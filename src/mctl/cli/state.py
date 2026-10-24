"""State shared by every command."""

from functools import cached_property
from pathlib import Path

import click

from mctl.config import ConfigError, Settings, load
from mctl.properties import load_properties
from mctl.rcon import Rcon, RconError


class ConfigFailed(click.ClickException):
    """A config error, reported with exit code 2."""

    exit_code = 2

    def __init__(self, error: ConfigError):
        lines = "\n".join(f" {message}" for message in error.messages)
        super().__init__(f"config error in {error.path}:\n{lines}")


class AppState:
    """Holds the config path; loads settings the first time a command needs them"""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path

    @cached_property
    def settings(self) -> Settings:
        try:
            return load(self.config_path)
        except ConfigError as e:
            raise ConfigFailed(e) from e

    @cached_property
    def server_properties(self) -> dict[str, str]:
        path = self.settings.server.dir / "server.properties"
        try:
            return load_properties(path)
        except OSError as e:
            raise click.ClickException(f"can't read {path}: {e.strerror}") from e

    def rcon(self) -> Rcon:
        """Connect to RCON using the port and password in server.properties."""
        props = self.server_properties
        if props.get("enable-rcon") != "true":
            raise click.ClickException(
                "RCON is off: set enable-rcon=true in server.properties"
            )
        port = props.get("rcon.port", "25575")
        if not port.isdigit():
            raise click.ClickException(f"rcon.port is {port!r}, not a port number")
        host = props.get("server-ip") or "localhost"
        try:
            return Rcon.connect(host, int(port), props.get("rcon.password", ""))
        except RconError as e:
            raise click.ClickException(f"RCON: {e}") from e
