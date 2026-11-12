from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ondemand_mcp.adapters.blender import install_connect_timeout


def test_only_connection_timeout_changes_and_existing_socket_is_reused(monkeypatch):
    class Connection:
        sock = None
        host, port = "localhost", 9876

    socket = Mock()
    create = Mock(return_value=socket)
    monkeypatch.setattr("ondemand_mcp.adapters.blender.socket.create_connection", create)
    install_connect_timeout(SimpleNamespace(BlenderConnection=Connection), 3)
    connection = Connection()
    assert connection.connect()
    create.assert_called_once_with(("localhost", 9876), timeout=3)
    socket.settimeout.assert_called_once_with(None)
    assert connection.connect()
    assert create.call_count == 1


def test_unavailable_addon_is_bounded_and_not_treated_as_connected(monkeypatch):
    class Connection:
        sock = None
        host, port = "localhost", 9876

    monkeypatch.setattr(
        "ondemand_mcp.adapters.blender.socket.create_connection", Mock(side_effect=TimeoutError)
    )
    install_connect_timeout(SimpleNamespace(BlenderConnection=Connection), 3)
    connection = Connection()
    assert not connection.connect()
    assert connection.sock is None
    with pytest.raises(ValueError):
        install_connect_timeout(SimpleNamespace(BlenderConnection=Connection), float("nan"))
