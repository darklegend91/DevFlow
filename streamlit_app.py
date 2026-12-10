import asyncio
import os

import streamlit as st
from dotenv import load_dotenv

from devflow.client import McpError, active_github_handle
from devflow.contracts import PullRef
from devflow.mcp_ui import mcp_console_panel
from devflow.model import available_providers, default_provider
from devflow.oauth import Vault, configured, oauth_origin, requested_scope
from devflow.policy import LocalStore, require_repo
from devflow.repository_ui import browse_repository
from devflow.runner_ui import device_test_panel
from devflow.runner_ui import device_tests_panel, render_test_results

if "PYTEST_CURRENT_TEST" not in os.environ:
    load_dotenv(override=True)
else:
    load_dotenv()
os.environ.setdefault("OTEL_SDK_DISABLED", "true")


def discard_review():
    from devflow.review_ui import discard_review as discard

    discard()


async def review(inputs, handle):
    from devflow.review import run_review

    context = active_github_handle.set(handle)
    try:
        return await run_review(inputs)
    finally:
        active_github_handle.reset(context)


def github_connection():
    handle = st.session_state.get("github_handle")
    account = Vault().session(handle) if handle else None
    if handle and account is None:
        st.session_state.pop("github_handle", None)
        discard_review()
        st.caption("GitHub sign-in expired. Connect again.")
    if account:
        st.caption(f"GitHub · @{account.login}")
        if st.button("Disconnect GitHub"):
            Vault().disconnect(handle)
            st.session_state.pop("github_handle", None)
            discard_review()
            st.rerun()
        return handle, account
    if not configured():
        return None, None
    if st.button("Connect GitHub"):
        st.session_state.github_attempt = Vault().begin()
    attempt = st.session_state.get("github_attempt")
    if attempt:
        st.link_button("Authorize on GitHub", f"{oauth_origin()}/auth/github/start/{attempt[0]}")
        st.caption(f"Requested access · {requested_scope()}")
        if st.button("Finish sign-in"):
            try:
                handle = Vault().finish(*attempt)
                if handle:
                    st.session_state.github_handle = handle
                    st.session_state.pop("github_attempt", None)
                    discard_review()
                    st.rerun()
                st.info("Complete authorization in GitHub first.")
            except ValueError as exc:
                st.session_state.pop("github_attempt", None)
                st.error(str(exc))
    return None, None


st.set_page_config(page_title="DevFlow · PR Review", page_icon="🔎", layout="wide")

with st.sidebar:
    st.title("DevFlow")
    st.caption("Pull request review workspace")
    st.divider()
    st.markdown("**Workflow**")
    st.caption("01 Collect evidence")
    st.caption("02 Draft the review")
    st.caption("03 Human review")
    st.caption("04 Publish approved comments")
    st.divider()
    st.caption("Each MCP call is recorded in the local audit log.")
    st.divider()
    github_handle, account = github_connection()

st.title("DevFlow")
st.write("Review GitHub pull requests, run isolated device tests, and inspect MCP servers.")

review_tab, mcp_tab = st.tabs(["Pull request review", "MCP console"])

with review_tab:
    browse_repository(github_handle)

    with st.form("review_form"):
        url = st.text_input(
            "GitHub pull request URL",
            placeholder="https://github.com/owner/repo/pull/123",
            key="review_pr_url",
        )
        columns = st.columns(2)
        ticket = (
            int(
                columns[0].number_input(
                    "Linked issue number (optional)",
                    min_value=0,
                    max_value=9_999_999_999,
                    key="review_issue_number",
                )
            )
            or None
        )
        ai = columns[1].checkbox(
            "Draft with CrewAI",
            help="Sends the collected evidence to the configured model provider.",
        )
        providers = available_providers()
        provider = st.selectbox(
            "Review model provider",
            providers or [default_provider()],
            index=providers.index(default_provider()) if providers else 0,
            format_func=lambda name: {"groq": "Groq", "openai": "OpenAI"}[name],
        )
        with st.expander("Dependency advisory lookup"):
            st.caption(
                "Sends the public PyPI package name and version to the external OSV service."
            )
            columns = st.columns(2)
            package = columns[0].text_input("Public package name")
            version = columns[1].text_input("Exact package version")

        start = st.form_submit_button("Review pull request", key="start_review", type="primary")

    if start:
        discard_review()
        try:
            normalized = PullRef.parse(url)
            require_repo(normalized)
            with st.spinner("Collecting pull request evidence…"):
                st.session_state.review = asyncio.run(
                    review(
                        {
                            "pr_url": normalized.url,
                            "ticket_number": ticket,
                            "model_review": ai,
                            "model_provider": provider,
                            "package": package.strip(),
                            "version": version.strip(),
                        },
                        github_handle,
                    )
                )
        except (ValueError, McpError) as exc:
            st.error(str(exc))
        except Exception:
            st.error("Review could not finish. Check DevFlow configuration and the audit log.")

    device_test_panel(github_handle, st.session_state.get("review_pr_url", ""))

