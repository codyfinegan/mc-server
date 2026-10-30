"""Run the server in a detached GNU screen session.

Sessions are found by parsing ``screen -ls`` and matching the name exactly.
``screen -S <name> -Q select .`` and ``screen -ls <name>`` both match by
prefix (``mcs`` finds ``mcs2``), and ``-Q select`` fails when two sessions share
a name, so neither can say whether *our* session is running.
"""

import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

Run = Callable[[Sequence[str], Path | None], subprocess.CompletedProcess[str]]

_LINE = re.compile(r"^\t(?P<pid>\d+)\.(?P<name>[^\t]+)\t(?P<rest>.*)$")


class ScreenError(Exception):
    """screen is missing, refused a command, or the session is in a bad state"""


@dataclass(frozen=True)
class Session:
    pid: int
    name: str

    @property
    def target(self) -> str:
        """The exact ``-S`` argument for this session ``<pid>.<name>``"""
        return f"{self.pid}.{self.name}"


def run_screen(
    args: Sequence[str], cwd: Path | None
) -> subprocess.CompletedProcess[str]:
    """Run a screen command, capturing its output. Raises ScreenError if missing."""
    try:
        return subprocess.run(
            args, cwd=cwd, capture_output=True, text=True, check=False, timeout=10
        )
    except FileNotFoundError as e:
        raise ScreenError("screen isn't installed (apt install screen)") from e
    except subprocess.TimeoutExpired as e:
        raise ScreenError(f"{' '.join(args)} timed out") from e


class Screen:
    """The screen session called ``name``."""

    def __init__(self, name: str, run: Run = run_screen) -> None:
        self.name = name
        self._run = run

    def sessions(self) -> list[Session]:
        """Live sessions with exactly this name (normally zero or one)."""
        result = self._run(["screen", "-ls"], None)
        sessions = []
        for line in result.stdout.splitlines():
            match = _LINE.match(line)
            if match and match["name"] == self.name and "Dead" not in match["rest"]:
                sessions.append(Session(int(match["pid"]), match["name"]))
        return sessions

    def running(self) -> bool:
        return bool(self.sessions())

    def start(self, command: str, cwd: Path, log: Path | None = None) -> None:
        """Start a screen session.

        screen exits 0 even if the command dies at once, so callers must check
        ``running()`` (or the server itself) afterward.
        """
        if self.sessions():
            raise ScreenError(
                f"a screen session named {self.name!r} is already running"
            )
        args = ["screen", "-dmS", self.name]
        if log is not None:
            args += ["-L", "-Logfile", str(log)]
        args += ["sh", "-c", command]
        result = self._run(args, cwd)
        if result.returncode != 0:
            raise ScreenError(f"screen failed to start: {result.stderr.strip()}")

    def attach_args(self) -> list[str]:
        """The command to attach to the session, for ``os.execvp``."""
        return ["screen", "-r", self._only().target]

    def quit(self) -> None:
        """Kill the session (last resort; stop the server first!)"""
        for session in self.sessions():
            self._run(["screen", "-S", session.target, "-X", "quit"], None)

    def _only(self) -> Session:
        sessions = self.sessions()
        if not sessions:
            raise ScreenError(f"no screen session named {self.name!r} is running")
        if len(sessions) > 1:
            targets = ", ".join(session.target for session in sessions)
            raise ScreenError(
                f"{len(sessions)} screen sessions are named {self.name!r} ({targets}); quit the extra ones"
            )
        return sessions[0]
