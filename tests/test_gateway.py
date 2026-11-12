import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from ondemand_mcp.broker import Broker, ensure_broker, frame, rpc, send
from ondemand_mcp.config import Catalog, Config, GatewayError, private_write, tool_name
from ondemand_mcp.runtime import FileLock, state_directory, windows_job_restricts_lifetime
from ondemand_mcp.upstream import Upstream


def events(marker, event="start"):
    return (
        [e for line in marker.read_text().splitlines() if (e := json.loads(line))["event"] == event]
        if marker.exists()
        else []
    )


async def wait_until(predicate, timeout=10):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.03)


async def running_broker(config, state):
    broker = Broker(config, state)
    task = asyncio.create_task(broker.run())
    await wait_until(lambda: (state / "broker.json").exists())
    return broker, task


async def call(config, state, workspace, session="a" * 32, **arguments):
    return await rpc(
        config,
        state,
        "call",
        workspace=str(workspace),
        session=session,
        name="fixture__echo",
        arguments=arguments,
    )


async def test_catalog_prime_closes_connections_and_preserves_tools(primed):
    config, state, workspace, marker = primed
    tools, mapping = Catalog(config, state, workspace).load()
    assert tools[0].name == "fixture__echo"
    assert tools[0].annotations.readOnlyHint is True
    assert mapping == {"fixture__echo": ("fixture", "echo")}
    assert len(events(marker)) == 1
    assert not (state / "broker.json").exists()


async def test_frontend_listing_is_cold_then_call_preserves_result(primed):
    config, state, workspace, marker = primed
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
    # Native Windows clients put stdio frontends in jobs that kill descendants.
    # Start the broker separately rather than silently tying its life to one client.
    if os.name == "nt":
        await start_explicit_broker(config, state)
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                assert (await client.list_tools()).tools[0].name == "fixture__echo"
                assert len(events(marker)) == 1
                if os.name != "nt":
                    assert not (state / "broker.json").exists()
                else:
                    assert (await rpc(config, state, "status"))["connections"] == []
                result = await client.call_tool("fixture__echo", {"text": "works"})
                assert not result.isError
                assert result.structuredContent["text"] == "works"
                assert result.content[1].type == "image"
                assert result.meta == {"fixture": True}
                assert len(events(marker)) == 2
        status = await rpc(config, state, "status")
        assert status["connections"] == []
    finally:
        if (state / "broker.json").exists():
            await rpc(config, state, "stop")
            await wait_until(lambda: not (state / "broker.json").exists())


async def test_reuse_isolation_and_idle_eviction(primed):
    config, state, workspace, marker = primed
    broker, task = await running_broker(config, state)
    try:
        one = await call(config, state, workspace)
        two = await call(config, state, workspace)
        other = await call(config, state, workspace, session="b" * 32)
        assert one["structuredContent"]["pid"] == two["structuredContent"]["pid"]
        assert one["structuredContent"]["pid"] != other["structuredContent"]["pid"]
        assert len(events(marker)) == 3
        await wait_until(lambda: all(w.task.done() for w in broker.workers.values()))
        assert (await rpc(config, state, "status"))["connections"] == []
    finally:
        broker.stopping.set()
        await task


async def test_shared_concurrent_calls_one_connection_and_no_idle_kill(primed):
    config, state, workspace, marker = primed
    config.servers["fixture"]["sharing"] = "workspace"
    # Change only the in-memory policy for this actor test; on-disk config remains unchanged.
    broker, task = await running_broker(config, state)
    try:
        results = await asyncio.gather(
            call(config, state, workspace, delay=0.7),
            call(config, state, workspace, session="b" * 32, text="second"),
        )
        assert results[0]["structuredContent"]["pid"] == results[1]["structuredContent"]["pid"]
        assert len(events(marker)) == 2
    finally:
        broker.stopping.set()
        await task


