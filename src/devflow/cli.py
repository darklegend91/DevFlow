"""Terminal UI and inspector for DevFlow's MCP servers, tools, and access details."""

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from devflow.client import LOCK, OSV_PIN, OSV_TOOL, OSV_URL, signature, verify_manifest
from devflow.server import SERVICES, make_server
from devflow.settings import endpoint, token, token_file

SERVICE_LABELS = {
    "github": "Git and PR",
    "tickets": "Tickets",
    "runner": "Test Runner",
}

ACCESS_LEVELS = {
    ("github", "list_branches"): "Read-only (local Git)",
    ("github", "get_diff"): "Read-only",
    ("github", "get_commit_history"): "Read-only",
    ("github", "comment_on_pr"): "Approval-gated write",
    ("tickets", "get_ticket"): "Read-only",
    ("tickets", "add_comment"): "Approval-gated write",
    ("runner", "run_tests"): "Sandboxed exec (offline Docker)",
}


@dataclass
class ToolEntry:
    service: str
    service_label: str
    name: str
    access: str
    parameters: str
    description: str
    pin: str
    verified: bool
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None


@dataclass
class ResourceEntry:
    service: str
    service_label: str
    uri: str
    description: str


@dataclass
class PromptEntry:
    service: str
    service_label: str
    name: str
    description: str


@dataclass
class ServerSummary:
    service: str
    label: str
    endpoint: str
    token_file: str
    token_ready: bool
    online: bool
    source: str
    manifest_verified: bool
    tools: list[ToolEntry]
    prompts: list[PromptEntry]
    resources: list[ResourceEntry]


def format_parameters(schema: dict[str, Any] | None) -> str:
    if not isinstance(schema, dict):
        return "-"
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return "(none)"
    required = set(schema.get("required") or [])
    return ", ".join(f"{name}*" if name in required else name for name in props)


def token_status(service: str) -> tuple[Path, bool]:
    path = token_file(service)
    try:
        token(service)
        return path, True
    except ValueError:
        return path, False


async def inspect_live_http(service: str, lock_pins: dict[str, str]) -> dict[str, Any] | None:
    path, ready = token_status(service)
    if not ready:
        return None
    bearer = path.read_text().strip()
    try:
        async with (
            asyncio.timeout(3),
            httpx.AsyncClient(
                trust_env=False,
                timeout=2.5,
                headers={"Authorization": f"Bearer {bearer}"},
            ) as http,
            streamable_http_client(endpoint(service), http_client=http) as (receive, send, _),
            ClientSession(receive, send) as session,
        ):
            await session.initialize()
            tools = (await session.list_tools()).tools
            prompts = (await session.list_prompts()).prompts
            resources = (await session.list_resources()).resources
            templates = (await session.list_resource_templates()).resourceTemplates
            try:
                verify_manifest(service, tools)
                verified = True
            except Exception:
                verified = False
            return {
                "online": True,
                "source": "Live HTTP",
                "manifest_verified": verified,
                "tools": tools,
                "prompts": prompts,
                "resources": list(resources) + list(templates),
                "pins": lock_pins,
            }
    except Exception:
        return None


async def inspect_local_server(service: str, lock_pins: dict[str, str]) -> dict[str, Any]:
    server = make_server(service)
    tools = await server.list_tools()
    prompts = await server.list_prompts()
    resources = list(await server.list_resources()) + list(await server.list_resource_templates())
    try:
        verify_manifest(service, tools)
        verified = True
    except Exception:
        verified = False
    return {
        "online": False,
        "source": "Local schema (HTTP offline)",
        "manifest_verified": verified,
        "tools": tools,
        "prompts": prompts,
        "resources": resources,
        "pins": lock_pins,
    }


def _uri_str(item: Any) -> str:
    return str(getattr(item, "uriTemplate", None) or getattr(item, "uri", ""))


