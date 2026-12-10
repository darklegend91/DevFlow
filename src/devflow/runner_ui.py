"""Device test runner UI and downloadable log formatting for Streamlit."""

import asyncio
import os

import streamlit as st

from devflow.client import McpError, active_github_handle, call, read_coverage
from devflow.contracts import PullRef, TestResult, TestSuite
from devflow.policy import require_repo

SUITE_LABELS: dict[TestSuite, str] = {
    "all": "All tests",
    "unit": "Unit tests (offline)",
    "network": "Network probe",
}


def format_test_log(result: TestResult, coverage_percent: float | None = None) -> str:
    """Render a bounded plain-text log bundle for download."""
    lines = [
        f"Status: {result.status}",
        f"Suite: {result.suite}",
        f"Run ID: {result.run_id or 'unavailable'}",
        f"Source commit: {result.source_commit or 'unavailable'}",
        f"Sandbox network disabled: {'yes' if result.network_disabled else 'no'}",
    ]
    if result.passed is not None:
        lines.append(
            f"Counts: passed={result.passed}, failed={result.failed}, skipped={result.skipped}"
        )
    if coverage_percent is not None:
        lines.append(f"Line coverage: {coverage_percent:.1f}%")
    if result.coverage_uri:
        lines.append(f"Coverage resource: {result.coverage_uri}")
    lines.extend(["", f"Message: {result.message}"])

    if result.failure_logs:
        lines.extend(["", "=== Failure logs ==="])
        for failure in result.failure_logs:
            tag = " [DEVFLOW_NO_INTERNET]" if failure.network_required else ""
            lines.extend(["", f"--- {failure.node}{tag} ---", failure.detail])
            if failure.output:
                lines.extend(["", "[Captured output]", failure.output])

    if result.omitted_failure_logs:
        lines.extend(
            ["", f"Omitted failure logs: {result.omitted_failure_logs} exceeded the report limit."]
        )

    if result.runner_log:
        lines.extend(["", "=== Runner output ===", result.runner_log])

    return "\n".join(lines) + "\n"


def render_test_results(
    result: TestResult,
    coverage_percent: float | None,
    *,
    demo_mode: bool,
    key_prefix: str,
) -> None:
    """Display structured test results, failure logs, coverage, and a log download button."""
    st.text(result.message)
    if result.source_commit:
        st.caption(f"Commit · {result.source_commit[:12]} · Suite · {result.suite}")
    if result.network_disabled:
        st.info("No internet is provided by the sandbox.")
    if result.passed is not None:
        counts = st.columns(3)
        counts[0].metric("Passed", result.passed)
        counts[1].metric("Failed", result.failed)
        counts[2].metric("Skipped", result.skipped)
    if result.failure_logs:
        st.markdown("**Failure logs**")
        for index, failure in enumerate(result.failure_logs):
            with st.expander(failure.node, expanded=index == 0):
                if failure.network_required:
                    st.warning("This test requires internet access. The sandbox is offline.")
                st.code(failure.detail, language=None)
                if failure.output:
                    st.caption("Captured test output")
                    st.code(failure.output, language=None)
    if result.omitted_failure_logs:
        st.caption(f"{result.omitted_failure_logs} failure logs exceeded the report limit.")
    if result.runner_log:
        with st.expander("Runner output", expanded=True):
            st.code(result.runner_log, language=None)
    if coverage_percent is not None:
        coverage_label = "Simulated coverage" if demo_mode else "Line coverage"
        st.metric(coverage_label, f"{coverage_percent:.1f}%")
    if result.coverage_uri:
        st.caption(f"MCP coverage resource · {result.coverage_uri}")

    st.download_button(
        "Download test logs",
        data=format_test_log(result, coverage_percent),
        file_name=f"devflow-tests-{result.suite}-{result.run_id or 'report'}.log",
        mime="text/plain",
        key=f"{key_prefix}_download_logs",
    )


async def execute_device_tests(
    pr_url: str,
    *,
    suite: TestSuite,
    handle: str | None,
    known_head: str | None = None,
    local_head: bool = False,
    progress=None,
) -> tuple[TestResult, float | None]:
    """Run tests in the local Docker sandbox without starting an AI review."""
    if local_head or not pr_url.strip():
        args: dict[str, object] = {"path": "local", "suite": suite}
    else:
        ref = PullRef.parse(pr_url)
        require_repo(ref)
        head = known_head
        if head is None:
            context = active_github_handle.set(handle)
            try:
                evidence = await call("github", "get_diff", {"pr_url": ref.url})
            finally:
                active_github_handle.reset(context)
            head = evidence["head"]
        args = {"path": ".", "pr_url": ref.url, "head": head, "suite": suite}

    raw = await call("runner", "run_tests", args, progress=progress)
    result = TestResult.model_validate(raw)
    coverage_percent = None
    if result.coverage_uri:
        try:
            coverage_percent = await read_coverage(result.coverage_uri)
        except McpError:
            pass
    return result, coverage_percent


def device_tests_panel(state, handle: str | None) -> None:
    """Render standalone device test controls for the selected PR or local checkout."""
    sandbox_repo = (os.getenv("DEVFLOW_SANDBOX_REPOSITORY") or "").strip()
    selected_pr = (st.session_state.get("review_pr_url") or "").strip()
    if st.session_state.get("device_test_synced_pr") != selected_pr:
        st.session_state.device_test_synced_pr = selected_pr
        if selected_pr:
            st.session_state.device_test_pr_url = selected_pr

    with st.expander(
        "Run tests on this device", expanded=bool(st.session_state.get("device_test_run"))
    ):
        st.caption(
            "Runs the selected suite in your offline local Docker sandbox without starting a "
            "CrewAI review or GitHub Actions."
        )
        if sandbox_repo:
            st.caption(f"Configured sandbox repository · {sandbox_repo}")
        pr_url = st.text_input(
            "Pull request URL (leave blank to run local checkout HEAD)",
            placeholder="https://github.com/owner/repo/pull/123",
            key="device_test_pr_url",
        ).strip()
        columns = st.columns(2)
        suite: TestSuite = columns[0].selectbox(
            "Test suite",
            tuple(SUITE_LABELS),
            format_func=lambda item: SUITE_LABELS[item],
            key="device_test_suite",
        )
        local_head = columns[1].checkbox(
            "Use local checkout HEAD",
            value=False,
            key="device_test_local_head",
            help="Run the current HEAD of DEVFLOW_LOCAL_REPO instead of looking up the PR commit.",
        )
        if st.button("Run tests on this device", key="run_device_tests"):
            known_head = None
            if not local_head and state and state.evidence and pr_url:
                try:
                    if PullRef.parse(pr_url).url == state.pr_url:
                        known_head = state.evidence.head
                except ValueError:
                    pass
            st.session_state.pop("device_test_run", None)
            progress_text = st.empty()

            async def progress(_value, _total, message):
                if message:
                    progress_text.caption(message)

            try:
                with st.spinner("Running tests in local Docker sandbox…"):
                    outcome = asyncio.run(
                        execute_device_tests(
                            pr_url,
                            suite=suite,
                            handle=handle,
                            known_head=known_head,
                            local_head=local_head,
                            progress=progress,
                        )
                    )
            except (ValueError, McpError) as exc:
                st.error(str(exc))
            else:
                st.session_state.device_test_run = (handle, outcome)
                st.rerun()

        outcome = st.session_state.get("device_test_run")
        if outcome is not None and outcome[0] == handle:
            result, coverage_percent = outcome[1]
            render_test_results(result, coverage_percent, demo_mode=False, key_prefix="device")
