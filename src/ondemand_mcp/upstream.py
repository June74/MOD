"""Upstream connections owned and closed by one task, including on cancellation."""

from __future__ import annotations

import asyncio
import os
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from .config import Config, GatewayError, expand


class Upstream:
    def __init__(self, config: Config, name: str, workspace: Path):
        self.config, self.name, self.workspace = config, name, workspace
        self.queue: asyncio.Queue = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self.busy = False

    async def request(self, method: str, **params):
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run())
        future = asyncio.get_running_loop().create_future()
        await self.queue.put((method, params, future))
        return await future

    async def run(self):
        active = None
        try:
            async with AsyncExitStack() as stack:
                server = self.config.enabled(self.name)
                async with asyncio.timeout(self.config.startup_timeout):
                    if server.get("transport", "stdio") == "stdio":
                        # Opening the OS null device performs no disk or network work.
                        stderr = stack.enter_context(open(os.devnull, "w"))  # noqa: ASYNC230
                        params = StdioServerParameters(
                            command=expand(server["command"], self.workspace),
                            args=[expand(a, self.workspace) for a in server.get("args", [])],
                            env={
                                **os.environ,
                                **{
                                    k: expand(v, self.workspace)
                                    for k, v in server.get("env", {}).items()
                                },
                            },
                            cwd=expand(server.get("cwd", "${WORKSPACE}"), self.workspace),
                        )
                        read, write = await stack.enter_async_context(
                            stdio_client(params, errlog=stderr)
                        )
                    else:
                        http_client = await stack.enter_async_context(
                            httpx.AsyncClient(
                                timeout=httpx.Timeout(30, read=self.config.call_timeout),
                                headers={
                                    k: expand(v, self.workspace)
                                    for k, v in server.get("headers", {}).items()
                                },
                            )
                        )
                        read, write, _ = await stack.enter_async_context(
                            streamable_http_client(
                                expand(server["url"], self.workspace),
                                http_client=http_client,
                            )
                        )

                    async def roots(_):
                        return types.ListRootsResult(
                            roots=[
                                types.Root(uri=self.workspace.as_uri(), name=self.workspace.name)
                            ]
                        )

                    session = await stack.enter_async_context(
                        ClientSession(read, write, list_roots_callback=roots)
                    )
                    self.initialized = await session.initialize()
                while True:
                    try:
                        method, params, active = await asyncio.wait_for(
                            self.queue.get(), self.config.idle
                        )
                    except TimeoutError:
                        return
                    if active.cancelled():
                        continue
                    self.busy = True
                    operation = asyncio.create_task(self.perform(session, method, params))
                    cancelled = asyncio.Event()
                    active.add_done_callback(
                        lambda f, e=cancelled: e.set() if f.cancelled() else None
                    )
                    watch = asyncio.create_task(cancelled.wait())
                    try:
                        done, _ = await asyncio.wait(
                            [operation, watch],
                            return_when=asyncio.FIRST_COMPLETED,
                            timeout=self.config.call_timeout,
                        )
                        if operation in done:
                            result = operation.result()
                            if not active.done():
                                active.set_result(result)
                        else:
                            if not active.done():
                                active.set_exception(
                                    GatewayError(
                                        "Upstream call timed out; its outcome may be unknown"
                                    )
                                )
                            return
                    finally:
                        operation.cancel()
                        watch.cancel()
                        await asyncio.gather(operation, watch, return_exceptions=True)
                        self.busy = False
                    active = None
        except asyncio.CancelledError:
            raise
        except Exception:
            if active is not None and not active.done():
                active.set_exception(GatewayError(f"Upstream connection failed: {self.name}"))
        finally:
            while not self.queue.empty():
                _, _, pending = self.queue.get_nowait()
                if not pending.done():
                    pending.set_exception(GatewayError(f"Upstream connection closed: {self.name}"))

    async def perform(self, session, method, params):
        if method == "describe":

            async def collect(fn, field):
                items, cursor = [], None
                while True:
                    page = await fn(cursor=cursor)
                    items.extend(
                        v.model_dump(mode="json", by_alias=True) for v in getattr(page, field)
                    )
                    cursor = page.nextCursor
                    if cursor is None:
                        return items

            capabilities = self.initialized.capabilities
            result = {
                "tools": await self.perform(session, "list", {}) if capabilities.tools else [],
                "instructions": self.initialized.instructions,
                "resources_supported": capabilities.resources is not None,
                "prompts_supported": capabilities.prompts is not None,
                "resources": [],
                "templates": [],
                "prompts": [],
            }
            if capabilities.resources is not None:
                result["resources"] = await collect(session.list_resources, "resources")
                result["templates"] = await collect(
                    session.list_resource_templates, "resourceTemplates"
                )
            if capabilities.prompts is not None:
                result["prompts"] = await collect(session.list_prompts, "prompts")
            return result
        if method == "list":
            definitions, cursor = [], None
            while True:
                page = await session.list_tools(cursor=cursor)
                definitions.extend(t.model_dump(mode="json", by_alias=True) for t in page.tools)
                cursor = page.nextCursor
                if cursor is None:
                    return definitions
        if method == "read":
            result = await session.read_resource(params["uri"])
        elif method == "prompt":
            result = await session.get_prompt(params["name"], params.get("arguments", {}))
        else:
            result = await session.call_tool(params["name"], params.get("arguments", {}))
        return result.model_dump(mode="json", by_alias=True)

    async def close(self):
        if self.task and not self.task.done():
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


async def prime(config: Config, workspace: Path, catalog):
    definitions, features = {}, {}
    for name, server in config.servers.items():
        if not server.get("enabled", True):
            continue
        upstream = Upstream(config, name, workspace)
        try:
            description = await upstream.request("describe")
            definitions[name] = description.pop("tools")
            features[name] = description
        finally:
            await upstream.close()
    config.unchanged()
    catalog.save(definitions, features)