async def collect_inventory(
    services: tuple[str, ...] = SERVICES, *, probe_http: bool = True
) -> list[ServerSummary]:
    manifest = json.loads(LOCK.read_text())
    summaries: list[ServerSummary] = []

    for service in services:
        lock_pins = manifest.get(service, {})
        path, ready = token_status(service)
        info = await inspect_live_http(service, lock_pins) if probe_http else None
        if info is None:
            info = await inspect_local_server(service, lock_pins)

        tools: list[ToolEntry] = []
        for tool in info["tools"]:
            actual_sig = signature(tool)
            expected_sig = lock_pins.get(tool.name, "")
            tools.append(
                ToolEntry(
                    service=service,
                    service_label=SERVICE_LABELS[service],
                    name=tool.name,
                    access=ACCESS_LEVELS.get((service, tool.name), "Allow-listed"),
                    parameters=format_parameters(tool.inputSchema),
                    description=(tool.description or "").strip(),
                    pin=actual_sig[:12],
                    verified=bool(expected_sig and actual_sig == expected_sig),
                    input_schema=dict(tool.inputSchema or {}),
                    output_schema=dict(tool.outputSchema) if tool.outputSchema else None,
                )
            )

        prompts = [
            PromptEntry(
                service=service,
                service_label=SERVICE_LABELS[service],
                name=prompt.name,
                description=(prompt.description or "").strip(),
            )
            for prompt in info["prompts"]
        ]
        resources = [
            ResourceEntry(
                service=service,
                service_label=SERVICE_LABELS[service],
                uri=_uri_str(resource),
                description=(resource.description or "").strip(),
            )
            for resource in info["resources"]
        ]
        summaries.append(
            ServerSummary(
                service=service,
                label=SERVICE_LABELS[service],
                endpoint=endpoint(service),
                token_file=str(path),
                token_ready=ready,
                online=info["online"],
                source=info["source"],
                manifest_verified=info["manifest_verified"],
                tools=tools,
                prompts=prompts,
                resources=resources,
            )
        )
    return summaries


def render_cli_ui(summaries: list[ServerSummary], console: Console | None = None) -> None:
    out = console or Console()
    total_tools = sum(len(s.tools) for s in summaries)
    total_prompts = sum(len(s.prompts) for s in summaries)
    total_resources = sum(len(s.resources) for s in summaries)
    online_count = sum(1 for s in summaries if s.online)
    all_pinned = all(s.manifest_verified for s in summaries)

    out.print(
        Panel.fit(
            f"[bold cyan]DevFlow MCP Toolkit[/bold cyan]\n"
            f"Servers: [bold]{len(summaries)}[/bold] ({online_count} live HTTP)  ·  "
            f"Local Tools: [bold]{total_tools}[/bold] (+1 external OSV pin)  ·  "
            f"Prompts: [bold]{total_prompts}[/bold]  ·  "
            f"Resources: [bold]{total_resources}[/bold]\n"
            f"Manifest ([dim]tools.lock.json[/dim]): "
            f"{'[green]Verified[/green]' if all_pinned else '[red]Mismatch[/red]'}",
            border_style="cyan",
        )
    )

    access_table = Table(
        title="MCP Endpoints & Access",
        box=box.ROUNDED,
        show_lines=True,
        header_style="bold",
        expand=True,
    )
    access_table.add_column("Service", overflow="fold")
    access_table.add_column("Status", overflow="fold")
    access_table.add_column("MCP Endpoint", overflow="fold", no_wrap=True)
    access_table.add_column("Bearer Token File", overflow="fold")
    access_table.add_column("Surface (T/P/R)", justify="right", no_wrap=True)

    for s in summaries:
        status = "[green]Online (HTTP)[/green]" if s.online else "[yellow]Offline[/yellow]"
        tok = (
            f"{s.token_file} [green](0600)[/green]"
            if s.token_ready
            else f"{s.token_file} [dim](missing)[/dim]"
        )
        access_table.add_row(
            f"[bold]{s.label}[/bold]\n[dim]({s.service})[/dim]",
            status,
            s.endpoint,
            tok,
            f"{len(s.tools)}T / {len(s.prompts)}P / {len(s.resources)}R",
        )
    out.print(access_table)

    tools_table = Table(
        title=f"MCP Tools ({total_tools} local + 1 external pinned)",
        box=box.ROUNDED,
        show_lines=True,
        header_style="bold",
        expand=True,
    )
    tools_table.add_column("Server", overflow="fold")
    tools_table.add_column("Tool", style="bold cyan", overflow="fold")
    tools_table.add_column("Access", overflow="fold")
    tools_table.add_column("Parameters", overflow="fold")
    tools_table.add_column("What It Does", overflow="fold")
    tools_table.add_column("Pin", no_wrap=True)

    for s in summaries:
        for tool in s.tools:
            pin_state = (
                f"[green]{tool.pin} ✓[/green]" if tool.verified else f"[red]{tool.pin} ✗[/red]"
            )
            tools_table.add_row(
                s.label,
                tool.name,
                tool.access,
                tool.parameters,
                tool.description,
                pin_state,
            )

    tools_table.add_row(
        "External OSV",
        OSV_TOOL,
        "Untrusted read-only (sanitized)",
        "name*, ecosystem*, version*",
        f"Query PyPI package advisories at {OSV_URL}",
        f"[cyan]{OSV_PIN[:12]} ✓[/cyan]",
    )
    out.print(tools_table)

    pr_table = Table(
        title=f"MCP Prompts ({total_prompts}) & Resources ({total_resources})",
        box=box.ROUNDED,
        show_lines=False,
        header_style="bold",
    )
    pr_table.add_column("Server", no_wrap=True)
    pr_table.add_column("Kind", no_wrap=True)
    pr_table.add_column("Name / URI", style="bold")
    pr_table.add_column("Description")

    for s in summaries:
        for prompt in s.prompts:
            pr_table.add_row(s.label, "Prompt", prompt.name, prompt.description)
        for resource in s.resources:
            pr_table.add_row(s.label, "Resource", resource.uri, resource.description)
    out.print(pr_table)

    out.print(
        Panel(
            "[bold]1. Start all 3 MCP HTTP servers:[/bold]\n"
            "   [cyan]uv run --locked devflow[/cyan]\n\n"
            "[bold]2. Connect a desktop/IDE client (Streamable HTTP + Bearer token):[/bold]\n"
            "   • VS Code: open [dim].vscode/mcp.json[/dim] (prompts for each token file)\n"
            "   • Manual header: [dim]Authorization: Bearer "
            "$(cat .devflow/http-tokens/<service>)[/dim]\n"
            "   • Endpoints: [dim]8611 (github), 8612 (tickets), 8613 (runner)[/dim]\n\n"
            "[bold]3. Mint a single-use write approval from CLI "
            "(before comment_on_pr / add_comment):[/bold]\n"
            "   [cyan]uv run --locked devflow-approve <PR_URL> "
            "--head <SHA> --body-file comment.txt[/cyan]\n\n"
            "[bold]4. Inspect full tool schemas interactively:[/bold]\n"
            "   [cyan]uv run --locked devflow-mcp --interactive[/cyan]",
            title="How to Access & Use DevFlow MCP",
            border_style="green",
        )
    )


