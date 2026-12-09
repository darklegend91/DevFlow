import asyncio
import os

import streamlit as st

from devflow.client import read_repository
from devflow.contracts import PullRef
from devflow.policy import allowed_repositories


def select_pr(repository: str, number: int) -> None:
    current = st.session_state.get("review_pr_url", "")
    try:
        current_repo = PullRef.parse(current).repository
    except ValueError:
        current_repo = None
    if repository not in {current_repo, st.session_state.get("selected_issue_repo")}:
        st.session_state.review_issue_number = 0
    st.session_state.review_pr_url = f"https://github.com/{repository}/pull/{number}"


def select_issue(repository: str, number: int) -> None:
    current = st.session_state.get("review_pr_url", "")
    if current and not current.lower().startswith(f"https://github.com/{repository}/pull/"):
        st.session_state.review_pr_url = ""
    st.session_state.selected_issue_repo = repository
    st.session_state.review_issue_number = number


def move_page(key: str, page: int) -> None:
    st.session_state[key] = page


def render_collection(repo: str, kind: str, handle: str | None) -> None:
    page_key = f"browse_{kind}_page"
    cache_key = f"browse_{kind}_data"
    page = st.session_state.get(page_key, 1)
    query = (repo, page, handle)
    previous = st.session_state.get(cache_key)
    if previous is None or previous[0] != query:
        try:
            result = asyncio.run(read_repository(repo, kind, page, handle))
        except ValueError as exc:
            result = str(exc)
        st.session_state[cache_key] = (query, result)

    result = st.session_state[cache_key][1]
    if isinstance(result, str):
        st.warning(str(result))
        return
    if not result.items:
        st.caption(
            "No pull requests on this page." if kind == "pulls" else "No issues on this page."
        )
    for item in result.items:
        name, action, browser = st.columns([5, 1, 1])
        name.text(f"#{item.number} {item.title} · {item.status}")
        if kind == "pulls":
            action.button(
                f"Use PR #{item.number}",
                key=f"browse_use_pr_{item.number}",
                on_click=select_pr,
                args=(repo, item.number),
            )
            path = "pull"
        else:
            action.button(
                f"Link issue #{item.number}",
                key=f"browse_use_issue_{item.number}",
                on_click=select_issue,
                args=(repo, item.number),
            )
            path = "issues"
        browser.link_button("GitHub", f"https://github.com/{repo}/{path}/{item.number}")

    if page > 1 or result.has_next:
        previous_page, counter, next_page = st.columns(3)
        previous_page.button(
            "Previous",
            key=f"browse_prev_{kind}",
            disabled=page <= 1,
            on_click=move_page,
            args=(page_key, page - 1),
        )
        counter.caption(f"Page {page}")
        next_page.button(
            "Next",
            key=f"browse_next_{kind}",
            disabled=not result.has_next,
            on_click=move_page,
            args=(page_key, page + 1),
        )


def browse_repository(handle: str | None) -> None:
    candidates = []
    for name in sorted(allowed_repositories()):
        try:
            candidates.append(PullRef.parse(f"https://github.com/{name}/pull/1").repository)
        except ValueError:
            continue
    if not candidates:
        return
    preferred = (os.getenv("DEVFLOW_SANDBOX_REPOSITORY") or "").lower()
    with st.expander("Browse repository", expanded=True):
        repo = st.selectbox(
            "Repository",
            candidates,
            index=candidates.index(preferred) if preferred in candidates else 0,
        )
        if repo != st.session_state.get("browse_current_repo"):
            st.session_state.browse_current_repo = repo
            st.session_state.browse_pulls_page = 1
            st.session_state.browse_issues_page = 1
        if st.button("Refresh lists"):
            st.session_state.pop("browse_pulls_data", None)
            st.session_state.pop("browse_issues_data", None)
        prs, issues = st.tabs(["Pull requests", "Issues"])
        with prs:
            render_collection(repo, "pulls", handle)
        with issues:
            render_collection(repo, "issues", handle)
