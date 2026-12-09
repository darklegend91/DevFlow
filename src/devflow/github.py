import asyncio
import json
import os
from pathlib import Path

import httpx

from devflow.contracts import PullEvidence, PullRef, RepositoryItem, RepositoryPage
from devflow.oauth import github_session
from devflow.policy import allowed_repositories, redact

MAX_RESPONSE = 3_000_000
MAX_FILES = 30
PATCH_BUDGET = 48_000
BLOCKED_BASENAMES = {".netrc", ".npmrc", ".pypirc", ".git-credentials", "id_rsa", "id_ed25519"}


def credential(write: bool, *, issue: bool) -> str | None:
    account = github_session.get()
    if account is not None:
        if write and not account.can_write:
            raise ValueError("The connected GitHub account is in read-only mode.")
        return account.token
    if issue:
        setting = (
            "DEVFLOW_GITHUB_ISSUE_TOKEN_FILE" if write else "DEVFLOW_GITHUB_ISSUE_READ_TOKEN_FILE"
        )
    else:
        setting = (
            "DEVFLOW_GITHUB_WRITE_TOKEN_FILE" if write else "DEVFLOW_GITHUB_PR_READ_TOKEN_FILE"
        )
    path = os.getenv(setting)
    if not path:
        if write:
            raise ValueError("Configure a scoped GitHub write credential first.")
        return None
    try:
        file = Path(path).expanduser()
        if file.stat().st_mode & 0o077:
            raise ValueError("GitHub credential files must have mode 600 or stricter.")
        if not file.is_file() or file.stat().st_size > 4096:
            raise ValueError("Invalid GitHub credential file.")
        return file.read_text().strip() or None
    except OSError as exc:
        raise ValueError("Unable to read the configured GitHub credential file.") from exc


async def github(path: str, *, write_payload: dict | None = None) -> dict | list:
    data, _ = await request(path, write_payload=write_payload)
    return data


async def request(path: str, *, write_payload: dict | None = None) -> tuple[dict | list, bool]:
    endpoint = path.split("?", 1)[0]
    token = credential(
        write_payload is not None, issue="/issues/" in endpoint or endpoint.endswith("/issues")
    )
    if write_payload is not None and not token:
        raise ValueError("The configured GitHub write credential is empty.")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with (
            asyncio.timeout(20),
            httpx.AsyncClient(
                base_url="https://api.github.com",
                timeout=10,
                follow_redirects=False,
                trust_env=False,
                headers=headers,
            ) as client,
            client.stream(
                "GET" if write_payload is None else "POST",
                path,
                json=write_payload,
            ) as response,
        ):
            if not response.is_success:
                explanations = {
                    401: "check the GitHub credential",
                    403: "check permissions or rate limits",
                    404: (
                        "check the URL and repository access. For a private repository, "
                        "reconnect with GitHub repo access or configure a scoped read token"
                    ),
                    429: "wait for the rate limit to reset",
                }
                detail = explanations.get(response.status_code, "check the GitHub request")
                raise ValueError(f"GitHub returned HTTP {response.status_code}. {detail}.")
            body = bytearray()
            async for chunk in response.aiter_bytes(16_384):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE:
                    raise ValueError("GitHub response exceeds the size limit.")
            return json.loads(body), "next" in response.links
    except (httpx.RequestError, TimeoutError, json.JSONDecodeError) as exc:
        raise ValueError("GitHub did not return a usable response.") from exc


async def repository_page(owner: str, repo: str, kind: str, page: int) -> RepositoryPage:
    ref = PullRef.parse(f"https://github.com/{owner}/{repo}/pull/1")
    if ref.repository not in allowed_repositories():
        raise ValueError("This repository is not in DEVFLOW_GITHUB_REPOS.")
    if kind not in {"pulls", "issues"} or not 1 <= page <= 100_000:
        raise ValueError("Invalid repository list or page.")
    path = f"/repos/{ref.repository}/{kind}?state=all&per_page=30&page={page}"
    records, has_next = await request(path)
    if not isinstance(records, list):
        raise ValueError("GitHub did not return a repository list.")
    items = []
    for row in records:
        if kind == "issues" and "pull_request" in row:
            continue
        status = "draft" if row.get("draft") and row["state"] == "open" else row["state"]
        items.append(
            RepositoryItem(
                number=row["number"],
                title=redact(row["title"], 300),
                status=status,
            )
        )
    return RepositoryPage(items=items, has_next=has_next)


async def metadata(ref: PullRef) -> dict:
    data = await github(ref.api_path)
    return {
        "url": ref.url,
        "title": redact(data["title"], 300),
        "description": redact(data.get("body") or "", 4000),
        "head": data["head"]["sha"],
        "base": data["base"]["sha"],
        "changed_files": data["changed_files"],
    }


def sensitive_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return (
        name == ".env"
        or name.startswith(".env.")
        or name in BLOCKED_BASENAMES
        or name.endswith((".key", ".pem", ".p12", ".pfx"))
    )


async def evidence(ref: PullRef) -> PullEvidence:
    before = await metadata(ref)
    files = await github(f"{ref.api_path}/files?per_page={MAX_FILES}")
    after = await metadata(ref)
    if (before["head"], before["base"]) != (after["head"], after["base"]):
        raise ValueError("The PR changed while reading it. Start a fresh review.")
    result = []
    limitations = []
    remaining = PATCH_BUDGET
    for file in files:
        path = file["filename"]
        patch = file.get("patch")
        if not patch or sensitive_path(path) or sensitive_path(file.get("previous_filename", "")):
            limitations.append(f"Patch omitted or unavailable for {redact(path, 250)}.")
            patch = None
        else:
            safe = redact(patch, MAX_RESPONSE)
            patch = safe[:remaining] or None
            if len(safe) > remaining:
                limitations.append("Some patches exceeded the review size limit.")
            remaining -= len(patch or "")
        result.append({"path": redact(path, 300), "patch": patch})
    if before["changed_files"] > len(files):
        limitations.append(f"Only the first {MAX_FILES} changed files are available.")
    return PullEvidence.model_validate({**before, "files": result, "limitations": limitations})