async def test_disconnect_cancels_call_and_no_retry_after_crash(primed):
    config, state, workspace, marker = primed
    broker, task = await running_broker(config, state)
    try:
        pending = asyncio.create_task(call(config, state, workspace, delay=10))
        await wait_until(lambda: len(events(marker, "call")) == 1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        await wait_until(lambda: all(w.task.done() for w in broker.workers.values()))
        with pytest.raises(GatewayError):
            await call(config, state, workspace, crash=True)
        assert len(events(marker, "call")) == 2
    finally:
        broker.stopping.set()
        await task


async def test_startup_failure_and_timeout_do_not_hang(primed):
    config, _, workspace, _ = primed
    config.servers["fixture"]["command"] = "nonexistent_ondemand_executable"
    upstream = Upstream(config, "fixture", workspace)
    with pytest.raises(GatewayError):
        await asyncio.wait_for(upstream.request("list"), 10)
    await upstream.close()


async def test_broker_rejects_unauthenticated_and_unknown_tool(primed):
    config, state, workspace, marker = primed
    broker, task = await running_broker(config, state)
    try:
        descriptor = json.loads((state / "broker.json").read_text())
        reader, writer = await asyncio.open_connection("127.0.0.1", descriptor["port"])
        await send(writer, {"token": "wrong", "fingerprint": config.fingerprint, "method": "stop"})
        assert "authentication" in (await frame(reader))["error"]
        writer.close()
        await writer.wait_closed()
        with pytest.raises(GatewayError, match="unknown"):
            await rpc(
                config,
                state,
                "call",
                workspace=str(workspace),
                session="a" * 32,
                name="fixture__missing",
                arguments={},
            )
        assert len(events(marker)) == 1
    finally:
        broker.stopping.set()
        await task


async def test_autostart_election_and_stale_descriptor(primed):
    config, state, _, _ = primed
    private_write(
        state / "broker.json", {"port": 1, "token": "stale", "fingerprint": config.fingerprint}
    )
    if windows_job_restricts_lifetime():
        with pytest.raises(GatewayError, match="Windows client"):
            await ensure_broker(config, state)
        await start_explicit_broker(config, state)
    try:
        statuses = await asyncio.gather(*(ensure_broker(config, state) for _ in range(4)))
        assert len({s["pid"] for s in statuses}) == 1
        assert all(s["connections"] == [] for s in statuses)
        with pytest.raises(GatewayError):
            await ensure_broker(replace(config, fingerprint="different"), state)
    finally:
        await rpc(config, state, "stop")
        await wait_until(lambda: not (state / "broker.json").exists())


async def start_explicit_broker(config, state):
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
    )
    await wait_until(lambda: (state / "broker.json").exists())
    return child


def test_missing_catalog_changed_config_and_disabled_server(setup):
    config, state, workspace, _ = setup
    with pytest.raises(GatewayError, match="prime"):
        Catalog(config, state, workspace).load()
    config.servers["fixture"]["enabled"] = False
    with pytest.raises(GatewayError, match="disabled"):
        config.enabled("fixture")
    private_write(config.path, {**config.raw, "idle_timeout_seconds": 99})
    with pytest.raises(GatewayError, match="changed"):
        config.unchanged()


def test_workspace_boundary_and_symlinks(setup, tmp_path):
    config, _, workspace, _ = setup
    with pytest.raises(GatewayError):
        config.workspace(workspace.parent)
    link = tmp_path / "escape"
    try:
        link.symlink_to(workspace.parent, target_is_directory=True)
    except OSError:
        pytest.skip("OS does not permit test symlink creation")
    with pytest.raises(GatewayError):
        config.workspace(link)


def test_lock_and_private_state(tmp_path):
    state = state_directory(tmp_path / "private")
    first, second = FileLock(state / "lock"), FileLock(state / "lock")
    assert first.acquire()
    assert not second.acquire()
    first.close()
    assert second.acquire()
    second.close()
    if os.name != "nt":
        state.chmod(0o755)
        with pytest.raises(GatewayError, match="0700"):
            state_directory(state)


@pytest.mark.parametrize("name", ["normal", "a" * 100, "spaces / and unicode \u00e9"])
def test_names_are_stable_and_bounded(name):
    assert tool_name("fixture", name) == tool_name("fixture", name)
    assert len(tool_name("fixture", name)) <= 64


@pytest.mark.parametrize("timeout", [0, -1, True, "1"])
def test_invalid_configuration_timeouts(setup, timeout):
    config, _, _, _ = setup
    private_write(config.path, {**config.raw, "idle_timeout_seconds": timeout})
    with pytest.raises(GatewayError):
        Config.load(config.path)
