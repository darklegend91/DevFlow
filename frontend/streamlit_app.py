"""DevFlow dashboard for Streamlit Community Cloud."""

import json
from urllib.parse import urlsplit

import httpx
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

SUITES = {"all": "All tests", "unit": "Unit tests (offline)", "network": "Network probe"}


# Bundled MCP definitions from the repository. Live status comes from the AWS API.
MCP_INVENTORY = json.loads(r"""
{
  "total_servers": 3,
  "total_local_tools": 7,
  "total_prompts": 1,
  "total_resources": 3,
  "external_advisory_tool": {
    "name": "osv_query_package",
    "url": "https://osv-advisory.caseyjhand.com/mcp",
    "pin": "531b1fba5b8cc935a87ce1124bbd1dbcf1f7aa40cec77b7d702a3c5e1daa5d94"
  },
  "servers": [
    {
      "service": "github",
      "label": "Git and PR",
      "manifest_verified": true,
      "tools": [
        {
          "service": "github",
          "service_label": "Git and PR",
          "name": "get_diff",
          "access": "Read-only",
          "parameters": "pr_url*",
          "description": "Read bounded changed-file patches and their commit IDs.",
          "pin": "3ac3ee0db848",
          "verified": true,
          "input_schema": {
            "properties": {
              "pr_url": {
                "title": "Pr Url",
                "type": "string"
              }
            },
            "required": [
              "pr_url"
            ],
            "title": "get_diffArguments",
            "type": "object"
          },
          "output_schema": {
            "$defs": {
              "ChangedFile": {
                "properties": {
                  "path": {
                    "title": "Path",
                    "type": "string"
                  },
                  "patch": {
                    "anyOf": [
                      {
                        "type": "string"
                      },
                      {
                        "type": "null"
                      }
                    ],
                    "title": "Patch"
                  }
                },
                "required": [
                  "path",
                  "patch"
                ],
                "title": "ChangedFile",
                "type": "object"
              }
            },
            "properties": {
              "url": {
                "title": "Url",
                "type": "string"
              },
              "title": {
                "title": "Title",
                "type": "string"
              },
              "description": {
                "title": "Description",
                "type": "string"
              },
              "head": {
                "pattern": "^[a-f0-9]{40}$",
                "title": "Head",
                "type": "string"
              },
              "base": {
                "pattern": "^[a-f0-9]{40}$",
                "title": "Base",
                "type": "string"
              },
              "files": {
                "items": {
                  "$ref": "#/$defs/ChangedFile"
                },
                "title": "Files",
                "type": "array"
              },
              "limitations": {
                "items": {
                  "type": "string"
                },
                "title": "Limitations",
                "type": "array"
              }
            },
            "required": [
              "url",
              "title",
              "description",
              "head",
              "base",
              "files"
            ],
            "title": "PullEvidence",
            "type": "object"
          }
        },
        {
          "service": "github",
          "service_label": "Git and PR",
          "name": "list_branches",
          "access": "Read-only (local Git)",
          "parameters": "(none)",
          "description": "List local branches within the configured project working tree.",
          "pin": "6cc9ec529420",
          "verified": true,
          "input_schema": {
            "properties": {},
            "title": "list_branchesArguments",
            "type": "object"
          },
          "output_schema": {
            "additionalProperties": true,
            "title": "list_branchesDictOutput",
            "type": "object"
          }
        },
        {
          "service": "github",
          "service_label": "Git and PR",
          "name": "get_commit_history",
          "access": "Read-only",
          "parameters": "pr_url*",
          "description": "Read up to ten commits for a GitHub pull request.",
          "pin": "6f529a6e67b9",
          "verified": true,
          "input_schema": {
            "properties": {
              "pr_url": {
                "title": "Pr Url",
                "type": "string"
              }
            },
            "required": [
              "pr_url"
            ],
            "title": "get_commit_historyArguments",
            "type": "object"
          },
          "output_schema": {
            "additionalProperties": true,
            "title": "get_commit_historyDictOutput",
            "type": "object"
          }
        },
        {
          "service": "github",
          "service_label": "Git and PR",
          "name": "comment_on_pr",
          "access": "Approval-gated write",
          "parameters": "pr_url*, head*, body*, approval*",
          "description": "Post a comment review for the approved commit and exact text.",
          "pin": "5a174b1ea36c",
          "verified": true,
          "input_schema": {
            "properties": {
              "pr_url": {
                "title": "Pr Url",
                "type": "string"
              },
              "head": {
                "title": "Head",
                "type": "string"
              },
              "body": {
                "title": "Body",
                "type": "string"
              },
              "approval": {
                "title": "Approval",
                "type": "string"
              }
            },
            "required": [
              "pr_url",
              "head",
              "body",
              "approval"
            ],
            "title": "comment_on_prArguments",
            "type": "object"
          },
          "output_schema": {
            "additionalProperties": true,
            "title": "comment_on_prDictOutput",
            "type": "object"
          }
        }
      ],
      "prompts": [
        {
          "service": "github",
          "service_label": "Git and PR",
          "name": "review_pull_request",
          "description": "Instructions for reviewing pull request evidence."
        }
      ],
      "resources": [
        {
          "service": "github",
          "service_label": "Git and PR",
          "uri": "github://repos/{owner}/{repo}/pulls/{page}",
          "description": "List open and closed pull requests in one allow-listed repository."
        }
      ]
    },
    {
      "service": "tickets",
      "label": "Tickets",
      "manifest_verified": true,
      "tools": [
        {
          "service": "tickets",
          "service_label": "Tickets",
          "name": "get_ticket",
          "access": "Read-only",
          "parameters": "pr_url*, number*",
          "description": "Read a GitHub issue from the same repository as the pull request.",
          "pin": "1b1d4f785b65",
          "verified": true,
          "input_schema": {
            "properties": {
              "pr_url": {
                "title": "Pr Url",
                "type": "string"
              },
              "number": {
                "title": "Number",
                "type": "integer"
              }
            },
            "required": [
              "pr_url",
              "number"
            ],
            "title": "get_ticketArguments",
            "type": "object"
          },
          "output_schema": {
            "additionalProperties": true,
            "title": "get_ticketDictOutput",
            "type": "object"
          }
        },
        {
          "service": "tickets",
          "service_label": "Tickets",
          "name": "add_comment",
          "access": "Approval-gated write",
          "parameters": "pr_url*, number*, body*, approval*",
          "description": "Post the exact approved comment to a GitHub issue.",
          "pin": "3c32b269c170",
          "verified": true,
          "input_schema": {
            "properties": {
              "pr_url": {
                "title": "Pr Url",
                "type": "string"
              },
              "number": {
                "title": "Number",
                "type": "integer"
              },
              "body": {
                "title": "Body",
                "type": "string"
              },
              "approval": {
                "title": "Approval",
                "type": "string"
              }
            },
            "required": [
              "pr_url",
              "number",
              "body",
              "approval"
            ],
            "title": "add_commentArguments",
            "type": "object"
          },
          "output_schema": {
            "additionalProperties": true,
            "title": "add_commentDictOutput",
            "type": "object"
          }
        }
      ],
      "prompts": [],
      "resources": [
        {
          "service": "tickets",
          "service_label": "Tickets",
          "uri": "github://repos/{owner}/{repo}/issues/{page}",
          "description": "List open and closed issues in one allow-listed repository."
        }
      ]
    },
    {
      "service": "runner",
      "label": "Test Runner",
      "manifest_verified": true,
      "tools": [
        {
          "service": "runner",
          "service_label": "Test Runner",
          "name": "run_tests",
          "access": "Sandboxed exec (offline Docker)",
          "parameters": "path*, pr_url, head, suite",
          "description":
            "Run a PR commit or the local checkout's HEAD in the offline Docker sandbox.",
          "pin": "aa17a2958c78",
          "verified": true,
          "input_schema": {
            "properties": {
              "path": {
                "title": "Path",
                "type": "string"
              },
              "pr_url": {
                "anyOf": [
                  {
                    "type": "string"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Pr Url"
              },
              "head": {
                "anyOf": [
                  {
                    "type": "string"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Head"
              },
              "suite": {
                "default": "all",
                "enum": [
                  "all",
                  "unit",
                  "network"
                ],
                "title": "Suite",
                "type": "string"
              }
            },
            "required": [
              "path"
            ],
            "title": "run_testsArguments",
            "type": "object"
          },
          "output_schema": {
            "$defs": {
              "TestFailure": {
                "properties": {
                  "node": {
                    "maxLength": 300,
                    "title": "Node",
                    "type": "string"
                  },
                  "detail": {
                    "maxLength": 1800,
                    "title": "Detail",
                    "type": "string"
                  },
                  "output": {
                    "default": "",
                    "maxLength": 800,
                    "title": "Output",
                    "type": "string"
                  },
                  "network_required": {
                    "default": false,
                    "title": "Network Required",
                    "type": "boolean"
                  }
                },
                "required": [
                  "node",
                  "detail"
                ],
                "title": "TestFailure",
                "type": "object"
              }
            },
            "properties": {
              "status": {
                "enum": [
                  "simulated",
                  "unavailable",
                  "passed",
                  "failed",
                  "error",
                  "timeout"
                ],
                "title": "Status",
                "type": "string"
              },
              "message": {
                "title": "Message",
                "type": "string"
              },
              "run_id": {
                "anyOf": [
                  {
                    "type": "string"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Run Id"
              },
              "coverage_uri": {
                "anyOf": [
                  {
                    "type": "string"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Coverage Uri"
              },
              "passed": {
                "anyOf": [
                  {
                    "type": "integer"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Passed"
              },
              "failed": {
                "anyOf": [
                  {
                    "type": "integer"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Failed"
              },
              "skipped": {
                "anyOf": [
                  {
                    "type": "integer"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Skipped"
              },
              "source_commit": {
                "anyOf": [
                  {
                    "pattern": "^[a-f0-9]{40}$",
                    "type": "string"
                  },
                  {
                    "type": "null"
                  }
                ],
                "default": null,
                "title": "Source Commit"
              },
              "suite": {
                "default": "all",
                "enum": [
                  "all",
                  "unit",
                  "network"
                ],
                "title": "Suite",
                "type": "string"
              },
              "network_disabled": {
                "default": false,
                "title": "Network Disabled",
                "type": "boolean"
              },
              "failure_logs": {
                "items": {
                  "$ref": "#/$defs/TestFailure"
                },
                "maxItems": 50,
                "title": "Failure Logs",
                "type": "array"
              },
              "omitted_failure_logs": {
                "default": 0,
                "maximum": 100000,
                "minimum": 0,
                "title": "Omitted Failure Logs",
                "type": "integer"
              },
              "runner_log": {
                "default": "",
                "maxLength": 4500,
                "title": "Runner Log",
                "type": "string"
              }
            },
            "required": [
              "status",
              "message"
            ],
            "title": "TestResult",
            "type": "object"
          }
        }
      ],
      "prompts": [],
      "resources": [
        {
          "service": "runner",
          "service_label": "Test Runner",
          "uri": "coverage://runs/{run_id}",
          "description": "Read bounded coverage summary for a completed run."
        }
      ]
    }
  ]
}
""")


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


