"""State shared by every command."""

import functools
from collections.abc import Callable
from functools import cached_property
from pathlib import Path
from typing import Any

import click

from mctl.config import ConfigError, Settings, load
from mctl.msmp import Msmp, MsmpError
from mctl.properties import load_properties
from mctl.rcon import Rcon, RconError


class ConfigFailed(click.ClickException):
    """A config error, reported with exit code 2."""

    exit_code = 2

    def __init__(self, error: ConfigError):
        lines = "\n".join(f" {message}" for message in error.messages)
        super().__init__(f"config error in {error.path}:\n{lines}")


def call(msmp: Msmp, method: str, params: dict[str, Any] | None = None) -> Any:
    """``msmp.call()``, with failures reported as ClickException."""
    try:
        return msmp.call(method, params)
    except MsmpError as e:
        raise click.ClickException(f"management API: {e}") from e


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

    def msmp_connector(self) -> Callable[[], Msmp]:
        """Check server.properties, then return a function that opens a connection.

        Unlike ``msmp()``, the function raises ``MsmpError`` and skips
        ``rpc.discover``, so it suits retrying while the server boots.
        """
        props = self.server_properties
        if props.get("management-server-enabled") != "true":
            raise click.ClickException(
                "the management API is off: set management-server-enabled=true"
                " in server.properties"
            )
        if props.get("management-server-tls-enabled", "true") != "false":
            raise click.ClickException(
                "mctl connects without TLS: set management-server-tls-enabled=false"
                " in server.properties"
            )
        port = props.get("management-server-port", "0")
        if not port.isdigit() or port == "0":
            raise click.ClickException(
                f"management-server-port is {port!r}: set a fixed port"
            )
        host = props.get("management-server-host") or "localhost"
        secret = props.get("management-server-secret", "")
        return functools.partial(Msmp.connect, host, int(port), secret)

    def msmp(self) -> Msmp:
        """Connect to MSMP and check it offers every method mctl needs."""
        connect = self.msmp_connector()
        try:
            msmp = connect()
        except MsmpError as e:
            raise click.ClickException(f"management API: {e}") from e
        try:
            missing = msmp.missing_methods()
        except MsmpError as e:
            msmp.close()
            raise click.ClickException(f"management API: {e}") from e
        if missing:
            msmp.close()
            raise click.ClickException(
                "the management API is missing "
                + ", ".join(sorted(missing))
                + "; mctl needs Minecraft 26.3 or newer"
            )
        return msmp
