"""Launch mcp-for-blender 2.1.3 with bounded connection attempts.

Run this file with the Python interpreter in the Blender MCP installation.
No upstream files or Blender settings are modified.
"""

from __future__ import annotations

import math
import os
import socket
from importlib.metadata import version


def install_connect_timeout(server, timeout: float):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Blender connect timeout must be a positive finite number")

    def connect(self):
        if self.sock:
            return True
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=timeout)
            # Preserve upstream timeouts for long-running Blender operations.
            self.sock.settimeout(None)
            return True
        except OSError:
            if self.sock:
                self.sock.close()
            self.sock = None
            return False

    server.BlenderConnection.connect = connect


def main():
    if version("mcp-for-blender") != "2.1.3":
        raise SystemExit("Blender adapter is qualified only for mcp-for-blender 2.1.3")
    from blender_mcp import server

    install_connect_timeout(server, float(os.environ.get("BLENDER_CONNECT_TIMEOUT_SECONDS", "3")))
    server.main()


if __name__ == "__main__":
    main()
