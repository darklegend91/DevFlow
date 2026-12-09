import asyncio
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from devflow.contracts import SHA, PullRef, TestFailure, TestResult, TestSuite
from devflow.policy import LocalStore, redact, require_repo

MAX_ARCHIVE = 12 * 1024 * 1024
MAX_TEST_REPORT = 700_000
WALL_SECONDS = 65
DOCKER_LIMITS = (
    "--pull=never",
    "--network=none",
    "--cpus=1",
    "--memory=512m",
    "--memory-swap=512m",
    "--pids-limit=64",
    "--read-only",
    "--user=65534:65534",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--ipc=none",
    "--log-driver=none",
    "--ulimit=cpu=60:60",
    "--ulimit=nofile=256:256",
    "--ulimit=fsize=4194304:4194304",
    "--tmpfs=/tmp:rw,nosuid,nodev,noexec,size=24m,mode=1777",
    "--tmpfs=/workspace:rw,nosuid,nodev,noexec,size=96m,mode=1777",
    "--workdir=/workspace",
    "--entrypoint=python",
    "--interactive",
)


class RunnerReport(BaseModel):
    exit_code: int
    passed: int = Field(ge=0, le=100_000)
    failed: int = Field(ge=0, le=100_000)
    skipped: int = Field(ge=0, le=100_000)
    coverage_percent: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    failure_logs: list[TestFailure] = Field(default_factory=list, max_length=50)
    omitted_failure_logs: int = Field(default=0, ge=0, le=100_000)
    runner_log: str = Field(default="", max_length=4500)
    suite: TestSuite | None = None


class RunnerUnavailable(ValueError):
    pass


def repo_root() -> Path:
    project = Path.cwd().resolve()
    root = Path(os.getenv("DEVFLOW_LOCAL_REPO") or ".").resolve()
    git = root / ".git"
    if not root.is_relative_to(project) or not git.is_dir() or git.is_symlink():
        raise RunnerUnavailable("Use a Git working tree inside the DevFlow project folder.")
    return root


async def command(*args: str, data: bytes | None = None, limit: int = 4096) -> bytes:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if data is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_OPTIONAL_LOCKS": "0",
        },
    )

    async def feed():
        if process.stdin is None or data is None:
            return
        try:
            for index in range(0, len(data), 65_536):
                process.stdin.write(data[index : index + 65_536])
                await process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            process.stdin.close()

    sender = asyncio.create_task(feed())
    try:
        try:
            await process.stdout.readexactly(limit + 1)
        except asyncio.IncompleteReadError as exc:
            output = exc.partial
        else:
            raise RunnerUnavailable("The runner exceeded its output size limit.")
        await sender
        if await process.wait() != 0:
            raise RunnerUnavailable(
                "Could not read the commit or use the configured sandbox. Check its local setup."
            )
        return output
    finally:
        if process.returncode is None:
            process.kill()
            # Drain the bounded OS/asyncio pipe after killing so Process.wait can complete.
            await process.stdout.read()
            await process.wait()
        if not sender.done():
            sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)


def docker_socket() -> Path:
    configured = os.getenv("DEVFLOW_DOCKER_SOCKET")
    if configured:
        return Path(configured).resolve()
    for candidate in (
        Path.home() / ".docker/run/docker.sock",
        Path.home() / ".colima/default/docker.sock",
    ):
        if candidate.exists():
            return candidate.resolve()
    return Path("/var/run/docker.sock").resolve()


def runtime() -> tuple[list[str], str]:
    binary = os.getenv("DEVFLOW_DOCKER_BIN") or shutil.which("docker")
    image = os.getenv("DEVFLOW_SANDBOX_IMAGE_ID", "")
    if not binary or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise RunnerUnavailable("Install Docker and configure a trusted sandbox image ID.")
    socket = docker_socket()
    if not socket.is_socket():
        raise RunnerUnavailable("Start Docker and check the local Docker socket.")
    return [str(Path(binary).resolve()), "--host", f"unix://{socket}"], image


async def resolve_test_commit(root: Path, pr_url: str | None, head: str | None) -> str:
    repository = os.getenv("DEVFLOW_SANDBOX_REPOSITORY", "").lower()
    if pr_url is None:
        if not repository:
            raise RunnerUnavailable("Configure a repository for the local sandbox checkout.")
        ref = PullRef.parse(f"https://github.com/{repository}/pull/1")
        require_repo(ref)
        async with asyncio.timeout(5):
            stdout = await command("/usr/bin/git", "-C", str(root), "rev-parse", "--verify", "HEAD")
        head = stdout.decode().strip()
    else:
        ref = PullRef.parse(pr_url)
        require_repo(ref)
        if ref.repository != repository:
            raise RunnerUnavailable("This repository has no configured local sandbox checkout.")
    if head is None or not re.fullmatch(SHA, head):
        raise RunnerUnavailable("A full commit SHA is required for a sandbox run.")
    return head