state = st.session_state.get("review")
    if state is not None and not hasattr(state, "draft_error"):
        from devflow.review import ReviewState

        state = ReviewState.model_validate(state.model_dump())
        st.session_state.review = state

    device_tests_panel(state, github_handle)

    if state and state.evidence:
        evidence = state.evidence
        st.divider()
        st.subheader(evidence.title)
        st.caption(f"PR head · {evidence.head}")
        metrics = st.columns(3)
        metrics[0].metric("Changed files shown", len(evidence.files))
        metrics[1].metric("Findings", len(state.draft.findings) if state.draft else 0)
        metrics[2].metric(
            "Tests",
            (
                state.tests.status.capitalize()
                if state.tests and state.tests.status != "unavailable"
                else "Not run"
            ),
        )
        tabs = st.tabs(["Draft", "Evidence", "Human review", "Audit"])
        with tabs[0]:
            if state.draft:
                st.text(state.draft.summary)
                if state.draft.changes_summary:
                    st.markdown("**What is in this pull request**")
                    st.write(state.draft.changes_summary)
                if state.draft.test_failure_analysis:
                    st.markdown("**Detailed test failure analysis**")
                    for analysis in state.draft.test_failure_analysis:
                        with st.container(border=True):
                            st.markdown(f"**{analysis.test_name}**")
                            st.write(analysis.cause)
                            st.caption(f"Next step: {analysis.next_step}")
                if state.draft.findings:
                    st.markdown("**Findings**")
                for finding in state.draft.findings:
                    with st.container(border=True):
                        st.text(finding.file)
                        st.code(finding.evidence)
                        st.text(finding.issue)
                        st.text(finding.recommendation)
            else:
                if state.draft_error:
                    st.warning(state.draft_error)
                elif not state.model_review:
                    st.info("Evidence is ready. Enable CrewAI to generate a draft.")
                gate = st.session_state.get("human_review")
                can_retry = state.model_review and (gate is None or gate.decision == "pending")
                if can_retry and st.button("Retry AI draft", key="retry_ai_draft"):
                    from devflow.review import comment_text, generate_draft

                    with st.spinner("Drafting from the existing evidence…"):
                        updated = asyncio.run(generate_draft(state))
                    if (
                        updated
                        and gate is not None
                        and not st.session_state.get("human_pr_body", "")
                    ):
                        gate.pr_body = comment_text(state)
                        st.session_state.reset_review_editors = True
                    st.rerun()
            for note in state.notes:
                st.warning(note)
            st.caption("Open Human review to edit, approve, or reject this draft.")
        with tabs[1]:
            if state.tests:
                st.subheader("Test results")
                render_test_results(
                    state.tests,
                    state.coverage_percent,
                    demo_mode=False,
                    key_prefix="evidence",
                )
            if state.ticket:
                st.subheader(f"Linked issue #{state.ticket['number']}")
                st.text(state.ticket["title"])
                st.text(state.ticket["body"])
            for limitation in evidence.limitations:
                st.text(limitation)
            for item in evidence.files:
                with st.expander(item.path):
                    st.code(item.patch or "Patch unavailable", language="diff")
            if state.commits:
                st.subheader("Recent commits")
                st.dataframe(state.commits)
            if state.advisories:
                st.subheader("Dependency advisories")
                st.dataframe(state.advisories)
        with tabs[2]:
            from devflow.review_ui import review_panel

            pr_write = (
                account.can_write if account else bool(os.getenv("DEVFLOW_GITHUB_WRITE_TOKEN_FILE"))
            )
            issue_write = (
                account.can_write if account else bool(os.getenv("DEVFLOW_GITHUB_ISSUE_TOKEN_FILE"))
            )
            review_panel(
                state,
                github_handle,
                can_post_pr=pr_write,
                can_post_issue=issue_write,
            )
        with tabs[3]:
            st.dataframe(LocalStore().recent())

with mcp_tab:
    mcp_console_panel()
