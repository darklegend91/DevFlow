"""DevFlow dashboard for Streamlit Community Cloud."""

from urllib.parse import urlsplit

import httpx
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

SUITES = {"all": "All tests", "unit": "Unit tests (offline)", "network": "Network probe"}


class ApiError(ValueError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class Backend:
    def __init__(self):
        try:
            self.url = str(st.secrets["BACKEND_URL"]).rstrip("/")
            self.token = str(st.secrets["BACKEND_API_TOKEN"])
        except (KeyError, StreamlitSecretNotFoundError) as exc:
            raise ApiError("Set BACKEND_URL and BACKEND_API_TOKEN in the app's secrets.") from exc
        parsed = urlsplit(self.url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or len(self.token) < 32
        ):
            raise ApiError("Set an HTTPS backend origin and a dashboard API credential.")

    def request(self, method, path, *, payload=None, params=None):
        headers = {"Authorization": f"Bearer {self.token}"}
        handle = st.session_state.get("handle")
        if handle:
            headers["X-DevFlow-GitHub-Session"] = handle
        try:
            timeout = httpx.Timeout(100, connect=5) if path.endswith("/review") else 32
            with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
                reply = client.request(
                    method, self.url + path, json=payload, params=params, headers=headers
                )
            data = reply.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ApiError("Could not reach the DevFlow backend.") from exc
        if not reply.is_success:
            raise ApiError(
                data.get("error", "The backend rejected the request."), reply.status_code
            )
        return data


def sign_in(backend):
    st.subheader("Connect GitHub")
    if st.button("Connect GitHub", type="primary"):
        try:
            st.session_state.oauth = backend.request("POST", "/v1/auth/begin")
        except ApiError as exc:
            st.error(str(exc))
    attempt = st.session_state.get("oauth")
    if attempt:
        st.link_button("Authorize on GitHub", attempt["authorize_url"])
        if st.button("Finish sign-in"):
            try:
                result = backend.request(
                    "POST",
                    "/v1/auth/finish",
                    payload={"attempt": attempt["attempt"], "proof": attempt["proof"]},
                )
            except ApiError as exc:
                st.session_state.pop("oauth", None)
                st.error(str(exc))
            else:
                if result["ready"]:
                    st.session_state.pop("oauth", None)
                    st.session_state.handle = result["handle"]
                    st.rerun()
                st.info("Complete authorization in GitHub, then return to this tab.")


def choose_pr(repo, number):
    st.session_state.pr_url = f"https://github.com/{repo}/pull/{number}"
    if st.session_state.get("issue_repo") != repo:
        st.session_state.issue_number = 0


def choose_issue(repo, number):
    st.session_state.issue_number = number
    st.session_state.issue_repo = repo
    current = st.session_state.get("pr_url", "")
    if current and not current.lower().startswith(f"https://github.com/{repo}/pull/"):
        st.session_state.pr_url = ""


def browse(backend, repositories):
    if not repositories:
        st.warning("No repositories are configured on the AWS backend.")
        return
    with st.expander("Browse repositories", expanded=True):
        repo = st.selectbox("Repository", repositories)
        if st.button("Refresh lists"):
            for kind in ("pulls", "issues"):
                st.session_state.pop(f"list_{kind}", None)
        tabs = st.tabs(["Pull requests", "Issues"])
        for kind, tab in zip(("pulls", "issues"), tabs, strict=True):
            with tab:
                key = f"page_{kind}_{repo}"
                page = st.session_state.get(key, 1)
                cached = st.session_state.get(f"list_{kind}")
                if not cached or cached[:2] != (repo, page):
                    try:
                        data = backend.request(
                            "GET", f"/v1/repository/{kind}", params={"repo": repo, "page": page}
                        )
                    except ApiError as exc:
                        st.warning(str(exc))
                        continue
                    st.session_state[f"list_{kind}"] = (repo, page, data)
                data = st.session_state[f"list_{kind}"][2]
                if not data["items"]:
                    st.caption("No results on this page.")
                for item in data["items"]:
                    number = item["number"]
                    details, choose, link = st.columns([5, 2, 1])
                    details.text(f"#{number} {item['title']} · {item['status']}")
                    pr = kind == "pulls"
                    choose.button(
                        f"Use {'PR' if pr else 'issue'} #{number}",
                        key=f"{kind}_{repo}_{number}",
                        on_click=choose_pr if pr else choose_issue,
                        args=(repo, number),
                    )
                    link.link_button(
                        "GitHub", f"https://github.com/{repo}/{'pull' if pr else 'issues'}/{number}"
                    )
                if page > 1 or data["has_next"]:
                    previous, label, next_page = st.columns(3)
                    if previous.button("Previous", key=f"prev_{kind}", disabled=page <= 1):
                        st.session_state[key] = page - 1
                        st.rerun()
                    label.caption(f"Page {page}")
                    if next_page.button("Next", key=f"next_{kind}", disabled=not data["has_next"]):
                        st.session_state[key] = page + 1
                        st.rerun()


def render_tests(result, coverage, key):
    st.text(result["message"])
    lines = [result["message"], f"Suite: {result['suite']}"]
    if result.get("source_commit"):
        st.caption(f"Commit · {result['source_commit']}")
        lines.append(f"Commit: {result['source_commit']}")
    if result.get("network_disabled"):
        message = "No internet is provided by the sandbox."
        st.info(message)
        lines.append(message)
    if result.get("passed") is not None:
        counts = (
            f"{result['passed']} passed · {result['failed']} failed · {result['skipped']} skipped"
        )
        st.caption(counts)
        lines.append(counts)
    if coverage is not None:
        st.metric("Line coverage", f"{coverage:.1f}%")
        lines.append(f"Line coverage: {coverage:.1f}%")
    for failure in result["failure_logs"]:
        with st.expander(failure["node"]):
            if failure["network_required"]:
                st.warning("This test requires internet access. The sandbox is offline.")
            st.code(failure["detail"], language=None)
            if failure["output"]:
                st.code(failure["output"], language=None)
        lines.extend(["", failure["node"], failure["detail"], failure["output"]])
    if result["omitted_failure_logs"]:
        note = f"{result['omitted_failure_logs']} failure logs exceeded the report limit."
        st.caption(note)
        lines.append(note)
    if result["runner_log"]:
        with st.expander("Runner output"):
            st.code(result["runner_log"], language=None)
        lines.extend(["", "Runner output", result["runner_log"]])
    st.download_button(
        "Download test logs",
        "\n".join(lines) + "\n",
        file_name="devflow-test.log",
        mime="text/plain",
        key=f"logs_{key}",
    )


def submit_job(backend, kind, payload):
    try:
        job = backend.request(
            "POST", "/v1/reviews" if kind == "review" else "/v1/tests", payload=payload
        )
    except ApiError as exc:
        st.error(str(exc))
    else:
        st.session_state[f"job_{kind}"] = (job["id"], job)
        st.rerun()


@st.fragment(run_every=2)
def poll_job(backend, kind, job_id):
    path = f"/v1/jobs/{job_id}"
    try:
        current = backend.request("GET", path)
        if current["status"] == "running":
            st.info(current.get("progress") or "Running on AWS…")
            if not st.button("Cancel", key=f"cancel_{job_id}"):
                return
            current = backend.request("DELETE", path)
    except ApiError as exc:
        if exc.status not in (401, 404):
            st.warning(str(exc))
            return
        current = {"status": "failed", "error": str(exc)}
    st.session_state[f"job_{kind}"] = (job_id, current)
    st.rerun()


def decision(backend, job_id, action, **fields):
    try:
        updated = backend.request(
            "POST", f"/v1/jobs/{job_id}/review", payload={"action": action, **fields}
        )
    except ApiError as exc:
        st.error(str(exc))
    else:
        st.session_state.job_review = (job_id, updated)
        for field in ("comment", "issue_comment", "feedback"):
            st.session_state.pop(f"{field}_{job_id}", None)
        st.rerun()


def human_review(backend, can_write, job_id, job):
    gate = job["review"]
    if gate["decision"] == "pending":
        with st.form(f"human_{job_id}"):
            pr_body = st.text_area(
                "Pull request comment", gate["pr_body"], max_chars=8000, key=f"comment_{job_id}"
            )
            issue_body = ""
            if gate["issue"]:
                issue_body = st.text_area(
                    f"Comment for issue #{gate['issue']}",
                    gate["issue_body"],
                    max_chars=8000,
                    key=f"issue_comment_{job_id}",
                )
            feedback = ""
            if job["result"]["model_review"] and job["result"]["draft"]:
                feedback = st.text_area(
                    "Feedback for the reviewer agent", max_chars=2000, key=f"feedback_{job_id}"
                )
            approve, reject, revise = st.columns(3)
            if approve.form_submit_button("Approve for publishing", disabled=not can_write):
                decision(backend, job_id, "approve", pr_body=pr_body, issue_body=issue_body)
            if reject.form_submit_button("Reject review"):
                decision(backend, job_id, "reject")
            if job["result"]["model_review"] and revise.form_submit_button(
                "Request AI revision" if job["result"]["draft"] else "Retry AI draft"
            ):
                decision(backend, job_id, "revise", feedback=feedback)
        if not can_write:
            st.caption("Reconnect with GitHub repository permissions to approve and publish.")
        return

    if gate["decision"] == "approved":
        st.success("Human review approved. Approval expires after five minutes.")
        for action, operation, label, text in (
            ("publish_pr", "comment_on_pr", "PR comment", gate["pr_body"]),
            ("publish_issue", "add_comment", "issue comment", gate["issue_body"]),
        ):
            if text.strip():
                st.text(text)
                outcome = gate["outcomes"].get(operation)
                if outcome:
                    (st.success if outcome[0] else st.warning)(outcome[1])
                elif st.button(
                    f"Publish {label}", key=f"{action}_{job_id}", disabled=not can_write
                ):
                    decision(backend, job_id, action)
    else:
        st.warning("The review was rejected.")
    if st.button("Reopen and edit", key=f"reopen_{job_id}"):
        decision(backend, job_id, "reopen")


def render_review(backend, can_write, job_id, job):
    result = job["result"]
    evidence = result.get("evidence")
    if not evidence:
        st.warning("The review returned no PR evidence.")
        return
    st.subheader(evidence["title"])
    st.caption(f"Reviewed commit · {evidence['head']}")
    draft, details, human = st.tabs(["Draft", "Evidence", "Human review"])
    with draft:
        if result["draft_error"]:
            st.warning(result["draft_error"])
        if report := result["draft"]:
            st.text(report["summary"])
            if report["changes_summary"]:
                st.text(report["changes_summary"])
            for finding in report["findings"]:
                st.text(finding["file"])
                st.code(finding["evidence"], language=None)
                st.text(finding["issue"])
                st.text(finding["recommendation"])
            for item in report["test_failure_analysis"]:
                st.text(f"{item['test_name']} · {item['cause']}")
                st.text(item["next_step"])
        elif not result["draft_error"]:
            st.info("The evidence is ready for human review.")
        for note in result["notes"]:
            st.text(note)
    with details:
        if result["tests"]:
            render_tests(result["tests"], result["coverage_percent"], job_id)
        if result["ticket"]:
            st.text(result["ticket"]["title"])
            st.text(result["ticket"]["body"])
        for limitation in evidence["limitations"]:
            st.text(limitation)
        for item in evidence["files"]:
            with st.expander(item["path"]):
                st.code(item["patch"] or "Patch unavailable", language="diff")
        if result["commits"]:
            st.dataframe(result["commits"])
        if result["advisories"]:
            st.dataframe(result["advisories"])
    with human:
        human_review(backend, can_write, job_id, job)


def show_job(backend, kind, can_write):
    current = st.session_state.get(f"job_{kind}")
    if not current:
        return
    job_id, job = current
    match job["status"]:
        case "running":
            poll_job(backend, kind, job_id)
        case "completed":
            if kind == "review":
                render_review(backend, can_write, job_id, job)
            else:
                result = job["result"]
                render_tests(result["tests"], result["coverage_percent"], job_id)
        case "cancelled":
            st.info("Job cancelled.")
        case "failed":
            st.error(job["error"])


def main():
    st.set_page_config(page_title="DevFlow", page_icon="🔎", layout="wide")
    st.title("DevFlow")
    try:
        backend = Backend()
        account = backend.request("GET", "/v1/config") if st.session_state.get("handle") else None
    except ApiError as exc:
        if exc.status in (401, 403) and st.session_state.get("handle"):
            st.session_state.clear()
            st.warning(str(exc))
            sign_in(backend)
        else:
            st.error(str(exc))
        return

    if account is None:
        sign_in(backend)
        return

    with st.sidebar:
        st.caption(f"GitHub · @{account['login']}")
        if st.button("Disconnect GitHub"):
            try:
                backend.request("POST", "/v1/auth/disconnect")
            except ApiError as exc:
                st.warning(str(exc))
            else:
                st.session_state.clear()
                st.rerun()
    browse(backend, account["repositories"])

    url = st.text_input("GitHub pull request URL", key="pr_url", max_chars=220)
    review_tab, test_tab, mcp_tab = st.tabs(
        ["Review pull request", "Run tests on AWS", "MCP status"]
    )
    with review_tab:
        with st.form("review"):
            issue = st.number_input(
                "Linked issue number (optional)",
                min_value=0,
                max_value=9_999_999_999,
                step=1,
                key="issue_number",
            )
            providers = account["providers"]
            use_model = st.checkbox("Draft with CrewAI", disabled=not providers)
            provider = (
                st.selectbox(
                    "Model provider",
                    providers,
                    index=providers.index(account["default_provider"])
                    if account["default_provider"] in providers
                    else 0,
                )
                if providers
                else None
            )
            with st.expander("Dependency advisory lookup"):
                package = st.text_input("Public PyPI package", max_chars=120)
                version = st.text_input("Exact version", max_chars=64)
            if st.form_submit_button("Review pull request", type="primary"):
                submit_job(
                    backend,
                    "review",
                    {
                        "pr_url": url,
                        "ticket_number": issue or None,
                        "model_review": use_model,
                        "model_provider": provider,
                        "package": package.strip(),
                        "version": version.strip(),
                    },
                )
        show_job(backend, "review", account["can_write"])
    with test_tab:
        st.caption("Runs the selected PR commit in the offline Docker sandbox on AWS.")
        with st.form("tests"):
            suite = st.selectbox("Test suite", tuple(SUITES), format_func=SUITES.get)
            if st.form_submit_button("Run tests on AWS", type="primary"):
                submit_job(backend, "tests", {"pr_url": url, "suite": suite})
        show_job(backend, "tests", account["can_write"])
    with mcp_tab:
        st.caption("Check the MCP servers running on AWS and see which tools they expose.")
        if st.button("Check MCP servers"):
            st.session_state.pop("mcp_status", None)
            try:
                with st.spinner("Checking MCP servers…"):
                    st.session_state.mcp_status = backend.request("GET", "/v1/mcp/status")
            except ApiError as exc:
                st.warning(str(exc))
        for server in st.session_state.get("mcp_status", {}).get("servers", []):
            label = {
                "github": "Git and pull requests",
                "tickets": "Tickets",
                "runner": "Test runner",
            }
            name = label[server["service"]]
            if server["status"] == "available":
                st.success(f"{name} · Available")
                st.text(", ".join(server["tools"]))
            else:
                st.warning(f"{name} · Unavailable")


if __name__ == "__main__":
    main()
