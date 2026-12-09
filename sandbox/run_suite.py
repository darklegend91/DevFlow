"""Trusted container entry point. Only the resulting bounded JSON leaves the container."""

import json
import os
import subprocess
import sys
import tarfile
import xml.etree.ElementTree as ET
from pathlib import Path

work = Path("/workspace")
scratch = Path("/tmp")
SUITE_FLAGS = {
    "all": (),
    "unit": ("-k", "not network_required"),
    "network": ("-k", "network_required"),
}
RUNNER_LOG_LIMIT = 4500


def checkout_source():
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            if not (member.isfile() or member.isdir()):
                raise ValueError("Source archive contains an unsupported entry.")
            archive.extract(member, path=work, filter="data")


def bounded_tail(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    marker = "[Earlier output truncated]\n"
    return marker + value[-(limit - len(marker)) :]


def result_report(exit_code: int, junit: Path, output_log: Path) -> dict:
    result = {
        "exit_code": exit_code,
        "passed": 0,
        "failed": 0,
        "skipped": 0,
        "failure_logs": [],
        "omitted_failure_logs": 0,
    }
    cases = []
    if junit.is_file() and junit.stat().st_size <= 2_000_000:
        try:
            cases = ET.parse(junit).iter("testcase")
        except ET.ParseError:
            pass
    for case in cases:
        failure = case.find("failure")
        if failure is None:
            failure = case.find("error")
        if failure is not None:
            result["failed"] += 1
            if len(result["failure_logs"]) >= 50:
                result["omitted_failure_logs"] += 1
                continue
            node = ".".join(filter(None, (case.get("classname"), case.get("name"))))
            message = failure.get("message") or ""
            detail = (failure.text or "").strip()
            if message and message not in detail:
                detail = f"{message}\n{detail}".strip()
            output = "\n".join(
                filter(
                    None,
                    (
                        case.findtext("system-out"),
                        case.findtext("system-err"),
                    ),
                )
            ).strip()
            result["failure_logs"].append(
                {
                    "node": (node or "Unnamed test")[:300],
                    "detail": bounded_tail(detail, 1800)
                    or "Pytest reported a failure without a traceback.",
                    "output": bounded_tail(output, 800),
                    "network_required": "DEVFLOW_NO_INTERNET" in detail,
                }
            )
        elif case.find("skipped") is not None:
            result["skipped"] += 1
        else:
            result["passed"] += 1
    if output_log.is_file():
        with output_log.open("rb") as log:
            size = log.seek(0, os.SEEK_END)
            log.seek(max(0, size - RUNNER_LOG_LIMIT))
            tail = log.read(RUNNER_LOG_LIMIT).decode("utf-8", errors="replace")
            if size > RUNNER_LOG_LIMIT:
                tail = "[Earlier runner output truncated]\n" + tail
            result["runner_log"] = bounded_tail(tail, RUNNER_LOG_LIMIT)
    return result


def run_suite(suite: str = "all"):
    flags = SUITE_FLAGS[suite]
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/tmp",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "COVERAGE_FILE": "/tmp/devflow.coverage",
    }
    junit = scratch / "devflow-junit.xml"
    coverage = scratch / "devflow-coverage.json"
    checkout_source()
    output_log = scratch / "suite-output.txt"
    with output_log.open("wb") as log:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "coverage",
                "run",
                "--rcfile=/dev/null",
                "--source=.",
                "-m",
                "pytest",
                "-c",
                "/dev/null",
                "--rootdir=/workspace",
                "--junitxml",
                str(junit),
                "-o",
                "junit_logging=all",
                "-o",
                "junit_log_passing_tests=false",
                "--color=no",
                *flags,
                ".",
            ],
            cwd=work,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
        try:
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "coverage",
                    "json",
                    "--rcfile=/dev/null",
                    "-o",
                    str(coverage),
                ],
                cwd=work,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=5,
            )
        except subprocess.TimeoutExpired:
            log.write(b"\nCoverage reporting timed out. Pytest results are retained.\n")

    report = result_report(result.returncode, junit, output_log)
    report["suite"] = suite
    if coverage.is_file() and coverage.stat().st_size <= 2_000_000:
        try:
            percent = json.loads(coverage.read_text())["totals"]["percent_covered"]
            if isinstance(percent, (int, float)) and 0 <= percent <= 100:
                report["coverage_percent"] = percent
        except (ValueError, KeyError, TypeError):
            pass
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) > 2 or (len(sys.argv) == 2 and sys.argv[1] not in SUITE_FLAGS):
        raise SystemExit("Unknown DevFlow test suite.")
    run_suite(sys.argv[1] if len(sys.argv) == 2 else "all")
