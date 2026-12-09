import hashlib
from base64 import urlsafe_b64encode
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from devflow import github, oauth
from devflow.model import GROQ_URL, default_provider, model_options
from devflow.policy import LocalStore


@pytest.mark.parametrize("scope,can_write", [("read:user", False), ("public_repo", True)])
async def test_oauth_pkce_browser_proof_one_time_and_encrypted_token(
    tmp_path,
    monkeypatch,
    scope,
    can_write,
):
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("GITHUB_CLIENT_ID", "test-client")
    monkeypatch.setenv("GITHUB_CLIENT_SECRET", "test-secret")
    monkeypatch.setenv("DEVFLOW_GITHUB_OAUTH_SCOPE", scope)
    vault = oauth.Vault()
    attempt, proof = vault.begin()
    mock_token = "gho_test_token_not_real"

    async def exchange(code, verifier):
        assert code == "test_code"
        challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
        assert submitted["code_challenge"] == [challenge.decode()]
        return {"access_token": mock_token, "scope": "repo,read:user"}, "reviewer"

    monkeypatch.setattr(oauth, "exchange", exchange)
    async with httpx.AsyncClient(
        base_url=oauth.oauth_origin(),
        transport=httpx.ASGITransport(app=oauth.app),
    ) as browser:
        start = await browser.get("/auth/github/start/" + attempt)
        assert start.status_code == 303
        submitted = parse_qs(urlsplit(start.headers["location"]).query)
        assert submitted["scope"] == [scope]
        assert submitted["code_challenge_method"] == ["S256"]
        callback = {"code": "test_code", "state": attempt}
        async with httpx.AsyncClient(
            base_url=oauth.oauth_origin(),
            transport=httpx.ASGITransport(app=oauth.app),
        ) as another_browser:
            no_cookie = await another_browser.get("/auth/github/callback", params=callback)
        assert no_cookie.status_code == 400
        # A wrong browser proof cannot consume a valid pending attempt.
        wrong = await browser.get(
            "/auth/github/callback",
            params={
                **callback,
                "state": "x" * 43,
            },
        )
        assert wrong.status_code == 400
        assert (await browser.get("/auth/github/callback", params=callback)).status_code == 200
        assert (await browser.get("/auth/github/callback", params=callback)).status_code == 400
    with pytest.raises(ValueError, match="did not finish"):
        vault.finish(attempt, "bad proof")
    handle = vault.finish(attempt, proof)
    assert mock_token.encode() not in vault.path.read_bytes()
    account = vault.session(handle)
    assert account.login == "reviewer" and account.can_write is can_write
    context = oauth.github_session.set(account)
    try:
        assert github.credential(False, issue=False) == mock_token
        if not can_write:
            with pytest.raises(ValueError, match="read-only"):
                github.credential(True, issue=False)
    finally:
        oauth.github_session.reset(context)
    vault.disconnect(handle)
    assert vault.session(handle) is None


def test_bound_approval_rejects_different_github_login_session(tmp_path):
    store = LocalStore(tmp_path / "state.db")
    payload = {"target": "example", "body": "review"}
    approval = store.approve("comment_on_pr", payload, actor="login1")
    with pytest.raises(ValueError, match="Approval"):
        store.claim(approval, "comment_on_pr", payload, actor="login2")
    store.claim(approval, "comment_on_pr", payload, actor="login1")


def test_groq_runs_without_openai_key_and_pins_endpoint(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq")
    monkeypatch.setenv("DEVFLOW_MODEL", "openai/gpt-4.1-mini")
    assert default_provider() == "groq"
    assert model_options()["base_url"] == GROQ_URL
    assert model_options()["api_key"] == "test-groq"
    monkeypatch.setenv("DEVFLOW_MODEL", "groq/openai/gpt-oss-120b")
    assert model_options()["model"] == "openai/openai/gpt-oss-120b"


def test_grounding_accepts_exact_added_lines_only(monkeypatch):
    monkeypatch.setenv("OTEL_SDK_DISABLED", "true")
    from devflow.contracts import ChangedFile
    from devflow.demo import DEMO, DEMO_REVIEW
    from devflow.review import grounded

    patch = "+++ b/invoice.py\n@@ -1,2 +1,6 @@\n context\n+x = 1\n+y = 2\n context\n+z = 3\n"
    evidence = DEMO.model_copy(update={"files": [ChangedFile(path="invoice.py", patch=patch)]})
    template = DEMO_REVIEW.findings[0]
    quotes = ["+ x = 1", "+x = 1\n+y = 2", "x = 1\nz = 3", "+++ b/invoice.py", "y = 99"]
    draft = DEMO_REVIEW.model_copy(
        update={
            "findings": [template.model_copy(update={"evidence": q}) for q in quotes],
        }
    )
    assert [item.evidence for item in grounded(draft, evidence).findings] == quotes[:2]
