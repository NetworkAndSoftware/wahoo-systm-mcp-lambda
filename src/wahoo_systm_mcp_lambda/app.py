"""ASGI app for the multi-user remote server."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from wahoo_systm_mcp.server.app import create_server

from wahoo_systm_mcp_lambda.athletes import SHARE_PATH, AthleteStore
from wahoo_systm_mcp_lambda.clients import UserClients
from wahoo_systm_mcp_lambda.coaching import register_coach_tools
from wahoo_systm_mcp_lambda.oauth import Sealer, WahooOAuthProvider, wahoo_login
from wahoo_systm_mcp_lambda.sharing import SharePage

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable

    from fastmcp import FastMCP
    from fastmcp.server.http import StarletteWithLifespan
    from wahoo_systm_mcp.server.lifecycle import ClientSource

    from wahoo_systm_mcp_lambda.settings import RemoteSettings

MCP_PATH = "/mcp"


def create_remote_app(
    settings: RemoteSettings,
    *,
    verify_login: Callable[[str, str], Awaitable[None]] = wahoo_login,
    clients: UserClients | None = None,
    athletes: AthleteStore | None = None,
) -> StarletteWithLifespan:
    """Build the app: OAuth endpoints, the sign-in page, and the MCP endpoint at /mcp.

    With an athlete store, people can also coach others: the coach_ tools and the /share page.
    """
    user_clients = clients or UserClients(athletes=athletes)

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncGenerator[dict[str, ClientSource]]:
        try:
            yield {"clients": user_clients}
        finally:
            await user_clients.close()

    provider = WahooOAuthProvider(settings, verify_login=verify_login)
    server = create_server(lifespan=lifespan, auth=provider)
    if athletes is not None:
        register_coach_tools(server, athletes)
        sealer = Sealer(settings.signing_secret)
        page = SharePage(settings, sealer, athletes, provider.check_password)
        server.custom_route(SHARE_PATH, methods=["GET", "POST"])(page.handle)
    # Stateless with plain JSON responses: any instance can serve any request, and there are no
    # sessions or SSE streams to keep (a Lambda instance only runs while handling a request)
    return server.http_app(path=MCP_PATH, stateless_http=True, json_response=True)
