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
from .config import Catalog, Config, GatewayError, tool_name
from .protocol import resource_uri


async def serve(config: Config, state: Path, workspace: Path):
    catalog = Catalog(config, state, workspace)
    tools, mapping = catalog.load()
    features = catalog.features()
    session = uuid.uuid4().hex
    server = Server("ondemand_mcp")
    connected = False

    async def invoke(method, **params):
        nonlocal connected
        config.unchanged()
        await ensure_broker(config, state)
        connected = True
        return await rpc(config, state, method, workspace=str(workspace), session=session, **params)

    @server.list_resources()
    async def list_resources() -> list[types.Resource]:
        config.unchanged()
        return [
            types.Resource.model_validate({**r, "uri": resource_uri(name, r["uri"])})
            for name, f in features.items()
            for r in f.get("resources", [])
        ]

    @server.list_resource_templates()
    async def list_templates() -> list[types.ResourceTemplate]:
        config.unchanged()
        return [
            types.ResourceTemplate.model_validate(
                {**r, "uriTemplate": resource_uri(name, r["uriTemplate"])}
            )
            for name, f in features.items()
            for r in f.get("templates", [])
        ]

    async def read_resource(request):
        result = await invoke("read", uri=str(request.params.uri))
        return types.ServerResult(types.ReadResourceResult.model_validate(result))

    # The SDK read_resource decorator reconstructs contents and discards result
    # metadata/multiple original URIs. Use its typed low-level handler instead.
    server.request_handlers[types.ReadResourceRequest] = read_resource

    @server.list_prompts()
    async def list_prompts() -> list[types.Prompt]:
        config.unchanged()
        return [
            types.Prompt.model_validate({**p, "name": tool_name(name, p["name"])})
            for name, f in features.items()
            for p in f.get("prompts", [])
        ]

    @server.get_prompt()
    async def get_prompt(name: str, arguments: dict[str, str] | None) -> types.GetPromptResult:
        known = {tool_name(n, p["name"]) for n, f in features.items() for p in f.get("prompts", [])}
        if name not in known:
            raise GatewayError("Prompt is unknown or disabled")
        result = await invoke("prompt", name=name, arguments=arguments or {})
        return types.GetPromptResult.model_validate(result)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        config.unchanged()
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> types.CallToolResult:
        try:
            config.unchanged()
            if name not in mapping:
                raise GatewayError("Tool is unknown or disabled")
            result = await invoke("call", name=name, arguments=arguments)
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
                    instructions="\n\n".join(
                        f"Instructions for {name} (tools use the {name}__ prefix):\n"
                        f"{f['instructions']}"
                        for name, f in features.items()
                        if f.get("instructions")
                    )
                    or None,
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
