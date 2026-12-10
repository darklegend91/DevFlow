"""Authenticated HTTP entry point for the hosted DevFlow dashboard."""

import asyncio
import hmac
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import wraps
from typing import Literal
from urllib.parse import urlsplit

import uvicorn
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from devflow import oauth
from devflow.client import (
    McpError,
    active_github_handle,
    call,
    local_session,
    read_coverage,
    read_repository,
)
from devflow.contracts import DEMO_URL, PullRef, TestResult, TestSuite
from devflow.model import available_providers, default_provider
from devflow.policy import LocalStore, allowed_repositories, redact, require_repo, stable_hash
from devflow.review import ReviewState, comment_text, generate_draft, run_review
from devflow.review_gate import HumanReview
from devflow.settings import SERVICES

LOGGER = logging.getLogger(__name__)
MAX_JOBS = 64
MAX_ACTIVE = 4
RESULT_LIFETIME = 3600
JOB_TIMEOUT = 240
OPERATIONS = {"publish_pr": "comment_on_pr", "publish_issue": "add_comment"}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignIn(Input):
    attempt: str = Field(pattern=oauth.HANDLE.pattern, min_length=43, max_length=43)
    proof: str = Field(pattern=oauth.HANDLE.pattern, min_length=43, max_length=43)


class PullInput(Input):
    pr_url: str = Field(max_length=220)


class ReviewInput(PullInput):
    ticket_number: int | None = Field(default=None, ge=1, le=9_999_999_999)
    model_review: bool = False
    model_provider: Literal["groq", "openai"] | None = None
    package: str = Field(default="", max_length=120)
    version: str = Field(default="", max_length=64)


class TestInput(PullInput):
    suite: TestSuite = "all"


class DecisionInput(Input):
    action: Literal["approve", "reject", "reopen", "publish_pr", "publish_issue", "revise"]
    pr_body: str = Field(default="", max_length=8000)
    issue_body: str = Field(default="", max_length=8000)
    feedback: str = Field(default="", max_length=2000)


@dataclass
class Job:
    owner: str
    kind: Literal["review", "tests"]
    status: str = "running"
    progress: str = "Starting…"
    error: str | None = None
    result: dict | None = None
    review: ReviewState | None = None
    gate: HumanReview | None = None
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    expires: float = 0

    def snapshot(self) -> dict:
        data = {
            "kind": self.kind,
            "status": self.status,
            "progress": self.progress,
            "error": self.error,
            "result": self.result,
        }
        if self.review:
            data["result"] = self.review.model_dump(mode="json")
        if self.gate:
            data["review"] = {
                "decision": self.gate.decision,
                "pr_body": self.gate.pr_body,
                "issue_body": self.gate.issue_body,
                "issue": self.gate.issue,
                "expires": self.gate.expires,
                "outcomes": self.gate.outcomes,
            }
        return data

    def revoke(self) -> None:
        if self.gate:
            LocalStore().revoke_approvals([comment.token for comment in self.gate.approvals])


def response(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "no-store"})


async def api_error(_request: Request, exc: HTTPException) -> JSONResponse:
    return response({"error": exc.detail}, exc.status_code)


async def unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
    LOGGER.error("Cloud API request failed (%s)", type(exc).__name__)
    return response({"error": "DevFlow could not complete this request."}, 500)


def authenticated(*, user: bool = True):
    def decorate(endpoint):
        @wraps(endpoint)
        async def run(request: Request):
            expected = "Bearer " + request.app.state.token
            supplied = request.headers.get("Authorization", "")
            if not hmac.compare_digest(expected.encode(), supplied.encode()):
                raise HTTPException(401, "Invalid dashboard credential.")
            if user:
                handle = request.headers.get(oauth.HEADER, "")
                account = oauth.Vault().session(handle)
                if account is None:
                    raise HTTPException(401, "Connect GitHub to continue.")
                if account.login.lower() not in request.app.state.users:
                    raise HTTPException(
                        403, "This GitHub account is outside the dashboard allow-list."
                    )
                request.state.handle = handle
                request.state.account = account
            try:
                return await endpoint(request)
            except McpError as exc:
                raise HTTPException(502, redact(str(exc), 350)) from exc
            except ValueError as exc:
                raise HTTPException(400, redact(str(exc), 350)) from exc

        return run

    return decorate


