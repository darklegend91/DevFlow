import asyncio
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import timedelta
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import McpError as ProtocolError
from pydantic import AnyUrl, BaseModel, Field

from devflow.contracts import PullRef, RepositoryPage
from devflow.oauth import HEADER
from devflow.policy import LocalStore, redact, stable_hash
from devflow.settings import SERVICE_ENV, endpoint, token

active_github_handle: ContextVar[str | None] = ContextVar("active_github_handle", default=None)

LOCK = Path(__file__).with_name("tools.lock.json")
OSV_URL = "https://osv-advisory.caseyjhand.com/mcp"
OSV_TOOL = "osv_query_package"
OSV_PIN = "531b1fba5b8cc935a87ce1124bbd1dbcf1f7aa40cec77b7d702a3c5e1daa5d94"


class McpError(ValueError):
    pass


def signature(tool) -> str:
    return stable_hash(
        {
            "name": tool.name,
            "description": tool.description,
            "input": tool.inputSchema,
            "output": tool.outputSchema,
        }
    )


def verify_manifest(service: str, tools) -> dict[str, str]:
    definitions = json.loads(LOCK.read_text())
    if service not in definitions:
        raise McpError("The requested MCP server is not allow-listed.")
    actual = {tool.name: signature(tool) for tool in tools}
    if actual != definitions[service]:
        raise McpError("MCP tool definitions differ from the trusted manifest.")
    return actual


@asynccontextmanager
async def connection(service: str):
    if service not in SERVICE_ENV:
        raise McpError("The requested MCP server is not allow-listed.")
    handle = active_github_handle.get() if service in {"github", "tickets"} else None
    if os.getenv("DEVFLOW_TRANSPORT") == "stdio":
        if handle:
            raise McpError("GitHub sign-in requires Streamable HTTP.")
        keys = SERVICE_ENV[service] | {"DEVFLOW_STATE_DB"}
        env = {key: os.environ[key] for key in keys if key in os.environ}
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "devflow.server", service],
            env=env,
        )
        async with stdio_client(server) as (receive, send):
            yield receive, send
        return

    headers = {"Authorization": f"Bearer {token(service)}"}
    if handle:
        headers[HEADER] = handle
    async with (
        httpx.AsyncClient(
            trust_env=False,
            timeout=90,
            headers=headers,
        ) as http,
        streamable_http_client(endpoint(service), http_client=http) as (receive, send, _),
    ):
        yield receive, send


@asynccontextmanager
async def local_session(service: str):
    async with (
        connection(service) as (receive, send),
        ClientSession(receive, send, read_timeout_seconds=timedelta(seconds=85)) as session,
    ):
        await session.initialize()
        actual = verify_manifest(service, (await session.list_tools()).tools)
        yield session, actual


def unwrap(result, *, show_error: bool = False) -> dict:
    if result.isError:
        message = "The MCP tool returned an error."
        if show_error and result.content and result.content[0].type == "text":
            message = redact(result.content[0].text, 350)
        raise McpError(message)
    if not isinstance(result.structuredContent, dict):
        raise McpError("The MCP server did not return a structured object.")
    return result.structuredContent


async def call(service: str, name: str, args: dict, *, progress=None) -> dict:
    # Keep domain errors outside AnyIO transport contexts, which wrap exceptions.
    try:
        async with local_session(service) as (session, tools):
            if name not in tools:
                raise McpError("The requested MCP tool is not allow-listed.")
            result = await session.call_tool(name, args, progress_callback=progress)
    except Exception as exc:
        raise McpError(
            f"{service} MCP session did not complete. Check the local audit log."
        ) from exc
    return unwrap(result, show_error=True)


def repository_error(message: str) -> str:
    prefix = "Error creating resource from template: "
    while message.startswith(prefix):
        message = message.removeprefix(prefix)
    return redact(message, 300)


async def read_repository(
    repository: str, kind: str, page: int, handle: str | None
) -> RepositoryPage:
    ref = PullRef.parse(f"https://github.com/{repository}/pull/1")
    if kind not in {"pulls", "issues"} or not 1 <= page <= 100_000:
        raise McpError("Invalid repository page.")
    service = "github" if kind == "pulls" else "tickets"
    uri = AnyUrl(f"github://repos/{ref.repository}/{kind}/{page}")
    context = active_github_handle.set(handle)
    error = None
    try:
        async with local_session(service) as (session, _):
            try:
                result = await session.read_resource(uri)
            except ProtocolError as exc:
                error = repository_error(exc.error.message)
        if error:
            raise McpError(error)
        (item,) = result.contents
        if not hasattr(item, "text") or len(item.text) > 30_000:
            raise ValueError("Invalid repository resource.")
        return RepositoryPage.model_validate_json(item.text)
    except McpError:
        raise
    except Exception as exc:
        raise McpError("Could not read the repository list. Check the MCP servers.") from exc
    finally:
        active_github_handle.reset(context)


class CoverageSummary(BaseModel):
    line_coverage_percent: float = Field(ge=0, le=100, allow_inf_nan=False)


async def read_coverage(uri: str) -> float:
    if not re.fullmatch(r"coverage://runs/(?:demo-1|[a-f0-9]{32})", uri):
        raise McpError("Invalid coverage resource ID.")
    try:
        async with local_session("runner") as (session, _):
            result = await session.read_resource(AnyUrl(uri))
        (item,) = result.contents
        if not hasattr(item, "text") or len(item.text) > 1024:
            raise ValueError("Invalid coverage resource.")
        return CoverageSummary.model_validate_json(item.text).line_coverage_percent
    except Exception as exc:
        raise McpError("Could not read the coverage resource.") from exc


async def advisory(package: str, version: str) -> list[dict]:
    """Call an optional pinned external MCP tool and project typed identifiers only."""
    store = LocalStore()
    started = time.monotonic()
    status = "failed"
    store.log("advisories", "lookup", "started")
    try:
        async with (
            asyncio.timeout(12),
            httpx.AsyncClient(trust_env=False, timeout=8) as http,
            streamable_http_client(
                OSV_URL,
                http_client=http,
                terminate_on_close=False,
            ) as (receive, send, _),
            ClientSession(receive, send) as session,
        ):
            await session.initialize()
            tool = next(
                (item for item in (await session.list_tools()).tools if item.name == OSV_TOOL), None
            )
            if tool is None or signature(tool) != OSV_PIN:
                raise McpError("The advisory tool does not match the trusted manifest.")
            result = await session.call_tool(
                OSV_TOOL, {"name": package, "ecosystem": "PyPI", "version": version}
            )
        payload = unwrap(result)
        identifiers = payload.get("vulns")
        if not isinstance(identifiers, list):
            raise McpError("The advisory response does not match the configured contract.")
        projected = [
            {"id": item["id"]}
            for item in identifiers[:25]
            if isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and re.fullmatch(r"(?:CVE|GHSA|PYSEC)-[A-Za-z0-9-]{1,60}", item["id"])
        ]
        if payload.get("truncated"):
            projected.append({"notice": "The external server truncated this result."})
        status = "ok"
        return projected
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except Exception as exc:
        raise McpError("Advisory lookup failed or did not match the pinned contract.") from exc
    finally:
        store.log("advisories", "lookup", status, round((time.monotonic() - started) * 1000))
