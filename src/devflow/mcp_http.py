"""Launch the three independent Streamable HTTP processes on loopback."""

import argparse
import asyncio
import os
import secrets
import shutil
import signal
import sys
from pathlib import Path

import uvicorn
from dotenv import load_dotenv
from starlette.responses import JSONResponse

from devflow.sandbox import docker_socket
from devflow.settings import SERVICE_ENV, SERVICES, port, token, token_file


def setup_token(service: str) -> None:
    file = token_file(service)
    file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        token(service)
    else:
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_urlsafe(36) + "\n")


def secure_http(app, service: str):
    expected = f"Bearer {token(service)}".encode()
    hosts = {f"127.0.0.1:{port(service)}".encode(), f"localhost:{port(service)}".encode()}
    origins = {b"http://" + host for host in hosts}

    async def middleware(scope, receive, send):
        if scope["type"] != "http":
            await app(scope, receive, send)
            return
        headers = scope["headers"]
        host = [v for k, v in headers if k == b"host"]
        origin = [v for k, v in headers if k == b"origin"]
        auth = [v for k, v in headers if k == b"authorization"]
        if (
            len(host) != 1
            or host[0] not in hosts
            or (origin and (len(origin) != 1 or origin[0] not in origins))
        ):
            response = JSONResponse({"error": "Host or origin is not allowed"}, status_code=403)
        elif len(auth) != 1 or not secrets.compare_digest(auth[0], expected):
            response = JSONResponse(
                {"error": "Authentication required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        else:
            await app(scope, receive, send)
            return
        await response(scope, receive, send)

    return middleware


async def serve(service: str):
    from devflow.client import verify_manifest
    from devflow.server import make_server

    server = make_server(service, http_port=port(service))
    verify_manifest(service, await server.list_tools())
    config = uvicorn.Config(
        secure_http(server.streamable_http_app(), service),
        host="127.0.0.1",
        port=port(service),
        proxy_headers=False,
        access_log=False,
    )
    await uvicorn.Server(config).serve()


def colima_binary() -> str | None:
    found = shutil.which("colima")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/colima", "/usr/local/bin/colima"):
        if Path(candidate).is_file():
            return candidate
    return None


async def ensure_docker_runtime() -> bool:
    if docker_socket().is_socket():
        return True
    binary = colima_binary()
    if not binary:
        print(
            "Docker socket not found. Start Docker Desktop or Colima to enable sandboxed tests.",
            file=sys.stderr,
        )
        return False
    print("Starting local Docker sandbox runtime (colima)...", file=sys.stderr)
    try:
        process = await asyncio.create_subprocess_exec(binary, "start")
        async with asyncio.timeout(180):
            code = await process.wait()
    except (OSError, TimeoutError) as exc:
        print(f"Could not start Colima automatically: {exc}", file=sys.stderr)
        return False
    if code != 0 or not docker_socket().is_socket():
        print("Colima did not expose a Docker socket. Run `colima status`.", file=sys.stderr)
        return False
    return True


async def launch(services: list[str], *, with_oauth: bool = False, ensure_docker: bool = False):
    if ensure_docker and "runner" in services:
        await ensure_docker_runtime()
    processes = []
    loop = asyncio.get_running_loop()
    main = asyncio.current_task()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, main.cancel)
    shared = {"DEVFLOW_STATE_DB", "DEVFLOW_MCP_TOKEN_DIR", "PATH", "HOME", "TMPDIR"}
    try:
        for service in services:
            setup_token(service)
            keys = SERVICE_ENV[service] | shared | {f"DEVFLOW_{service.upper()}_PORT"}
            env = {key: os.environ[key] for key in keys if key in os.environ}
            processes.append(
                await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "devflow.mcp_http",
                    service,
                    "--child",
                    env=env,
                )
            )
        if with_oauth:
            keys = shared | {
                "GITHUB_CLIENT_ID",
                "GITHUB_CLIENT_SECRET",
                "DEVFLOW_GITHUB_OAUTH_SCOPE",
                "DEVFLOW_OAUTH_PORT",
                "DEVFLOW_OAUTH_HOST",
            }
            env = {key: os.environ[key] for key in keys if key in os.environ}
            processes.append(
                await asyncio.create_subprocess_exec(
                    sys.executable,
                    "-m",
                    "devflow.oauth",
                    "--child",
                    env=env,
                )
            )
        waits = [asyncio.create_task(process.wait()) for process in processes]
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if any(task.result() != 0 for task in done):
            raise SystemExit("A DevFlow MCP endpoint stopped. Check the server startup logs.")
    except asyncio.CancelledError:
        pass
    finally:
        for process in processes:
            if process.returncode is None:
                process.terminate()
        await asyncio.gather(*(process.wait() for process in processes))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("service", nargs="?", default="all", choices=("all", *SERVICES))
    parser.add_argument("--no-oauth", action="store_true", help="Skip the GitHub callback server")
    parser.add_argument(
        "--no-docker",
        action="store_true",
        help="Skip automatically starting the local Docker sandbox runtime",
    )
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.child:
        if args.service == "all":
            parser.error("Select one service in a child process.")
        asyncio.run(serve(args.service))
    else:
        load_dotenv(override="PYTEST_CURRENT_TEST" not in os.environ)
        from devflow.oauth import configured

        all_services = args.service == "all"
        asyncio.run(
            launch(
                list(SERVICES) if all_services else [args.service],
                with_oauth=all_services and not args.no_oauth and configured(),
                ensure_docker=(not args.no_docker) and ("PYTEST_CURRENT_TEST" not in os.environ),
            )
        )


if __name__ == "__main__":
    main()
