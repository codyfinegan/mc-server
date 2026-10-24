import socket
from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import CliRunner, Result
from fake_rcon import FakeRconServer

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
    lines = {"enable-rcon": "true", **values}
    (server_dir / "server.properties").write_text(
        "".join(f"{key.replace('_', '-')}={value}\n" for key, value in lines.items())
    )


def point_at(server_dir: Path, server: FakeRconServer, **extra: str) -> None:
    write_properties(
        server_dir,
        **{"rcon.port": str(server.port), "rcon.password": server.password},
        **extra,
    )


def run(config: Path, *args: str) -> Result:
    return CliRunner().invoke(cli, ["--config", str(config), "run", *args])


def test_prints_reply(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server, server_ip="127.0.0.1")

    result = run(config, "time", "query", "gametime")

    assert result.exit_code == 0
    assert result.output == "ran time query gametime\n"
    assert rcon_server.commands == ["time query gametime"]


def test_defaults_to_localhost(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server)

    result = run(config, "list")

    assert result.exit_code == 0
    assert result.output == "ran list\n"


def test_dash_arguments_go_to_the_server(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server)

    result = run(config, "tp", "@p", "~", "-10", "~", "--flag")

    assert result.exit_code == 0
    assert rcon_server.commands == ["tp @p ~ -10 ~ --flag"]


def test_empty_reply_prints_nothing(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server)
    rcon_server.handler = lambda command: ""

    result = run(config, "say", "hi")

    assert result.exit_code == 0
    assert result.output == ""


def test_server_error_text_still_exits_0(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server)
    rcon_server.handler = lambda command: "Unknown or incomplete command"

    result = run(config, "notacommand")

    assert result.exit_code == 0
    assert result.output == "Unknown or incomplete command\n"


def test_needs_a_command(config: Path) -> None:
    result = run(config)

    assert result.exit_code == 2
    assert "Missing argument 'COMMAND...'" in result.output


def test_help_is_mctls(config: Path) -> None:
    result = run(config, "--help")

    assert result.exit_code == 0
    assert "Run a console COMMAND over RCON" in result.output


def test_rcon_disabled(config: Path, server_dir: Path) -> None:
    write_properties(server_dir, enable_rcon="false")

    result = run(config, "list")

    assert result.exit_code == 1
    assert "RCON is off: set enable-rcon=true in server.properties" in result.output


def test_bad_port(config: Path, server_dir: Path) -> None:
    write_properties(server_dir, **{"rcon.port": "abc"})

    result = run(config, "list")

    assert result.exit_code == 1
    assert "rcon.port is 'abc', not a port number" in result.output


def test_missing_server_properties(config: Path, server_dir: Path) -> None:
    result = run(config, "list")

    assert result.exit_code == 1
    assert f"can't read {server_dir / 'server.properties'}" in result.output
    assert "No such file or directory" in result.output


def test_server_not_running(config: Path, server_dir: Path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    write_properties(server_dir, server_ip="127.0.0.1", **{"rcon.port": str(port)})

    result = run(config, "list")

    assert result.exit_code == 1
    assert f"RCON: can't connect to 127.0.0.1:{port}" in result.output


def test_wrong_password(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    write_properties(
        server_dir, **{"rcon.port": str(rcon_server.port), "rcon.password": "nope"}
    )

    result = run(config, "list")

    assert result.exit_code == 1
    assert "RCON: authentication failed" in result.output


def test_connection_lost_during_command(
    config: Path, server_dir: Path, rcon_server: FakeRconServer
) -> None:
    point_at(server_dir, rcon_server)
    rcon_server.respond = lambda sock, request_id: sock.shutdown(socket.SHUT_RDWR)

    result = run(config, "list")

    assert result.exit_code == 1
    assert "RCON: connection closed by the server" in result.output