def mcp_console(backend):
    st.subheader("DevFlow MCP Console")
    st.caption("Inspect AWS MCP status, tool pins, prompts, resources, and bundled JSON schemas.")
    servers = MCP_INVENTORY["servers"]
    labels = {item["service"]: item["label"] for item in servers}
    controls = st.columns([2, 2, 1])
    probe = controls[0].checkbox(
        "Probe live HTTP endpoints", value=True, help="Checks the AWS backend on demand."
    )
    selected = controls[1].selectbox(
        "Filter server", ("all", *labels), format_func=lambda item: labels.get(item, "All servers")
    )
    checked = st.session_state.get("mcp_status")
    button = "Refresh MCP" if checked is not None else "Check MCP servers"
    if controls[2].button(button, disabled=not probe):
        st.session_state.pop("mcp_status", None)
        try:
            with st.spinner("Checking MCP servers…"):
                checked = backend.request("GET", "/v1/mcp/status")
            st.session_state.mcp_status = checked
        except ApiError as exc:
            checked = None
            st.warning(str(exc))
    live = {item["service"]: item for item in checked["servers"]} if probe and checked else {}
    visible = [item for item in servers if selected in ("all", item["service"])]
    ports = {"github": 8611, "tickets": 8612, "runner": 8613}
    tools = [tool for server in visible for tool in server["tools"]]
    details = [
        {
            "Server": server["label"],
            "Kind": kind,
            "Name / URI": item.get("name") or item.get("uri"),
            "Description": item["description"],
        }
        for server in visible
        for kind, items in (("Prompt", server["prompts"]), ("Resource", server["resources"]))
        for item in items
    ]
    online = 0
    rows = []
    for server in visible:
        key = server["service"]
        status = live.get(key, {}).get("status")
        online += status == "available"
        rows.append(
            {
                "Service": f"{server['label']} ({key})",
                "Status": {"available": "Online (HTTP)", "unavailable": "Unavailable"}.get(
                    status, "Unchecked"
                ),
                "MCP Endpoint": f"http://127.0.0.1:{ports[key]}/mcp (AWS default)",
                "Bearer Token File": "Managed on AWS",
                "Surface": (
                    f"{len(server['tools'])}T / {len(server['prompts'])}P / "
                    f"{len(server['resources'])}R"
                ),
            }
        )
    metrics = st.columns(5)
    metrics[0].metric("Servers", f"{len(visible)} ({online} live)" if live else str(len(visible)))
    metrics[1].metric("Local tools", f"{len(tools)} (+1 OSV)")
    prompts = sum(item["Kind"] == "Prompt" for item in details)
    metrics[2].metric("Prompts", prompts)
    metrics[3].metric("Resources", len(details) - prompts)
    metrics[4].metric("tools.lock.json", "Bundled pins")
    st.markdown("**MCP Endpoints & Access**")
    st.dataframe(rows, hide_index=True, width="stretch")
    if live:
        names = {
            "github": "Git and pull requests",
            **{k: v for k, v in labels.items() if k != "github"},
        }
        available = [
            names[key]
            for key in labels
            if live.get(key, {}).get("status") == "available" and selected in ("all", key)
        ]
        if available:
            st.success("Available on AWS · " + ", ".join(available))
    st.markdown("**MCP Tools**")
    tool_rows = [
        {
            "Server": tool["service_label"],
            "Tool": tool["name"],
            "Access": tool["access"],
            "Parameters": tool["parameters"],
            "What It Does": tool["description"],
            "Pin": tool["pin"],
        }
        for tool in tools
    ]
    if selected == "all":
        osv = MCP_INVENTORY["external_advisory_tool"]
        tool_rows.append(
            {
                "Server": "External OSV",
                "Tool": osv["name"],
                "Access": "Read-only",
                "Parameters": "name*, ecosystem*, version*",
                "What It Does": "Query package advisories",
                "Pin": osv["pin"][:12],
            }
        )
    st.dataframe(tool_rows, hide_index=True, width="stretch")
    st.markdown(f"**MCP Prompts ({prompts}) & Resources ({len(details) - prompts})**")
    if details:
        st.dataframe(details, hide_index=True, width="stretch")
    else:
        st.caption("This server lists no prompts or resources in the bundled inventory.")
    if tools:
        st.markdown("**Interactive Tool Schema Inspector**")
        index = st.selectbox(
            "Select tool to inspect",
            range(len(tools)),
            format_func=lambda item: f"[{tools[item]['service']}] {tools[item]['name']}",
        )
        schema = tools[index]
        for label, key, column in zip(
            ("Input schema", "Output schema"),
            ("input_schema", "output_schema"),
            st.columns(2),
            strict=True,
        ):
            with column:
                st.caption(label)
                st.json(schema[key] or {})
    with st.expander("How to access"):
        st.write(
            "This console checks MCP through the signed-in DevFlow API. The MCP endpoints "
            "and bearer token files are on EC2."
        )
    st.download_button(
        "Download MCP inventory JSON",
        json.dumps(
            {
                "bundled_servers": visible,
                "live_status": {
                    server["service"]: live[server["service"]]
                    for server in visible
                    if server["service"] in live
                },
            },
            indent=2,
        ),
        file_name="devflow-mcp-inventory.json",
        mime="application/json",
    )


