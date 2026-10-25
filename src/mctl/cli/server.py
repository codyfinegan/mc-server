import click

from mctl.cli.state import AppState
from mctl.msmp import MsmpCallError, MsmpError

NOT_INITIALISED = -32600
"""JSON-RPC error the server returns until it has finished early startup"""


@click.group("server")
def server_group() -> None:
    """Start, stop and inspect the server."""


@server_group.command()
@click.pass_obj
def status(state: AppState) -> None:
    """Show whether the server is up, its version and who's online."""
    with state.msmp() as msmp:
        try:
            result = msmp.call("minecraft:server/status")
        except MsmpCallError as e:
            if e.code != NOT_INITIALISED:
                raise click.ClickException(f"management API: {e}") from e
            click.echo("Status: starting (loading mods)")
            return
        except MsmpError as e:
            raise click.ClickException(f"management API: {e}") from e

    version = result.get("version", {})
    players = [player["name"] for player in result.get("players", [])]
    click.echo(f"Status: {'running' if result.get('started') else 'starting'}")
    click.echo(
        f"Version: {version.get('name', '?')} (protocol {version.get('protocol', '?')})"
    )
    click.echo(f"Players: {_players_line(players)}")


def _players_line(names: list[str]) -> str:
    if not names:
        return "none online"
    return f"{len(names)} online: {', '.join(sorted(names, key=str.lower))}"
