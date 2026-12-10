# DevFlow

DevFlow gathers GitHub pull request evidence over MCP, drafts a review with CrewAI, and gives an operator the final say on any comment. The application and desktop clients use the same three Streamable HTTP servers.

## Run it

From the project directory, install the locked dependencies and start the servers.

```bash
uv sync --locked
uv run --locked devflow
```

Run Streamlit from a second terminal in the same project directory.

```bash
uv run --locked streamlit run streamlit_app.py --server.address 127.0.0.1
```

Open <http://127.0.0.1:8501> and run the demo review. It shows the invoice threshold defect, linked issue, simulated test results, and a draft comment. Open **Human review**, approve the displayed comment for publishing, and then publish it to simulate the write. The two decisions appear in the audit log.

Copy `.env.example` to `.env` for live integrations and restart the MCP processes and Streamlit after changing settings. Add repositories to `DEVFLOW_GITHUB_REPOS`; the example allows `https://github.com/pallets/flask/pull/5610`.

In **GitHub pull request** mode, the **Browse repository** panel lists open and closed PRs and issues for the selected allowed repository. Use **Next** to page through results. Selecting **Use PR** or **Link issue** fills the review form. Click **Review pull request** when you want to start the workflow. You can also expand **Run tests on this device** to run `All tests`, `Unit tests (offline)`, or `Network probe` in your local Docker sandbox and download the `.log` report without starting a CrewAI review.

## Deploy on Streamlit Community Cloud and AWS

The hosted entry point is `frontend/streamlit_app.py`. It calls the DevFlow HTTPS API on AWS. CrewAI, GitHub OAuth, the three MCP servers, the audit database, and the test runner live on AWS. The root `streamlit_app.py` is the local operator app.

### AWS backend

1. Launch an EC2 Linux instance with Python 3.12, `uv`, and Docker. Clone the DevFlow application repo to a directory such as `/opt/devflow`. Install dependencies and prepare the trusted test image.

   ```bash
   uv sync --locked --no-dev
   docker build -t devflow-test-runner:local sandbox
   docker image inspect --format '{{.Id}}' devflow-test-runner:local
   ```

2. Use a dedicated service account that can run the sandbox through the local Docker socket. Mount persistent EBS storage and grant the service account access to its state directory. Set the shared settings below for both the backend API and the MCP launcher.

   | Setting | Example |
   | --- | --- |
   | `DEVFLOW_STATE_DB` | `/var/lib/devflow/state.db` |
   | `DEVFLOW_MCP_TOKEN_DIR` | `/var/lib/devflow/http-tokens` |
   | `DEVFLOW_GITHUB_REPOS` | `your-account/devflow-test-lab` |
   | `DEVFLOW_SANDBOX_REPOSITORY` | `your-account/devflow-test-lab` |
   | `DEVFLOW_LOCAL_REPO` | `/opt/devflow/.devflow/test-lab` |
   | `DEVFLOW_SANDBOX_IMAGE_ID` | Full `sha256:…` image ID printed above |

   The checkout must be inside the DevFlow project directory. Use a scoped, read-only checkout credential. Before testing a PR, fetch its current head into that checkout, for example:

   ```bash
   git -C /opt/devflow/.devflow/test-lab fetch origin refs/pull/3/head
   ```

   The runner tests the exact SHA read from GitHub. If it reports a missing commit, fetch the current PR head and rerun the test. Build any vetted dependencies into the runner image in advance. The test container stays offline.

