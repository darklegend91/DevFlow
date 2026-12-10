import io
import json

from rich.console import Console

from devflow import cli


async def test_cli_collects_exact_tools_prompts_and_resources_offline(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVFLOW_MCP_TOKEN_DIR", str(tmp_path / "tokens"))
    summaries = await cli.collect_inventory(probe_http=False)
    assert [item.service for item in summaries] == ["github", "tickets", "runner"]
    assert sum(len(item.tools) for item in summaries) == 7
    assert sum(len(item.prompts) for item in summaries) == 1
    assert sum(len(item.resources) for item in summaries) == 3
    assert all(item.manifest_verified for item in summaries)
    assert [item.endpoint for item in summaries] == [
        "http://127.0.0.1:8611/mcp",
        "http://127.0.0.1:8612/mcp",
        "http://127.0.0.1:8613/mcp",
    ]


async def test_cli_render_shows_endpoints_tools_and_never_leaks_tokens(tmp_path, monkeypatch):
    token_dir = tmp_path / "tokens"
    token_dir.mkdir(mode=0o700)
    secret = "secret-bearer-token-value-do-not-print"
    for service in ("github", "tickets", "runner"):
        path = token_dir / service
        path.write_text(secret + "\n")
        path.chmod(0o600)
    monkeypatch.setenv("DEVFLOW_MCP_TOKEN_DIR", str(token_dir))

    summaries = await cli.collect_inventory(probe_http=False)
    buffer = io.StringIO()
    cli.render_cli_ui(summaries, Console(file=buffer, width=140, no_color=True))
    output = buffer.getvalue()

    assert "Local Tools: 7 (+1 external OSV pin)" in output
    assert "http://127.0.0.1:8611/mcp" in output
    assert "http://127.0.0.1:8612/mcp" in output
    assert "http://127.0.0.1:8613/mcp" in output
    for name in (
        "get_diff",
        "list_branches",
        "get_commit_history",
        "comment_on_pr",
        "get_ticket",
        "add_comment",
        "run_tests",
        "osv_query_package",
        "review_pull_request",
    ):
        assert name in output
    assert secret not in output


def test_cli_json_mode_outputs_valid_inventory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DEVFLOW_MCP_TOKEN_DIR", str(tmp_path / "tokens"))
    cli.main(["--offline", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert payload["total_servers"] == 3
    assert payload["total_local_tools"] == 7
    assert payload["total_prompts"] == 1
    assert payload["total_resources"] == 3
    assert payload["external_advisory_tool"]["name"] == "osv_query_package"


def test_streamlit_mcp_console_renders_inventory_without_demo_mode(tmp_path, monkeypatch):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    token_dir = tmp_path / "tokens"
    token_dir.mkdir(mode=0o700)
    secret = "frontend-secret-token-value-do-not-leak"
    for service in ("github", "tickets", "runner"):
        file = token_dir / service
        file.write_text(secret + "\n")
        file.chmod(0o600)

    monkeypatch.setenv("DEVFLOW_STATE_DB", str(tmp_path / "state.db"))
    monkeypatch.setenv("DEVFLOW_MCP_TOKEN_DIR", str(token_dir))
    monkeypatch.setenv("DEVFLOW_GITHUB_REPOS", "")

    app = AppTest.from_file(Path.cwd() / "streamlit_app.py", default_timeout=30).run()
    assert not app.exception
    assert not app.radio
    assert any(
        metric.label == "Local tools" and metric.value == "7 (+1 OSV)" for metric in app.metric
    )
    assert any(
        metric.label == "tools.lock.json" and metric.value == "Verified" for metric in app.metric
    )
    assert any("uv run --locked devflow-mcp" in code.value for code in app.code)
    assert secret not in str(app.dataframe)
    assert secret not in str(app.json)
