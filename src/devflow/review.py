import asyncio
import json
import re

from crewai import LLM, Agent, Crew, Process, Task
from crewai.flow.flow import Flow, listen, start
from pydantic import BaseModel, Field, ValidationError

from devflow.client import McpError, advisory, call, read_coverage
from devflow.contracts import (
    DEMO_URL,
    PullEvidence,
    PullRef,
    ReviewDraft,
    TestFailureAnalysis,
    TestResult,
)
from devflow.demo import DEMO_REVIEW
from devflow.model import default_provider, draft_failure_message, model_options
from devflow.policy import redact, require_repo
from devflow.server import REVIEW_PROMPT


class ReviewState(BaseModel):
    pr_url: str = DEMO_URL
    ticket_number: int | None = None
    model_review: bool = False
    model_provider: str | None = None
    package: str = ""
    version: str = ""
    evidence: PullEvidence | None = None
    commits: list[dict] = Field(default_factory=list)
    ticket: dict | None = None
    tests: TestResult | None = None
    coverage_percent: float | None = None
    advisories: list[dict] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    draft: ReviewDraft | None = None
    draft_error: str | None = None


def reviewer(llm) -> Crew:
    agent = Agent(
        role="Pull request reviewer",
        goal="Identify evidence-backed correctness or regression issues.",
        backstory="You review code changes for maintainers and keep findings concise.",
        llm=llm,
        max_iter=3,
        max_retry_limit=1,
        allow_delegation=False,
        verbose=False,
    )
    task = Task(
        description=(
            REVIEW_PROMPT
            + " When human_revision is present, address the operator's feedback using "
            "the same evidence. The revised draft still needs human approval."
            + "\nSupplied evidence as JSON:\n{evidence}"
        ),
        expected_output=(
            "A concise review summary, a PR changes overview, detailed causes for any failing "
            "tests, and zero or more evidence-backed findings."
        ),
        agent=agent,
        output_pydantic=ReviewDraft,
    )
    return Crew(agents=[agent], tasks=[task], process=Process.sequential, tracing=False)


def grounded(draft: ReviewDraft, evidence: PullEvidence) -> ReviewDraft:
    blocks: dict[str, list[list[str]]] = {}
    for file in evidence.files:
        current: list[str] = []
        found: list[list[str]] = []
        in_hunk = False
        for line in (file.patch or "").splitlines():
            if in_hunk and line.startswith("+"):
                current.append(line[1:].strip())
                continue
            if current:
                found.append(current)
                current = []
            if line.startswith("@@"):
                in_hunk = True
        if current:
            found.append(current)
        blocks[file.path] = found

    def matches(quote: str, file: str) -> bool:
        lines = [line.strip() for line in quote.strip().splitlines()]
        bare = [
            line[1:].strip() if line.startswith("+") and not line.startswith("+++") else line
            for line in lines
        ]
        return bool(lines) and any(
            block[i : i + len(lines)] in (lines, bare)
            for block in blocks.get(file, [])
            for i in range(len(block) - len(lines) + 1)
        )

    findings = [item for item in draft.findings if matches(item.evidence, item.file)]
    return draft.model_copy(update={"findings": findings})


class ReviewFlow(Flow[ReviewState]):
    @start()
    async def collect(self):
        ref = PullRef.parse(self.state.pr_url)
        require_repo(ref)
        self.state.pr_url = ref.url
        self.state.evidence = PullEvidence.model_validate(
            await call("github", "get_diff", {"pr_url": ref.url})
        )

        async def optional(service, name, args):
            try:
                return await call(service, name, args)
            except McpError:
                self.state.notes.append(f"{name} was unavailable.")
                return {}

        if self.state.ticket_number is None:
            match = re.search(
                r"(?im)\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?|implements?)\s+#([1-9]\d{0,9})\b",
                self.state.evidence.description,
            )
            if match:
                self.state.ticket_number = int(match[1])

        async with asyncio.TaskGroup() as group:
            commits = group.create_task(
                optional("github", "get_commit_history", {"pr_url": ref.url})
            )
            tests = group.create_task(
                optional(
                    "runner",
                    "run_tests",
                    {
                        "path": "demo" if ref.url == DEMO_URL else ".",
                        "pr_url": ref.url,
                        "head": self.state.evidence.head,
                    },
                )
            )
            ticket = (
                group.create_task(
                    optional(
                        "tickets",
                        "get_ticket",
                        {"pr_url": ref.url, "number": self.state.ticket_number},
                    )
                )
                if self.state.ticket_number is not None
                else None
            )
        self.state.commits = commits.result().get("commits", [])
        self.state.tests = TestResult.model_validate(tests.result()) if tests.result() else None
        self.state.ticket = ticket.result() or None if ticket else None
        if self.state.tests and self.state.tests.coverage_uri:
            try:
                self.state.coverage_percent = await read_coverage(self.state.tests.coverage_uri)
            except McpError as exc:
                self.state.notes.append(str(exc))

        if self.state.package or self.state.version:
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,120}", self.state.package) or not re.fullmatch(
                r"[a-zA-Z0-9_.+!-]{1,64}", self.state.version
            ):
                self.state.notes.append("Enter a package name and an exact version for advisories.")
            else:
                try:
                    self.state.advisories = await advisory(self.state.package, self.state.version)
                    self.state.notes.append(
                        "Advisory lookup completed."
                        if self.state.advisories
                        else "No advisories returned for this version."
                    )
                except McpError as exc:
                    self.state.notes.append(str(exc))

    @listen(collect)
    async def draft_review(self):
        evidence = self.state.evidence
        if evidence is None:
            raise ValueError("No pull request evidence was collected.")
        if not self.state.model_review:
            if evidence.url == DEMO_URL:
                self.state.draft = DEMO_REVIEW
            return
        await generate_draft(self.state)