async def body(request: Request, model: type[Input]):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 96_000:
            raise HTTPException(413, "Request exceeds the size limit.")
        data.extend(chunk)
    try:
        return model.model_validate_json(data)
    except ValidationError as exc:
        first = exc.errors(include_input=False)[0]
        field = ".".join(str(item) for item in first["loc"])
        raise HTTPException(422, f"Invalid request field: {field or 'body'}.") from exc


def live_pull(value: str) -> PullRef:
    ref = PullRef.parse(value)
    require_repo(ref)
    if ref.url == DEMO_URL:
        raise ValueError("Use a real GitHub pull request in the hosted dashboard.")
    return ref


async def health(_request: Request):
    return response({"status": "ok"})


@authenticated(user=False)
async def begin_sign_in(request: Request):
    if not oauth.configured():
        raise HTTPException(503, "GitHub OAuth is not configured on AWS.")
    attempt, proof = oauth.Vault().begin()
    return response(
        {
            "attempt": attempt,
            "proof": proof,
            "authorize_url": f"{request.app.state.oauth_origin}/auth/github/start/{attempt}",
        }
    )


@authenticated(user=False)
async def finish_sign_in(request: Request):
    attempt = await body(request, SignIn)
    vault = oauth.Vault()
    handle = vault.finish(attempt.attempt, attempt.proof)
    if handle is None:
        return response({"ready": False})
    account = vault.session(handle)
    if account is None or account.login.lower() not in request.app.state.users:
        vault.disconnect(handle)
        raise HTTPException(403, "This GitHub account is outside the dashboard allow-list.")
    return response({"ready": True, "handle": handle})


@authenticated()
async def disconnect(request: Request):
    handle = request.state.handle
    owner = stable_hash(handle)
    jobs = request.app.state.jobs
    oauth.Vault().disconnect(handle)
    for job_id, job in list(jobs.items()):
        if job.owner == owner:
            if job.task and not job.task.done():
                job.task.cancel()
            async with job.lock:
                job.revoke()
                jobs.pop(job_id, None)
    return response({"status": "disconnected"})


@authenticated()
async def configuration(request: Request):
    account = request.state.account
    return response(
        {
            "login": account.login,
            "can_write": account.can_write,
            "repositories": sorted(allowed_repositories()),
            "providers": available_providers(),
            "default_provider": default_provider(),
        }
    )


@authenticated()
async def mcp_status(_request: Request):
    async def inspect(service: str) -> dict:
        try:
            async with asyncio.timeout(5), local_session(service) as (_, tools):
                return {"service": service, "status": "available", "tools": sorted(tools)}
        except Exception:
            return {"service": service, "status": "unavailable", "tools": []}

    return response({"servers": await asyncio.gather(*(inspect(service) for service in SERVICES))})


@authenticated()
async def repository(request: Request):
    name = request.query_params.get("repo", "")
    ref = PullRef.parse(f"https://github.com/{name}/pull/1")
    require_repo(ref)
    kind = request.path_params["kind"]
    page = int(request.query_params.get("page", "1"))
    result = await read_repository(ref.repository, kind, page, request.state.handle)
    return response(result.model_dump(mode="json"))


async def execute_job(job: Job, operation, handle: str) -> None:
    context = active_github_handle.set(handle)
    try:
        async with asyncio.timeout(JOB_TIMEOUT):
            await operation()
        job.status = "completed"
    except asyncio.CancelledError:
        job.status = "cancelled"
        raise
    except TimeoutError:
        job.status, job.error = "failed", "The job timed out."
    except ValueError as exc:
        job.status, job.error = "failed", redact(str(exc), 350)
    except Exception as exc:
        LOGGER.error("Cloud %s job failed (%s)", job.kind, type(exc).__name__)
        job.status, job.error = "failed", "The job failed. Check the AWS service logs."
    finally:
        active_github_handle.reset(context)
        job.expires = time.monotonic() + RESULT_LIFETIME


