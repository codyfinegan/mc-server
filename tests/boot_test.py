import getpass
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from mctl.boot import (
    CRON_MARK,
    BootError,
    cron_line,
    install_cron,
    install_unit,
    other_reboot_lines,
    read_crontab,
    render_unit,
    run_command,
    uninstall_cron,
    uninstall_unit,
)

MCTL = Path("/home/minecraft/.local/bin/mctl")


class FakeRun:
    """Records commands; answers ``crontab -l`` from ``crontab``."""

    def __init__(self, crontab: str | None = "") -> None:
        self.crontab = crontab  # None means "no crontab for <user>"
        self.calls: list[tuple[list[str], str | None]] = []
        self.fail: dict[str, str] = {}
        """Commands (joined with spaces) to fail, with their stderr."""

    def __call__(
        self, args: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        args = list(args)
        self.calls.append((args, stdin))
        joined = " ".join(args)
        if joined in self.fail:
            return subprocess.CompletedProcess(args, 1, "", self.fail[joined])
        if args[0] == "crontab" and args[-1] == "-l":
            if self.crontab is None:
                return subprocess.CompletedProcess(args, 1, "", "no crontab for x\n")
            return subprocess.CompletedProcess(args, 0, self.crontab, "")
        if args == ["crontab", "-"]:
            self.crontab = stdin
        return subprocess.CompletedProcess(args, 0, "", "")

    def commands(self) -> list[list[str]]:
        return [args for args, _ in self.calls]


# --- run_command ---------------------------------------------------------------


def test_run_command_passes_stdin() -> None:
    result = run_command(["cat"], "hello\n")

    assert (result.returncode, result.stdout) == (0, "hello\n")


def test_run_command_reports_failure_without_raising() -> None:
    result = run_command(["sh", "-c", "echo nope >&2; exit 3"])

    assert (result.returncode, result.stderr) == (3, "nope\n")


def test_run_command_missing_program() -> None:
    with pytest.raises(BootError, match="no-such-program-here isn't installed"):
        run_command(["no-such-program-here"])


def test_run_command_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(["systemctl", "enable"], 60)

    monkeypatch.setattr(subprocess, "run", hang)

    with pytest.raises(BootError, match="systemctl enable timed out"):
        run_command(["systemctl", "enable"])


# --- the unit ------------------------------------------------------------------


def test_unit_runs_mctl_as_the_instance_user() -> None:
    unit = render_unit(MCTL)

    assert "User=%i\n" in unit
    assert f"ExecStart={MCTL} server start\n" in unit
    assert f"ExecStop={MCTL} server stop --timeout 120\n" in unit
    assert "Type=oneshot\nRemainAfterExit=yes\n" in unit
    assert "WantedBy=multi-user.target\n" in unit


def test_unit_waits_longer_than_mctl_does() -> None:
    unit = render_unit(MCTL)

    # mctl's own waits (180 s start, 120 s stop) must finish first.
    assert "TimeoutStartSec=300\n" in unit
    assert "TimeoutStopSec=180\n" in unit


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="no systemd")
def test_unit_passes_systemd_analyze(tmp_path: Path) -> None:
    instance = tmp_path / f"mctl@{getpass.getuser()}.service"
    instance.write_text(render_unit(Path(sys.executable)))

    result = subprocess.run(
        ["systemd-analyze", "verify", str(instance)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr


def test_install_unit(tmp_path: Path) -> None:
    run = FakeRun()

    path = install_unit("minecraft", MCTL, run, tmp_path)

    assert path == tmp_path / "mctl@.service"
    assert path.read_text() == render_unit(MCTL)
    assert path.stat().st_mode & 0o777 == 0o644
    assert run.commands() == [
        ["systemctl", "daemon-reload"],
        ["systemctl", "enable", "mctl@minecraft.service"],
    ]


def test_install_unit_replaces_an_old_unit(tmp_path: Path) -> None:
    (tmp_path / "mctl@.service").write_text("old")

    install_unit("minecraft", MCTL, FakeRun(), tmp_path)

    assert (tmp_path / "mctl@.service").read_text() == render_unit(MCTL)


def test_install_unit_systemctl_fails(tmp_path: Path) -> None:
    run = FakeRun()
    run.fail["systemctl enable mctl@minecraft.service"] = "Access denied\n"

    with pytest.raises(
        BootError,
        match="systemctl enable mctl@minecraft.service failed: Access denied$",
    ):
        install_unit("minecraft", MCTL, run, tmp_path)


def test_uninstall_unit(tmp_path: Path) -> None:
    (tmp_path / "mctl@.service").write_text(render_unit(MCTL))
    run = FakeRun()

    assert uninstall_unit("minecraft", run, tmp_path) is True

    assert not (tmp_path / "mctl@.service").exists()
    assert run.commands() == [
        ["systemctl", "disable", "mctl@minecraft.service"],
        ["systemctl", "daemon-reload"],
    ]


def test_uninstall_unit_when_not_installed(tmp_path: Path) -> None:
    run = FakeRun()

    assert uninstall_unit("minecraft", run, tmp_path) is False
    assert run.calls == []


def test_uninstall_keeps_the_file_if_disable_fails(tmp_path: Path) -> None:
    (tmp_path / "mctl@.service").write_text("unit")
    run = FakeRun()
    run.fail["systemctl disable mctl@minecraft.service"] = "nope"

    with pytest.raises(BootError):
        uninstall_unit("minecraft", run, tmp_path)

    assert (tmp_path / "mctl@.service").exists()


# --- cron ----------------------------------------------------------------------


def test_cron_line() -> None:
    line = cron_line(
        MCTL, Path("/home/minecraft/.config/mctl/config.toml"), Path("/srv/boot.log")
    )

    assert line == (
        f"@reboot {MCTL} --config /home/minecraft/.config/mctl/config.toml"
        f" server start >> /srv/boot.log 2>&1 {CRON_MARK}"
    )


def test_cron_line_quotes_paths_with_spaces() -> None:
    line = cron_line(MCTL, Path("/home/m/my config.toml"), Path("/srv/my logs/b.log"))

    assert "--config '/home/m/my config.toml'" in line
    assert ">> '/srv/my logs/b.log'" in line


def test_read_crontab() -> None:
    assert read_crontab(FakeRun("MAILTO=x\n@daily backup\n")) == [
        "MAILTO=x",
        "@daily backup",
    ]


def test_read_crontab_when_there_is_none() -> None:
    assert read_crontab(FakeRun(crontab=None)) == []


def test_read_crontab_for_another_user() -> None:
    run = FakeRun()

    read_crontab(run, user="minecraft")

    assert run.commands() == [["crontab", "-u", "minecraft", "-l"]]


def test_read_crontab_fails() -> None:
    run = FakeRun()
    run.fail["crontab -l"] = "crontab: permission denied\n"

    with pytest.raises(
        BootError, match="crontab -l failed: crontab: permission denied$"
    ):
        read_crontab(run)


def test_install_cron_appends_and_keeps_other_lines() -> None:
    run = FakeRun("MAILTO=x\n@daily backup\n")

    install_cron(f"@reboot new {CRON_MARK}", run)

    assert run.crontab == f"MAILTO=x\n@daily backup\n@reboot new {CRON_MARK}\n"


def test_install_cron_into_an_empty_crontab() -> None:
    run = FakeRun(crontab=None)

    install_cron(f"@reboot new {CRON_MARK}", run)

    assert run.crontab == f"@reboot new {CRON_MARK}\n"


def test_install_cron_replaces_its_own_line() -> None:
    run = FakeRun(f"@daily backup\n@reboot old {CRON_MARK}\n")

    install_cron(f"@reboot new {CRON_MARK}", run)

    assert run.crontab == f"@daily backup\n@reboot new {CRON_MARK}\n"


def test_install_cron_write_fails() -> None:
    run = FakeRun()
    run.fail["crontab -"] = "errors in crontab file\n"

    with pytest.raises(BootError, match="crontab - failed: errors in crontab file$"):
        install_cron(f"@reboot new {CRON_MARK}", run)


def test_uninstall_cron() -> None:
    run = FakeRun(f"@daily backup\n@reboot old {CRON_MARK}\n")

    assert uninstall_cron(run) is True
    assert run.crontab == "@daily backup\n"


def test_uninstall_cron_when_absent_writes_nothing() -> None:
    run = FakeRun("@daily backup\n")

    assert uninstall_cron(run) is False
    assert ["crontab", "-"] not in run.commands()


def test_uninstall_cron_leaves_an_empty_crontab() -> None:
    run = FakeRun(f"@reboot old {CRON_MARK}\n")

    assert uninstall_cron(run) is True
    assert run.crontab == ""


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("@reboot cd ~/server && screen -dmS mc ./run.sh", True),
        ("@reboot /home/m/.local/bin/mctl server start", True),
        ("  @reboot screen -dmS mc java -jar server.jar", True),
        (f"@reboot /usr/bin/mctl server start {CRON_MARK}", False),
        ("@reboot /usr/local/bin/backup-photos", False),
        ("@daily cd ~/server && ./run.sh", False),
        ("# @reboot ./run.sh", False),
    ],
)
def test_other_reboot_lines(line: str, found: bool) -> None:
    assert other_reboot_lines([line]) == ([line] if found else [])
