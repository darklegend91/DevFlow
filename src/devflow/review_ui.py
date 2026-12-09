"""Human review controls for the Streamlit operator."""

import asyncio

import streamlit as st

from devflow.client import McpError, active_github_handle, call
from devflow.policy import LocalStore
from devflow.review import ReviewState, comment_text, generate_draft
from devflow.review_gate import ApprovedComment, HumanReview


def discard_review() -> None:
    gate = st.session_state.pop("human_review", None)
    if gate:
        LocalStore().revoke_approvals([comment.token for comment in gate.approvals])
    st.session_state.pop("review", None)
    reset_editors()


def reset_editors() -> None:
    for key in ("human_pr_body", "human_issue_body", "human_feedback"):
        st.session_state.pop(key, None)


async def publish(gate: HumanReview, comment: ApprovedComment, handle: str | None) -> dict:
    gate.authorize_publish(comment, handle)
    context = active_github_handle.set(handle)
    try:
        if comment.issue is not None:
            evidence = await call("github", "get_diff", {"pr_url": comment.pr_url})
            if evidence["head"] != comment.head:
                raise ValueError("The PR changed. Run a fresh review before publishing.")
        return await call(comment.service, comment.operation, comment.arguments())
    finally:
        active_github_handle.reset(context)


def review_panel(
    state: ReviewState, handle: str | None, *, can_post_pr: bool, can_post_issue: bool
) -> None:
    if state.evidence is None:
        return
    gate = st.session_state.get("human_review")
    if gate is None:
        gate = HumanReview(
            state.pr_url,
            state.evidence.head,
            state.ticket["number"] if state.ticket else None,
            pr_body=comment_text(state),
        )
        st.session_state.human_review = gate
    if st.session_state.pop("reset_review_editors", False):
        reset_editors()

    st.subheader("Human review")
    st.caption(f"{gate.pr_url} · {gate.head[:12]}")
    if gate.decision == "pending":
        st.info("Check the draft and evidence, then edit or approve the comments below.")
        with st.form("human_review_form"):
            pr_body = st.text_area(
                "Pull request comment",
                value=gate.pr_body,
                key="human_pr_body",
                max_chars=8000,
                help="Leave blank to skip posting a pull request comment.",
            )
            issue_body = ""
            if gate.issue is not None:
                st.caption(f"Linked issue #{gate.issue}")
                issue_body = st.text_area(
                    "Issue comment",
                    value=gate.issue_body,
                    key="human_issue_body",
                    max_chars=8000,
                    help="Leave blank to skip posting an issue comment.",
                )
            feedback = ""
            if state.model_review and state.draft:
                feedback = st.text_area(
                    "Feedback for the reviewer agent",
                    value=gate.feedback,
                    key="human_feedback",
                    max_chars=2000,
                )
            columns = st.columns(3)
            approved = columns[0].form_submit_button(
                "Approve for publishing",
                key="approve_review",
                type="primary",
            )
            rejected = columns[1].form_submit_button("Reject review", key="reject_review")
            revise = False
            if state.model_review and state.draft:
                revise = columns[2].form_submit_button("Request AI revision", key="revise_review")
        if approved or rejected or revise:
            gate.pr_body, gate.issue_body, gate.feedback = pr_body, issue_body, feedback
            store = LocalStore()
            if approved:
                try:
                    gate.approve(store, handle)
                except ValueError as exc:
                    st.warning(str(exc))
                else:
                    st.rerun()
            elif rejected:
                gate.reject(store)
                st.rerun()
            elif not feedback.strip():
                st.warning("Describe what the agent should revise.")
            else:
                store.log("operator", "human_review", "revision_requested")
                with st.spinner("Revising the draft from the same evidence…"):
                    updated = asyncio.run(generate_draft(state, feedback.strip()))
                if updated:
                    gate.pr_body = comment_text(state)
                    gate.feedback = ""
                    st.session_state.reset_review_editors = True
                    store.log("operator", "human_review", "revision_ready")
                    st.rerun()
                else:
                    st.warning(
                        state.draft_error or "Revision failed. Your draft is still pending review."
                    )
        return

    if gate.decision == "rejected":
        st.warning("Rejected. No comments from this review can be published.")
    else:
        st.success("Human review approved. The exact comments below are ready for publishing.")
        for comment in gate.approvals:
            is_pr = comment.issue is None
            st.markdown(
                "**Pull request comment**" if is_pr else f"**Issue #{comment.issue} comment**"
            )
            st.text(comment.body)
            outcome = gate.outcomes.get(comment.operation)
            if outcome is not None:
                (st.success if outcome[0] else st.warning)(outcome[1])
                continue
            if not (can_post_pr if is_pr else can_post_issue):
                st.caption("Connect an account or configure a credential with write permission.")
                continue
            label = "Publish PR comment" if is_pr else "Publish issue comment"
            if st.button(label, key="publish_pr" if is_pr else "publish_issue"):
                try:
                    result = asyncio.run(publish(gate, comment, handle))
                except (McpError, ValueError) as exc:
                    LocalStore().revoke_approvals([comment.token])
                    gate.outcomes[comment.operation] = (
                        False,
                        f"{exc} Check the destination before requesting a new approval.",
                    )
                else:
                    if result["status"] == "simulated":
                        message = (
                            "Simulated comment recorded."
                            if is_pr
                            else "Simulated issue comment recorded."
                        )
                    else:
                        message = f"GitHub comment published. ID {result['id']}."
                    gate.outcomes[comment.operation] = (True, message)
                st.rerun()
    if st.button("Reopen and edit", key="reopen_review"):
        gate.reopen(LocalStore())
        st.session_state.reset_review_editors = True
        st.rerun()
