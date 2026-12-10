from pathlib import Path

import pytest

from devflow.contracts import PullRef
from devflow.policy import LocalStore


def test_rejects_non_github_pr():
    with pytest.raises(ValueError):
        PullRef.parse("https://github.com.example.com/org/repo/pull/1")


def test_approval_binds_body_head_and_is_single_use(tmp_path):
    store = LocalStore(tmp_path / "state.db")
    action = {"target": "demo/devflow#1", "head": "a" * 40, "body": "Check the empty input."}
    approval = store.approve("comment_on_pr", action)
    with pytest.raises(ValueError):
        store.claim(approval, "comment_on_pr", {**action, "body": "edited"})
    with pytest.raises(ValueError):
        store.claim(approval, "comment_on_pr", {**action, "head": "b" * 40})
    store.claim(approval, "comment_on_pr", action)
    with pytest.raises(ValueError):
        store.claim(approval, "comment_on_pr", action)


async def test_demo_crosses_mcp_and_audits(tmp_path, monkeypatch):
    from devflow.client import call
    from devflow.contracts import PullEvidence

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    result = await call("github", "get_diff", {"pr_url": "https://github.com/demo/devflow/pull/1"})
    evidence = PullEvidence.model_validate(result)
    assert evidence.head == "a" * 40
    assert evidence.files[0].path == "invoice.py"
    events = LocalStore(Path(tmp_path / "state.db")).recent()
    assert any(event["operation"] == "get_diff" and event["status"] == "ok" for event in events)


async def test_runner_reports_progress_and_refuses_local_execution(tmp_path, monkeypatch):
    from devflow.client import call

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    progress = []

    async def on_progress(value, total, message):
        progress.append((value, total, message))

    denied = await call("runner", "run_tests", {"path": ".."})
    assert denied["status"] == "unavailable"
    demo = await call("runner", "run_tests", {"path": "demo"}, progress=on_progress)
    assert demo["status"] == "simulated"
    assert [item[0] for item in progress] == [1, 2, 3]


async def test_mcp_rejects_unapproved_and_replayed_writes(tmp_path, monkeypatch):
    from devflow.client import McpError, call
    from devflow.contracts import DEMO_URL

    db = tmp_path / "state.db"
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(db))
    body = "Include the discount boundary."
    args = {"pr_url": DEMO_URL, "body": body, "head": "a" * 40}
    with pytest.raises(McpError):
        await call("github", "comment_on_pr", {**args, "approval": "invalid"})
    approval = LocalStore(db).approve(
        "comment_on_pr", {"target": DEMO_URL, "head": args["head"], "body": body}
    )
    result = await call("github", "comment_on_pr", {**args, "approval": approval})
    assert result == {"status": "simulated", "id": 1}
    with pytest.raises(McpError):
        await call("github", "comment_on_pr", {**args, "approval": approval})


def test_streamlit_demo_and_approval(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from devflow.contracts import DEMO_URL

    token_file = tmp_path / "write_token"
    token_file.write_text("test-token\n")
    token_file.chmod(0o600)
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "")
    monkeypatch.setenv("DEVFLOW_GITHUB_WRITE_TOKEN_FILE", str(token_file))
    app = AppTest.from_file(Path.cwd() / "streamlit_app.py", default_timeout=30).run()
    assert not app.exception
    assert not app.radio
    app.text_input(key="review_pr_url").set_value(DEMO_URL)
    app.button(key="start_review").click().run()
    assert not app.exception
    assert any("exactly 100" in element.value for element in app.text)
    assert not any(button.key == "publish_pr" for button in app.button)
    app.text_area(key="human_pr_body").set_value("Human-reviewed edit.")
    app.button(key="approve_review").click().run()
    assert any(element.value == "Human-reviewed edit." for element in app.text)
    store = LocalStore(tmp_path / "state.db")
    assert not any(
        event["service"] == "github" and event["operation"] == "comment_on_pr"
        for event in store.recent()
    )

    app.button(key="reopen_review").click().run()
    assert not any(button.key == "publish_pr" for button in app.button)
    app.button(key="reject_review").click().run()
    assert not any(button.key == "publish_pr" for button in app.button)
    assert any(event["status"] == "rejected" for event in store.recent())

    app.button(key="reopen_review").click().run()
    app.text_area(key="human_pr_body").set_value("Approved after reconsideration.")
    app.button(key="approve_review").click().run()
    app.button(key="publish_pr").click().run()
    assert not app.exception
    assert any("Simulated comment" in element.value for element in app.success)
    assert not any(button.key == "publish_pr" for button in app.button)


async def test_desktop_client_can_read_prompt_and_coverage(tmp_path, monkeypatch):
    from pydantic import AnyUrl

    from devflow.client import local_session

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    async with local_session("github") as (session, _):
        result = await session.get_prompt("review_pull_request")
        assert "exact added line" in result.messages[0].content.text
    async with local_session("runner") as (session, _):
        result = await session.read_resource(AnyUrl("coverage://runs/demo-1"))
        assert '"kind":"simulated"' in result.contents[0].text