def start_job(request: Request, kind: Literal["review", "tests"], operation) -> JSONResponse:
    jobs = request.app.state.jobs
    now = time.monotonic()
    for job_id, job in list(jobs.items()):
        if job.expires and now >= job.expires and not job.lock.locked():
            job.revoke()
            del jobs[job_id]
    owner = stable_hash(request.state.handle)
    active = [job for job in jobs.values() if job.status == "running"]
    if len(jobs) >= MAX_JOBS or len(active) >= MAX_ACTIVE:
        raise HTTPException(429, "The backend is busy. Try again shortly.")
    if any(job.owner == owner and job.kind == kind for job in active):
        raise HTTPException(409, "A job of this type is already running for this session.")
    if kind == "review":
        previous = {
            key: job for key, job in jobs.items() if job.owner == owner and job.kind == "review"
        }
        if any(job.lock.locked() for job in previous.values()):
            raise HTTPException(
                409, "Wait for the current approval or publishing action to finish."
            )
        for key, job in previous.items():
            job.revoke()
            del jobs[key]
    job = Job(owner=owner, kind=kind)
    key = secrets.token_urlsafe(24)
    jobs[key] = job
    job.task = asyncio.create_task(execute_job(job, lambda: operation(job), request.state.handle))
    return response({"id": key, "status": job.status}, 202)


@authenticated()
async def start_review(request: Request):
    inputs = await body(request, ReviewInput)
    ref = live_pull(inputs.pr_url)

    async def work(job: Job):
        job.progress = "Collecting evidence, running tests, and preparing the review"
        state = await run_review({**inputs.model_dump(), "pr_url": ref.url})
        job.review = state
        if state.evidence:
            job.gate = HumanReview(
                ref.url,
                state.evidence.head,
                state.ticket["number"] if state.ticket else None,
                pr_body=comment_text(state),
            )

    return start_job(request, "review", work)


@authenticated()
async def start_tests(request: Request):
    inputs = await body(request, TestInput)
    ref = live_pull(inputs.pr_url)

    async def work(job: Job):
        job.progress = "Looking up the exact PR commit"
        evidence = await call("github", "get_diff", {"pr_url": ref.url})

        async def progress(_value, _total, message):
            if message:
                job.progress = redact(message, 250)

        args = {"path": ".", "pr_url": ref.url, "head": evidence["head"], "suite": inputs.suite}
        result = TestResult.model_validate(
            await call("runner", "run_tests", args, progress=progress)
        )
        coverage = None
        if result.coverage_uri:
            try:
                coverage = await read_coverage(result.coverage_uri)
            except McpError:
                pass
        job.result = {"tests": result.model_dump(mode="json"), "coverage_percent": coverage}

    return start_job(request, "tests", work)


def own_job(request: Request) -> Job:
    job = request.app.state.jobs.get(request.path_params["job_id"])
    owner = stable_hash(request.state.handle)
    if not job or job.owner != owner or (job.expires and time.monotonic() >= job.expires):
        raise HTTPException(404, "This job expired or is unavailable in this session.")
    return job


@authenticated()
async def job_status(request: Request):
    job = own_job(request)
    if request.method == "DELETE" and job.task and not job.task.done():
        job.status = "cancelled"
        job.expires = time.monotonic() + RESULT_LIFETIME
        job.task.cancel()
    return response(job.snapshot())


async def publish(job: Job, action: str, handle: str) -> None:
    gate = job.gate
    target = next((item for item in gate.approvals if item.operation == OPERATIONS[action]), None)
    if target is None:
        raise HTTPException(409, "Approve this comment before publishing.")
    try:
        gate.authorize_publish(target, handle)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    context = active_github_handle.set(handle)
    try:
        if target.issue is not None:
            evidence = await call("github", "get_diff", {"pr_url": target.pr_url})
            if evidence["head"] != target.head:
                raise ValueError("The PR changed. Run a fresh review before publishing.")
        posted = await call(target.service, target.operation, target.arguments())
        comment_id = posted["id"]
    except (Exception, asyncio.CancelledError):
        LocalStore().revoke_approvals([target.token])
        gate.outcomes[target.operation] = (
            False,
            "Publishing failed. Check GitHub before requesting a new approval.",
        )
        raise
    finally:
        active_github_handle.reset(context)
    gate.outcomes[target.operation] = (True, f"GitHub comment published. ID {comment_id}.")


