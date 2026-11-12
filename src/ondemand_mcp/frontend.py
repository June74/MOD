"""MCP stdio frontend. Initialization and tool listing never start the broker."""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path

from mcp import types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server

from . import __version__
from .broker import ensure_broker, rpc
from .config import Catalog, Config, GatewayError


async def serve(config: Config, state: Path, workspace: Path):
    catalog = Catalog(config, state, workspace)
    tools, mapping = catalog.load()
    session = uuid.uuid4().hex
    server = Server("ondemand_mcp")
    connected = False

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        config.unchanged()
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        nonlocal connected
        try:
            config.unchanged()
            if name not in mapping:
                raise GatewayError("Tool is unknown or disabled")
            await ensure_broker(config, state)
            connected = True
            result = await rpc(
                config,
                state,
                "call",
                workspace=str(workspace),
                session=session,
                name=name,
                arguments=arguments,
            )
            return types.CallToolResult.model_validate(result)
        except (GatewayError, OSError, TimeoutError) as exc:
            message = (
                str(exc)
                if isinstance(exc, GatewayError)
                else ("Broker connection failed; the tool outcome may be unknown")
            )
            return types.CallToolResult(
                isError=True, content=[types.TextContent(type="text", text=message)]
            )

    try:
        async with stdio_server() as (read, write):
            await server.run(
                read,
                write,
                InitializationOptions(
                    server_name="ondemand_mcp",
                    server_version=__version__,
                    capabilities=server.get_capabilities(
                        notification_options=NotificationOptions(), experimental_capabilities={}
                    ),
                ),
            )
    finally:
        if connected:
            with contextlib.suppress(Exception):
                import asyncio

                await asyncio.wait_for(
                    rpc(config, state, "release", workspace=str(workspace), session=session), 10
                )
