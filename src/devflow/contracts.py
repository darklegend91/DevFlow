import re
from typing import Literal

from pydantic import BaseModel, Field

PR_URL = re.compile(
    r"https://github\.com/([A-Za-z0-9][A-Za-z0-9-]{0,38})/"
    r"([A-Za-z0-9_][A-Za-z0-9._-]{0,99})/pull/([1-9][0-9]{0,9})/?"
)
SHA = r"^[a-f0-9]{40}$"
DEMO_URL = "https://github.com/demo/devflow/pull/1"


class PullRef(BaseModel):
    owner: str
    repo: str
    number: int

    @classmethod
    def parse(cls, value: str) -> "PullRef":
        match = PR_URL.fullmatch(value.strip())
        if not match:
            raise ValueError("Enter a GitHub URL like https://github.com/owner/repo/pull/123.")
        owner, repo, number = match.groups()
        return cls(owner=owner.lower(), repo=repo.lower(), number=int(number))

    @property
    def repository(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.repository}/pull/{self.number}"

    @property
    def api_path(self) -> str:
        return f"/repos/{self.repository}/pulls/{self.number}"


class ChangedFile(BaseModel):
    path: str
    patch: str | None


class PullEvidence(BaseModel):
    url: str
    title: str
    description: str
    head: str = Field(pattern=SHA)
    base: str = Field(pattern=SHA)
    files: list[ChangedFile]
    limitations: list[str] = Field(default_factory=list)


class TestFailure(BaseModel):
    node: str = Field(max_length=300)
    detail: str = Field(max_length=1800)
    output: str = Field(default="", max_length=800)
    network_required: bool = False


class RepositoryItem(BaseModel):
    number: int = Field(ge=1, le=9_999_999_999)
    title: str = Field(max_length=300)
    status: Literal["open", "closed", "draft"]


class RepositoryPage(BaseModel):
    items: list[RepositoryItem] = Field(default_factory=list, max_length=30)
    has_next: bool = False


TestSuite = Literal["all", "unit", "network"]


class TestResult(BaseModel):
    status: Literal["simulated", "unavailable", "passed", "failed", "error", "timeout"]
    message: str
    run_id: str | None = None
    coverage_uri: str | None = None
    passed: int | None = None
    failed: int | None = None
    skipped: int | None = None
    source_commit: str | None = Field(default=None, pattern=SHA)
    suite: TestSuite = "all"
    network_disabled: bool = False
    failure_logs: list[TestFailure] = Field(default_factory=list, max_length=50)
    omitted_failure_logs: int = Field(default=0, ge=0, le=100_000)
    runner_log: str = Field(default="", max_length=4500)


class Finding(BaseModel):
    file: str
    evidence: str = Field(min_length=5, max_length=300)
    issue: str = Field(min_length=5, max_length=400)
    recommendation: str = Field(min_length=5, max_length=400)


class TestFailureAnalysis(BaseModel):
    test_name: str = Field(min_length=1, max_length=300)
    cause: str = Field(min_length=5, max_length=600)
    next_step: str = Field(min_length=5, max_length=400)


class ReviewDraft(BaseModel):
    summary: str = Field(min_length=1, max_length=1000)
    changes_summary: str = Field(default="", max_length=1500)
    findings: list[Finding] = Field(default_factory=list, max_length=8)
    test_failure_analysis: list[TestFailureAnalysis] = Field(default_factory=list, max_length=10)
