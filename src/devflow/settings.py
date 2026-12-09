import os
from pathlib import Path

SERVICES = {"github": 8611, "tickets": 8612, "runner": 8613}
SERVICE_ENV = {
    "github": {
        "DEVFLOW_GITHUB_REPOS",
        "DEVFLOW_GITHUB_PR_READ_TOKEN_FILE",
        "DEVFLOW_GITHUB_WRITE_TOKEN_FILE",
        "DEVFLOW_LOCAL_REPO",
    },
    "tickets": {
        "DEVFLOW_GITHUB_REPOS",
        "DEVFLOW_GITHUB_ISSUE_READ_TOKEN_FILE",
        "DEVFLOW_GITHUB_ISSUE_TOKEN_FILE",
    },
    "runner": {
        "DEVFLOW_GITHUB_REPOS",
        "DEVFLOW_LOCAL_REPO",
        "DEVFLOW_SANDBOX_REPOSITORY",
        "DEVFLOW_SANDBOX_IMAGE_ID",
        "DEVFLOW_DOCKER_BIN",
        "DEVFLOW_DOCKER_SOCKET",
    },
}


def endpoint(service: str) -> str:
    return f"http://127.0.0.1:{port(service)}/mcp"


def port(service: str) -> int:
    return int(os.getenv(f"DEVFLOW_{service.upper()}_PORT", str(SERVICES[service])))


def token_file(service: str) -> Path:
    directory = Path(os.getenv("DEVFLOW_MCP_TOKEN_DIR") or ".devflow/http-tokens")
    return directory / service


def token(service: str) -> str:
    file = token_file(service)
    if file.is_symlink() or not file.is_file() or file.stat().st_mode & 0o077:
        raise ValueError(
            f"Start the {service} HTTP MCP server and check its token file permissions."
        )
    value = file.read_text().strip()
    if not value or len(value) > 256:
        raise ValueError(f"Invalid MCP token file for {service}.")
    return value