async def isolated_tests(
    pr_url: str | None, head: str | None, ctx: Any, *, suite: TestSuite = "all"
) -> TestResult:
    if suite not in {"all", "unit", "network"}:
        raise RunnerUnavailable("Select a supported test suite.")
    root = repo_root()
    head = await resolve_test_commit(root, pr_url, head)
    docker, image = runtime()
    run_id = uuid.uuid4().hex
    name = f"devflow-{run_id}"
    container_started = False
    create_interrupted = False
    try:
        async with asyncio.timeout(WALL_SECONDS):
            if suite != "all":
                label = await command(
                    *docker,
                    "image",
                    "inspect",
                    "--format",
                    '{{ index .Config.Labels "io.devflow.test-suites" }}',
                    image,
                )
                if label.strip() != b"1":
                    raise RunnerUnavailable(
                        "Rebuild the sandbox image and update its ID to select a test suite."
                    )
            await ctx.report_progress(1, None, "Preparing committed source")
            source = await command(
                "/usr/bin/git",
                "-C",
                str(root),
                "archive",
                "--format=tar",
                head,
                limit=MAX_ARCHIVE,
            )
            await ctx.report_progress(2, None, "Creating isolated test container")
            try:
                await command(
                    *docker,
                    "create",
                    "--name",
                    name,
                    *DOCKER_LIMITS,
                    image,
                    "-I",
                    "/opt/devflow/run_suite.py",
                    suite,
                )
            except asyncio.CancelledError:
                create_interrupted = True
                raise
            container_started = True
            await ctx.report_progress(3, None, "Running tests without network access")
            job = asyncio.create_task(
                command(
                    *docker,
                    "start",
                    "--attach",
                    "--interactive",
                    name,
                    data=source,
                    limit=MAX_TEST_REPORT,
                )
            )
            try:
                tick = 3
                while not job.done():
                    if not (await asyncio.wait({job}, timeout=2))[0]:
                        tick += 1
                        await ctx.report_progress(tick, None, "Tests still running")
                report = RunnerReport.model_validate_json(job.result())
                if report.suite not in (None, suite):
                    raise RunnerUnavailable("The sandbox reported a different test suite.")
            finally:
                if not job.done():
                    job.cancel()
                await asyncio.gather(job, return_exceptions=True)
            await ctx.report_progress(tick + 1, None, "Test run finished")
    except TimeoutError:
        return TestResult(
            status="timeout",
            message="The sandbox exceeded its wall-time limit.",
            run_id=run_id,
            source_commit=head,
            suite=suite,
            network_disabled=True,
        )
    except (json.JSONDecodeError, ValueError) as exc:
        if isinstance(exc, RunnerUnavailable):
            raise
        raise RunnerUnavailable("The isolated runner did not return a usable test report.") from exc
    finally:
        if container_started or create_interrupted:
            # AnyIO cancels the MCP request scope. Shield container removal from that scope.
            import anyio

            with anyio.move_on_after(8, shield=True):
                if create_interrupted:
                    # The daemon may have accepted a create before the client was cancelled.
                    for _ in range(3):
                        try:
                            await command(*docker, "container", "inspect", name)
                        except (OSError, RunnerUnavailable):
                            await asyncio.sleep(0.2)
                        else:
                            container_started = True
                            break
                if container_started:
                    try:
                        await command(*docker, "rm", "--force", name)
                    except (OSError, RunnerUnavailable):
                        LocalStore().log("runner", "container_cleanup", "failed")
    coverage_uri = None
    if report.coverage_percent is not None:
        LocalStore().save_coverage(run_id, report.coverage_percent)
        coverage_uri = f"coverage://runs/{run_id}"
    status = "passed" if report.exit_code == 0 else "failed" if report.exit_code == 1 else "error"
    return TestResult(
        status=status,
        message=f"Sandboxed pytest exited with code {report.exit_code}.",
        run_id=run_id,
        source_commit=head,
        suite=suite,
        coverage_uri=coverage_uri,
        passed=report.passed,
        failed=report.failed,
        skipped=report.skipped,
        network_disabled=True,
        failure_logs=[
            TestFailure(
                node=redact(item.node, 300),
                detail=redact(item.detail, 1800),
                output=redact(item.output, 800),
                network_required=item.network_required,
            )
            for item in report.failure_logs
        ],
        omitted_failure_logs=report.omitted_failure_logs,
        runner_log=redact(report.runner_log, 4500),
    )
