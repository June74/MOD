"""Namespacing for resources, prompts and resource references in tool results."""

from __future__ import annotations

import copy

from .config import GatewayError

PREFIX = "ondemand-mcp://"
UI_PREFIX = "ui://ondemand-mcp/"


def resource_uri(server: str, uri: str) -> str:
    # Preserve URI-template expressions verbatim so clients can still expand them.
    if uri.startswith("ui://"):
        return f"{UI_PREFIX}{server}/{uri[5:]}"
    return f"{PREFIX}{server}/{uri}"


def resource_route(uri: str) -> tuple[str, str]:
    if len(uri) > 8192:
        raise GatewayError("Resource URI does not belong to this gateway")
    if uri.startswith(UI_PREFIX):
        server, separator, original = uri[len(UI_PREFIX) :].partition("/")
        if not separator or not original:
            raise GatewayError("Invalid gateway resource URI")
        return server, "ui://" + original
    if not uri.startswith(PREFIX):
        raise GatewayError("Resource URI does not belong to this gateway")
    server, separator, original = uri[len(PREFIX) :].partition("/")
    if not separator or not original or ":" not in original:
        raise GatewayError("Invalid gateway resource URI")
    return server, original


def rewrite_meta(server: str, metadata: dict | None):
    metadata = copy.deepcopy(metadata)
    if metadata:
        for key in ("ui/resourceUri", "openai/outputTemplate"):
            if isinstance(metadata.get(key), str):
                metadata[key] = resource_uri(server, metadata[key])
        ui = metadata.get("ui")
        if isinstance(ui, dict) and isinstance(ui.get("resourceUri"), str):
            ui["resourceUri"] = resource_uri(server, ui["resourceUri"])
    return metadata


def rewrite_result(server: str, data: dict) -> dict:
    data = copy.deepcopy(data)

    def content(item):
        if item.get("type") == "resource_link" and isinstance(item.get("uri"), str):
            item["uri"] = resource_uri(server, item["uri"])
        elif (
            item.get("type") == "resource"
            and isinstance(item.get("resource"), dict)
            and isinstance(item["resource"].get("uri"), str)
        ):
            item["resource"]["uri"] = resource_uri(server, item["resource"]["uri"])

    for item in data.get("content", []):
        content(item)
    for message in data.get("messages", []):
        content(message["content"])
    for item in data.get("contents", []):
        item["uri"] = resource_uri(server, item["uri"])

    def structured(value):
        if isinstance(value, dict):
            content(value)
            for child in value.values():
                structured(child)
        elif isinstance(value, list):
            for child in value:
                structured(child)

    # Blender returns typed resource links inside structuredContent.items.
    # Rewrite those while preserving unrelated ordinary URI fields.
    structured(data.get("structuredContent"))
    if "_meta" in data:
        data["_meta"] = rewrite_meta(server, data["_meta"])
    return data
