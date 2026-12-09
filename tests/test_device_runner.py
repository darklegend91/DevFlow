import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from devflow import repository_ui, runner_ui, sandbox
from devflow.contracts import RepositoryPage
from devflow.contracts import TestFailure as FailureRecord
from devflow.contracts import TestResult as RunnerOutput


def test_format_test_log_includes_failures_coverage_and_runner_output():
    result = RunnerOutput(
        status="failed",
        message="Sandboxed pytest exited with code 1.",
        run_id="a" * 32,
        source_commit="b" * 40,
        suite="unit",
        passed=8,
        failed=1,
        skipped=0,
        network_disabled=True,
        coverage_uri=f"coverage://runs/{'a' * 32}",
        failure_logs=[
            FailureRecord(
                node="tests.test_invoice.test_exact_discount_threshold",
                detail="AssertionError: 10000 != 9000",
                output="Checking threshold",
                network_required=False,
            )
        ],
        omitted_failure_logs=2,
        runner_log="1 failed, 8 passed in 0.12s",
    )
    text = runner_ui.format_test_log(result, 92.5)
    assert "Status: failed" in text
    assert "Suite: unit" in text
    assert f"Source commit: {'b' * 40}" in text
    assert "Line coverage: 92.5%" in text
    assert "tests.test_invoice.test_exact_discount_threshold" in text
    assert "AssertionError: 10000 != 9000" in text
    assert "Checking threshold" in text
    assert "Omitted failure logs: 2" in text
    assert "1 failed, 8 passed in 0.12s" in text


def test_suite_flags_select_unit_or_network_cases():
    suite_flags = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "sandbox" / "run_suite.py")
    )["SUITE_FLAGS"]
    assert suite_flags["all"] == ()
    assert suite_flags["unit"] == ("-k", "not network_required")
    assert suite_flags["network"] == ("-k", "network_required")


async def test_local_head_suite_selection_checks_image_label(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "example/project")
    monkeypatch.setenv("DEVFLOW_SANDBOX_REPOSITORY", "example/project")
    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setattr(sandbox, "runtime", lambda: (["docker"], "sha256:" + "a" * 64))
    monkeypatch.setattr(sandbox, "repo_root", lambda: tmp_path)

    class Progress:
        async def report_progress(self, value, total, message):
            pass

    calls = []

    async def fake_command(binary, *args, **kwargs):
        calls.append((binary, *args))
        if binary == "/usr/bin/git" and "rev-parse" in args:
            return ("c" * 40 + "\n").encode()
        if binary == "/usr/bin/git" and "archive" in args:
            assert args[-1] == "c" * 40
            return b"tar"
        if args[0] == "image":
            return b"1\n"
        if args[0] == "create":
            assert args[-1] == "unit"
            return b""
        if args[0] == "start":
            return json.dumps(
                {
                    "exit_code": 0,
                    "passed": 8,
                    "failed": 0,
                    "skipped": 0,
                    "suite": "unit",
                    "coverage_percent": 95.0,
                    "runner_log": "8 passed",
                }
            ).encode()
        return b""

    monkeypatch.setattr(sandbox, "command", fake_command)
    result = await sandbox.isolated_tests(None, None, Progress(), suite="unit")
    assert result.status == "passed"
    assert result.suite == "unit"
    assert result.source_commit == "c" * 40
    assert result.runner_log == "8 passed"
    assert any(item[1:3] == ("image", "inspect") for item in calls)


async def test_unit_and_network_suite_selection_via_pytest(tmp_path):
    (tmp_path / "test_unit_case.py").write_text("def test_invoice_math():\n    assert 10 == 10\n")
    (tmp_path / "test_network_case.py").write_text(
        "def test_network_required_probe():\n    assert True\n"
    )
    suite_flags = runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "sandbox" / "run_suite.py")
    )["SUITE_FLAGS"]

    for suite, expected_count in (
        ("unit", "1 passed, 1 deselected"),
        ("network", "1 passed, 1 deselected"),
    ):
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                "--rootdir",
                str(tmp_path),
                *suite_flags[suite],
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert expected_count in proc.stdout


