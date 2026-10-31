"""``mctl server start | stop | restart | attach`` against fakes.

screen is a fake, the management API is the fake MSMP server over a real
WebSocket, and the countdown clock is fake, so nothing really waits.
"""

import os
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from fake_msmp import FakeMsmpServer, RpcError, Session

import mctl.cli.server as server_cli
from mctl.cli import cli
from mctl.lifecycle import Clock
from mctl.lock import server_lock
from mctl.screen import ScreenError

SAY = "minecraft:server/system_message"


class FakeScreen:
    """Stands in for ``Screen``: alive or not, on command."""

    def __init__(self) -> None:
        self.alive = False
        self.started: list[tuple[str, Path, Path | None]] = []
        self.quit_calls = 0
        self.start_error: ScreenError | None = None
        self.dies_on_start = False

    def running(self) -> bool:
        return self.alive

    def start(self, command: str, cwd: Path, log: Path | None = None) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started.append((command, cwd, log))
        self.alive = not self.dies_on_start

    def quit(self) -> None:
        self.quit_calls += 1
        self.alive = False

    def attach_args(self) -> list[str]:
        if not self.alive:
            raise ScreenError("no screen session named 'mcs' is running")
        return ["screen", "-r", "1234.mcs"]


class FakeClock:
    def __init__(self) -> None:
        self.time = 0.0
        self.tick = 0.0
        """Seconds that pass each time the clock is read, for waits that block
        in real time (``wait_for``) instead of sleeping."""
        self.slept: list[float] = []
        self.on_sleep: Callable[[], None] = lambda: None

    def now(self) -> float:
        self.time += self.tick
        return self.time

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.time += seconds
        self.on_sleep()

    def clock(self) -> Clock:
        return Clock(now=self.now, sleep=self.sleep)


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch) -> FakeScreen:
    fake = FakeScreen()
    names: list[str] = []

    def make(name: str) -> FakeScreen:
        names.append(name)
        return fake

    monkeypatch.setattr(server_cli, "Screen", make)
    fake.names = names  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(server_cli, "CLOCK", fake.clock())
    return fake


@pytest.fixture
def server_dir(tmp_path: Path) -> Path:
    path = tmp_path / "server"
    path.mkdir()
    return path


@pytest.fixture
def config(write_config: Callable[[str], Path], server_dir: Path) -> Path:
    return write_config(
        f'[server]\ndir = "{server_dir}"\nstart_command = "./run.sh"\n'
        'screen_session = "mcs"\n'
    )


@pytest.fixture
def api(
    msmp_server: FakeMsmpServer, server_dir: Path, screen: FakeScreen
) -> FakeMsmpServer:
    """The fake management API, wired to server.properties and the fake screen."""
    props = {
        "management-server-enabled": "true",
        "management-server-host": "127.0.0.1",
        "management-server-port": str(msmp_server.port),
        "management-server-secret": msmp_server.secret,
        "management-server-tls-enabled": "false",
    }
    write_properties(server_dir, props)

    def stop(session: Session, params: Any) -> Any:
        screen.alive = False
        return True

    msmp_server.handlers["minecraft:server/stop"] = stop
    return msmp_server


def write_properties(server_dir: Path, props: dict[str, str]) -> None:
    (server_dir / "server.properties").write_text(
        "".join(f"{key}={value}\n" for key, value in props.items())
    )


def mctl(config: Path, *args: str) -> Result:
    return CliRunner().invoke(cli, ["--config", str(config), "server", *args])


def said(api: FakeMsmpServer) -> list[str]:
    return [
        request["params"]["message"]["message"]["literal"]
        for request in api.requests
        if request["method"] == SAY
    ]


# --- start ---------------------------------------------------------------------