def main():
    st.set_page_config(page_title="DevFlow", page_icon="🔎", layout="wide")
    with st.sidebar:
        st.title("DevFlow")
        st.caption("Pull request review workspace")
        st.divider()
        st.markdown("**Workflow**")
        for step in (
            "01 Collect evidence",
            "02 Draft the review",
            "03 Human review",
            "04 Publish approved comments",
        ):
            st.caption(step)
        st.divider()
        st.caption("Each MCP call is recorded in the AWS audit log.")
        st.divider()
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
    st.write("Review GitHub pull requests, run isolated tests on AWS, and inspect MCP servers.")
    review_tab, mcp_tab = st.tabs(["Pull request review", "MCP console"])
    with review_tab:
        browse(backend, account["repositories"])
        url = st.text_input("GitHub pull request URL", key="pr_url", max_chars=220)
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
    with review_tab, st.expander("Run tests on AWS"):
        st.caption("Runs the selected PR commit in the offline Docker sandbox on AWS.")
        with st.form("tests"):
            suite = st.selectbox("Test suite", tuple(SUITES), format_func=SUITES.get)
            if st.form_submit_button("Run tests on AWS", type="primary"):
                submit_job(backend, "tests", {"pr_url": url, "suite": suite})
        show_job(backend, "tests", account["can_write"])
    with mcp_tab:
        mcp_console(backend)


if __name__ == "__main__":
    main()
