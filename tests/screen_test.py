import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from mctl.screen import Screen, ScreenError, Session, run_screen

# Real `screen -ls` output from screen 4.09: header and footer end in \r.
NO_SESSIONS = "No Sockets found in /run/screen/S-cody.\n\n"


def listing(*lines: str) -> str:
    body = "".join(f"\t{line}\n" for line in lines)
    count = len(lines)
    return f"There are screens on:\r\n{body}{count} Sockets in /run/screen/S-cody.\r\n"


class FakeScreen:
    """A stand-in for ``run_screen`` that records calls and replays output."""

    def __init__(self, ls_output: str = NO_SESSIONS) -> None:
        self.ls_output = ls_output
        self.start_result = subprocess.CompletedProcess[str]([], 0, "", "")
        self.calls: list[tuple[list[str], Path | None]] = []

    def __call__(
        self, args: Sequence[str], cwd: Path | None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(args), cwd))
        if list(args) == ["screen", "-ls"]:
            code = 1 if self.ls_output == NO_SESSIONS else 0
            return subprocess.CompletedProcess(list(args), code, self.ls_output, "")
        return self.start_result

    def commands(self) -> list[list[str]]:
        """Every call except the ``screen -ls`` checks."""
        return [args for args, _ in self.calls if args != ["screen", "-ls"]]


# --- finding sessions ----------------------------------------------------------


def test_no_sessions() -> None:
    screen = Screen("mcs", FakeScreen())

    assert screen.sessions() == []
    assert screen.running() is False


@pytest.mark.parametrize("state", ["(Detached)", "(Attached)"])
def test_finds_exact_name(state: str) -> None:
    fake = FakeScreen(listing(f"2285100.mcs\t(29/10/26 21:22:00)\t{state}"))

    assert Screen("mcs", fake).sessions() == [Session(2285100, "mcs")]


def test_prefix_decoy_is_not_ours() -> None:
    fake = FakeScreen(
        listing(
            "2285103.mcs2\t(29/10/26 21:22:00)\t(Detached)",
            "2285104.mcs-old\t(29/10/26 21:22:00)\t(Detached)",
        )
    )

    assert Screen("mcs", fake).running() is False


def test_longer_name_is_not_matched_by_ours() -> None:
    fake = FakeScreen(listing("2285100.mcs\t(29/10/26 21:22:00)\t(Detached)"))

    assert Screen("mc", fake).running() is False


def test_name_with_a_dot() -> None:
    fake = FakeScreen(
        listing(
            "2285107.my.server\t(29/10/26 21:22:00)\t(Detached)",
            "2285108.my\t(29/10/26 21:22:00)\t(Detached)",
        )
    )

    assert Screen("my.server", fake).sessions() == [Session(2285107, "my.server")]
    assert Screen("my", fake).sessions() == [Session(2285108, "my")]


def test_dead_sessions_are_skipped() -> None:
    fake = FakeScreen(
        listing(
            "2285100.mcs\t(29/10/26 21:22:00)\t(Dead ???)",
            "2285101.mcs\t(29/10/26 21:23:00)\t(Detached)",
        )
    )

    assert Screen("mcs", fake).sessions() == [Session(2285101, "mcs")]


def test_line_without_a_date() -> None:
    fake = FakeScreen(listing("2285100.mcs\t(Detached)"))

    assert Screen("mcs", fake).running() is True


def test_two_sessions_with_our_name() -> None:
    fake = FakeScreen(
        listing(
            "2285100.mcs\t(29/10/26 21:22:00)\t(Detached)",
            "2285101.mcs\t(29/10/26 21:23:00)\t(Detached)",
        )
    )

    assert Screen("mcs", fake).sessions() == [
        Session(2285100, "mcs"),
        Session(2285101, "mcs"),
    ]


def test_session_target() -> None:
    assert Session(42, "my.server").target == "42.my.server"


# --- start ---------------------------------------------------------------------


def test_start(tmp_path: Path) -> None:
    fake = FakeScreen()

    Screen("mcs", fake).start("./run.sh", tmp_path)

    assert fake.calls[-1] == (
        ["screen", "-dmS", "mcs", "sh", "-c", "./run.sh"],
        tmp_path,
    )


