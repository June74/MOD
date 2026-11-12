import sys
from pathlib import Path

import pytest

from ondemand_mcp.config import Catalog, Config, private_write
from ondemand_mcp.runtime import state_directory
from ondemand_mcp.upstream import prime


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "config.json"
    marker = tmp_path / "marker.jsonl"
    private_write(
        path,
        {
            "version": 1,
            "allowed_workspaces": [str(tmp_path)],
            "idle_timeout_seconds": 0.4,
            "startup_timeout_seconds": 15,
            "call_timeout_seconds": 20,
            "servers": {
                "fixture": {
                    "command": sys.executable,
                    "args": [str(Path(__file__).with_name("fixture_server.py"))],
                    "env": {"FIXTURE_MARKER": str(marker)},
                }
            },
        },
    )
    config = Config.load(path)
    state = state_directory(tmp_path / "state")
    return config, state, tmp_path, marker


@pytest.fixture
async def primed(setup):
    config, state, workspace, _ = setup
    await prime(config, workspace, Catalog(config, state, workspace))
    return setup
