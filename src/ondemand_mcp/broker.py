"""One authenticated loopback broker; never retries a dispatched tool call."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

from .config import Catalog, Config, GatewayError, private_write, read_json
from .protocol import resource_route, rewrite_result
from .runtime import FileLock, state_directory, windows_job_restricts_lifetime
from .upstream import Upstream

MAX_FRAME = 16 * 1024 * 1024


async def frame(reader):
    line = await reader.readline()
    if not line or len(line) > MAX_FRAME or not line.endswith(b"\n"):
        raise GatewayError("Invalid local RPC frame")
    value = json.loads(line)
    if not isinstance(value, dict):
        raise GatewayError("Invalid local RPC object")
    return value


async def send(writer, data):
    payload = json.dumps(data, separators=(",", ":")).encode() + b"\n"
    if len(payload) > MAX_FRAME:
        raise GatewayError("Local RPC response exceeds 16 MiB")
    writer.write(payload)
    await writer.drain()


class Broker:
    def __init__(self, config: Config, state: Path):
        self.config, self.state = config, state_directory(state)
        self.token = secrets.token_urlsafe(48)
        self.workers: dict[tuple, Upstream] = {}
        self.stopping = asyncio.Event()
        self.handlers: set[asyncio.Task] = set()

    async def dispatch(self, request):
        if not hmac.compare_digest(str(request.get("token", "")), self.token):
            raise GatewayError("Local RPC authentication failed")
        if request.get("fingerprint") != self.config.fingerprint:
            raise GatewayError(
                "Broker configuration differs; stop it before changing configuration"
            )
        method = request.get("method")
        if method == "status":
            return {
                "pid": os.getpid(),
                "connections": [
                    {"server": key[0], "workspace": key[1], "busy": worker.busy}
                    for key, worker in self.workers.items()
                    if worker.task and not worker.task.done()
                ],
            }
        if method == "stop":
            self.stopping.set()
            return {"stopping": True}
        self.config.unchanged()
        workspace = self.config.workspace(request["workspace"])
        if method == "release":
            session = request["session"]
            keys = [key for key in self.workers if key[2] == session]
            for key in keys:
                await self.workers.pop(key).close()
            return {}
        if method not in {"call", "read", "prompt"}:
            raise GatewayError("Unknown local RPC method")
        catalog = Catalog(self.config, self.state, workspace)
        if method == "call":
            _, mapping = catalog.load()
            route = mapping.get(request.get("name"))
            if route is None:
                raise GatewayError("Tool is unknown or disabled")
            name, tool = route
            params = {"name": tool, "arguments": request.get("arguments", {})}
        elif method == "read":
            name, uri = resource_route(request.get("uri", ""))
            if not catalog.features().get(name, {}).get("resources_supported"):
                raise GatewayError("Resource server is unknown, disabled or not cataloged")
            params = {"uri": uri}
        else:
            from .config import tool_name

            routes = {
                tool_name(n, p["name"]): (n, p["name"])
                for n, feature in catalog.features().items()
                for p in feature.get("prompts", [])
            }
            route = routes.get(request.get("name"))
            if route is None:
                raise GatewayError("Prompt is unknown or disabled")
            name, prompt = route
            params = {"name": prompt, "arguments": request.get("arguments", {})}
        definition = self.config.enabled(name)
        session = request.get("session")
        if not isinstance(session, str) or not 16 <= len(session) <= 128:
            raise GatewayError("Invalid client session")
        arguments = request.get("arguments", {})
        if not isinstance(arguments, dict):
            raise GatewayError("Tool arguments must be an object")
        key = (
            name,
            str(workspace),
            "shared" if definition.get("sharing", "session") == "workspace" else session,
        )
        # Prune completed actors so departed clients do not accumulate metadata forever.
        self.workers = {
            k: w for k, w in self.workers.items() if w.task is None or not w.task.done()
        }
        worker = self.workers.setdefault(key, Upstream(self.config, name, workspace))
        result = await worker.request(method, **params)
        return rewrite_result(name, result)

    async def handle(self, reader, writer):
        current = asyncio.current_task()
        self.handlers.add(current)
        operation = disconnected = None
        try:
            async with asyncio.timeout(10):
                request = await frame(reader)
            operation = asyncio.create_task(self.dispatch(request))
            disconnected = asyncio.create_task(reader.read(1))
            done, _ = await asyncio.wait(
                [operation, disconnected], return_when=asyncio.FIRST_COMPLETED
            )
            if operation in done:
                await send(writer, {"result": operation.result()})
        except GatewayError as exc:
            with contextlib.suppress(Exception):
                await send(writer, {"error": str(exc)})
        except Exception:
            with contextlib.suppress(Exception):
                await send(writer, {"error": "Local RPC request failed"})
        finally:
            for task in (operation, disconnected):
                if task:
                    task.cancel()
            await asyncio.gather(
                *(t for t in (operation, disconnected) if t), return_exceptions=True
            )
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
            self.handlers.discard(current)

    async def run(self):
        with FileLock(self.state / "broker.lock"):
            listener = await asyncio.start_server(self.handle, "127.0.0.1", 0, limit=MAX_FRAME + 1)
            descriptor = {
                "port": listener.sockets[0].getsockname()[1],
                "token": self.token,
                "pid": os.getpid(),
                "fingerprint": self.config.fingerprint,
                "config": str(self.config.path),
            }
            private_write(self.state / "broker.json", descriptor)
            try:
                async with listener:
                    await self.stopping.wait()
            finally:
                listener.close()
                await listener.wait_closed()
                for task in list(self.handlers):
                    task.cancel()
                await asyncio.gather(*list(self.handlers), return_exceptions=True)
                await asyncio.gather(*(w.close() for w in self.workers.values()))
                (self.state / "broker.json").unlink(missing_ok=True)


async def rpc(config: Config | None, state: Path, method: str, **params):
    descriptor = read_json(state / "broker.json")
    if config is None and method not in {"status", "stop"}:
        raise GatewayError("Configuration is required for tool calls")
    fingerprint = config.fingerprint if config else descriptor["fingerprint"]
    if descriptor.get("fingerprint") != fingerprint:
        raise GatewayError("Broker configuration differs; stop it using its original configuration")
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection("127.0.0.1", descriptor["port"], limit=MAX_FRAME + 1), 5
    )
    try:
        await send(
            writer,
            {
                **params,
                "method": method,
                "token": descriptor["token"],
                "fingerprint": fingerprint,
            },
        )
        reply = await frame(reader)
        if "error" in reply:
            raise GatewayError(reply["error"])
        return reply["result"]
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


async def ensure_broker(config: Config, state: Path):
    state = state_directory(state)
    try:
        return await rpc(config, state, "status")
    except (OSError, GatewayError, TimeoutError):
        pass
    lock = FileLock(state / "startup.lock")
    for _ in range(600):
        if lock.acquire():
            break
        await asyncio.sleep(0.05)
    else:
        raise GatewayError("Broker startup election timed out")
    try:
        try:
            return await rpc(config, state, "status")
        except (OSError, GatewayError, TimeoutError):
            pass
        # A live lock with an unreachable/incompatible descriptor is never overwritten.
        probe = FileLock(state / "broker.lock")
        if not probe.acquire():
            raise GatewayError(
                "An existing broker is unavailable or uses a different configuration"
            )
        probe.close()
        if windows_job_restricts_lifetime():
            raise GatewayError(
                "Windows client owns this process job. Start 'ondemand-mcp broker' "
                "from a separate terminal first, or use the WSL frontend."
            )
        options = (
            {"start_new_session": True}
            if os.name != "nt"
            else {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            }
        )
        # A detached process must survive the short-lived frontend event loop.
        child = subprocess.Popen(  # noqa: ASYNC220
            [
                sys.executable,
                "-m",
                "ondemand_mcp",
                "broker",
                "--config",
                str(config.path),
                "--state-dir",
                str(state),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **options,
        )
        for _ in range(200):
            try:
                result = await rpc(config, state, "status")
                # Reap the launcher if it already exited; the broker normally stays running.
                child.poll()
                return result
            except (OSError, GatewayError, TimeoutError):
                if child.poll() is not None:
                    raise GatewayError("Broker failed to start") from None
                await asyncio.sleep(0.05)
        raise GatewayError("Broker startup timed out")
    finally:
        lock.close()