async def test_runner_handles_protocol_cancellation(tmp_path, monkeypatch):
    import asyncio

    from mcp.shared.exceptions import McpError as ProtocolError
    from mcp.types import CancelledNotification, CancelledNotificationParams, ClientNotification

    from devflow.client import local_session

    path = tmp_path / "state.db"
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(path))
    first_update = asyncio.Event()

    async def mark_progress(value, total, message):
        first_update.set()

    async with local_session("runner") as (session, _):
        # Session initialization and listing tools used IDs 0 and 1.
        pending = asyncio.create_task(
            session.call_tool("run_tests", {"path": "demo"}, progress_callback=mark_progress)
        )
        await asyncio.wait_for(first_update.wait(), timeout=3)
        await session.send_notification(
            ClientNotification(
                CancelledNotification(
                    params=CancelledNotificationParams(requestId=2, reason="Test cancellation")
                )
            )
        )
        async with asyncio.timeout(3):
            while not any(item["status"] == "cancelled" for item in LocalStore(path).recent()):
                await asyncio.sleep(0.025)
        with pytest.raises(ProtocolError, match="Request cancelled"):
            await asyncio.wait_for(pending, timeout=3)


async def test_crewai_generates_structured_review_with_local_model_double(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")

    from crewai import BaseLLM

    from devflow.contracts import ReviewDraft
    from devflow.demo import DEMO, DEMO_REVIEW
    from devflow.review import grounded, reviewer

    class FixtureModel(BaseLLM):
        def call(self, messages, **kwargs):
            return DEMO_REVIEW.model_dump_json()

        async def acall(self, messages, **kwargs):
            return self.call(messages, **kwargs)

    result = await reviewer(FixtureModel(model="devflow-test-model")).akickoff(
        inputs={"evidence": DEMO.model_dump_json()}
    )
    assert isinstance(result.pydantic, ReviewDraft)
    assert grounded(result.pydantic, DEMO).findings[0].file == "invoice.py"


async def test_git_tool_surface_is_exact():
    from devflow.server import make_server

    tools = await make_server("github").list_tools()
    assert {tool.name for tool in tools} == {
        "list_branches",
        "get_diff",
        "get_commit_history",
        "comment_on_pr",
    }


def test_pull_and_issue_read_credentials_are_separate(tmp_path, monkeypatch):
    from devflow.github import credential

    first = tmp_path / "pr"
    second = tmp_path / "issue"
    for file in (first, second):
        file.write_text(f"fixture-{file.name}")
        file.chmod(0o600)
    monkeypatch.setenv("DEVFLOW_GITHUB_PR_READ_TOKEN_FILE", str(first))
    monkeypatch.setenv("DEVFLOW_GITHUB_ISSUE_READ_TOKEN_FILE", str(second))
    assert credential(False, issue=False) == "fixture-pr"
    assert credential(False, issue=True) == "fixture-issue"


def test_reopening_revokes_the_previous_payload(tmp_path):
    from devflow.contracts import DEMO_URL
    from devflow.review_gate import HumanReview

    store = LocalStore(tmp_path / "state.db")
    gate = HumanReview(DEMO_URL, "a" * 40, 42, pr_body="First version.")
    gate.approve(store, None)
    (previous,) = gate.approvals
    gate.reopen(store)
    with pytest.raises(ValueError, match="must approve"):
        gate.authorize_publish(previous, None)
    with pytest.raises(ValueError, match="Approval"):
        store.claim(
            previous.token,
            previous.operation,
            {
                "target": previous.pr_url,
                "head": previous.head,
                "body": previous.body,
            },
        )


def test_ai_revision_returns_to_human_review(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    from devflow import review_ui
    from devflow.contracts import DEMO_URL

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "")

    async def revised(state, feedback):
        assert feedback == "Make the reasoning shorter."
        state.draft = state.draft.model_copy(update={"summary": "Revised invoice finding."})
        return True

    monkeypatch.setattr(review_ui, "generate_draft", revised)
    app = AppTest.from_file(Path.cwd() / "streamlit_app.py", default_timeout=30).run()
    app.text_input(key="review_pr_url").set_value(DEMO_URL)
    app.button(key="start_review").click().run()
    app.session_state["review"].model_review = True
    app.run()
    app.text_area(key="human_feedback").set_value("Make the reasoning shorter.")
    app.button(key="revise_review").click().run()
    assert not app.exception
    assert any("Revised invoice finding." in element.value for element in app.text)
    assert app.text_area(key="human_pr_body").value.startswith("Revised invoice finding.")
    assert not any(button.key == "publish_pr" for button in app.button)
    assert LocalStore(tmp_path / "state.db").recent()[0]["status"] == "revision_ready"