3. Supply these API-only settings in the API service environment. Use AWS Secrets Manager with an instance role limited to reading the relevant secret, or load secrets into a private service environment file. Keep the generated `.oauth-key` next to the SQLite database and back up both together.

   | Setting | Value |
   | --- | --- |
   | `DEVFLOW_PUBLIC_API_URL` | `https://api.yourdomain.com` |
   | `DEVFLOW_CLOUD_PORT` | `8080` |
   | `DEVFLOW_CLOUD_API_TOKEN` | A random service credential, for example generated with `openssl rand -hex 32` |
   | `DEVFLOW_CLOUD_USERS` | Comma-separated GitHub logins allowed into the dashboard |
   | `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Production GitHub OAuth App credentials |
   | `DEVFLOW_GITHUB_OAUTH_SCOPE` | `read:user` for read-only public access, `public_repo` for public repo comments, or `repo` for private repos |
   | `GROQ_API_KEY` | Groq credential for CrewAI drafts |
   | `OTEL_SDK_DISABLED` | `true` |

4. Run these from the project directory as separate supervised services, for example under systemd with `WorkingDirectory=/opt/devflow`, the service account as `User`, and separate `EnvironmentFile` settings. Use the absolute path to `uv` in each `ExecStart`.

   ```bash
   uv run --locked --no-dev devflow --no-oauth --no-docker
   uv run --locked --no-dev python -m devflow.cloud
   ```

5. Point `api.yourdomain.com` at an Application Load Balancer with an ACM certificate. Forward HTTPS on port 443 to the API target on port 8080 and use `/healthz` for the target health check. Allow port 8080 on the EC2 security group only from the load balancer security group. Enable the load balancer's **Preserve host header** attribute so OAuth receives the configured API hostname, and use a 120-second idle timeout for comment requests. Keep the MCP listeners and Docker socket private. [AWS HTTPS listeners](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/create-https-listener.html) · [AWS load balancer attributes](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/edit-load-balancer-attributes.html)

   Deploy one API process for this setup. Jobs and draft review state expire after one hour and are cleared by an API restart. GitHub sessions, approval records, and audit events persist on EBS. The runner supports one configured test checkout. Use a dedicated worker VM if you extend the deployment to multiple tenants submitting untrusted code.

### GitHub OAuth and Streamlit Cloud

1. In your production GitHub OAuth App, set **Homepage URL** to the deployed Streamlit app URL. Set **Redirect URI** to `https://api.yourdomain.com/auth/github/callback`. On sign-in, authorize in GitHub and use **Finish sign-in** in the original Streamlit tab. The OAuth token stays in the AWS vault. [GitHub OAuth flow](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps)
2. In Streamlit Community Cloud, select the DevFlow application repo and the branch containing these changes. Choose `frontend/streamlit_app.py` as the entry point and Python 3.12 under **Advanced settings**. The frontend dependency file is beside the entry point. [Streamlit app dependencies](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/app-dependencies)
3. Paste the following in **Advanced settings → Secrets**. Use the same service token as `DEVFLOW_CLOUD_API_TOKEN` on AWS. Restrict app sharing to your intended users for private repository reviews. [Streamlit secrets](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/secrets-management)

   ```toml
   BACKEND_URL = "https://api.yourdomain.com"
   BACKEND_API_TOKEN = "replace-with-the-AWS-service-token"
   ```

4. When ready, check the API's `/healthz`, connect GitHub, and browse your test repository. Use **Run tests on AWS** to verify the passing, failing, and network-probe suites and download their logs. Start a PR review, then verify that **Approve for publishing** leaves GitHub unchanged until you click the separate **Publish** button.

## CLI commands

### Start the servers and UI

```bash
# Install locked dependencies
uv sync --locked

# Terminal 1: start the 3 MCP HTTP servers (8611, 8612, 8613) + OAuth callback (8614, if configured)
# Automatically starts Colima if installed and no Docker socket is running yet (pass --no-docker to skip)
uv run --locked devflow

# Terminal 2: start the Streamlit operator UI
uv run --locked streamlit run streamlit_app.py --server.address 127.0.0.1
```

If you run services individually and need the OAuth callback server separately:

```bash
uv run --locked devflow-oauth
```

### Start and build the Docker sandbox

```bash
# Start Colima manually (or let `uv run --locked devflow` start it automatically)
colima start --cpu 2 --memory 2
colima status

# Build and inspect the pinned sandbox runner image
docker build -t devflow-test-runner:local sandbox
docker image inspect --format '{{.Id}}' devflow-test-runner:local
```

### Inspect MCP servers, tools, and access (`devflow-mcp`)

```bash
# Rich summary of endpoints, token files, tool counts, descriptions, pins, prompts, resources, and access instructions
uv run --locked devflow-mcp

# Interactive mode (pick any tool by number or name to inspect its full JSON input/output schema)
uv run --locked devflow-mcp --interactive

# Filter by server, inspect offline schemas, or export JSON
uv run --locked devflow-mcp --service github
uv run --locked devflow-mcp --offline
uv run --locked devflow-mcp --json
```

### Approve writes from the CLI (`devflow-approve`)

```bash
# Mint a single-use approval for comment_on_pr (or use --issue 42 for add_comment)
uv run --locked devflow-approve https://github.com/OWNER/REPO/pull/123 \
  --head FULL_COMMIT_SHA --body-file ./review-comment.txt
```

### Run tests and checks

```bash
uv run --locked pytest -v
uv run --locked ruff check .
uv run --locked ruff format --check .
```

