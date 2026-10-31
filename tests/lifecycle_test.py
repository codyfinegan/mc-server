from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

import pytest

from mctl.lifecycle import (
    REAL_CLOCK,
    STARTED,
    Clock,
    LifecycleError,
    MsmpConnection,
    ServerControl,
)
from mctl.msmp import MsmpCallError, MsmpError
from mctl.screen import Screen, ScreenError

NOT_READY = MsmpCallError("minecraft:server/status", -32600, "Invalid Request", None)


class FakeClock:
    """Time that only moves when something sleeps."""

    def __init__(self) -> None:
        self.time = 1000.0
        self.slept: list[float] = []
        self.on_sleep: Callable[[], None] = lambda: None

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.time += seconds
        self.on_sleep()

    def clock(self) -> Clock:
        return Clock(now=self.now, sleep=self.sleep)


class FakeScreen(Screen):
    """A screen session that's alive while ``alive`` is true."""

    def __init__(self, alive: bool = False) -> None:
        super().__init__("mcs", run=self._unused)
        self.alive = alive
        self.started: list[tuple[str, Path, Path | None]] = []
        self.quit_calls = 0
        self.start_error: ScreenError | None = None

    def running(self) -> bool:
        return self.alive

    def start(self, command: str, cwd: Path, log: Path | None = None) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started.append((command, cwd, log))
        self.alive = True

    def quit(self) -> None:
        self.quit_calls += 1
        self.alive = False

    @staticmethod
    def _unused(*args: Any) -> Any:
        raise AssertionError("FakeScreen should never run screen")


Step = Any
"""A scripted reply: a value to return, or an exception to raise."""


class FakeMsmp:
    """One connection that replays scripted status replies and notifications."""

    def __init__(
        self, statuses: list[Step], notifications: list[Step] | None = None
    ) -> None:
        self.statuses = statuses
        self.notifications = notifications or []
        self.calls: list[str] = []
        self.waits: list[tuple[str, float]] = []
        self.closed = False

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        self.calls.append(method)
        if method == "minecraft:server/stop":
            return True
        if method == "minecraft:server/status":
            return _play(self.statuses.pop(0))
        # Like the real server: a misspelt method is "Method not found".
        raise MsmpCallError(method, -32601, "Method not found", None)

    def wait_for(self, notification: str, timeout: float) -> Any:
        self.waits.append((notification, timeout))
        if not self.notifications:
            raise MsmpError("timed out waiting for the server")
        return _play(self.notifications.pop(0))

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.closed = True


def _play(step: Step) -> Any:
    if isinstance(step, BaseException):
        raise step
    return step


class Connector:
    """Hands out scripted connections; ``MsmpError`` entries mean "refused"."""

    def __init__(self, *attempts: FakeMsmp | MsmpError) -> None:
        self.attempts = list(attempts)
        self.made: list[FakeMsmp] = []

    def __call__(self) -> MsmpConnection:
        attempt = self.attempts.pop(0)
        if isinstance(attempt, MsmpError):
            raise attempt
        self.made.append(attempt)
        return attempt


REFUSED = MsmpError("can't connect to localhost:25585: Connection refused")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def server_dir(tmp_path: Path) -> Path:
    return tmp_path / "server"


def control(
    screen: FakeScreen, connect: Connector, server_dir: Path, clock: FakeClock
) -> ServerControl:
    server_dir.mkdir(exist_ok=True)
    return ServerControl(screen, connect, server_dir, "./run.sh", clock.clock())


# --- start -------------------------------------------------------------------


def test_start_runs_command_in_screen_with_log(
    server_dir: Path, clock: FakeClock
) -> None:
    screen = FakeScreen()
    ctl = control(screen, Connector(FakeMsmp([{"started": True}])), server_dir, clock)

    ctl.start()

    log = server_dir / "logs" / "screen.log"
    assert screen.started == [("./run.sh", server_dir, log)]
    assert log.parent.is_dir()
    assert ctl.screen_log == log


