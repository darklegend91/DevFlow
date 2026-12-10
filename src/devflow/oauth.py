"""GitHub OAuth for local and hosted DevFlow."""

import base64
import hashlib
import os
import re
import secrets
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from urllib.parse import urlencode

import httpx
import uvicorn
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse
from starlette.routing import Route

from devflow.policy import LocalStore, stable_hash

HEADER = "X-DevFlow-GitHub-Session"
BROWSER_COOKIE = "devflow_github_flow"
ATTEMPT_LIFETIME = 600
SESSION_LIFETIME = 28_800
HANDLE = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class GithubSession:
    login: str
    can_write: bool
    token: str = field(repr=False)


github_session: ContextVar[GithubSession | None] = ContextVar("github_session", default=None)
github_actor: ContextVar[str | None] = ContextVar("github_actor", default=None)


def configured() -> bool:
    return bool(os.getenv("GITHUB_CLIENT_ID") and os.getenv("GITHUB_CLIENT_SECRET"))


def oauth_port() -> int:
    return int(os.getenv("DEVFLOW_OAUTH_PORT", "8614"))


def oauth_origin() -> str:
    return f"http://{os.getenv('DEVFLOW_OAUTH_HOST', '127.0.0.1')}:{oauth_port()}"


def redirect_uri(origin: str | None = None) -> str:
    return (origin or oauth_origin()) + "/auth/github/callback"


def requested_scope() -> str:
    value = os.getenv("DEVFLOW_GITHUB_OAUTH_SCOPE", "read:user")
    if value not in {"read:user", "public_repo", "repo"}:
        raise ValueError("Use read:user, public_repo, or repo for GitHub OAuth.")
    return value


