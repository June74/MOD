import asyncio
import ctypes
import json
import os
import socket
from dataclasses import replace
from pathlib import Path

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP
from test_gateway import events, wait_until

from ondemand_mcp.config import Config, GatewayError, private_write
from ondemand_mcp.upstream import Upstream


def alive(pid):
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        stat = Path(f"/proc/{pid}/stat")
        return not stat.exists() or stat.read_text().split(") ", 1)[1][0] != "Z"
    except (ProcessLookupError, FileNotFoundError):
        return False


async def test_real_process_exits_on_idle_and_cancellation(setup):
    config, _, workspace, marker = setup
    worker = Upstream(config, "fixture", workspace)
    await worker.request("list")
    pid = events(marker)[-1]["pid"]
    assert alive(pid)
    await wait_until(lambda: worker.task.done())
    await wait_until(lambda: not alive(pid))
    call = asyncio.create_task(worker.request("call", name="echo", arguments={"delay": 20}))
    await wait_until(lambda: len(events(marker, "call")) == 1)
    pid = events(marker)[-1]["pid"]
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await wait_until(lambda: worker.task.done())
    await wait_until(lambda: not alive(pid))


async def test_call_timeout_closes_process_without_retry(setup):
    config, _, workspace, marker = setup
    config = replace(config, call_timeout=0.2)
    worker = Upstream(config, "fixture", workspace)
    with pytest.raises(GatewayError, match="outcome may be unknown"):
        await worker.request("call", name="echo", arguments={"delay": 20})
    await worker.close()
    assert len(events(marker, "call")) == 1
    await wait_until(lambda: not alive(events(marker)[0]["pid"]))


async def test_initialize_timeout_closes_unresponsive_process(setup):
    config, _, workspace, marker = setup
    config.servers["fixture"]["args"] = [
        "-c",
        "import os,time,pathlib; "
        "pathlib.Path(os.environ['FIXTURE_MARKER']).write_text(str(os.getpid())); "
        "time.sleep(30)",
    ]
    config = replace(config, startup_timeout=0.2)
    worker = Upstream(config, "fixture", workspace)
    with pytest.raises(GatewayError):
        await asyncio.wait_for(worker.request("list"), 10)
    await worker.close()
    if marker.exists():
        await wait_until(lambda: not alive(int(marker.read_text())))


async def test_streamable_http_discovery_and_call(tmp_path):
    mcp = FastMCP("HTTP fixture", json_response=True, stateless_http=True)

    @mcp.tool()
    def add(a: int, b: int) -> int:
        return a + b

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), log_level="critical"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    worker = None
    try:
        await wait_until(lambda: server.started)
        path = tmp_path / "http.json"
        private_write(
            path,
            {
                "version": 1,
                "allowed_workspaces": [str(tmp_path)],
                "servers": {"http": {"transport": "http", "url": f"http://127.0.0.1:{port}/mcp"}},
            },
        )
        config = Config.load(path)
        worker = Upstream(config, "http", tmp_path)
        assert (await worker.request("list"))[0]["name"] == "add"
        result = await worker.request("call", name="add", arguments={"a": 2, "b": 3})
        assert not result["isError"]
        assert json.loads(result["content"][0]["text"]) == 5
    finally:
        if worker:
            await worker.close()
        server.should_exit = True
        await task
        sock.close()


async def test_unknown_tool_error_result_is_preserved(setup):
    config, _, workspace, _ = setup
    worker = Upstream(config, "fixture", workspace)
    try:
        result = await worker.request("call", name="absent", arguments={})
        assert result["isError"] is True
        assert result["content"][0]["type"] == "text"
    finally:
        await worker.close()