## Model providers and GitHub sign-in

Set `GROQ_API_KEY` for Groq, `OPENAI_API_KEY` for OpenAI, or both. In **GitHub pull request** mode, enable **Draft with CrewAI** and select a provider. Groq defaults to GPT-OSS 20B, and OpenAI defaults to GPT-4.1 mini. Override with an explicit provider and model such as `DEVFLOW_MODEL=groq/openai/gpt-oss-120b`. If the configured provider has no key, the default selection falls back to a configured provider. The selected provider receives the collected review evidence only when model drafting is enabled. The demo never calls a model. [Groq supported models](https://console.groq.com/docs/models)

To connect your GitHub account, set `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET` from a **GitHub OAuth App**. Set the app’s **Authorization callback URL** to `http://127.0.0.1:8614/auth/github/callback` exactly. The default DevFlow launcher starts the local callback service when both credentials are present. If running the services separately, start it with `uv run --locked devflow-oauth` as well. In **GitHub pull request** mode, click **Connect GitHub**, open **Authorize on GitHub**, then return to the original DevFlow tab and click **Finish sign-in**. [GitHub OAuth web application flow](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps)

The default OAuth scope `read:user` identifies the account and leaves DevFlow in read-only mode. Set `DEVFLOW_GITHUB_OAUTH_SCOPE=public_repo` to request public repository writes or `repo` for private repositories. GitHub OAuth App repository scopes are broader than DevFlow’s own tool permissions. Repository allow-lists and single-use human approval still apply. Prefer scoped token files for a narrower credential, especially for private automation. [GitHub OAuth scopes](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps)

A browser-bound, single-use OAuth state and S256 PKCE protect sign-in. The access token is encrypted in the private local SQLite vault and the app sends a session handle to the Git/PR and Tickets servers, separate from tool arguments. An OAuth approval is bound to that specific sign-in session. **Disconnect GitHub** clears the local session. To revoke the grant on GitHub itself, remove DevFlow under your GitHub account’s authorized OAuth Apps. Streamlit and the callback are local operator interfaces.


CrewAI is an agreed replacement for LangChain because this project uses CrewAI Flow for orchestration and CrewAI Agent for review. The protocols and tools are independent of either framework, so a LangChain MCP client can consume the same URLs if needed. Git, tests, routing, and approval are fixed Python steps. The model drafts findings and has no shell, credential access, or comment tools.

## Human review and publishing

DevFlow stops after the reviewer agent and evidence collection finish. In Streamlit, review the draft and evidence, then open **Human review**. Edit the proposed PR comment, optionally write a linked issue comment, or leave either field blank to skip it. **Reject review** closes the draft without producing a publishing approval. If an AI draft is available, **Request AI revision** sends your feedback and the original evidence to the selected model. The revised draft comes back to the same pending human review step.

**Approve for publishing** locks the exact text, destination, and reviewed PR head. It creates a separate single-use approval for each included comment and performs no GitHub write. Use the publish button for each approved comment you want to send. **Reopen and edit** invalidates unused approvals, so edits require a new human decision. A new review or GitHub disconnect also invalidates unused approvals in that Streamlit session. Publishing still checks the PR head and requires an authorized GitHub credential.

## Connect an AI client

Each entry is a separate process with its own bearer token. Add these as **Streamable HTTP** connections in a client that supports custom Authorization headers. Use the contents of the relevant local token file as the bearer value and store it in the client's credential store.

| Service | MCP endpoint | Bearer token file |
|---|---|---|
| Git and PR | `http://127.0.0.1:8611/mcp` | `.devflow/http-tokens/github` |
| Tickets | `http://127.0.0.1:8612/mcp` | `.devflow/http-tokens/tickets` |
| Test Runner | `http://127.0.0.1:8613/mcp` | `.devflow/http-tokens/runner` |

Run `uv run --locked devflow-mcp` to view live server status, tool details, and connection headers (see [CLI commands](#cli-commands)).

VS Code's editor-managed MCP client can load the provided `.vscode/mcp.json` profile and prompt for the three tokens. If using the separate Copilot harness configuration, use the authentication method documented for that harness. [VS Code MCP configuration reference](https://code.visualstudio.com/docs/agents/reference/mcp-configuration)

Example for other clients that use a JSON connection profile. Client-specific key names vary.

```json
{
  "mcpServers": {
    "devflow-github": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8611/mcp",
      "headers": {"Authorization": "Bearer <github token>"}
    },
    "devflow-tickets": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8612/mcp",
      "headers": {"Authorization": "Bearer <tickets token>"}
    },
    "devflow-runner": {
      "type": "streamable-http",
      "url": "http://127.0.0.1:8613/mcp",
      "headers": {"Authorization": "Bearer <runner token>"}
    }
  }
}
```

Keep only the connections you want the client to use. The endpoints bind to loopback, check Host and Origin, and reject requests with missing or invalid bearer credentials. A client on another trusted machine can use an authenticated SSH port forward while preserving the loopback URLs. Cloud-only clients need a separately deployed authenticated HTTPS entry point that does not expose the loopback token files. [MCP transport specification](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)

The HTTP servers refuse to start when their registered tools differ from `src/devflow/tools.lock.json`. DevFlow's client checks the same manifest after discovery. Other clients using these endpoints receive the server-enforced allow-list and pinned definitions. For independent client-side verification, configure the same manifest if the client offers schema pinning. Desktop clients can read the review prompt and invoke tools over HTTP. For a desktop write using the scoped token files, use the local operator CLI to preview and mint a one-time approval:

```bash
uv run --locked devflow-approve https://github.com/OWNER/REPO/pull/123 \
  --head FULL_COMMIT_SHA --body-file ./review-comment.txt
```

Use `--issue 42` instead of `--head` for an issue comment. Type `APPROVE` in the terminal after checking the preview. Pass stdout as the MCP tool's `approval` value and use the exact comment text, including line breaks. Desktop CLI approvals use the server's scoped token files. OAuth account approvals are issued in Streamlit.


## Trust zones and workflow

```mermaid
flowchart LR
    subgraph Local["Local trusted operator and services"]
        UI["Streamlit + CrewAI Flow"]
        AI["Desktop MCP client"]
        G["Git / PR MCP"]
        T["Tickets MCP"]
        R["Test Runner MCP controller"]
        DB["Approval + append-only audit"]
        UI -->|bearer authenticated HTTP| G
        UI -->|bearer authenticated HTTP| T
        UI -->|bearer authenticated HTTP| R
        AI -->|allow-listed HTTP| G
        AI -->|allow-listed HTTP| T
        AI -->|allow-listed HTTP| R
        UI -->|human reviews and approves exact comments| DB
        G --> DB
        T --> DB
        R --> DB
    end
    subgraph Isolated["Sandbox zone"]
        W["Disposable Docker test container"]
    end
    subgraph External["External services"]
        GH["GitHub REST"]
        OSV["Untrusted OSV MCP"]
        M["Configured model provider"]
    end
    R -->|committed source archive| W
    W -->|bounded counts + coverage| R
    G -->|PR reads + approval-gated write| GH
    T -->|issue reads + approval-gated write| GH
    UI -->|public package and version only| OSV
    UI -->|opt-in review evidence| M
```

The sandbox receives an archive of the requested commit, with no path to the local database, credentials, host mounts, Docker socket, or external network. Git/PR and Tickets have separate read and write credential files with only the required GitHub scopes. Runner gets no GitHub or model credentials. Set mode 600 on credentials stored outside the repository. The launcher passes only the configuration each process needs. GitHub enforces the actual token scope. Keep Contents write permission disabled.

MCP calls are audited at the server, so logs cover Streamlit and third-party clients. The operator approves the destination and exact comment. The server atomically claims a five-minute, single-use approval before writing. PR comments also bind the reviewed commit, which the server rechecks immediately before sending. The SQLite audit table blocks ordinary updates and deletes. A local administrator with filesystem control can replace the database. If GitHub times out during a write, inspect the destination before issuing a fresh approval.

PR patches and tickets remain untrusted data. Sensitive paths are omitted from the model context and common credential patterns are redacted. Use provider-approved data only. The third-party OSV tool and its schema are pinned. DevFlow forwards only a public PyPI package and version and retains only validated advisory IDs and a truncation notice.

## MCP contracts and GitHub calls

| Service | Contract |
|---|---|
| Git / PR | `list_branches()` reads local Git refs inside the project. `get_diff(pr_url)` returns bounded patches and base/head commit IDs. `get_commit_history(pr_url)` returns up to ten commits. `comment_on_pr(pr_url, head, body, approval)` is the only write. `review_pull_request` is a separate MCP prompt. |
| Tickets | `get_ticket(pr_url, number)` and approval-gated `add_comment(pr_url, number, body, approval)` target GitHub Issues in the PR repository. |
| Test Runner | `run_tests(path, pr_url?, head?)` takes `.` for the configured checkout or `demo` for the fixture. It returns structured status and counts, and may include a `coverage://runs/{run_id}` resource. MCP progress notifications and cancellation are supported. |

Git/PR uses only GitHub pull metadata, changed files, commit history, and the gated `POST /repos/{owner}/{repo}/pulls/{number}/reviews` with event `COMMENT`. Metadata is used internally to bind the diff and comment to a commit. Branches come from local Git. Tickets uses only issue read and comment endpoints. No push or merge tools are registered. [GitHub pull request API](https://docs.github.com/en/rest/pulls/pulls)

## Enable the isolated runner

Start a trusted local Docker Engine, Docker Desktop, or Colima (`colima start --cpu 2 --memory 2`). When you run `uv run --locked devflow`, DevFlow automatically starts `colima` if it is installed and no Docker socket is active yet (pass `--no-docker` to skip). Build the runner image before reviewing code. The image ships pytest and coverage. If a repository requires extra dependencies, add vetted dependencies to a trusted image build under operator control. The runner never installs dependencies from a PR.

```bash
colima start --cpu 2 --memory 2
docker build -t devflow-test-runner:local sandbox
docker image inspect --format '{{.Id}}' devflow-test-runner:local
```

Set `DEVFLOW_SANDBOX_IMAGE_ID` to that full `sha256:…` image ID in `.env`. Set `DEVFLOW_SANDBOX_REPOSITORY` to the allow-listed GitHub repo and `DEVFLOW_LOCAL_REPO` to its checkout inside the DevFlow project folder. Keep its commits available locally by fetching the PR head before reviewing. The runner archives the exact commit from the Review page, so uncommitted working tree files and Git metadata stay on the host. It uses a local Unix Docker socket and does not allow a remote Docker daemon endpoint.

The container runs unprivileged with a read-only root, a private writable workspace, no host mounts, no capabilities, no network other than loopback, one CPU, 512 MB memory, and a 65-second wall clock limit. The controller removes the container on completion, timeout, or cancellation. It stores only a bounded test result and coverage percentage. A missing runtime, unapproved checkout, missing commit, or unavailable pinned image causes refusal. Docker is the isolation boundary. For a multi-tenant deployment, place the worker on a dedicated machine or VM. [Docker isolation and resource limits](https://docs.docker.com/engine/containers/resource_constraints/)

The **Evidence** tab shows test counts and a failure log for each reported failing test, including its traceback and captured output. Reports are bounded and indicate omitted entries. The model receives the test summary only. A real sandbox run shows **No internet is provided by the sandbox**. The test lab's `codex/network-isolation-fixture` branch includes a public HTTPS connectivity check and the existing threshold defect. The network test is expected to fail inside Docker with a clear no-internet message. Rebuild the runner image and update `DEVFLOW_SANDBOX_IMAGE_ID` to use the new failure-report format.

## Verify the implementation

```bash
uv run --locked pytest -q
uv run --locked ruff check .
uv run --locked ruff format --check .
```

The suite covers the end-to-end Streamlit demo over real HTTP MCP, independent tool discovery, bearer and Origin enforcement, exact tool surface, approval tampering and replay, progress and cancellation, runner limits and cleanup, and CrewAI output with a local model double. To run the Docker smoke test, use the image ID from the preceding setup.

```bash
DEVFLOW_DOCKER_SMOKE=1 \
DEVFLOW_SANDBOX_IMAGE_ID="$(docker image inspect --format '{{.Id}}' devflow-test-runner:local)" \
  uv run --locked pytest -q -k real_container
```

## Trainee lifecycle

1. Engineers supply a PR and optional linked issue. DevFlow gathers evidence and drafts findings. Posting requires the operator's approval.
2. Scope credentials to each process, block local execution, bound evidence, and treat external responses as untrusted.
3. Use the trust-zone diagram to identify which steps are fixed code, model review, and human approval.
4. Use the MCP contract table and Pydantic types to identify who supplies and consumes each result.
5. Predict one invoice threshold finding, simulated test evidence, and one successful approved demo write.
6. Run the Streamlit demo and verify evidence, draft, and audit records.
7. Drill stale approval, edited text, unreachable service, sandbox timeout, and cancellation.
8. Compare known cases and assertions separately from the model's explanation.
9. Start with GitHub Issues, one reviewer, and one trusted operator. At higher volume, use a shared audit service and separate runner hosts.

See [the full Trainee Solution Sheet](SOLUTION_SHEET.md) for predicted outcomes, verification evidence, failure drills, and trade-offs.
