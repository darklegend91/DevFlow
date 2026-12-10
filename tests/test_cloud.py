from pathlib import Path
from time import monotonic, sleep

import httpx
import pytest
from starlette.testclient import TestClient
from streamlit.testing.v1 import AppTest

from devflow import oauth
from devflow.contracts import PullEvidence
from devflow.review import ReviewState

TOKEN = "f" * 48
PR = "https://github.com/example/project/pull/7"
ORIGIN = "https://api.example.test"


def test_local_streamlit_entrypoint_compiles():
    source = Path("streamlit_app.py")
    compile(source.read_bytes(), str(source), "exec")


@pytest.fixture
def cloud_client(tmp_path, monkeypatch):
    from devflow import cloud

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "example/project")
    monkeypatch.setenv("DEVFLOW_CLOUD_USERS", "alice,bob")
    monkeypatch.setenv("DEVFLOW_CLOUD_API_TOKEN", TOKEN)
    monkeypatch.setenv("DEVFLOW_PUBLIC_API_URL", ORIGIN)
    monkeypatch.setenv("GITHUB_CLIENT_ID", "test-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "test-secret")
    with TestClient(cloud.create_app(), base_url=ORIGIN) as client:
        yield client


def login(name):
    vault = oauth.Vault()
    attempt, proof = vault.begin()
    browser, _ = vault.start(attempt, "repo")
    vault.accept_callback(attempt, browser)
    vault.complete(attempt, name, "private-github-token", True, 10**12)
    return {"Authorization": f"Bearer {TOKEN}", oauth.HEADER: vault.finish(attempt, proof)}


def test_cloud_requires_service_token_and_user_session(cloud_client):
    assert cloud_client.get("/healthz").status_code == 200
    assert cloud_client.get("/v1/config").status_code == 401
    assert (
        cloud_client.get("/v1/config", headers={"Authorization": f"Bearer {TOKEN}"}).status_code
        == 401
    )
    assert cloud_client.get("/v1/config", headers=login("eve")).status_code == 403
    response = cloud_client.get("/v1/config", headers=login("alice"))
    assert response.json()["repositories"] == ["example/project"]
    assert "private-github-token" not in response.text


def test_oauth_uses_public_callback_and_secure_cookie(cloud_client, monkeypatch):
    async def exchange(_code, _verifier, *, origin):
        assert origin == ORIGIN
        return {"access_token": "private-github-token", "scope": "repo"}, "alice"

    monkeypatch.setattr(oauth, "exchange", exchange)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    attempt = cloud_client.post("/v1/auth/begin", headers=headers).json()
    link = attempt["authorize_url"]
    start = cloud_client.get(link, follow_redirects=False)
    assert start.status_code == 303
    assert "https%3A%2F%2Fapi.example.test%2Fauth%2Fgithub%2Fcallback" in start.headers["location"]
    assert "Secure" in start.headers["set-cookie"]
    assert (
        cloud_client.get(
            "/auth/github/callback", params={"state": attempt["attempt"], "code": "fake-code"}
        ).status_code
        == 200
    )
    finish = {field: attempt[field] for field in ("attempt", "proof")}
    signed_in = cloud_client.post("/v1/auth/finish", headers=headers, json=finish)
    assert signed_in.json()["ready"]
    assert "private-github-token" not in signed_in.text
    assert cloud_client.post("/v1/auth/finish", headers=headers, json=finish).status_code == 400


def test_review_job_is_private_and_requires_approval_before_publishing(cloud_client, monkeypatch):
    from devflow import cloud

    async def draft(inputs):
        return ReviewState(
            pr_url=inputs["pr_url"],
            evidence=PullEvidence(
                url=PR, title="Sample", description="", head="a" * 40, base="b" * 40, files=[]
            ),
        )

    writes = []

    async def post(_service, _operation, arguments):
        writes.append(arguments)
        return {"id": 17}

    monkeypatch.setattr(cloud, "run_review", draft)
    monkeypatch.setattr(cloud, "call", post)
    alice, bob = login("alice"), login("bob")
    response = cloud_client.post("/v1/reviews", headers=alice, json={"pr_url": PR})
    assert response.status_code == 202
    path = "/v1/jobs/" + response.json()["id"]
    assert cloud_client.get(path, headers=bob).status_code == 404
    assert finished(cloud_client, path, alice)["status"] == "completed"
    action = path + "/review"
    assert (
        cloud_client.post(action, headers=alice, json={"action": "publish_pr"}).status_code == 409
    )
    approved = cloud_client.post(
        action, headers=alice, json={"action": "approve", "pr_body": "Reviewed manually"}
    )
    assert approved.json()["review"]["decision"] == "approved"
    assert "token" not in approved.text
    assert writes == []
    overwrite = cloud_client.post(
        action, headers=alice, json={"action": "approve", "pr_body": "Different content"}
    )
    assert overwrite.status_code == 409
    assert cloud_client.get(path, headers=alice).json()["review"]["pr_body"] == "Reviewed manually"
    assert (
        cloud_client.post(action, headers=alice, json={"action": "publish_pr"}).status_code == 200
    )
    assert writes[0]["body"] == "Reviewed manually"
    assert writes[0]["head"] == "a" * 40
    assert (
        cloud_client.post(action, headers=alice, json={"action": "publish_pr"}).status_code == 409
    )
    assert len(writes) == 1


def finished(client, path, headers):
    deadline = monotonic() + 2
    while monotonic() < deadline:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        record = response.json()
        if record["status"] != "running":
            return record
        sleep(0.01)
    pytest.fail("The mocked job did not finish.")


def test_cloud_standalone_test_returns_logs_for_pinned_pr(cloud_client, monkeypatch):
    from devflow import cloud

    async def mcp(service, tool, args, *, progress=None):
        if service == "github":
            return {"head": "d" * 40}
        assert (service, tool) == ("runner", "run_tests")
        assert args == {"path": ".", "pr_url": PR, "head": "d" * 40, "suite": "network"}
        await progress(1, 1, "Sandbox complete")
        return {
            "status": "failed",
            "suite": "network",
            "message": "Network probe failed",
            "source_commit": "d" * 40,
            "network_disabled": True,
            "runner_log": "Network is unreachable",
        }

    monkeypatch.setattr(cloud, "call", mcp)
    headers = login("alice")
    response = cloud_client.post(
        "/v1/tests", headers=headers, json={"pr_url": PR, "suite": "network"}
    )
    assert response.status_code == 202
    job = finished(cloud_client, "/v1/jobs/" + response.json()["id"], headers)
    assert job["progress"] == "Sandbox complete"
    assert job["result"]["tests"]["runner_log"] == "Network is unreachable"
    assert job["result"]["tests"]["network_disabled"]
    assert "review" not in job


def test_hosted_page_sends_tests_only_after_click(monkeypatch):
    calls = []
    client_class = httpx.Client

    def route(request):
        assert request.url.host == "api.example.test"
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers[oauth.HEADER] == "session-handle"
        path = request.url.path
        calls.append((request.method, path))
        if path == "/v1/config":
            return httpx.Response(
                200,
                json={
                    "login": "alice",
                    "can_write": True,
                    "repositories": ["example/project"],
                    "providers": [],
                    "default_provider": "groq",
                },
            )
        if path.startswith("/v1/repository/"):
            return httpx.Response(200, json={"items": [], "has_next": False})
        if path == "/v1/mcp/status":
            return httpx.Response(
                200,
                json={
                    "servers": [{"service": "github", "status": "available", "tools": ["get_diff"]}]
                },
            )
        if path == "/v1/tests":
            return httpx.Response(202, json={"id": "test-id", "status": "running"})
        if path == "/v1/jobs/test-id":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "result": {
                        "tests": {
                            "message": "Sandbox result",
                            "suite": "all",
                            "network_disabled": True,
                            "failure_logs": [],
                            "omitted_failure_logs": 0,
                            "runner_log": "Test output",
                        },
                        "coverage_percent": None,
                    },
                },
            )
        pytest.fail(f"Unexpected path: {path}")

    def client(*args, **kwargs):
        return client_class(*args, **kwargs, transport=httpx.MockTransport(route))

    monkeypatch.setattr(httpx, "Client", client)
    app = AppTest.from_file(Path("frontend/streamlit_app.py").resolve())
    app.secrets.update({"BACKEND_URL": ORIGIN, "BACKEND_API_TOKEN": TOKEN})
    app.session_state["handle"] = "session-handle"
    app.run()
    assert not app.exception
    assert ("GET", "/v1/mcp/status") not in calls
    next(button for button in app.button if button.label == "Check MCP servers").click().run()
    assert any("Git and pull requests" in item.value for item in app.success)
    assert all(method == "GET" for method, _ in calls)
    app.text_input(key="pr_url").set_value(PR)
    next(button for button in app.button if button.label == "Run tests on AWS").click().run()
    assert not app.exception
    assert [path for method, path in calls if method == "POST"] == ["/v1/tests"]
    assert any(element.value == "Test output" for element in app.code)


def test_mcp_status_requires_login_and_reports_each_service(cloud_client, monkeypatch):
    from contextlib import asynccontextmanager

    from devflow import cloud

    @asynccontextmanager
    async def inspect(service):
        if service == "runner":
            raise OSError("private connection details")
        yield None, {"get_diff": "pin"} if service == "github" else {"get_ticket": "pin"}

    monkeypatch.setattr(cloud, "local_session", inspect, raising=False)
    assert cloud_client.get("/v1/mcp/status").status_code == 401
    result = cloud_client.get("/v1/mcp/status", headers=login("alice"))
    assert result.json() == {
        "servers": [
            {"service": "github", "status": "available", "tools": ["get_diff"]},
            {"service": "tickets", "status": "available", "tools": ["get_ticket"]},
            {"service": "runner", "status": "unavailable", "tools": []},
        ]
    }