def test_start_with_log(tmp_path: Path) -> None:
    fake = FakeScreen()
    log = tmp_path / "logs/screen.log"

    Screen("mcs", fake).start("./run.sh", tmp_path, log=log)

    assert fake.commands() == [
        ["screen", "-dmS", "mcs", "-L", "-Logfile", str(log), "sh", "-c", "./run.sh"]
    ]


def test_start_refuses_when_already_running(tmp_path: Path) -> None:
    fake = FakeScreen(listing("2285100.mcs\t(29/10/26 21:22:00)\t(Detached)"))

    with pytest.raises(ScreenError, match="a screen session named 'mcs' is already"):
        Screen("mcs", fake).start("./run.sh", tmp_path)

    assert fake.commands() == []


def test_start_ignores_prefix_decoy(tmp_path: Path) -> None:
    fake = FakeScreen(listing("2285103.mcs2\t(29/10/26 21:22:00)\t(Detached)"))

    Screen("mcs", fake).start("./run.sh", tmp_path)

    assert fake.commands() == [["screen", "-dmS", "mcs", "sh", "-c", "./run.sh"]]


def test_start_fails(tmp_path: Path) -> None:
    fake = FakeScreen()
    fake.start_result = subprocess.CompletedProcess([], 1, "", "Must be connected.\n")

    with pytest.raises(
        ScreenError, match="screen failed to start: Must be connected.$"
    ):
        Screen("mcs", fake).start("./run.sh", tmp_path)


# --- attach and quit -----------------------------------------------------------


def test_attach_uses_exact_target() -> None:
    fake = FakeScreen(
        listing(
            "2285103.mcs2\t(29/10/26 21:22:00)\t(Detached)",
            "2285100.mcs\t(29/10/26 21:22:00)\t(Detached)",
        )
    )

    assert Screen("mcs", fake).attach_args() == ["screen", "-r", "2285100.mcs"]


def test_attach_when_not_running() -> None:
    with pytest.raises(ScreenError, match="no screen session named 'mcs' is running"):
        Screen("mcs", FakeScreen()).attach_args()


def test_attach_with_two_sessions() -> None:
    fake = FakeScreen(
        listing(
            "2285100.mcs\t(29/10/26 21:22:00)\t(Detached)",
            "2285101.mcs\t(29/10/26 21:23:00)\t(Detached)",
        )
    )

    with pytest.raises(ScreenError) as exc:
        Screen("mcs", fake).attach_args()

    assert str(exc.value) == (
        "2 screen sessions are named 'mcs' (2285100.mcs, 2285101.mcs);"
        " quit the extra ones"
    )


def test_quit_only_touches_our_sessions() -> None:
    fake = FakeScreen(
        listing(
            "2285100.mcs\t(29/10/26 21:22:00)\t(Detached)",
            "2285103.mcs2\t(29/10/26 21:22:00)\t(Detached)",
            "2285101.mcs\t(29/10/26 21:23:00)\t(Attached)",
        )
    )

    Screen("mcs", fake).quit()

    assert fake.commands() == [
        ["screen", "-S", "2285100.mcs", "-X", "quit"],
        ["screen", "-S", "2285101.mcs", "-X", "quit"],
    ]


def test_quit_when_not_running() -> None:
    fake = FakeScreen()

    Screen("mcs", fake).quit()

    assert fake.commands() == []


# --- run_screen ----------------------------------------------------------------


def test_run_screen_captures_output(tmp_path: Path) -> None:
    result = run_screen(["pwd"], tmp_path)

    assert result.returncode == 0
    assert result.stdout == f"{tmp_path}\n"


def test_run_screen_reports_failure_without_raising() -> None:
    result = run_screen(["sh", "-c", "echo oops >&2; exit 1"], None)

    assert result.returncode == 1
    assert result.stderr == "oops\n"


def test_run_screen_when_screen_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")

    with pytest.raises(ScreenError, match="screen isn't installed"):
        run_screen(["screen", "-ls"], None)


def test_run_screen_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(["screen", "-ls"], 10)

    monkeypatch.setattr(subprocess, "run", hang)

    with pytest.raises(ScreenError, match="screen -ls timed out"):
        run_screen(["screen", "-ls"], None)


def test_default_runner_is_run_screen() -> None:
    assert Screen("mcs")._run is run_screen
