"""Start and stop the server: screen runs the process, MSMP says when it's ready.

Readiness is the ``server/started`` notification *or* ``server/status``
reporting ``started: true``, whichever comes first. The notification arrives
about 100 ms before status agrees, so status is never re-checked after it.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import TracebackType
from typing import Any, Protocol, Self

from mctl.msmp import MsmpCallError, MsmpError
from mctl.screen import Screen

STARTED = "minecraft:notification/server/started"
NOT_INITIALISED = -32600
"""JSON-RPC error the server returns until it has finished early startup."""


class LifecycleError(Exception):
    """The server didn't start or stop as asked."""


class MsmpConnection(Protocol):
    """The parts of ``Msmp`` this module uses, so tests can pass fakes."""

    def call(self, method: str, params: dict[str, Any] | None = None) -> Any: ...

    def wait_for(self, notification: str, timeout: float) -> Any: ...

    def __enter__(self) -> Self: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


@dataclass(frozen=True)
class Clock:
    """Time functions, injectable so tests don't really wait."""

    now: Callable[[], float] = field(default=time.monotonic)
    sleep: Callable[[float], None] = field(default=time.sleep)


REAL_CLOCK = Clock()


class ServerControl:
    def __init__(
        self,
        screen: Screen,
        connect: Callable[[], MsmpConnection],
        server_dir: Path,
        start_command: str,
        clock: Clock = REAL_CLOCK,
    ) -> None:
        self.screen = screen
        self.connect = connect
        self.server_dir = server_dir
        self.start_command = start_command
        self.clock = clock

    @property
    def screen_log(self) -> Path:
        return self.server_dir / "logs" / "screen.log"

    def start(self, timeout: float = 180.0) -> None:
        """Start the server in screen and wait until it's ready."""
        if self.screen.running():
            raise LifecycleError("the server is already running")
        self.screen_log.parent.mkdir(exist_ok=True)
        if self.screen_log.exists():
            # screen -L appends; keep one previous run instead of growing forever.
            self.screen_log.replace(self.screen_log.with_name("screen.log.1"))
        self.screen.start(self.start_command, self.server_dir, log=self.screen_log)
        self.wait_until_ready(timeout)

    def wait_until_ready(self, timeout: float) -> None:
        deadline = self.clock.now() + timeout
        while True:
            self._check_alive()
            try:
                with self.connect() as msmp:
                    if self._wait_on(msmp, deadline):
                        return
            except MsmpError:
                pass  # not listening yet, or dropped: retry
            if self.clock.now() >= deadline:
                raise LifecycleError(f"the server wasn't ready after {timeout:.0f}s")
            self.clock.sleep(1)

    def stop(self, timeout: float = 60.0) -> None:
        """Ask the server to stop (it saves first) and wait for screen to end."""
        if not self.screen.running():
            raise LifecycleError("the server isn't running")
        try:
            with self.connect() as msmp:
                msmp.call("minecraft:server/stop")
        except MsmpCallError as e:
            raise LifecycleError(f"the server refused to stop: {e}") from e
        except MsmpError as e:
            raise LifecycleError(f"can't reach the management API: {e}") from e
        deadline = self.clock.now() + timeout
        while self.screen.running():
            if self.clock.now() >= deadline:
                raise LifecycleError(
                    f"the server was still running {timeout:.0f}s after stopping"
                )
            self.clock.sleep(1)

    def kill(self) -> None:
        """Quit the screen session without saving. Only after ``stop`` failed."""
        self.screen.quit()

    def _wait_on(self, msmp: MsmpConnection, deadline: float) -> bool:
        """Wait on one connection; True once ready, False if out of time."""
        while self.clock.now() < deadline:
            self._check_alive()
            try:
                status = msmp.call("minecraft:server/status")
            except MsmpCallError as e:
                if e.code != NOT_INITIALISED:
                    raise LifecycleError(f"server/status failed: {e}") from e
                self.clock.sleep(1)
                continue
            if status.get("started"):
                return True
            try:
                msmp.wait_for(STARTED, timeout=1.0)
            except MsmpError:
                continue  # No notification yet: check the session, ask again
            return True
        return False

    def _check_alive(self) -> None:
        if not self.screen.running():
            raise LifecycleError(
                f"the server exited during startup; see logs/latest.log and {self.screen_log}"
            )