@authenticated()
async def review_action(request: Request):
    job = own_job(request)
    inputs = await body(request, DecisionInput)
    action = inputs.action
    handle = request.state.handle
    async with job.lock:
        # Recheck after waiting for another action or a disconnect.
        own_job(request)
        if oauth.Vault().session(handle) is None:
            raise HTTPException(401, "Connect GitHub to continue.")
        gate = job.gate
        if job.status != "completed" or not gate:
            raise HTTPException(409, "Wait for a review with evidence before taking action.")
        if action in {*OPERATIONS, "approve"} and not request.state.account.can_write:
            raise HTTPException(403, "Reconnect with a GitHub scope that can post comments.")
        store = LocalStore()
        if action == "approve":
            if gate.decision != "pending":
                raise HTTPException(409, "Reopen this review before changing the decision.")
            previous = gate.pr_body, gate.issue_body
            gate.pr_body, gate.issue_body = inputs.pr_body, inputs.issue_body
            try:
                gate.approve(store, handle)
            except Exception:
                gate.pr_body, gate.issue_body = previous
                raise
        elif action == "reject":
            gate.reject(store)
        elif action == "reopen":
            gate.reopen(store)
        elif action == "revise":
            if gate.decision != "pending" or not job.review.model_review:
                raise HTTPException(409, "A pending AI review is required.")
            if (
                sum(item.status == "running" for item in request.app.state.jobs.values())
                >= MAX_ACTIVE
            ):
                raise HTTPException(429, "The backend is busy. Try again shortly.")
            if job.review.draft and not inputs.feedback.strip():
                raise ValueError("Describe what the agent should revise.")

            async def revise():
                store.log("operator", "human_review", "revision_requested")
                if await generate_draft(job.review, inputs.feedback.strip()):
                    gate.pr_body = comment_text(job.review)
                    store.log("operator", "human_review", "revision_ready")

            job.status, job.progress, job.error = "running", "Preparing the AI draft", None
            job.expires = 0
            job.task = asyncio.create_task(execute_job(job, revise, handle))
        else:
            await publish(job, action, handle)
        return response(job.snapshot())


@asynccontextmanager
async def lifespan(app):
    yield
    tasks = [job.task for job in app.state.jobs.values() if job.task and not job.task.done()]
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def create_app() -> Starlette:
    token = os.getenv("DEVFLOW_CLOUD_API_TOKEN", "")
    public_url = os.getenv("DEVFLOW_PUBLIC_API_URL", "").rstrip("/")
    url = urlsplit(public_url)
    users = {
        name.strip().lower()
        for name in os.getenv("DEVFLOW_CLOUD_USERS", "").split(",")
        if name.strip()
    }
    if len(token) < 32 or not token.isascii() or not users:
        raise ValueError(
            "Set DEVFLOW_CLOUD_API_TOKEN (32+ ASCII characters) and DEVFLOW_CLOUD_USERS."
        )
    if (
        url.scheme != "https"
        or not url.hostname
        or (url.path or url.query or url.fragment or url.username or url.password)
    ):
        raise ValueError("Set DEVFLOW_PUBLIC_API_URL to the external HTTPS origin.")
    app = Starlette(
        routes=[
            Route("/healthz", health),
            Route("/auth/github/start/{attempt}", oauth.start),
            Route("/auth/github/callback", oauth.callback),
            Route("/v1/auth/begin", begin_sign_in, methods=["POST"]),
            Route("/v1/auth/finish", finish_sign_in, methods=["POST"]),
            Route("/v1/auth/disconnect", disconnect, methods=["POST"]),
            Route("/v1/config", configuration),
            Route("/v1/mcp/status", mcp_status),
            Route("/v1/repository/{kind}", repository),
            Route("/v1/reviews", start_review, methods=["POST"]),
            Route("/v1/tests", start_tests, methods=["POST"]),
            Route("/v1/jobs/{job_id}", job_status, methods=["GET", "DELETE"]),
            Route("/v1/jobs/{job_id}/review", review_action, methods=["POST"]),
        ],
        exception_handlers={HTTPException: api_error, Exception: unexpected_error},
        lifespan=lifespan,
    )
    app.state.token = token
    app.state.users = users
    app.state.oauth_origin = public_url
    app.state.jobs = {}
    return app


def main() -> None:
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    uvicorn.run(
        create_app(),
        host="0.0.0.0",
        port=int(os.getenv("DEVFLOW_CLOUD_PORT", "8080")),
        access_log=False,
        proxy_headers=False,
        workers=1,
    )


if __name__ == "__main__":
    main()
