import asyncio

import streamlit as st

from devflow.client import McpError, active_github_handle, call, read_coverage
from devflow.contracts import PullRef, TestResult
from devflow.policy import require_repo

SUITE_LABELS = {
    "all": "All tests",
    "unit": "Unit tests (exclude the network fixture)",
    "network": "Network fixture only",
}


async def run_device_tests(source, pr_url, suite, handle, progress=None):
    scope = active_github_handle.set(handle)
    try:
        args = {"path": "local", "suite": suite}
        target = "Configured local checkout"
        if source == "PR commit":
            ref = PullRef.parse(pr_url)
            require_repo(ref)
            evidence = await call("github", "get_diff", {"pr_url": ref.url})
            args = {"path": ".", "pr_url": ref.url, "head": evidence["head"], "suite": suite}
            target = ref.url
        result = TestResult.model_validate(
            await call("runner", "run_tests", args, progress=progress)
        )
        coverage = None
        if result.coverage_uri:
            try:
                coverage = await read_coverage(result.coverage_uri)
            except McpError:
                pass
        return target, result, coverage
    finally:
        active_github_handle.reset(scope)


def format_log(target: str, result: TestResult, coverage: float | None = None) -> str:
    lines = [target, f"Suite: {SUITE_LABELS[result.suite]}", result.message]
    if result.source_commit:
        lines.append(f"Commit: {result.source_commit}")
    if result.network_disabled:
        lines.append("No internet is provided by the sandbox.")
    if result.passed is not None:
        lines.append(
            f"Passed: {result.passed} | Failed: {result.failed} | Skipped: {result.skipped}"
        )
    if coverage is not None:
        lines.append(f"Coverage: {coverage:.1f}%")
    for failure in result.failure_logs:
        lines.extend(("", failure.node, failure.detail, failure.output))
    if result.omitted_failure_logs:
        lines.append(f"{result.omitted_failure_logs} failure logs exceeded the report limit.")
    if result.runner_log:
        lines.extend(("", "Runner output", result.runner_log))
    return "\n".join(lines) + "\n"


def render_results(target, result, coverage):
    st.caption(target)
    st.text(result.message)
    if result.source_commit:
        st.caption(f"Commit · {result.source_commit}")
    if result.network_disabled:
        st.info("No internet is provided by the sandbox.")
    if result.passed is not None:
        columns = st.columns(3)
        columns[0].metric("Passed", result.passed)
        columns[1].metric("Failed", result.failed)
        columns[2].metric("Skipped", result.skipped)
    if coverage is not None:
        st.metric("Line coverage", f"{coverage:.1f}%")
    for index, item in enumerate(result.failure_logs):
        with st.expander(item.node, expanded=index == 0):
            if item.network_required:
                st.warning("This test requires internet access. The sandbox is offline.")
            st.code(item.detail, language=None)
            if item.output:
                st.code(item.output, language=None)
    if result.omitted_failure_logs:
        st.caption(f"{result.omitted_failure_logs} failure logs exceeded the report limit.")
    if result.runner_log:
        with st.expander("Runner output"):
            st.code(result.runner_log, language=None)
    st.download_button(
        "Download test logs",
        format_log(target, result, coverage),
        file_name=f"devflow-{result.source_commit or 'tests'}-{result.suite}.txt",
        mime="text/plain",
        key="download_device_test_logs",
    )


def device_test_panel(handle, default_pr):
    with st.expander("Tests on this device"):
        st.caption("Runs a committed snapshot in local Docker with internet access disabled.")
        source = st.radio("Test source", ["Local checkout", "PR commit"], horizontal=True)
        with st.form("device_tests"):
            pr_url = ""
            if source == "PR commit":
                pr_url = st.text_input("PR URL for testing", value=default_pr, key="device_test_pr")
            suite = st.selectbox("Test suite", list(SUITE_LABELS), format_func=SUITE_LABELS.get)
            start = st.form_submit_button("Run tests on this device", key="run_device_tests")
        if start:
            st.session_state.pop("device_test_result", None)
            with st.spinner("Running the local sandbox…"):
                progress_text = st.empty()

                async def progress(_value, _total, message):
                    if message:
                        progress_text.caption(message)

                try:
                    report = asyncio.run(run_device_tests(source, pr_url, suite, handle, progress))
                except (ValueError, McpError) as exc:
                    st.error(str(exc))
                else:
                    st.session_state.device_test_result = (handle, report)
        record = st.session_state.get("device_test_result")
        if record is not None and record[0] == handle:
            render_results(*record[1])
