"""CLI-like MCP server, tool, prompt, resource, and schema inspector for Streamlit."""

import asyncio
import json

import streamlit as st

from devflow.cli import (
    OSV_PIN,
    OSV_TOOL,
    OSV_URL,
    ServerSummary,
    build_json_payload,
    collect_inventory,
)
from devflow.server import SERVICES


def load_inventory(*, probe_http: bool = True, refresh: bool = False) -> list[ServerSummary]:
    key = "mcp_inventory_cache"
    cached = st.session_state.get(key)
    if refresh or cached is None or cached[0] != probe_http:
        summaries = asyncio.run(collect_inventory(probe_http=probe_http))
        st.session_state[key] = (probe_http, summaries)
    return st.session_state[key][1]


def mcp_console_panel() -> None:
    """Render a terminal-style MCP inspector inside Streamlit."""
    st.subheader("DevFlow MCP Console")
    st.caption(
        "Inspect active MCP endpoints, bearer token files, tool counts, pin status, "
        "prompts, resources, and full JSON schemas."
    )

    controls = st.columns([2, 2, 1])
    probe_http = controls[0].checkbox(
        "Probe live HTTP endpoints",
        value=True,
        key="mcp_probe_http",
        help="Connects to 127.0.0.1:8611-8613 using local bearer token files.",
    )
    selected_service = controls[1].selectbox(
        "Filter server",
        ("all", *SERVICES),
        format_func=lambda item: (
            "All servers"
            if item == "all"
            else {"github": "Git and PR (github)", "tickets": "Tickets", "runner": "Test Runner"}[
                item
            ]
        ),
        key="mcp_filter_service",
    )
    refresh = controls[2].button("Refresh MCP", key="mcp_refresh_button")

    all_summaries = load_inventory(probe_http=probe_http, refresh=refresh)
    summaries = (
        all_summaries
        if selected_service == "all"
        else [item for item in all_summaries if item.service == selected_service]
    )

    total_tools = sum(len(item.tools) for item in summaries)
    total_prompts = sum(len(item.prompts) for item in summaries)
    total_resources = sum(len(item.resources) for item in summaries)
    online_count = sum(1 for item in summaries if item.online)
    all_pinned = all(item.manifest_verified for item in summaries)

    metrics = st.columns(5)
    metrics[0].metric("Servers", f"{len(summaries)} ({online_count} live)")
    metrics[1].metric("Local tools", f"{total_tools} (+1 OSV)")
    metrics[2].metric("Prompts", total_prompts)
    metrics[3].metric("Resources", total_resources)
    metrics[4].metric("tools.lock.json", "Verified" if all_pinned else "Mismatch")

    st.markdown("**MCP Endpoints & Access**")
    endpoint_rows = [
        {
            "Service": f"{item.label} ({item.service})",
            "Status": "Online (HTTP)" if item.online else "Offline (schema)",
            "MCP Endpoint": item.endpoint,
            "Bearer Token File": (
                f"{item.token_file} (0600)" if item.token_ready else f"{item.token_file} (missing)"
            ),
            "Surface": f"{len(item.tools)}T / {len(item.prompts)}P / {len(item.resources)}R",
        }
        for item in summaries
    ]
    st.dataframe(endpoint_rows, width="stretch", hide_index=True)

    st.markdown(f"**MCP Tools ({total_tools} local + 1 external pinned)**")
    tool_rows = [
        {
            "Server": item.label,
            "Tool": tool.name,
            "Access": tool.access,
            "Parameters": tool.parameters,
            "What It Does": tool.description,
            "Pin": f"{tool.pin} {'✓' if tool.verified else '✗'}",
        }
        for item in summaries
        for tool in item.tools
    ]
    if selected_service == "all":
        tool_rows.append(
            {
                "Server": "External OSV",
                "Tool": OSV_TOOL,
                "Access": "Untrusted read-only (sanitized)",
                "Parameters": "name*, ecosystem*, version*",
                "What It Does": f"Query PyPI package advisories at {OSV_URL}",
                "Pin": f"{OSV_PIN[:12]} ✓",
            }
        )
    st.dataframe(tool_rows, width="stretch", hide_index=True)

    st.markdown(f"**MCP Prompts ({total_prompts}) & Resources ({total_resources})**")
    pr_rows = [
        {
            "Server": item.label,
            "Kind": "Prompt",
            "Name / URI": prompt.name,
            "Description": prompt.description,
        }
        for item in summaries
        for prompt in item.prompts
    ] + [
        {
            "Server": item.label,
            "Kind": "Resource",
            "Name / URI": resource.uri,
            "Description": resource.description,
        }
        for item in summaries
        for resource in item.resources
    ]
    st.dataframe(pr_rows, width="stretch", hide_index=True)

    tools = [tool for item in summaries for tool in item.tools]
    if tools:
        st.markdown("**Interactive Tool Schema Inspector**")
        labels = [f"[{tool.service}] {tool.name} — {tool.access}" for tool in tools]
        selected_index = st.selectbox(
            "Select tool to inspect",
            range(len(tools)),
            format_func=lambda idx: labels[idx],
            key="mcp_selected_tool",
        )
        chosen = tools[selected_index]
        st.caption(
            f"Pin `{chosen.pin}` ({'verified' if chosen.verified else 'mismatch'}) · "
            f"{chosen.description}"
        )
        schema_cols = st.columns(2)
        with schema_cols[0]:
            st.caption("Input schema")
            st.json(chosen.input_schema)
        with schema_cols[1]:
            st.caption("Output schema")
            st.json(chosen.output_schema or {})

    with st.expander("How to access & CLI equivalents", expanded=False):
        st.code(
            "# Start all 3 MCP HTTP servers (+ OAuth callback if configured)\n"
            "uv run --locked devflow\n\n"
            "# Terminal MCP inspector (same inventory)\n"
            "uv run --locked devflow-mcp\n"
            "uv run --locked devflow-mcp --interactive\n\n"
            "# Manual Bearer header (reads 0600 token file without exposing secrets)\n"
            "Authorization: Bearer $(cat .devflow/http-tokens/<service>)\n\n"
            "# Mint a single-use approval for comment_on_pr / add_comment\n"
            "uv run --locked devflow-approve <PR_URL> --head <SHA> --body-file comment.txt",
            language="bash",
        )

    st.download_button(
        "Download MCP inventory JSON",
        data=json.dumps(build_json_payload(summaries), indent=2) + "\n",
        file_name="devflow-mcp-inventory.json",
        mime="application/json",
        key="mcp_download_json",
    )
