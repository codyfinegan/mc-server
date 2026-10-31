"""Start the server at boot: a systemd template unit, or a cron ``@reboot`` line.

The systemd unit is ``mctl@.service``, enabled per user as ``mctl@<user>``. It
runs ``mctl server start`` at boot and ``mctl server stop`` at shutdown, so the
world is saved before the machine goes down. The .deb will ship the same unit
in /usr/lib/systemd/system; until then ``install_unit`` writes it to /etc.

cron can only start the server: nothing stops it cleanly at shutdown.
"""

import shlex
import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

Run = Callable[[Sequence[str], str | None], subprocess.CompletedProcess[str]]

UNIT_NAME = "mctl@.service"
UNIT_DIR = Path("/etc/systemd/system")
CRON_MARK = "# mctl boot"


class BootError(Exception):
    """systemctl or crontab failed, or the setup isn't possible here."""


def run_command(
    args: Sequence[str], stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a command, capturing output; raises BootError if it's missing."""
    try:
        return subprocess.run(
            args, input=stdin, capture_output=True, text=True, check=False, timeout=60
        )
    except FileNotFoundError as e:
        raise BootError(f"{args[0]} isn't installed") from e
    except subprocess.TimeoutExpired as e:
        raise BootError(f"{' '.join(args)} timed out") from e


def render_unit(mctl: Path) -> str:
    """The template unit; ``%i`` is the user that runs the server."""
    return f"""\
[Unit]
Description=Minecraft server (mctl) for %i
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=%i
ExecStart={mctl} server start
ExecStop={mctl} server stop --timeout 120
TimeoutStartSec=300
TimeoutStopSec=180

[Install]
WantedBy=multi-user.target
"""


def install_unit(
    user: str, mctl: Path, run: Run = run_command, unit_dir: Path = UNIT_DIR
) -> Path:
    """Write the unit and enable it for ``user``. Needs root."""
    path = unit_dir / UNIT_NAME
    path.write_text(render_unit(mctl))
    path.chmod(0o644)
    _systemctl(run, "daemon-reload")
    _systemctl(run, "enable", f"mctl@{user}.service")
    return path


def uninstall_unit(
    user: str, run: Run = run_command, unit_dir: Path = UNIT_DIR
) -> bool:
    """Disable ``mctl@user`` and remove the unit. False if it wasn't installed."""
    path = unit_dir / UNIT_NAME
    if not path.exists():
        return False
    _systemctl(run, "disable", f"mctl@{user}.service")
    path.unlink()
    _systemctl(run, "daemon-reload")
    return True


def cron_line(mctl: Path, config: Path, log: Path) -> str:
    """cron runs the line with sh, so each path is shell-quoted."""
    mctl_, config_, log_ = (shlex.quote(str(path)) for path in (mctl, config, log))
    return f"@reboot {mctl_} --config {config_} server start >> {log_} 2>&1 {CRON_MARK}"


def read_crontab(run: Run = run_command, user: str | None = None) -> list[str]:
    """The crontab's lines; empty when there's no crontab yet."""
    result = run(["crontab", *_as(user), "-l"], None)
    if result.returncode != 0:
        if "no crontab" in result.stderr:
            return []
        raise BootError(f"crontab -l failed: {result.stderr.strip()}")
    return result.stdout.splitlines()


def install_cron(line: str, run: Run = run_command) -> None:
    """Add ``line``, replacing any earlier mctl boot line."""
    lines = [kept for kept in read_crontab(run) if not kept.endswith(CRON_MARK)]
    _write_crontab(run, [*lines, line])


def uninstall_cron(run: Run = run_command) -> bool:
    """Remove the mctl boot line. False if there wasn't one."""
    lines = read_crontab(run)
    kept = [line for line in lines if not line.endswith(CRON_MARK)]
    if kept == lines:
        return False
    _write_crontab(run, kept)
    return True


def other_reboot_lines(lines: Sequence[str]) -> list[str]:
    """Hand-made ``@reboot`` lines that look like they start the server."""
    return [
        line
        for line in lines
        if line.lstrip().startswith("@reboot")
        and not line.endswith(CRON_MARK)
        and any(hint in line for hint in ("mctl", "run.sh", "screen"))
    ]


def _systemctl(run: Run, *args: str) -> None:
    result = run(["systemctl", *args], None)
    if result.returncode != 0:
        raise BootError(f"systemctl {' '.join(args)} failed: {result.stderr.strip()}")


def _write_crontab(run: Run, lines: Sequence[str]) -> None:
    text = "".join(f"{line}\n" for line in lines)
    result = run(["crontab", "-"], text)
    if result.returncode != 0:
        raise BootError(f"crontab - failed: {result.stderr.strip()}")


def _as(user: str | None) -> list[str]:
    return [] if user is None else ["-u", user]