class Vault(LocalStore):
    def __init__(self):
        super().__init__()
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS oauth_attempts (
                    id TEXT PRIMARY KEY, proof TEXT NOT NULL, expires REAL NOT NULL,
                    status TEXT NOT NULL, browser TEXT, verifier TEXT, scope TEXT,
                    login TEXT, token BLOB, can_write INTEGER, token_expires REAL
                );
                CREATE TABLE IF NOT EXISTS oauth_sessions (
                    id TEXT PRIMARY KEY, login TEXT NOT NULL, can_write INTEGER NOT NULL,
                    token BLOB NOT NULL, expires REAL NOT NULL
                );
            """)

    def encryptor(self) -> Fernet:
        file = self.path.with_suffix(".oauth-key")
        if not file.exists():
            try:
                fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                pass
            else:
                with os.fdopen(fd, "wb") as f:
                    f.write(Fernet.generate_key())
        if file.is_symlink() or not file.is_file() or file.stat().st_mode & 0o077:
            raise ValueError("The OAuth vault key must be a private file.")
        return Fernet(file.read_bytes())

    def begin(self) -> tuple[str, str]:
        attempt, proof = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = time.time()
        with self.connection() as db:
            db.execute("DELETE FROM oauth_attempts WHERE expires <= ?", (now,))
            db.execute("DELETE FROM oauth_sessions WHERE expires <= ?", (now,))
            db.execute(
                "INSERT INTO oauth_attempts(id, proof, expires, status) VALUES (?, ?, ?, 'new')",
                (stable_hash(attempt), stable_hash(proof), now + ATTEMPT_LIFETIME),
            )
        return attempt, proof

    def start(self, attempt: str, scope: str) -> tuple[str, str]:
        browser, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        with self.connection() as db:
            row = db.execute(
                "UPDATE oauth_attempts SET status='started', browser=?, verifier=?, scope=? "
                "WHERE id=? AND expires>? AND status='new'",
                (stable_hash(browser), verifier, scope, stable_hash(attempt), time.time()),
            )
            if row.rowcount != 1:
                raise ValueError("Start a new GitHub connection from DevFlow.")
        return browser, verifier

    def accept_callback(self, attempt: str, browser: str) -> tuple[str, str]:
        with self.connection() as db:
            row = db.execute(
                "UPDATE oauth_attempts SET status='exchange' WHERE id=? AND browser=? "
                "AND expires>? AND status='started' RETURNING verifier, scope",
                (stable_hash(attempt), stable_hash(browser), time.time()),
            ).fetchone()
            if not row:
                raise ValueError("This GitHub sign-in was invalid, expired, or already used.")
            return row["verifier"], row["scope"]

    def fail(self, attempt: str):
        with self.connection() as db:
            db.execute(
                "UPDATE oauth_attempts SET status='failed', verifier=NULL WHERE id=? "
                "AND status='exchange'",
                (stable_hash(attempt),),
            )

    def complete(self, attempt: str, login: str, token: str, write: bool, expires: float):
        sealed_token = self.encryptor().encrypt(token.encode())
        with self.connection() as db:
            db.execute(
                "UPDATE oauth_attempts SET status='ready', login=?, token=?, can_write=?, "
                "token_expires=?, verifier=NULL WHERE id=? AND status='exchange' AND expires>?",
                (login, sealed_token, int(write), expires, stable_hash(attempt), time.time()),
            )

    def finish(self, attempt: str, proof: str) -> str | None:
        now = time.time()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM oauth_attempts WHERE id=? AND proof=? AND expires>?",
                (stable_hash(attempt), stable_hash(proof), now),
            ).fetchone()
            if row is None or row["status"] == "failed":
                raise ValueError("The GitHub sign-in did not finish. Start a new connection.")
            if row["status"] != "ready":
                return None
            handle = secrets.token_urlsafe(32)
            db.execute(
                "INSERT INTO oauth_sessions VALUES (?, ?, ?, ?, ?)",
                (
                    stable_hash(handle),
                    row["login"],
                    row["can_write"],
                    row["token"],
                    row["token_expires"],
                ),
            )
            db.execute("DELETE FROM oauth_attempts WHERE id=?", (stable_hash(attempt),))
            return handle

    def session(self, handle: str) -> GithubSession | None:
        if not HANDLE.fullmatch(handle):
            return None
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM oauth_sessions WHERE id=? AND expires>?",
                (stable_hash(handle), time.time()),
            ).fetchone()
        if row is None:
            return None
        try:
            token = self.encryptor().decrypt(row["token"]).decode()
        except (InvalidToken, OSError, ValueError):
            return None
        return GithubSession(row["login"], bool(row["can_write"]), token)

    def disconnect(self, handle: str):
        with self.connection() as db:
            db.execute("DELETE FROM oauth_sessions WHERE id=?", (stable_hash(handle),))


async def exchange(code: str, verifier: str, *, origin: str | None = None) -> tuple[dict, str]:
    async with httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False) as client:
        response = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": os.environ["GITHUB_CLIENT_ID"],
                "client_secret": os.environ["GITHUB_CLIENT_SECRET"],
                "code": code,
                "redirect_uri": redirect_uri(origin),
                "code_verifier": verifier,
            },
        )
        response.raise_for_status()
        data = response.json()
        token = data.get("access_token", "")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{12,512}", token):
            raise ValueError("GitHub did not return an access token.")
        profile = await client.get(
            "https://api.github.com/user",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        profile.raise_for_status()
        login = profile.json().get("login")
        if not isinstance(login, str) or not re.fullmatch(r"[A-Za-z0-9-]{1,39}", login):
            raise ValueError("GitHub did not return an account login.")
    return data, login


def trusted(request: Request) -> bool:
    origin = getattr(request.app.state, "oauth_origin", None) or oauth_origin()
    host = origin.split("://", 1)[1]
    return request.headers.get("host") == host


async def start(request: Request):
    attempt = request.path_params["attempt"]
    if not trusted(request) or not configured() or not HANDLE.fullmatch(attempt):
        return PlainTextResponse("GitHub sign-in is unavailable.", status_code=403)
    try:
        scope = requested_scope()
        browser, verifier = Vault().start(attempt, scope)
    except ValueError as exc:
        return PlainTextResponse(str(exc), status_code=400)
    origin = getattr(request.app.state, "oauth_origin", None)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    query = urlencode(
        {
            "client_id": os.environ["GITHUB_CLIENT_ID"],
            "redirect_uri": redirect_uri(origin),
            "state": attempt,
            "scope": scope,
            "code_challenge_method": "S256",
            "code_challenge": challenge.rstrip(b"=").decode(),
            "prompt": "select_account",
        }
    )
    response = RedirectResponse(
        "https://github.com/login/oauth/authorize?" + query, status_code=303
    )
    response.set_cookie(
        BROWSER_COOKIE,
        browser,
        max_age=ATTEMPT_LIFETIME,
        httponly=True,
        secure=bool(origin),
        samesite="lax",
        path="/auth/github",
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


async def callback(request: Request):
    attempt = request.query_params.get("state", "")
    browser = request.cookies.get(BROWSER_COOKIE, "")
    if not trusted(request) or not HANDLE.fullmatch(attempt) or not HANDLE.fullmatch(browser):
        return PlainTextResponse("Invalid GitHub sign-in. Return to DevFlow.", status_code=400)
    vault = Vault()
    try:
        verifier, scope = vault.accept_callback(attempt, browser)
    except ValueError as exc:
        return PlainTextResponse(str(exc), status_code=400)

    try:
        code = request.query_params.get("code", "")
        if request.query_params.get("error") or not re.fullmatch(r"[A-Za-z0-9_-]{4,512}", code):
            raise ValueError("Authorization denied.")
        origin = getattr(request.app.state, "oauth_origin", None)
        data, login = (
            await exchange(code, verifier, origin=origin)
            if origin
            else await exchange(code, verifier)
        )
        scopes = {item.strip() for item in data.get("scope", "").split(",")}
        can_write = scope in {"public_repo", "repo"} and bool(scopes & {"repo", "public_repo"})
        expires = time.time() + min(int(data.get("expires_in", SESSION_LIFETIME)), SESSION_LIFETIME)
        vault.complete(attempt, login, data["access_token"], can_write, expires)
        response = PlainTextResponse(
            "GitHub authorized. Return to DevFlow and select Finish sign-in."
        )
    except (KeyError, ValueError, TypeError, httpx.HTTPError):
        vault.fail(attempt)
        response = PlainTextResponse(
            "GitHub authorization failed. Check the OAuth app settings and start again.",
            status_code=400,
        )
    response.delete_cookie(
        BROWSER_COOKIE,
        path="/auth/github",
        secure=bool(getattr(request.app.state, "oauth_origin", None)),
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


app = Starlette(
    routes=[
        Route("/auth/github/start/{attempt}", start),
        Route("/auth/github/callback", callback),
    ]
)


def main():
    if "--child" not in sys.argv[1:]:
        load_dotenv()
    if not configured():
        raise SystemExit("Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET in .env.")
    if os.getenv("DEVFLOW_OAUTH_HOST", "127.0.0.1") not in {"127.0.0.1", "localhost"}:
        raise SystemExit("The GitHub OAuth callback host must be localhost or 127.0.0.1.")
    uvicorn.run(app, host="127.0.0.1", port=oauth_port(), proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
