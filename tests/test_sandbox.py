import asyncio
import json
import os
import subprocess

import pytest

from devflow import sandbox
from devflow.policy import LocalStore

URL = "https://github.com/example/project/pull/1"


class Progress:
    def __init__(self):
        self.messages = []

    async def report_progress(self, value, total, message):
        self.messages.append((value, message))


def configure(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "example/project")
    monkeypatch.setenv("DEVFLOW_SANDBOX_REPOSITORY", "example/project")
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))


async def test_sandbox_configures_limits_and_returns_coverage(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    image = "sha256:" + "a" * 64
    calls = []
    monkeypatch.setattr(sandbox, "runtime", lambda: (["docker"], image))
    monkeypatch.setattr(sandbox, "repo_root", lambda: tmp_path)

    async def wrapped(action, *args, **kwargs):
        calls.append((action, *args))
        if action == "/usr/bin/git":
            assert args[-1] == "b" * 40
            return b"source tar"
        if args[0] == "start":
            assert kwargs == {"data": b"source tar", "limit": sandbox.MAX_TEST_REPORT}
            return json.dumps(
                {
                    "exit_code": 1,
                    "passed": 2,
                    "failed": 1,
                    "skipped": 0,
                    "coverage_percent": 70,
                }
            ).encode()
        return b""

    monkeypatch.setattr(sandbox, "command", wrapped)
    result = await sandbox.isolated_tests(URL, "b" * 40, Progress())
    assert result.status == "failed"
    assert result.failed == 1
    create = calls[1]
    assert {
        "--network=none",
        "--cpus=1",
        "--read-only",
        "--cap-drop=ALL",
        "--pull=never",
        "--memory=512m",
    }.issubset(create)
    assert all(item not in create for item in ("--privileged", "-v", "--mount"))
    assert calls[-1][:3] == ("docker", "rm", "--force")
    assert LocalStore().coverage(result.run_id) == 70


@pytest.mark.parametrize("interrupt", ["cancel", "timeout"])
async def test_running_container_is_removed_on_interrupt(tmp_path, monkeypatch, interrupt):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sandbox, "runtime", lambda: (["docker"], "sha256:" + "a" * 64))
    monkeypatch.setattr(sandbox, "repo_root", lambda: tmp_path)
    ready = asyncio.Event()
    cleanup = []

    async def wrapped(action, *args, **kwargs):
        if action == "/usr/bin/git":
            return b"source tar"
        if args[0] == "start":
            ready.set()
            await asyncio.Event().wait()
        if args[0] == "rm":
            cleanup.append(args[-1])
        return b""

    monkeypatch.setattr(sandbox, "command", wrapped)
    monkeypatch.setattr(sandbox, "WALL_SECONDS", 0.15 if interrupt == "timeout" else 20)
    task = asyncio.create_task(sandbox.isolated_tests(URL, "b" * 40, Progress()))
    await asyncio.wait_for(ready.wait(), timeout=2)
    if interrupt == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await task).status == "timeout"
    assert len(cleanup) == 1


@pytest.mark.skipif(
    os.getenv("DEVFLOW_DOCKER_SMOKE") != "1", reason="requires a local Docker engine"
)
async def test_real_container_runs_pytest_and_has_only_loopback(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "test_smoke.py").write_text(
        "import os\nimport socket\n\n"
        "def test_isolation():\n"
        "    assert os.getuid() == 65534\n"
        "    assert [name for _, name in socket.if_nameindex()] == ['lo']\n"
        "    assert not os.path.exists('/var/run/docker.sock')\n"
        "    assert 'OPENAI_API_KEY' not in os.environ\n"
    )
    monkeypatch.setenv("DEVFLOW_LOCAL_REPO", str(tmp_path))
    monkeypatch.delenv("DEVFLOW_DOCKER_SMOKE", raising=False)
    subprocess.run(["git", "init", "-q"], check=True, cwd=tmp_path)
    subprocess.run(["git", "add", "test_smoke.py"], check=True, cwd=tmp_path)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=DevFlow",
            "-c",
            "user.email=devflow@example.invalid",
            "commit",
            "-qm",
            "Sandbox smoke test",
        ],
        check=True,
        cwd=tmp_path,
    )
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    result = await sandbox.isolated_tests(URL, head, Progress())
    assert result.status == "passed"
    assert result.passed == 1
    assert result.coverage_uri
    assert LocalStore().coverage(result.run_id) is not None


async def test_failed_create_does_not_attempt_to_remove_a_container(tmp_path, monkeypatch):
    configure(tmp_path, monkeypatch)
    monkeypatch.setattr(sandbox, "runtime", lambda: (["docker"], "sha256:" + "a" * 64))
    monkeypatch.setattr(sandbox, "repo_root", lambda: tmp_path)
    calls = []

    async def command(bin, *args, **kwargs):
        calls.append(bin if bin == "/usr/bin/git" else args[0])
        if bin == "/usr/bin/git":
            return b"archive"
        raise sandbox.RunnerUnavailable("Image unavailable.")

    monkeypatch.setattr(sandbox, "command", command)
    with pytest.raises(sandbox.RunnerUnavailable, match="Image unavailable"):
        await sandbox.isolated_tests(URL, "b" * 40, Progress())
    assert calls == ["/usr/bin/git", "create"]
    assert not LocalStore().recent()
