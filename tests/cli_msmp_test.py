from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from fake_msmp import FakeMsmpServer, RpcError, Session

from mctl.cli import cli


@pytest.fixture
def server_dir(tmp_path: Path) -> Path:
    path = tmp_path / "server"
    path.mkdir()
    return path


@pytest.fixture
def config(write_config: Callable[[str], Path], server_dir: Path) -> Path:
    return write_config(f'[server]\ndir = "{server_dir}"\nstart_command = "./run.sh"\n')


def write_properties(server_dir: Path, **values: str) -> None:
    (server_dir / "server.properties").write_text(
        "".join(f"{key}={value}\n" for key, value in values.items())
    )


def point_at(server_dir: Path, server: FakeMsmpServer, **extra: str) -> None:
    write_properties(
        server_dir,
        **{
            "management-server-enabled": "true",
            "management-server-host": "127.0.0.1",
            "management-server-port": str(server.port),
            "management-server-secret": server.secret,
            "management-server-tls-enabled": "false",
            **extra,
        },
    )


def mctl(config: Path, *args: str) -> Result:
    return CliRunner().invoke(cli, ["--config", str(config), *args])


@pytest.fixture
def connected(
    config: Path, server_dir: Path, msmp_server: FakeMsmpServer
) -> FakeMsmpServer:
    """The fake server, with server.properties pointing at it."""
    point_at(server_dir, msmp_server)
    return msmp_server


# --- server status ---------------------------------------------------------


def test_status_running(config: Path, connected: FakeMsmpServer) -> None:
    connected.players = [{"name": "bob", "id": "1"}, {"name": "Alice", "id": "2"}]

    result = mctl(config, "server", "status")

    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "Status: running",
        "Version: 26.3 (protocol 777)",
        "Players: 2 online: Alice, bob",
    ]


def test_status_nobody_online(config: Path, connected: FakeMsmpServer) -> None:
    result = mctl(config, "server", "status")

    assert result.exit_code == 0
    assert "Players: none online" in result.output


def test_status_starting(config: Path, connected: FakeMsmpServer) -> None:
    connected.started = False

    result = mctl(config, "server", "status")

    assert result.exit_code == 0
    assert result.output.splitlines()[0] == "Status: starting"


def test_status_while_loading_mods(config: Path, connected: FakeMsmpServer) -> None:
    def early(session: Session, params: Any) -> Any:
        raise RpcError(-32600, "Invalid Request", "pre server initialization")

    connected.handlers["minecraft:server/status"] = early

    result = mctl(config, "server", "status")

    assert result.exit_code == 0
    assert result.output == "Status: starting (loading mods)\n"


def test_status_other_rpc_error(config: Path, connected: FakeMsmpServer) -> None:
    def broken(session: Session, params: Any) -> Any:
        raise RpcError(-32603, "Internal error")

    connected.handlers["minecraft:server/status"] = broken

    result = mctl(config, "server", "status")

    assert result.exit_code == 1
    assert "management API: minecraft:server/status failed (-32603" in result.output


def test_status_connection_lost(config: Path, connected: FakeMsmpServer) -> None:
    connected.handlers["minecraft:server/status"] = lambda session, params: (
        session.drop()
    )

    result = mctl(config, "server", "status")

    assert result.exit_code == 1
    assert "management API: connection closed by the server" in result.output


def test_status_tolerates_missing_fields(
    config: Path, connected: FakeMsmpServer
) -> None:
    connected.handlers["minecraft:server/status"] = lambda session, params: {}

    result = mctl(config, "server", "status")

    assert result.exit_code == 0
    assert result.output.splitlines() == [
        "Status: starting",
        "Version: ? (protocol ?)",
        "Players: none online",
    ]


# --- say -------------------------------------------------------------------


def test_say_broadcasts(config: Path, connected: FakeMsmpServer) -> None:
    result = mctl(config, "say", "restarting", "in", "5", "minutes")

    assert result.exit_code == 0
    assert result.output == ""
    assert connected.requests[-1]["params"] == {
        "message": {"message": {"literal": "restarting in 5 minutes"}, "overlay": False}
    }


def test_say_not_sent(config: Path, connected: FakeMsmpServer) -> None:
    connected.handlers["minecraft:server/system_message"] = lambda s, p: False

    result = mctl(config, "say", "hi")

    assert result.exit_code == 1
    assert "the server didn't send the message" in result.output


