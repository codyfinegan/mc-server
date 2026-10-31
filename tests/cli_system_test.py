"""``mctl system install | uninstall`` with fake systemctl, crontab and users.

Nothing here touches the real crontab, /etc/systemd or the user database.
"""

import os
import pwd
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

import mctl.cli.system as system_cli
from mctl.boot import CRON_MARK, render_unit
from mctl.cli import cli

MCTL = "/home/minecraft/.local/bin/mctl"


class FakeRun:
    def __init__(self, crontab: str | None = None) -> None:
        self.crontab = crontab
        self.calls: list[list[str]] = []
        self.fail: dict[str, str] = {}

    def __call__(
        self, args: Sequence[str], stdin: str | None
    ) -> subprocess.CompletedProcess[str]:
        args = list(args)
        self.calls.append(args)
        joined = " ".join(args)
        if joined in self.fail:
            return subprocess.CompletedProcess(args, 1, "", self.fail[joined])
        if args[0] == "crontab" and args[-1] == "-l":
            if self.crontab is None:
                return subprocess.CompletedProcess(args, 1, "", "no crontab\n")
            return subprocess.CompletedProcess(args, 0, self.crontab, "")
        if args == ["crontab", "-"]:
            self.crontab = stdin
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun()
    monkeypatch.setattr(system_cli, "RUN", fake)
    return fake