def test_start_when_already_running(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    ctl = control(screen, Connector(), server_dir, clock)

    with pytest.raises(LifecycleError, match="the server is already running"):
        ctl.start()

    assert screen.started == []


def test_start_screen_error_propagates(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen()
    screen.start_error = ScreenError("screen isn't installed (apt install screen)")
    ctl = control(screen, Connector(), server_dir, clock)

    with pytest.raises(ScreenError, match="screen isn't installed"):
        ctl.start()


def test_start_keeps_existing_logs_folder(server_dir: Path, clock: FakeClock) -> None:
    (server_dir / "logs").mkdir(parents=True)
    (server_dir / "logs" / "latest.log").write_text("old")
    ctl = control(
        FakeScreen(), Connector(FakeMsmp([{"started": True}])), server_dir, clock
    )

    ctl.start()

    assert (server_dir / "logs" / "latest.log").read_text() == "old"


def test_start_keeps_the_previous_screen_log(
    server_dir: Path, clock: FakeClock
) -> None:
    logs = server_dir / "logs"
    logs.mkdir(parents=True)
    (logs / "screen.log").write_text("last run")
    (logs / "screen.log.1").write_text("the run before")
    ctl = control(
        FakeScreen(), Connector(FakeMsmp([{"started": True}])), server_dir, clock
    )

    ctl.start()

    assert (logs / "screen.log.1").read_text() == "last run"
    assert not (logs / "screen.log").exists()  # screen creates it fresh


def test_start_without_a_previous_screen_log(
    server_dir: Path, clock: FakeClock
) -> None:
    ctl = control(
        FakeScreen(), Connector(FakeMsmp([{"started": True}])), server_dir, clock
    )

    ctl.start()

    assert not (server_dir / "logs" / "screen.log.1").exists()


# --- waiting until ready -------------------------------------------------------


def test_ready_when_status_says_started(server_dir: Path, clock: FakeClock) -> None:
    msmp = FakeMsmp([{"started": True}])
    ctl = control(FakeScreen(alive=True), Connector(msmp), server_dir, clock)

    ctl.wait_until_ready(180)

    assert msmp.calls == ["minecraft:server/status"]
    assert msmp.waits == []
    assert msmp.closed
    assert clock.slept == []


def test_full_boot_sequence(server_dir: Path, clock: FakeClock) -> None:
    """Refused while mods load, then -32600, then started=false, then notified."""
    msmp = FakeMsmp(
        statuses=[NOT_READY, NOT_READY, {"started": False}],
        notifications=[None],
    )
    connect = Connector(REFUSED, REFUSED, msmp)
    ctl = control(FakeScreen(alive=True), connect, server_dir, clock)

    ctl.wait_until_ready(180)

    assert msmp.calls == ["minecraft:server/status"] * 3
    assert msmp.waits == [(STARTED, 1.0)]
    assert clock.slept == [1, 1, 1, 1]


def test_does_not_recheck_status_after_notification(
    server_dir: Path, clock: FakeClock
) -> None:
    # Status would still say false here (the real server lags ~100 ms).
    msmp = FakeMsmp(
        statuses=[{"started": False}, {"started": False}], notifications=[None]
    )
    ctl = control(FakeScreen(alive=True), Connector(msmp), server_dir, clock)

    ctl.wait_until_ready(180)

    assert msmp.calls == ["minecraft:server/status"]


def test_keeps_asking_until_notified(server_dir: Path, clock: FakeClock) -> None:
    msmp = FakeMsmp(
        statuses=[{"started": False}, {"started": False}, {"started": True}],
    )
    ctl = control(FakeScreen(alive=True), Connector(msmp), server_dir, clock)

    ctl.wait_until_ready(180)

    assert len(msmp.waits) == 2
    assert msmp.calls == ["minecraft:server/status"] * 3


def test_reconnects_when_connection_drops(server_dir: Path, clock: FakeClock) -> None:
    dropped = FakeMsmp([MsmpError("connection closed by the server")])
    fresh = FakeMsmp([{"started": True}])
    ctl = control(FakeScreen(alive=True), Connector(dropped, fresh), server_dir, clock)

    ctl.wait_until_ready(180)

    assert dropped.closed and fresh.closed
    assert clock.slept == [1]


def test_other_status_error_fails(server_dir: Path, clock: FakeClock) -> None:
    broken = MsmpCallError("minecraft:server/status", -32603, "Internal error", None)
    ctl = control(
        FakeScreen(alive=True), Connector(FakeMsmp([broken])), server_dir, clock
    )

    with pytest.raises(LifecycleError, match="server/status failed: .*-32603"):
        ctl.wait_until_ready(180)


def test_server_dies_before_listening(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    clock.on_sleep = lambda: setattr(screen, "alive", False)
    ctl = control(screen, Connector(REFUSED), server_dir, clock)

    with pytest.raises(LifecycleError) as exc:
        ctl.wait_until_ready(180)

    assert str(exc.value) == (
        "the server exited during startup; see logs/latest.log and"
        f" {server_dir / 'logs' / 'screen.log'}"
    )
    assert clock.slept == [1]


def test_server_dies_while_connected(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    clock.on_sleep = lambda: setattr(screen, "alive", False)
    msmp = FakeMsmp([NOT_READY])
    ctl = control(screen, Connector(msmp), server_dir, clock)

    with pytest.raises(LifecycleError, match="exited during startup"):
        ctl.wait_until_ready(180)


def test_session_gone_at_once(server_dir: Path, clock: FakeClock) -> None:
    ctl = control(FakeScreen(alive=False), Connector(), server_dir, clock)

    with pytest.raises(LifecycleError, match="exited during startup"):
        ctl.wait_until_ready(180)


def test_times_out_while_refused(server_dir: Path, clock: FakeClock) -> None:
    ctl = control(FakeScreen(alive=True), Connector(*[REFUSED] * 5), server_dir, clock)

    with pytest.raises(LifecycleError, match="the server wasn't ready after 3s"):
        ctl.wait_until_ready(3)

    assert clock.slept == [1, 1, 1]


def test_times_out_while_connected(server_dir: Path, clock: FakeClock) -> None:
    msmp = FakeMsmp([NOT_READY] * 10)
    ctl = control(FakeScreen(alive=True), Connector(msmp), server_dir, clock)

    with pytest.raises(LifecycleError, match="wasn't ready after 3s"):
        ctl.wait_until_ready(3)

    assert len(msmp.calls) == 3


# --- stop ----------------------------------------------------------------------


def test_stop(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    msmp = FakeMsmp([])
    ticks = iter([True, True, False])
    clock.on_sleep = lambda: setattr(screen, "alive", next(ticks))
    ctl = control(screen, Connector(msmp), server_dir, clock)

    ctl.stop()

    assert msmp.calls == ["minecraft:server/stop"]
    assert msmp.closed
    assert clock.slept == [1, 1, 1]
    assert screen.quit_calls == 0


def test_stop_when_session_ends_at_once(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    msmp = FakeMsmp([])

    def stop_call(method: str, params: dict[str, Any] | None = None) -> Any:
        screen.alive = False
        return True

    msmp.call = stop_call  # type: ignore[method-assign]
    ctl = control(screen, Connector(msmp), server_dir, clock)

    ctl.stop()

    assert clock.slept == []


def test_stop_when_not_running(server_dir: Path, clock: FakeClock) -> None:
    connect = Connector()
    ctl = control(FakeScreen(alive=False), connect, server_dir, clock)

    with pytest.raises(LifecycleError, match="the server isn't running"):
        ctl.stop()


def test_stop_cannot_connect(server_dir: Path, clock: FakeClock) -> None:
    ctl = control(FakeScreen(alive=True), Connector(REFUSED), server_dir, clock)

    with pytest.raises(
        LifecycleError, match="can't reach the management API: .*refused"
    ):
        ctl.stop()


def test_stop_refused(server_dir: Path, clock: FakeClock) -> None:
    msmp = FakeMsmp([])
    refusal = MsmpCallError("minecraft:server/stop", -32603, "Internal error", None)

    def refuse(method: str, params: dict[str, Any] | None = None) -> Any:
        raise refusal

    msmp.call = refuse  # type: ignore[method-assign]
    ctl = control(FakeScreen(alive=True), Connector(msmp), server_dir, clock)

    with pytest.raises(LifecycleError, match="the server refused to stop: .*-32603"):
        ctl.stop()


def test_stop_times_out_without_killing(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    ctl = control(screen, Connector(FakeMsmp([])), server_dir, clock)

    with pytest.raises(LifecycleError) as exc:
        ctl.stop(timeout=5)

    assert str(exc.value) == "the server was still running 5s after stopping"
    assert screen.alive
    assert screen.quit_calls == 0


def test_kill(server_dir: Path, clock: FakeClock) -> None:
    screen = FakeScreen(alive=True)
    ctl = control(screen, Connector(), server_dir, clock)

    ctl.kill()

    assert screen.quit_calls == 1
    assert not screen.alive


# --- defaults -----------------------------------------------------------------


def test_real_clock_is_the_default(tmp_path: Path) -> None:
    ctl = ServerControl(FakeScreen(), Connector(), tmp_path, "./run.sh")

    assert ctl.clock is REAL_CLOCK
    assert REAL_CLOCK.now() > 0