def test_say_rpc_error(config: Path, connected: FakeMsmpServer) -> None:
    def invalid(session: Session, params: Any) -> Any:
        raise RpcError(-32602, "Invalid params", "overlay is required")

    connected.handlers["minecraft:server/system_message"] = invalid

    result = mctl(config, "say", "hi")

    assert result.exit_code == 1
    assert "overlay is required" in result.output


def test_say_needs_a_message(config: Path) -> None:
    result = mctl(config, "say")

    assert result.exit_code == 2
    assert "Missing argument 'MESSAGE...'" in result.output


# --- players list ------------------------------------------------------------


def test_players_list(config: Path, connected: FakeMsmpServer) -> None:
    connected.players = [
        {"name": "zed", "id": "1"},
        {"name": "Alice", "id": "2"},
        {"name": "bob", "id": "3"},
    ]

    result = mctl(config, "players", "list")

    assert result.exit_code == 0
    assert result.output == "Alice\nbob\nzed\n"


def test_players_list_empty(config: Path, connected: FakeMsmpServer) -> None:
    result = mctl(config, "players", "list")

    assert result.exit_code == 0
    assert result.output == "No players online.\n"


# --- connecting (AppState.msmp) ---------------------------------------------


def test_checks_methods_on_connect(config: Path, connected: FakeMsmpServer) -> None:
    mctl(config, "players", "list")

    assert connected.methods_called() == ["rpc.discover", "minecraft:players"]


def test_missing_methods(config: Path, connected: FakeMsmpServer) -> None:
    connected.offered -= {
        "minecraft:server/stop",
        "minecraft:notification/server/started",
    }

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert (
        "the management API is missing minecraft:notification/server/started, "
        "minecraft:server/stop; mctl needs Minecraft 26.3 or newer"
    ) in result.output
    assert connected.methods_called() == ["rpc.discover"]


def test_discover_fails(config: Path, connected: FakeMsmpServer) -> None:
    def early(session: Session, params: Any) -> Any:
        raise RpcError(-32600, "Invalid Request")

    connected.handlers["rpc.discover"] = early

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert "management API: rpc.discover failed (-32600" in result.output


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        pytest.param(
            {"management-server-enabled": "false"},
            "the management API is off: set management-server-enabled=true",
            id="disabled",
        ),
        pytest.param(
            {"management-server-tls-enabled": "true"},
            "set management-server-tls-enabled=false",
            id="tls-on",
        ),
        pytest.param(
            {"management-server-port": "0"},
            "management-server-port is '0': set a fixed port",
            id="random-port",
        ),
        pytest.param(
            {"management-server-port": "abc"},
            "management-server-port is 'abc': set a fixed port",
            id="bad-port",
        ),
    ],
)
def test_bad_server_properties(
    config: Path,
    server_dir: Path,
    msmp_server: FakeMsmpServer,
    changes: dict[str, str],
    message: str,
) -> None:
    point_at(server_dir, msmp_server, **changes)

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert message in result.output
    assert msmp_server.requests == []


def test_tls_defaults_to_on(config: Path, server_dir: Path) -> None:
    write_properties(
        server_dir,
        **{"management-server-enabled": "true", "management-server-port": "25585"},
    )

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert "set management-server-tls-enabled=false" in result.output


def test_port_defaults_to_random(config: Path, server_dir: Path) -> None:
    write_properties(
        server_dir,
        **{
            "management-server-enabled": "true",
            "management-server-tls-enabled": "false",
        },
    )

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert "management-server-port is '0'" in result.output


def test_host_defaults_to_localhost(
    config: Path, server_dir: Path, msmp_server: FakeMsmpServer
) -> None:
    point_at(server_dir, msmp_server, **{"management-server-host": ""})

    result = mctl(config, "players", "list")

    assert result.exit_code == 0
    assert result.output == "No players online.\n"


def test_wrong_secret(
    config: Path, server_dir: Path, msmp_server: FakeMsmpServer
) -> None:
    point_at(server_dir, msmp_server, **{"management-server-secret": "x" * 40})

    result = mctl(config, "players", "list")

    assert result.exit_code == 1
    assert "management API: authentication failed" in result.output


def test_server_not_running(
    config: Path, server_dir: Path, msmp_server: FakeMsmpServer
) -> None:
    point_at(server_dir, msmp_server)
    msmp_server.stop()

    result = mctl(config, "server", "status")

    assert result.exit_code == 1
    assert "management API: can't connect to 127.0.0.1:" in result.output
