import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from devflow.contracts import DEMO_URL, PullRef


def allowed_repositories() -> set[str]:
    return {
        name.strip().lower()
        for name in os.getenv("DEVFLOW_GITHUB_REPOS", "").split(",")
        if name.strip()
    }


def require_repo(ref: PullRef) -> None:
    if ref.url != DEMO_URL and ref.repository not in allowed_repositories():
        raise ValueError("This repository is not in DEVFLOW_GITHUB_REPOS.")


def stable_hash(value: object) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def redact(value: str, limit: int) -> str:
    value = re.sub(
        r"-----BEGIN [^-\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)",
        "[REDACTED PRIVATE KEY]",
        value,
    )
    value = re.sub(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
        r"(?:sk-|gsk_)[A-Za-z0-9_-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b",
        "[REDACTED]",
        value,
    )
    value = re.sub(
        r"(?im)((?:api[_-]?key|password|secret|token)\s*[:=]\s*)[^\n]+", r"\1[REDACTED]", value
    )
    return "".join(c for c in value if c in "\t\n" or (c.isprintable()))[:limit]


class LocalStore:
    def __init__(self, path: Path | None = None):
        self.path = path or Path(os.getenv("DEVFLOW_STATE_DB") or ".devflow/state.db")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
                    expires REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS coverage (
                    run_id TEXT PRIMARY KEY, percent REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at TEXT DEFAULT CURRENT_TIMESTAMP,
                    service TEXT NOT NULL, operation TEXT NOT NULL,
                    status TEXT NOT NULL, duration_ms INTEGER
                );
                CREATE TRIGGER IF NOT EXISTS no_event_updates BEFORE UPDATE ON events
                    BEGIN SELECT RAISE(ABORT, 'append only'); END;
                CREATE TRIGGER IF NOT EXISTS no_event_deletes BEFORE DELETE ON events
                    BEGIN SELECT RAISE(ABORT, 'append only'); END;
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def approve(self, operation: str, payload: dict, *, actor: str | None = None) -> str:
        approval = secrets.token_urlsafe(32)
        with self.connection() as db:
            db.execute(
                "INSERT INTO approvals(id, fingerprint, expires) VALUES (?, ?, ?)",
                (
                    stable_hash(approval),
                    stable_hash(
                        [operation, payload] if actor is None else [operation, payload, actor]
                    ),
                    time.time() + 300,
                ),
            )
        self.log("operator", operation, "approved")
        return approval

    def claim(
        self, approval: str, operation: str, payload: dict, *, actor: str | None = None
    ) -> None:
        with self.connection() as db:
            result = db.execute(
                "UPDATE approvals SET consumed=1 WHERE id=? AND fingerprint=? "
                "AND expires>? AND consumed=0",
                (
                    stable_hash(approval),
                    stable_hash(
                        [operation, payload] if actor is None else [operation, payload, actor]
                    ),
                    time.time(),
                ),
            )
            if result.rowcount != 1:
                raise ValueError("Approval is invalid, expired, or already used.")

    def revoke_approvals(self, approvals: list[str]) -> None:
        if approvals:
            with self.connection() as db:
                db.executemany(
                    "UPDATE approvals SET consumed=1 WHERE id=? AND consumed=0",
                    [(stable_hash(approval),) for approval in approvals],
                )

    def log(self, service: str, operation: str, status: str, duration_ms: int | None = None):
        with self.connection() as db:
            db.execute(
                "INSERT INTO events(service, operation, status, duration_ms) VALUES (?, ?, ?, ?)",
                (service, operation, status, duration_ms),
            )

    def save_coverage(self, run_id: str, percent: float) -> None:
        with self.connection() as db:
            db.execute("INSERT INTO coverage(run_id, percent) VALUES (?, ?)", (run_id, percent))

    def coverage(self, run_id: str) -> float | None:
        with self.connection() as db:
            row = db.execute("SELECT percent FROM coverage WHERE run_id=?", (run_id,)).fetchone()
        return row["percent"] if row is not None else None

    def recent(self) -> list[dict]:
        with self.connection() as db:
            return [
                dict(row)
                for row in db.execute(
                    "SELECT at, service, operation, status, duration_ms "
                    "FROM events ORDER BY id DESC LIMIT 30"
                )
            ]
