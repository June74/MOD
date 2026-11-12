"""Operator commands. Stdout is reserved for the MCP protocol in serve mode."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .broker import Broker, rpc
from .config import Catalog, Config, GatewayError, private_write
from .frontend import serve
from .runtime import state_directory
from .upstream import prime


def default_home():
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ondemand_mcp"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "ondemand_mcp"


def parser():
    p = argparse.ArgumentParser(description="Start trusted MCP servers only when a tool is called")
    p.add_argument("--version", action="version", version=__version__)
    commands = p.add_subparsers(dest="command", required=True)
    for name in ("init", "prime", "serve", "broker", "status", "stop"):
        sub = commands.add_parser(name)
        sub.add_argument("--config", type=Path, default=default_home() / "config.json")
        sub.add_argument("--state-dir", type=Path, default=default_home() / "runtime")
        if name in ("init", "prime", "serve"):
            sub.add_argument("--workspace", type=Path, default=Path.cwd())
    return p


async def execute(args):
    if args.command == "init":
        if args.config.exists():
            raise GatewayError("Configuration already exists; edit it explicitly")
        workspace = args.workspace.expanduser().resolve(strict=True)
        private_write(
            args.config,
            {
                "version": 1,
                "allowed_workspaces": [str(workspace)],
                "idle_timeout_seconds": 300,
                "servers": {},
            },
        )
        print(f"Created {args.config}. Add trusted servers, then run prime.")
        return
    state = state_directory(args.state_dir)
    if args.command == "stop":
        try:
            result = await rpc(None, state, "stop")
        except (OSError, GatewayError) as exc:
            if not (state / "broker.json").exists() or isinstance(exc, OSError):
                print("Broker is not running.")
                return
            raise
        print(json.dumps(result, indent=2))
        return
    config = Config.load(args.config)
    if args.command == "broker":
        await Broker(config, state).run()
    elif args.command in ("prime", "serve"):
        workspace = config.workspace(args.workspace)
        if args.command == "prime":
            catalog = Catalog(config, state, workspace)
            await prime(config, workspace, catalog)
            tools, _ = catalog.load()
            print(f"Cached {len(tools)} tools. Discovery connections are closed.")
        else:
            await serve(config, state, workspace)
    else:
        try:
            result = await rpc(config, state, args.command)
        except (OSError, GatewayError) as exc:
            if not (state / "broker.json").exists() or isinstance(exc, OSError):
                print("Broker is not running.")
                return
            raise
        print(json.dumps(result, indent=2))


def main():
    args = parser().parse_args()
    # Libraries can log raw protocol failures/URLs. Only our sanitized errors are emitted.
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(execute(args))
    except KeyboardInterrupt:
        pass
    except (GatewayError, OSError, ValueError):
        # Do not dump tracebacks, server output or malformed configuration values into client logs.
        exc = sys.exception()
        message = (
            str(exc)
            if isinstance(exc, GatewayError)
            else "Command failed; check paths and configuration"
        )
        print(f"ondemand_mcp: {message}", file=sys.stderr)
        raise SystemExit(1) from None