def test_streamlit_device_tests_runs_without_starting_review(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "example/project")
    monkeypatch.setenv("DEVFLOW_SANDBOX_REPOSITORY", "example/project")

    called = []

    async def fake_call(service, name, args, **_kwargs):
        called.append((service, name, args))
        if service == "github" and name == "get_diff":
            return {"head": "d" * 40}
        if service == "runner" and name == "run_tests":
            return RunnerOutput(
                status="failed",
                message="Sandboxed pytest exited with code 1.",
                run_id="e" * 32,
                source_commit="d" * 40,
                suite=args["suite"],
                passed=7,
                failed=1,
                skipped=0,
                network_disabled=True,
                coverage_uri=f"coverage://runs/{'e' * 32}",
                failure_logs=[
                    FailureRecord(
                        node="tests.test_network_required.test_public_https_request_requires_internet",
                        detail="[DEVFLOW_NO_INTERNET] Network is unreachable",
                        output="Checking HTTPS connectivity",
                        network_required=True,
                    )
                ],
                runner_log="1 failed, 7 passed",
            ).model_dump()
        pytest.fail(f"Unexpected MCP call: {service}.{name}")

    async def fake_coverage(uri):
        assert uri == f"coverage://runs/{'e' * 32}"
        return 87.5

    async def empty_page(_repo, _kind, _page, _handle):
        return RepositoryPage()

    monkeypatch.setattr(repository_ui, "read_repository", empty_page)
    monkeypatch.setattr(runner_ui, "call", fake_call)
    monkeypatch.setattr(runner_ui, "read_coverage", fake_coverage)

    app = AppTest.from_file(Path.cwd() / "streamlit_app.py", default_timeout=30).run()
    app.radio[0].set_value("GitHub pull request").run()
    app.text_input(key="device_test_pr_url").set_value("https://github.com/example/project/pull/7")
    app.selectbox(key="device_test_suite").set_value("network")
    app.button(key="run_device_tests").click().run()

    assert not app.exception
    assert called == [
        ("github", "get_diff", {"pr_url": "https://github.com/example/project/pull/7"}),
        (
            "runner",
            "run_tests",
            {
                "path": ".",
                "pr_url": "https://github.com/example/project/pull/7",
                "head": "d" * 40,
                "suite": "network",
            },
        ),
    ]
    assert "review" not in app.session_state
    assert any("1 failed, 7 passed" in code.value for code in app.code)
    assert any("internet access" in warning.value for warning in app.warning)
    assert any(metric.label == "Line coverage" and metric.value == "87.5%" for metric in app.metric)


async def test_ensure_docker_runtime_starts_colima_when_socket_missing(tmp_path, monkeypatch):
    from devflow import mcp_http

    sock = tmp_path / "docker.sock"
    monkeypatch.setenv("DEVFLOW_DOCKER_SOCKET", str(sock))
    monkeypatch.setattr(mcp_http, "colima_binary", lambda: "/opt/homebrew/bin/colima")

    class FakeSocket:
        def __init__(self, ready: bool):
            self.ready = ready

        def is_socket(self) -> bool:
            return self.ready

    state = FakeSocket(False)
    monkeypatch.setattr(mcp_http, "docker_socket", lambda: state)

    started = []

    class FakeProcess:
        async def wait(self) -> int:
            state.ready = True
            return 0

    async def fake_exec(*args, **_kwargs):
        started.append(args)
        return FakeProcess()

    monkeypatch.setattr(mcp_http.asyncio, "create_subprocess_exec", fake_exec)
    assert await mcp_http.ensure_docker_runtime() is True
    assert started == [("/opt/homebrew/bin/colima", "start")]


async def test_ensure_docker_runtime_skips_start_when_socket_exists(monkeypatch):
    from devflow import mcp_http

    class ReadySocket:
        def is_socket(self) -> bool:
            return True

    monkeypatch.setattr(mcp_http, "docker_socket", lambda: ReadySocket())
    monkeypatch.setattr(
        mcp_http,
        "colima_binary",
        lambda: pytest.fail("colima should not be invoked when socket is already active"),
    )
    assert await mcp_http.ensure_docker_runtime() is True