@pytest.fixture
def unit_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "systemd"
    path.mkdir()
    monkeypatch.setattr(system_cli, "UNIT_DIRECTORY", path)
    return path


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A fake user database: only ``minecraft`` and ``root`` exist."""
    homes = tmp_path / "home"

    def getpwnam(name: str) -> pwd.struct_passwd:
        if name not in ("minecraft", "root"):
            raise KeyError(name)
        home = homes / name
        return pwd.struct_passwd((name, "x", 1000, 1000, "", str(home), "/bin/sh"))

    monkeypatch.setattr(pwd, "getpwnam", getpwnam)
    return homes


@pytest.fixture(autouse=True)
def mctl_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", [MCTL])


@pytest.fixture
def as_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 0)


@pytest.fixture
def as_user(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "geteuid", lambda: 1000)


def mctl(*args: str, env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(cli, ["system", *args], env=env)


def with_config(config: Path, *args: str) -> Result:
    return CliRunner().invoke(cli, ["--config", str(config), "system", *args])


def sudo(*args: str, user: str | None = "minecraft") -> Result:
    env = {"SUDO_USER": user} if user is not None else {"SUDO_USER": ""}
    return mctl(*args, env=env)


# --- install --systemd ---------------------------------------------------------


@pytest.mark.usefixtures("as_root")
def test_install_systemd(run: FakeRun, unit_dir: Path, homes: Path) -> None:
    (homes / "minecraft/.config/mctl").mkdir(parents=True)
    (homes / "minecraft/.config/mctl/config.toml").touch()

    result = sudo("install", "--systemd")

    assert result.exit_code == 0, result.output
    assert (unit_dir / "mctl@.service").read_text() == render_unit(Path(MCTL))
    assert run.calls == [
        ["systemctl", "daemon-reload"],
        ["systemctl", "enable", "mctl@minecraft.service"],
        ["crontab", "-u", "minecraft", "-l"],
    ]
    assert result.output.splitlines() == [
        f"Installed {unit_dir / 'mctl@.service'} and enabled mctl@minecraft.",
        "The server will start at boot and be saved at shutdown.",
        "To run it under systemd now, stop the server, then:"
        " sudo systemctl start mctl@minecraft",
    ]


@pytest.mark.usefixtures("as_root")
def test_install_systemd_warns_without_a_config(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    result = sudo("install", "--systemd")

    assert result.exit_code == 0
    assert (
        f"Warning: {homes}/minecraft/.config/mctl/config.toml doesn't exist yet;"
        " the unit reads minecraft's default config."
    ) in result.output


@pytest.mark.usefixtures("as_root")
def test_install_systemd_warns_about_the_old_cron_rule(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    run.crontab = "@reboot cd ~/server && screen -dmS mc ./run.sh\n"

    result = sudo("install", "--systemd")

    assert result.exit_code == 0
    assert (
        "Warning: minecraft's crontab also starts something at boot:"
        " @reboot cd ~/server && screen -dmS mc ./run.sh"
    ) in result.output
    assert "Remove it (crontab -e)" in result.output


@pytest.mark.usefixtures("as_root")
def test_install_systemd_user_option_wins(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    result = mctl("install", "--systemd", "--user", "minecraft", env={"SUDO_USER": "x"})

    assert result.exit_code == 0, result.output
    assert ["systemctl", "enable", "mctl@minecraft.service"] in run.calls


def test_install_systemd_needs_root(
    as_user: None, run: FakeRun, unit_dir: Path
) -> None:
    result = mctl("install", "--systemd")

    assert result.exit_code == 1
    assert f'this needs root: sudo "{MCTL}" system install --systemd' in result.output
    assert run.calls == []
    assert not (unit_dir / "mctl@.service").exists()


@pytest.mark.usefixtures("as_root")
@pytest.mark.parametrize("sudo_user", [None, "root"])
def test_install_systemd_refuses_root_as_the_server_user(
    run: FakeRun, unit_dir: Path, homes: Path, sudo_user: str | None
) -> None:
    result = sudo("install", "--systemd", user=sudo_user)

    assert result.exit_code == 1
    assert "say who runs the server with --user (it shouldn't be root)" in result.output
    assert run.calls == []


@pytest.mark.usefixtures("as_root")
def test_install_systemd_unknown_user(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    result = sudo("install", "--systemd", "--user", "nobody-here")

    assert result.exit_code == 1
    assert "there's no user named 'nobody-here'" in result.output
    assert run.calls == []


@pytest.mark.usefixtures("as_root")
def test_install_systemd_systemctl_fails(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    run.fail["systemctl daemon-reload"] = "Failed to connect to bus\n"

    result = sudo("install", "--systemd")

    assert result.exit_code == 1
    assert (
        "Error: systemctl daemon-reload failed: Failed to connect to bus"
        in result.output
    )


# --- uninstall --systemd -------------------------------------------------------


@pytest.mark.usefixtures("as_root")
def test_uninstall_systemd(run: FakeRun, unit_dir: Path, homes: Path) -> None:
    (unit_dir / "mctl@.service").write_text("unit")

    result = sudo("uninstall", "--systemd")

    assert result.exit_code == 0
    assert result.output == (
        f"Disabled mctl@minecraft and removed {unit_dir / 'mctl@.service'}.\n"
    )
    assert not (unit_dir / "mctl@.service").exists()


@pytest.mark.usefixtures("as_root")
def test_uninstall_systemd_when_not_installed(
    run: FakeRun, unit_dir: Path, homes: Path
) -> None:
    result = sudo("uninstall", "--systemd")

    assert result.exit_code == 0
    assert result.output == "The mctl systemd unit isn't installed.\n"
    assert run.calls == []


def test_uninstall_systemd_needs_root(as_user: None, run: FakeRun) -> None:
    result = mctl("uninstall", "--systemd")

    assert result.exit_code == 1
    assert "system uninstall --systemd" in result.output


@pytest.mark.usefixtures("as_root")
def test_uninstall_systemd_fails(run: FakeRun, unit_dir: Path, homes: Path) -> None:
    (unit_dir / "mctl@.service").write_text("unit")
    run.fail["systemctl disable mctl@minecraft.service"] = "nope\n"

    result = sudo("uninstall", "--systemd")

    assert result.exit_code == 1
    assert "systemctl disable mctl@minecraft.service failed: nope" in result.output


# --- install / uninstall --cron ------------------------------------------------


@pytest.fixture
def config(write_config: Callable[[str], Path], tmp_path: Path) -> Path:
    server = tmp_path / "server"
    return write_config(f'[server]\ndir = "{server}"\nstart_command = "./run.sh"\n')


@pytest.mark.usefixtures("as_user")
def test_install_cron(run: FakeRun, config: Path, tmp_path: Path) -> None:
    result = with_config(config, "install", "--cron")

    line = (
        f"@reboot {MCTL} --config {config} server start"
        f" >> {tmp_path / 'server/logs/mctl-boot.log'} 2>&1 {CRON_MARK}"
    )
    assert result.exit_code == 0, result.output
    assert run.crontab == f"{line}\n"
    assert result.output.splitlines() == [
        "Added to your crontab:",
        f"  {line}",
        "cron only starts the server; nothing saves it at shutdown.",
    ]


@pytest.mark.usefixtures("as_user")
def test_install_cron_uses_an_absolute_config_path(
    run: FakeRun, config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(config.parent)

    result = CliRunner().invoke(
        cli, ["--config", config.name, "system", "install", "--cron"]
    )

    assert result.exit_code == 0, result.output
    assert f"--config {config} " in (run.crontab or "")


@pytest.mark.usefixtures("as_user")
def test_install_cron_warns_about_the_old_rule(run: FakeRun, config: Path) -> None:
    run.crontab = "@reboot cd ~/server && ./run.sh\n"

    result = with_config(config, "install", "--cron")

    assert result.exit_code == 0
    assert (
        "Warning: your crontab also starts something at boot:"
        " @reboot cd ~/server && ./run.sh"
    ) in result.output


@pytest.mark.usefixtures("as_user")
def test_install_cron_needs_a_valid_config(run: FakeRun, tmp_path: Path) -> None:
    result = with_config(tmp_path / "missing.toml", "install", "--cron")

    assert result.exit_code == 2
    assert "No such file or directory" in result.output
    assert run.calls == []


def test_install_cron_refuses_root(as_root: None, run: FakeRun, config: Path) -> None:
    result = with_config(config, "install", "--cron")

    assert result.exit_code == 1
    assert "run 'mctl system install --cron' as the user who runs the server" in (
        result.output
    )
    assert run.calls == []


@pytest.mark.usefixtures("as_user")
def test_install_cron_crontab_fails(run: FakeRun, config: Path) -> None:
    run.fail["crontab -"] = "errors in crontab file\n"

    result = with_config(config, "install", "--cron")

    assert result.exit_code == 1
    assert "crontab - failed: errors in crontab file" in result.output


@pytest.mark.usefixtures("as_user")
def test_uninstall_cron(run: FakeRun) -> None:
    run.crontab = f"@daily backup\n@reboot x {CRON_MARK}\n"

    result = mctl("uninstall", "--cron")

    assert result.exit_code == 0
    assert result.output == "Removed the mctl @reboot line from your crontab.\n"
    assert run.crontab == "@daily backup\n"


@pytest.mark.usefixtures("as_user")
def test_uninstall_cron_when_absent(run: FakeRun) -> None:
    result = mctl("uninstall", "--cron")

    assert result.exit_code == 0
    assert result.output == "Your crontab has no mctl @reboot line.\n"


def test_uninstall_cron_refuses_root(as_root: None, run: FakeRun) -> None:
    result = mctl("uninstall", "--cron")

    assert result.exit_code == 1
    assert "run 'mctl system uninstall --cron' as the user" in result.output


# --- choosing a method ---------------------------------------------------------


@pytest.mark.parametrize("command", ["install", "uninstall"])
def test_a_method_is_required(command: str, run: FakeRun) -> None:
    result = mctl(command)

    assert result.exit_code == 2
    assert "Error: choose --systemd or --cron" in result.output
    assert run.calls == []


def test_help_mentions_shutdown() -> None:
    result = mctl("install", "--help")

    assert result.exit_code == 0
    assert "systemd also stops the server cleanly at shutdown" in result.output
    assert "--systemd" in result.output and "--cron" in result.output
