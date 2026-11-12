import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.shared.exceptions import McpError
from test_gateway import events, start_explicit_broker, wait_until

from ondemand_mcp.broker import rpc
from ondemand_mcp.config import GatewayError
from ondemand_mcp.protocol import resource_route, resource_uri, rewrite_meta, rewrite_result


async def test_cached_capabilities_are_cold_and_resources_prompts_route(primed):
    config, state, workspace, marker = primed
    # Own the broker separately so Windows MCP job cleanup cannot kill it.
    await start_explicit_broker(config, state)
    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "ondemand_mcp",
            "serve",
            "--config",
            str(config.path),
            "--state-dir",
            str(state),
            "--workspace",
            str(workspace),
        ],
    )
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                initialized = await client.initialize()
                assert "Use the fixture tools only for testing" in initialized.instructions
                resources = await client.list_resources()
                templates = await client.list_resource_templates()
                prompts = await client.list_prompts()
                assert len(events(marker)) == 1
                assert (await rpc(config, state, "status"))["connections"] == []
                assert str(resources.resources[0].uri) == resource_uri(
                    "fixture", "memory://fixture/document"
                )
                assert templates.resourceTemplates[0].uriTemplate == resource_uri(
                    "fixture", "memory://fixture/{name}"
                )
                assert prompts.prompts[0].name == "fixture__greet"
                result = await client.read_resource(resources.resources[0].uri)
                assert result.contents[0].text == "Resource text"
                assert result.contents[1].blob == "aGVsbG8="
                assert str(result.contents[1].uri) == resource_uri(
                    "fixture", "memory://fixture/blob"
                )
                assert result.meta == {"resource": True}
                greeting = await client.get_prompt("fixture__greet", {"name": "Neuro"})
                assert greeting.messages[0].content.text == "Hello Neuro"
                result = await client.call_tool("fixture__echo", {"roots": True})
                assert result.structuredContent["roots"] == [workspace.as_uri()]
                assert len(events(marker)) == 2
                with pytest.raises(McpError):
                    await client.read_resource("ondemand-mcp://disabled/file:///secret")
                with pytest.raises(McpError):
                    await client.get_prompt("disabled__greet", {})
                assert len(events(marker)) == 2
    finally:
        await rpc(config, state, "stop")
        await wait_until(lambda: not (state / "broker.json").exists())


def test_resource_namespaces_preserve_templates_and_server_boundaries():
    original = "file:///tmp/{path}{?query}"
    assert resource_route(resource_uri("first", original)) == ("first", original)
    assert resource_uri("first", original) != resource_uri("second", original)
    ui = "ui://n8n-mcp/health-dashboard"
    assert resource_uri("n8n", ui).startswith("ui://")
    assert resource_route(resource_uri("n8n", ui)) == ("n8n", ui)
    for invalid in ("file:///tmp/secret", "ondemand-mcp://first/", "ondemand-mcp://first/noscheme"):
        with pytest.raises(GatewayError):
            resource_route(invalid)


def test_resource_references_rewrite_without_changing_structured_payloads():
    data = {
        "content": [
            {"type": "resource_link", "uri": "memory://doc", "name": "doc"},
            {"type": "resource", "resource": {"uri": "memory://inline", "text": "hi"}},
        ],
        "structuredContent": {
            "uri": "https://example.com",
            "items": [{"type": "resource_link", "uri": "blender://object/Cube", "name": "Cube"}],
        },
        "_meta": {"ui": {"resourceUri": "ui://app"}, "other": True},
    }
    result = rewrite_result("n8n", data)
    assert result["content"][0]["uri"] == resource_uri("n8n", "memory://doc")
    assert result["content"][1]["resource"]["uri"] == resource_uri("n8n", "memory://inline")
    assert result["structuredContent"]["uri"] == data["structuredContent"]["uri"]
    assert result["structuredContent"]["items"][0]["uri"] == resource_uri(
        "n8n", "blender://object/Cube"
    )
    assert result["_meta"]["ui"]["resourceUri"] == resource_uri("n8n", "ui://app")
    assert rewrite_meta("n8n", {"ui/resourceUri": "ui://app"}) == {
        "ui/resourceUri": resource_uri("n8n", "ui://app")
    }
    assert data["content"][0]["uri"] == "memory://doc"
    assert rewrite_result("n8n", {"structuredContent": {"type": "resource", "value": "data"}}) == {
        "structuredContent": {"type": "resource", "value": "data"}
    }
