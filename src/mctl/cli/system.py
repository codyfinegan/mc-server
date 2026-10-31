"""``mctl system`` commands: start the server when the machine boots."""

import os
import pwd
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import click

from mctl.boot import (
    UNIT_DIR,
    BootError,
    Run,
    cron_line,
    install_cron,
    install_unit,
    other_reboot_lines,
    read_crontab,
    run_command,
    uninstall_cron,
    uninstall_unit,
)
from mctl.cli.state import AppState

RUN: Run = run_command
"""Runs systemctl and crontab; tests swap in a fake."""

UNIT_DIRECTORY: Path = UNIT_DIR


def method_options[F: Callable[..., Any]](function: F) -> F:
    """The shared ``--systemd`` / ``--cron`` choice."""
    function = click.option(
        "--cron", "method", flag_value="cron", help="Use a crontab @reboot line."
    )(function)
    return click.option(
        "--systemd",
        "method",
        flag_value="systemd",
        help="Use the mctl@<user> systemd unit (run with sudo).",
    )(function)


@click.group("system")
def system_group() -> None:
    """Start the server when the machine boots."""


@system_group.command()
@method_options
@click.option(
    "--user", help="Who runs the server (systemd). Default: whoever ran sudo."
)
@click.pass_obj
def install(state: AppState, method: str | None, user: str | None) -> None:
    """Start the server at boot, with systemd or cron.

    systemd also stops the server cleanly at shutdown; cron only starts it.
    """
    try:
        if method == "systemd":
            _install_systemd(user)
        elif method == "cron":
            _install_cron(state)
        else:
            raise click.UsageError("choose --systemd or --cron")
    except BootError as e:
        raise click.ClickException(str(e)) from e


@system_group.command()
@method_options
@click.option(
    "--user", help="Whose unit to disable (systemd). Default: whoever ran sudo."
)
def uninstall(method: str | None, user: str | None) -> None:
    """Stop starting the server at boot."""
    try:
        if method == "systemd":
            name = _target_user(user, "uninstall")
            removed = uninstall_unit(name, RUN, UNIT_DIRECTORY)
            click.echo(
                f"Disabled mctl@{name} and removed {UNIT_DIRECTORY / 'mctl@.service'}."
                if removed
                else "The mctl systemd unit isn't installed."
            )
        elif method == "cron":
            _refuse_root("uninstall --cron")
            removed = uninstall_cron(RUN)
            click.echo(
                "Removed the mctl @reboot line from your crontab."
                if removed
                else "Your crontab has no mctl @reboot line."
            )
        else:
            raise click.UsageError("choose --systemd or --cron")
    except BootError as e:
        raise click.ClickException(str(e)) from e


def _install_systemd(user: str | None) -> None:
    name = _target_user(user, "install")
    home = Path(pwd.getpwnam(name).pw_dir)
    path = install_unit(name, _mctl(), RUN, UNIT_DIRECTORY)
    click.echo(f"Installed {path} and enabled mctl@{name}.")
    click.echo("The server will start at boot and be saved at shutdown.")
    if not (home / ".config/mctl/config.toml").exists():
        click.echo(
            f"Warning: {home}/.config/mctl/config.toml doesn't exist yet;"
            f" the unit reads {name}'s default config.",
            err=True,
        )
    _warn_about(other_reboot_lines(read_crontab(RUN, user=name)), f"{name}'s")
    click.echo(
        f"To run it under systemd now, stop the server, then:"
        f" sudo systemctl start mctl@{name}"
    )


def _install_cron(state: AppState) -> None:
    _refuse_root("install --cron")
    settings = state.settings
    log = settings.server.dir / "logs" / "mctl-boot.log"
    line = cron_line(_mctl(), state.config_path.absolute(), log)
    install_cron(line, RUN)
    click.echo("Added to your crontab:")
    click.echo(f"  {line}")
    click.echo("cron only starts the server; nothing saves it at shutdown.")
    _warn_about(other_reboot_lines(read_crontab(RUN)), "your")


def _target_user(user: str | None, action: str) -> str:
    if os.geteuid() != 0:
        raise click.ClickException(
            f'this needs root: sudo "{_mctl()}" system {action} --systemd'
        )
    name = user or os.environ.get("SUDO_USER")
    if not name or name == "root":
        raise click.ClickException(
            "say who runs the server with --user (it shouldn't be root)"
        )
    try:
        pwd.getpwnam(name)
    except KeyError:
        raise click.ClickException(f"there's no user named {name!r}") from None
    return name


def _refuse_root(action: str) -> None:
    if os.geteuid() == 0:
        raise click.ClickException(
            f"run 'mctl system {action}' as the user who runs the server, not root"
        )


def _warn_about(lines: list[str], owner: str) -> None:
    for line in lines:
        click.echo(
            f"Warning: {owner} crontab also starts something at boot: {line}\n"
            "  Remove it (crontab -e) so the server isn't started twice.",
            err=True,
        )


def _mctl() -> Path:
    """This mctl, by absolute path: sudo and cron don't have ~/.local/bin."""
    return Path(sys.argv[0]).absolute()