def test_start(
    config: Path, server_dir: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    result = mctl(config, "start")

    assert result.exit_code == 0, result.output
    assert result.output == "Server started.\n"
    assert screen.started == [
        ("./run.sh", server_dir, server_dir / "logs" / "screen.log")
    ]
    assert screen.names == ["mcs"]  # type: ignore[attr-defined]


def test_start_when_running(
    config: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    screen.alive = True

    result = mctl(config, "start")

    assert result.exit_code == 1
    assert "the server is already running" in result.output


def test_start_refuses_tls_that_stops_boot(
    config: Path, server_dir: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    props = (server_dir / "server.properties").read_text()
    (server_dir / "server.properties").write_text(
        props.replace("tls-enabled=false", "tls-enabled=true")
    )

    result = mctl(config, "start")

    assert result.exit_code == 1
    assert (
        "management-server-tls-enabled is 'true' with no keystore,"
        " so the server won't start"
    ) in result.output
    assert screen.started == []


def test_start_needs_the_management_api(
    config: Path, server_dir: Path, screen: FakeScreen
) -> None:
    write_properties(server_dir, {"management-server-tls-enabled": "false"})

    result = mctl(config, "start")

    assert result.exit_code == 1
    assert "the management API is off" in result.output
    assert screen.started == []


def test_start_screen_missing(
    config: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    screen.start_error = ScreenError("screen isn't installed (apt install screen)")

    result = mctl(config, "start")

    assert result.exit_code == 1
    assert "screen isn't installed" in result.output


def test_start_server_dies(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.dies_on_start = True

    result = mctl(config, "start")

    assert result.exit_code == 1
    assert "the server exited during startup" in result.output


def test_start_timeout_option(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    api.started = False
    clock.tick = 1.0

    result = mctl(config, "start", "--timeout", "1")

    assert result.exit_code == 1
    assert "the server wasn't ready after 1s" in result.output


def test_start_timeout_must_be_positive(config: Path) -> None:
    result = mctl(config, "start", "--timeout", "0")

    assert result.exit_code == 2


def test_start_takes_the_lock(
    config: Path, server_dir: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    with server_lock(server_dir / ".mctl.lock", "backup create"):
        result = mctl(config, "start")

    assert result.exit_code == 1
    assert "another mctl command is running (backup create, pid" in result.output
    assert screen.started == []


# --- stop ----------------------------------------------------------------------


def test_stop(config: Path, screen: FakeScreen, api: FakeMsmpServer) -> None:
    screen.alive = True

    result = mctl(config, "stop")

    assert result.exit_code == 0, result.output
    assert result.output == "Server stopped.\n"
    assert api.methods_called() == ["minecraft:server/stop"]
    assert said(api) == []


def test_stop_when_not_running(
    config: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    result = mctl(config, "stop")

    assert result.exit_code == 1
    assert "the server isn't running" in result.output


def test_stop_with_countdown(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True

    result = mctl(config, "stop", "--in", "1m")

    assert result.exit_code == 0, result.output
    expected = [
        "Server stopping in 1 minute",
        "Server stopping in 30 seconds",
        "Server stopping in 10 seconds",
        *[
            f"Server stopping in {n} second{'s' if n > 1 else ''}"
            for n in range(5, 0, -1)
        ],
    ]
    assert said(api) == expected
    assert result.output == "\n".join([*expected, "Server stopped.", ""])
    assert sum(clock.slept) == 60
    assert api.methods_called()[-1] == "minecraft:server/stop"


def test_stop_countdown_needs_a_running_server(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    result = mctl(config, "stop", "--in", "5m")

    assert result.exit_code == 1
    assert "the server isn't running" in result.output
    assert said(api) == []


def test_stop_countdown_cancelled_by_signal(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    clock.on_sleep = lambda: os.kill(os.getpid(), signal.SIGHUP)

    result = mctl(config, "stop", "--in", "5m")

    assert result.exit_code == 1
    assert "Error: stop cancelled by SIGHUP" in result.output
    assert said(api) == ["Server stopping in 5 minutes", "Stop cancelled"]
    assert "minecraft:server/stop" not in api.methods_called()
    assert screen.alive


def test_announcement_failure_is_only_a_warning(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True

    def refuse(session: Session, params: Any) -> Any:
        raise RpcError(-32602, "Invalid params")

    api.handlers[SAY] = refuse

    result = mctl(config, "stop", "--in", "2s")

    assert result.exit_code == 0, result.output
    assert result.output.count("Warning: couldn't announce in game:") == 2
    assert "Server stopped." in result.output


@pytest.mark.parametrize("value", ["1x", "30", "0s"])
def test_stop_bad_duration(config: Path, value: str) -> None:
    result = mctl(config, "stop", "--in", value)

    assert result.exit_code == 2
    assert "Invalid value for '--in'" in result.output


def test_stop_timeout_without_kill(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    api.handlers["minecraft:server/stop"] = lambda session, params: True

    result = mctl(config, "stop", "--timeout", "3")

    assert result.exit_code == 1
    assert "the server was still running 3s after stopping" in result.output
    assert screen.quit_calls == 0


def test_stop_timeout_with_kill(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    api.handlers["minecraft:server/stop"] = lambda session, params: True

    result = mctl(config, "stop", "--timeout", "3", "--kill")

    assert result.exit_code == 0, result.output
    assert (
        "Warning: the server was still running 3s after stopping;"
        " killing its screen session"
    ) in result.output
    assert screen.quit_calls == 1


def test_kill_when_the_api_is_unreachable(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    api.stop()

    result = mctl(config, "stop", "--kill")

    assert result.exit_code == 0, result.output
    assert "can't reach the management API" in result.output
    assert screen.quit_calls == 1


def test_kill_does_nothing_when_not_running(
    config: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    result = mctl(config, "stop", "--kill")

    assert result.exit_code == 1
    assert "the server isn't running" in result.output
    assert screen.quit_calls == 0


def test_lock_names_the_countdown(
    config: Path,
    server_dir: Path,
    screen: FakeScreen,
    api: FakeMsmpServer,
    clock: FakeClock,
) -> None:
    screen.alive = True
    notes: list[str] = []
    clock.on_sleep = lambda: notes.append((server_dir / ".mctl.lock").read_text())

    mctl(config, "stop", "--in", "2s")

    assert notes[0].startswith("server stop --in 2 seconds, pid ")


# --- restart -------------------------------------------------------------------


def test_restart(config: Path, screen: FakeScreen, api: FakeMsmpServer) -> None:
    screen.alive = True

    result = mctl(config, "restart")

    assert result.exit_code == 0, result.output
    assert result.output == "Server restarted.\n"
    assert screen.alive
    assert len(screen.started) == 1
    assert api.methods_called() == ["minecraft:server/stop", "minecraft:server/status"]


def test_restart_with_countdown(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True

    result = mctl(config, "restart", "--in", "3s")

    assert result.exit_code == 0, result.output
    assert said(api) == [
        "Server restarting in 3 seconds",
        "Server restarting in 2 seconds",
        "Server restarting in 1 second",
    ]
    assert screen.alive


def test_restart_cancelled(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    clock.on_sleep = lambda: os.kill(os.getpid(), signal.SIGTERM)

    result = mctl(config, "restart", "--in", "10m")

    assert result.exit_code == 1
    assert "Error: restart cancelled by SIGTERM" in result.output
    assert said(api)[-1] == "Restart cancelled"
    assert screen.started == []


def test_restart_checks_tls_before_stopping(
    config: Path, server_dir: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    screen.alive = True
    props = (server_dir / "server.properties").read_text()
    (server_dir / "server.properties").write_text(
        props.replace("tls-enabled=false", "tls-enabled=true")
    )

    result = mctl(config, "restart")

    assert result.exit_code == 1
    assert "the server won't start" in result.output
    assert api.requests == []
    assert screen.alive


def test_restart_when_not_running(
    config: Path, screen: FakeScreen, api: FakeMsmpServer
) -> None:
    result = mctl(config, "restart")

    assert result.exit_code == 1
    assert "the server isn't running" in result.output
    assert screen.started == []


def test_restart_kill_then_start(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True
    api.handlers["minecraft:server/stop"] = lambda session, params: True

    result = mctl(config, "restart", "--stop-timeout", "2", "--kill")

    assert result.exit_code == 0, result.output
    assert screen.quit_calls == 1
    assert len(screen.started) == 1


def test_restart_start_timeout(
    config: Path, screen: FakeScreen, api: FakeMsmpServer, clock: FakeClock
) -> None:
    screen.alive = True

    def stop(session: Session, params: Any) -> Any:
        screen.alive = False
        api.started = False  # the new run never finishes booting
        return True

    api.handlers["minecraft:server/stop"] = stop
    clock.tick = 1.0

    result = mctl(config, "restart", "--start-timeout", "1")

    assert result.exit_code == 1
    assert "the server wasn't ready after 1s" in result.output


# --- attach --------------------------------------------------------------------


def test_attach_replaces_mctl_with_screen(
    config: Path, screen: FakeScreen, monkeypatch: pytest.MonkeyPatch
) -> None:
    screen.alive = True
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(os, "execvp", lambda file, args: calls.append((file, args)))

    result = mctl(config, "attach")

    assert result.exit_code == 0
    assert calls == [("screen", ["screen", "-r", "1234.mcs"])]


def test_attach_when_not_running(config: Path, screen: FakeScreen) -> None:
    result = mctl(config, "attach")

    assert result.exit_code == 1
    assert "no screen session named 'mcs' is running" in result.output


# --- Duration ------------------------------------------------------------------


def test_duration_passes_ints_through() -> None:
    assert server_cli.Duration().convert(90, None, None) == 90


def test_duration_parses_text() -> None:
    assert server_cli.Duration().convert("1h30m", None, None) == 5400
