"""Trusted, local configuration and workspace-scoped tool catalogs."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.types import Tool


class GatewayError(Exception):
    """An operator-facing error containing no credentials or raw server output."""


def private_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".ondemand-")
    try:
        os.chmod(name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(value, dict):
            raise ValueError
        return value
    except (OSError, ValueError) as exc:
        raise GatewayError(f"Cannot read valid JSON from {path}") from exc


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def expand(value: str, workspace: Path) -> str:
    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key == "WORKSPACE":
            return str(workspace)
        if key not in os.environ:
            raise GatewayError(f"Required environment variable is not set: {key}")
        return os.environ[key]

    return re.sub(r"\$\{([A-Za-z_][A-Za-z_0-9]*)\}", replace, value)


@dataclass(frozen=True)
class Config:
    path: Path
    raw: dict
    fingerprint: str
    roots: tuple[Path, ...]
    servers: dict[str, dict]
    idle: float
    startup_timeout: float
    call_timeout: float

    @classmethod
    def load(cls, path: Path) -> Config:
        path = path.expanduser().resolve()
        raw = read_json(path)
        if raw.get("version") != 1:
            raise GatewayError("Configuration version must be 1")
        root_values = raw.get("allowed_workspaces")
        if not isinstance(root_values, list) or not root_values:
            raise GatewayError("allowed_workspaces must contain at least one trusted directory")
        if not all(isinstance(p, str) and p for p in root_values):
            raise GatewayError("allowed_workspaces must contain directory path strings")
        roots = tuple((path.parent / Path(p).expanduser()).resolve() for p in root_values)
        if any(not root.is_dir() for root in roots):
            raise GatewayError("Every allowed workspace must be an existing directory")
        servers = raw.get("servers")
        if not isinstance(servers, dict):
            raise GatewayError("servers must be an object")
        for name, server in servers.items():
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,30}", name):
                raise GatewayError("Server identifiers must be short ASCII names")
            if not isinstance(server, dict) or not isinstance(server.get("enabled", True), bool):
                raise GatewayError(f"Invalid definition: {name}")
            if server.get("transport", "stdio") not in {"stdio", "http"}:
                raise GatewayError(f"Unsupported transport: {name}")
            if server.get("sharing", "session") not in {"session", "workspace"}:
                raise GatewayError(f"Unsupported sharing policy: {name}")
            if server.get("transport", "stdio") == "stdio":
                if not isinstance(server.get("command"), str) or not server["command"]:
                    raise GatewayError(f"Missing command: {name}")
                if not isinstance(server.get("args", []), list) or not all(
                    isinstance(v, str) for v in server.get("args", [])
                ):
                    raise GatewayError(f"args must be a list of strings: {name}")
            elif not isinstance(server.get("url"), str) or not server["url"].startswith(
                ("https://", "http://")
            ):
                raise GatewayError(f"Missing HTTP(S) URL: {name}")
            for field in ("env", "headers"):
                values = server.get(field, {})
                if not isinstance(values, dict) or not all(
                    isinstance(k, str) and isinstance(v, str) for k, v in values.items()
                ):
                    raise GatewayError(f"{field} must map strings to strings: {name}")
            if not isinstance(server.get("cwd", "${WORKSPACE}"), str):
                raise GatewayError(f"cwd must be a string: {name}")
        times = [
            raw.get(k, d)
            for k, d in (
                ("idle_timeout_seconds", 300),
                ("startup_timeout_seconds", 30),
                ("call_timeout_seconds", 120),
            )
        ]
        if any(
            isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) or v <= 0
            for v in times
        ):
            raise GatewayError("Timeouts must be positive numbers")
        return cls(path, raw, digest(raw), roots, servers, *map(float, times))

    def workspace(self, value: str | Path) -> Path:
        workspace = Path(value).expanduser().resolve()
        if not workspace.is_dir() or not any(workspace.is_relative_to(root) for root in self.roots):
            raise GatewayError("Workspace is outside the configured allowed directories")
        return workspace

    def enabled(self, name: str) -> dict:
        server = self.servers.get(name)
        if server is None or not server.get("enabled", True):
            raise GatewayError("Server is unknown or disabled")
        return server

    def unchanged(self) -> None:
        if digest(read_json(self.path)) != self.fingerprint:
            raise GatewayError("Configuration changed; restart the broker and refresh its catalog")


def tool_name(server: str, name: str) -> str:
    raw = server + "__" + re.sub(r"[^A-Za-z0-9_-]", "_", name)
    if raw != server + "__" + name or len(raw) > 64:
        raw = raw[:51] + "_" + digest([server, name])[:12]
    return raw


class Catalog:
    def __init__(self, config: Config, state: Path, workspace: Path):
        self.config = config
        self.workspace = config.workspace(workspace)
        key = digest([config.fingerprint, str(self.workspace)])
        self.path = state / "catalogs" / (key + ".json")

    def save(self, servers: dict[str, list[dict]], features: dict | None = None) -> None:
        private_write(
            self.path,
            {
                "version": 1,
                "fingerprint": self.config.fingerprint,
                "workspace": str(self.workspace),
                "servers": servers,
                "features": features or {},
            },
        )

    def load(self) -> tuple[list[Tool], dict[str, tuple[str, str]]]:
        if not self.path.exists():
            raise GatewayError(
                "Tool catalog is missing; run 'ondemand-mcp prime' for this workspace"
            )
        data = read_json(self.path)
        if (
            data.get("fingerprint") != self.config.fingerprint
            or data.get("workspace") != str(self.workspace)
            or data.get("version") != 1
        ):
            raise GatewayError("Tool catalog is stale; run 'ondemand-mcp prime'")
        tools, mapping = [], {}
        enabled_names = {n for n, s in self.config.servers.items() if s.get("enabled", True)}
        if set(data.get("servers", {})) != enabled_names:
            raise GatewayError("Tool catalog is incomplete; run 'ondemand-mcp prime'")
        for server, definitions in data["servers"].items():
            self.config.enabled(server)
            for definition in definitions:
                original = Tool.model_validate(definition)
                from .protocol import rewrite_meta

                name = tool_name(server, original.name)
                if name in mapping:
                    raise GatewayError("Duplicate tool names in the catalog")
                mapping[name] = (server, original.name)
                tools.append(
                    original.model_copy(
                        update={"name": name, "meta": rewrite_meta(server, original.meta)}
                    )
                )
        return tools, mapping

    def features(self) -> dict:
        self.load()
        features = read_json(self.path).get("features", {})
        if not isinstance(features, dict) or any(
            name not in self.config.servers or not isinstance(value, dict)
            for name, value in features.items()
        ):
            raise GatewayError("Invalid capability catalog; run 'ondemand-mcp prime'")
        return features
