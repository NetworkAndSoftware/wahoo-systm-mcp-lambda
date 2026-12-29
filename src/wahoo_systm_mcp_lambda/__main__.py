"""Run the server locally, as on AWS Lambda but with settings from the environment."""

from __future__ import annotations

import sys

import uvicorn
from wahoo_systm_mcp.server.config import HTTP_HOST, HTTP_PORT

from wahoo_systm_mcp_lambda.app import create_remote_app
from wahoo_systm_mcp_lambda.settings import RemoteSettings, SettingsError


def main() -> None:
    try:
        settings = RemoteSettings.from_env()
    except SettingsError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"Multi-user server: {settings.public_url}/mcp", file=sys.stderr)
    uvicorn.run(create_remote_app(settings), host=HTTP_HOST, port=HTTP_PORT)


if __name__ == "__main__":
    main()
