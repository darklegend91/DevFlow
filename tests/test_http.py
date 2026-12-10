import asyncio
import socket
import sys
from pathlib import Path

import httpx
import pytest
from mcp.shared.exceptions import McpError as ProtocolError
from mcp.types import CancelledNotification, CancelledNotificationParams, ClientNotification
from streamlit.testing.v1 import AppTest

from devflow.client import McpError, active_github_handle, call, local_session
from devflow.contracts import DEMO_URL
from devflow.oauth import Vault
from devflow.policy import LocalStore, stable_hash
from devflow.settings import SERVICES, endpoint, token


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def test_http_clients_tools_approval_and_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVFLOW_TRANSPORT", "http")
    # Some terminal and IDE configurations expose this directory as a search path.
    monkeypatch.setenv("PYTHONPATH", str(Path.cwd() / "src" / "devflow"))
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_MCP_TOKEN_DIR", str(tmp_path / "tokens"))
    reserved = set()
    for name in SERVICES:
        chosen = free_port()
        while chosen in reserved:
            chosen = free_port()
        reserved.add(chosen)
        monkeypatch.setenv(f"DEVFLOW_{name.upper()}_PORT", str(chosen))

    server = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "devflow.mcp_http", "all", "--no-oauth"
    )
    try:
        async with httpx.AsyncClient(trust_env=False) as http:
            async with asyncio.timeout(12):
                for name in SERVICES:
                    while True:
                        try:
                            response = await http.get(endpoint(name))
                            if response.status_code == 401:
                                break
                        except httpx.ConnectError:
                            pass
                        await asyncio.sleep(0.075)
            for name in SERVICES:
                wrong = await http.get(endpoint(name), headers={"Authorization": "Bearer invalid"})
                assert wrong.status_code == 401
                rebinding = await http.get(
                    endpoint(name),
                    headers={
                        "Authorization": f"Bearer {token(name)}",
                        "Origin": "https://other.example",
                    },
                )
                assert rebinding.status_code == 403
                forged_host = await http.get(
                    endpoint(name),
                    headers={
                        "Authorization": f"Bearer {token(name)}",
                        "Host": "other.example",
                    },
                )
                assert forged_host.status_code == 403

        async with httpx.AsyncClient(trust_env=False) as http:
            cross_service = await http.get(
                endpoint("runner"),
                headers={
                    "Authorization": f"Bearer {token('github')}",
                },
            )
            assert cross_service.status_code == 401

        async with local_session("github") as (_, tools):
            assert set(tools) == {
                "get_diff",
                "list_branches",
                "get_commit_history",
                "comment_on_pr",
            }
        async with local_session("tickets") as (_, tools):
            assert set(tools) == {"get_ticket", "add_comment"}
        async with local_session("runner") as (_, tools):
            assert set(tools) == {"run_tests"}

        updates = []

        async def progress(value, total, message):
            updates.append(value)

        result = await call("runner", "run_tests", {"path": "demo"}, progress=progress)
        assert result["status"] == "simulated"
        assert updates == [1, 2, 3]
        assert (await call("github", "get_diff", {"pr_url": DEMO_URL}))["head"] == "a" * 40

        ticket_args = {"pr_url": DEMO_URL, "number": 42, "body": "Evaluate the boundary."}
        with pytest.raises(McpError, match="Approval"):
            await call("tickets", "add_comment", {**ticket_args, "approval": "invalid"})
        approval = LocalStore().approve(
            "add_comment",
            {
                "target": DEMO_URL,
                "number": 42,
                "body": ticket_args["body"],
            },
        )
        assert (
            await call(
                "tickets",
                "add_comment",
                {
                    **ticket_args,
                    "approval": approval,
                },
            )
        )["status"] == "simulated"

        first_update = asyncio.Event()

        async def first_progress(value, total, message):
            first_update.set()

        async with local_session("runner") as (session, _):
            pending = asyncio.create_task(
                session.call_tool("run_tests", {"path": "demo"}, progress_callback=first_progress)
            )
            await asyncio.wait_for(first_update.wait(), timeout=3)
            await session.send_notification(
                ClientNotification(
                    CancelledNotification(
                        params=CancelledNotificationParams(
                            requestId=2, reason="HTTP cancellation test"
                        )
                    )
                )
            )
            with pytest.raises(ProtocolError, match="Request cancelled"):
                await asyncio.wait_for(pending, timeout=3)
        assert any(
            row["operation"] == "run_tests" and row["status"] == "cancelled"
            for row in LocalStore().recent()
        )

        import time

        vault = Vault()
        attempt, proof = vault.begin()
        browser, _ = vault.start(attempt, "public_repo")
        vault.accept_callback(attempt, browser)
        vault.complete(attempt, "fixture-account", "mock-token", True, time.time() + 60)
        handle = vault.finish(attempt, proof)
        oauth_args = {"pr_url": DEMO_URL, "head": "a" * 40, "body": "OAuth-bound test"}
        payload = {"target": DEMO_URL, "head": oauth_args["head"], "body": oauth_args["body"]}
        approval = LocalStore().approve("comment_on_pr", payload, actor=stable_hash(handle))
        with pytest.raises(McpError, match="Approval"):
            await call("github", "comment_on_pr", {**oauth_args, "approval": approval})
        context = active_github_handle.set(handle)
        try:
            assert (
                await call(
                    "github",
                    "comment_on_pr",
                    {
                        **oauth_args,
                        "approval": approval,
                    },
                )
            )["status"] == "simulated"
            vault.disconnect(handle)
            with pytest.raises(McpError, match="sign-in expired"):
                await call("github", "get_diff", {"pr_url": DEMO_URL})
        finally:
            active_github_handle.reset(context)

        write_token = tmp_path / "write_token"
        write_token.write_text("test-token\n")
        write_token.chmod(0o600)
        monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "")
        monkeypatch.setenv("DEVFLOW_GITHUB_WRITE_TOKEN_FILE", str(write_token))
        monkeypatch.setenv("DEVFLOW_GITHUB_ISSUE_TOKEN_FILE", str(write_token))

        def exercise_app():
            app = AppTest.from_file(Path.cwd() / "streamlit_app.py", default_timeout=30).run()
            app.text_input(key="review_pr_url").set_value(DEMO_URL)
            app.button(key="start_review").click().run()
            assert not app.exception
            assert any("exactly 100" in element.value for element in app.text)
            assert any(
                item.label == "Line coverage" and item.value == "80.0%" for item in app.metric
            )
            assert not any(button.key == "publish_pr" for button in app.button)
            app.text_area(key="human_issue_body").set_value("Human-approved ticket update.")
            app.button(key="approve_review").click().run()
            assert any(element.value == "Human-approved ticket update." for element in app.text)
            app.button(key="publish_issue").click().run()
            assert any("Simulated issue comment" in element.value for element in app.success)
            app.button(key="publish_pr").click().run()
            assert any("Simulated comment" in element.value for element in app.success)

        await asyncio.to_thread(exercise_app)
    finally:
        if server.returncode is None:
            server.terminate()
            await asyncio.wait_for(server.wait(), timeout=12)
