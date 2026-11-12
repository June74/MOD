"""Real SDK server used by subprocess integration tests."""

import asyncio
import json
import os
from pathlib import Path

from mcp import types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server

marker = Path(os.environ["FIXTURE_MARKER"])
with marker.open("a") as out:
    out.write(json.dumps({"event": "start", "pid": os.getpid()}) + "\n")
server = Server("fixture")


@server.list_resources()
async def resources():
    return [types.Resource(uri="memory://fixture/document", name="document", mimeType="text/plain")]


@server.list_resource_templates()
async def templates():
    return [types.ResourceTemplate(uriTemplate="memory://fixture/{name}", name="dynamic")]


async def read_resource(request):
    return types.ServerResult(
        types.ReadResourceResult(
            contents=[
                types.TextResourceContents(
                    uri=request.params.uri, text="Resource text", mimeType="text/plain"
                ),
                types.BlobResourceContents(
                    uri="memory://fixture/blob",
                    blob="aGVsbG8=",
                    mimeType="application/octet-stream",
                ),
            ],
            _meta={"resource": True},
        )
    )


server.request_handlers[types.ReadResourceRequest] = read_resource


@server.list_prompts()
async def prompts():
    return [
        types.Prompt(
            name="greet",
            description="Fixture prompt",
            arguments=[types.PromptArgument(name="name", required=True)],
        )
    ]


@server.get_prompt()
async def prompt(name, arguments):
    return types.GetPromptResult(
        description="Greeting",
        messages=[
            types.PromptMessage(
                role="user",
                content=types.TextContent(type="text", text=f"Hello {arguments['name']}"),
            )
        ],
    )


@server.list_tools()
async def tools():
    return [
        types.Tool(
            name="echo",
            description="Fixture echo",
            inputSchema={
                "type": "object",
                "properties": {
                    "delay": {"type": "number"},
                    "text": {"type": "string"},
                    "crash": {"type": "boolean"},
                },
            },
            annotations=types.ToolAnnotations(readOnlyHint=True),
        )
    ]


@server.call_tool()
async def call(name: str, arguments: dict) -> types.CallToolResult:
    if name != "echo":
        return types.CallToolResult(
            isError=True, content=[types.TextContent(type="text", text="Fixture tool error")]
        )
    with marker.open("a") as out:
        out.write(json.dumps({"event": "call", "pid": os.getpid()}) + "\n")
    if arguments.get("crash"):
        os._exit(7)
    await asyncio.sleep(arguments.get("delay", 0))
    result = {"text": arguments.get("text", "hello"), "pid": os.getpid()}
    if arguments.get("roots"):
        roots = await server.request_context.session.list_roots()
        result["roots"] = [str(root.uri) for root in roots.roots]
    return types.CallToolResult(
        content=[
            types.TextContent(type="text", text=result["text"]),
            types.ImageContent(type="image", data="aGVsbG8=", mimeType="image/png"),
        ],
        structuredContent=result,
        isError=False,
        _meta={"fixture": True},
    )


async def main():
    async with stdio_server() as (read, write):
        await server.run(
            read,
            write,
            InitializationOptions(
                server_name="fixture",
                server_version="1",
                instructions="Use the fixture tools only for testing.",
                capabilities=server.get_capabilities(
                    notification_options=NotificationOptions(), experimental_capabilities={}
                ),
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
