"""The local operator's review decisions and immutable publishing inputs."""

import time
from dataclasses import dataclass, field
from typing import Literal

from devflow.policy import LocalStore, stable_hash

Decision = Literal["pending", "approved", "rejected"]


@dataclass(frozen=True)
class ApprovedComment:
    pr_url: str
    head: str
    body: str
    issue: int | None
    token: str = field(repr=False)
    actor: str | None

    @property
    def service(self) -> str:
        return "github" if self.issue is None else "tickets"

    @property
    def operation(self) -> str:
        return "comment_on_pr" if self.issue is None else "add_comment"

    def arguments(self) -> dict:
        target_fields = {"head": self.head} if self.issue is None else {"number": self.issue}
        return {"pr_url": self.pr_url, "body": self.body, "approval": self.token, **target_fields}


@dataclass
class HumanReview:
    pr_url: str
    head: str
    issue: int | None
    decision: Decision = "pending"
    pr_body: str = ""
    issue_body: str = ""
    feedback: str = ""
    approvals: tuple[ApprovedComment, ...] = ()
    expires: float = 0
    outcomes: dict[str, tuple[bool, str]] = field(default_factory=dict)

    def approve(self, store: LocalStore, handle: str | None) -> None:
        if self.decision != "pending":
            raise ValueError("Reopen this review before changing the decision.")
        if self.issue_body.strip() and self.issue is None:
            raise ValueError("The draft has no linked issue.")
        drafts = [
            (issue, body)
            for issue, body in ((None, self.pr_body), (self.issue, self.issue_body))
            if body.strip()
        ]
        if not drafts or any(len(body) > 8000 for _, body in drafts):
            raise ValueError("Enter at least one comment of up to 8,000 characters.")
        actor = stable_hash(handle) if handle else None
        created = []
        expires = time.time() + 300
        try:
            for issue, body in drafts:
                operation = "comment_on_pr" if issue is None else "add_comment"
                target_field = {"head": self.head} if issue is None else {"number": issue}
                token = store.approve(
                    operation,
                    {"target": self.pr_url, "body": body, **target_field},
                    actor=actor,
                )
                created.append(ApprovedComment(self.pr_url, self.head, body, issue, token, actor))
        except Exception:
            store.revoke_approvals([comment.token for comment in created])
            raise
        self.approvals = tuple(created)
        self.expires = expires
        self.decision = "approved"
        store.log("operator", "human_review", "approved")

    def reopen(self, store: LocalStore) -> None:
        store.revoke_approvals([comment.token for comment in self.approvals])
        self.approvals = ()
        self.expires = 0
        if self.outcomes.get("comment_on_pr", (False, ""))[0]:
            self.pr_body = ""
        if self.outcomes.get("add_comment", (False, ""))[0]:
            self.issue_body = ""
        self.outcomes.clear()
        self.decision = "pending"
        store.log("operator", "human_review", "reopened")

    def reject(self, store: LocalStore) -> None:
        if self.decision != "pending":
            raise ValueError("Reopen this review before changing the decision.")
        self.decision = "rejected"
        store.log("operator", "human_review", "rejected")

    def authorize_publish(self, comment: ApprovedComment, handle: str | None) -> None:
        if self.decision != "approved" or comment not in self.approvals:
            raise ValueError("A human must approve this comment before publishing.")
        if comment.operation in self.outcomes:
            raise ValueError("This comment was already attempted.")
        if self.expires <= time.time():
            raise ValueError("Approval expired. Reopen the review and approve it again.")
        if comment.actor != (stable_hash(handle) if handle else None):
            raise ValueError("The GitHub session changed. Reopen the review and approve it again.")