def interactive_loop(summaries: list[ServerSummary], console: Console) -> None:
    tools = [tool for s in summaries for tool in s.tools]
    while True:
        console.print("\n[bold]Tools:[/bold]")
        for index, tool in enumerate(tools, 1):
            console.print(
                f"  [cyan]{index}[/cyan]. [{tool.service}] "
                f"[bold]{tool.name}[/bold] — {tool.description}"
            )
        console.print(
            "  [dim]Enter a number or tool name for schema details, "
            "'r' to refresh, or 'q' to quit.[/dim]"
        )
        try:
            choice = input("devflow-mcp> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not choice or choice.lower() in {"q", "quit", "exit"}:
            break
        if choice.lower() in {"r", "refresh"}:
            summaries = asyncio.run(collect_inventory())
            tools = [tool for s in summaries for tool in s.tools]
            render_cli_ui(summaries, console)
            continue
        selected = None
        if choice.isdigit() and 1 <= int(choice) <= len(tools):
            selected = tools[int(choice) - 1]
        else:
            selected = next((t for t in tools if t.name == choice), None)
        if selected is None:
            console.print("[red]Unknown tool.[/red]")
            continue
        console.print(
            Panel(
                f"[bold]{selected.service_label} · {selected.name}[/bold]\n"
                f"Access: {selected.access}\n"
                f"Pin: {selected.pin} ({'verified' if selected.verified else 'mismatch'})\n\n"
                f"[bold]Input schema:[/bold]\n{json.dumps(selected.input_schema, indent=2)}\n\n"
                f"[bold]Output schema:[/bold]\n{json.dumps(selected.output_schema, indent=2)}",
                border_style="cyan",
            )
        )


def build_json_payload(summaries: list[ServerSummary]) -> dict[str, Any]:
    return {
        "total_servers": len(summaries),
        "total_local_tools": sum(len(s.tools) for s in summaries),
        "total_prompts": sum(len(s.prompts) for s in summaries),
        "total_resources": sum(len(s.resources) for s in summaries),
        "external_advisory_tool": {"name": OSV_TOOL, "url": OSV_URL, "pin": OSV_PIN},
        "servers": [asdict(s) for s in summaries],
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--service",
        choices=("all", *SERVICES),
        default="all",
        help="Filter inspection to one MCP service",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Inspect local MCP server schemas without probing HTTP ports",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print machine-readable JSON instead of the rich terminal UI",
    )
    parser.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="Open an interactive prompt to inspect tool JSON schemas",
    )
    args = parser.parse_args(argv)
    targets = SERVICES if args.service == "all" else (args.service,)
    summaries = asyncio.run(collect_inventory(targets, probe_http=not args.offline))
    if args.as_json:
        print(json.dumps(build_json_payload(summaries), indent=2))
        return
    console = Console(file=sys.stdout)
    render_cli_ui(summaries, console)
    if args.interactive:
        interactive_loop(summaries, console)


if __name__ == "__main__":
    main()