class ReviewOutputError(ValueError):
    """The model response contains no valid DevFlow review draft."""


def parse_review_result(result) -> ReviewDraft:
    for item in (result.pydantic, result.json_dict, result.raw):
        try:
            if isinstance(item, BaseModel):
                return ReviewDraft.model_validate(item.model_dump())
            if isinstance(item, dict):
                return ReviewDraft.model_validate(item)
            if isinstance(item, str):
                text = item.strip()
                fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)```", text, re.IGNORECASE)
                return ReviewDraft.model_validate_json(fenced[1] if fenced else text)
        except ValidationError:
            continue
    raise ReviewOutputError("The model output did not match the review format.")


async def generate_draft(state: ReviewState, feedback: str = "") -> bool:
    evidence = state.evidence
    if evidence is None:
        raise ValueError("No pull request evidence was collected.")
    state.draft_error = None
    provider = state.model_provider or default_provider()
    try:
        options = model_options(provider)
    except ValueError as exc:
        state.draft_error = str(exc)
        return False

    tests_payload = None
    if state.tests:
        tests_payload = state.tests.model_dump(exclude={"runner_log"})
        tests_payload["failure_logs"] = [
            {
                "node": redact(item.node, 300),
                "detail": redact(item.detail, 900),
                "output": redact(item.output, 400),
                "network_required": item.network_required,
            }
            for item in state.tests.failure_logs[:10]
        ]

    data = {
        **evidence.model_dump(),
        "commits": state.commits,
        "ticket": state.ticket,
        "tests": tests_payload,
        "advisories": state.advisories,
    }
    if feedback:
        data["human_revision"] = {
            "feedback": feedback,
            "previous_draft": state.draft.model_dump() if state.draft else None,
        }
    try:
        llm = LLM(**options)
        async with asyncio.timeout(45):
            result = await reviewer(llm).akickoff(inputs={"evidence": json.dumps(data)})
        draft = parse_review_result(result)
    except ReviewOutputError:
        state.draft_error = "The model returned an invalid review format. Retry the AI draft."
        return False
    except Exception as exc:
        state.draft_error = draft_failure_message(provider, exc)
        return False
    state.draft = grounded(draft, evidence)
    state.draft.summary = redact(state.draft.summary, 1000)
    state.draft.changes_summary = redact(state.draft.changes_summary, 1500)
    state.draft.test_failure_analysis = [
        TestFailureAnalysis(
            test_name=redact(item.test_name, 300),
            cause=redact(item.cause, 600),
            next_step=redact(item.next_step, 400),
        )
        for item in state.draft.test_failure_analysis
    ]
    if len(state.draft.findings) != len(draft.findings):
        state.notes.append("Removed model findings without matching added lines.")
    return True


async def run_review(inputs: dict) -> ReviewState:
    flow = ReviewFlow(tracing=False)
    await flow.akickoff(inputs=inputs)
    return flow.state


def comment_text(state: ReviewState) -> str:
    if state.draft is None:
        return ""
    lines = [state.draft.summary]
    for item in state.draft.findings:
        lines.extend(
            ["", f"- {item.file}: {item.issue}", f"  Suggested fix: {item.recommendation}"]
        )
    lines.extend(
        ["", "Tests: " + (state.tests.message if state.tests else "No test results available.")]
    )
    return "\n".join(lines)
