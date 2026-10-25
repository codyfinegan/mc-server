"""``mctl players`` commands."""

import click

from mctl.cli.state import AppState, call


@click.group("players")
def players_group() -> None:
    """See and manage who's on the server."""


@players_group.command("list")
@click.pass_obj
def list_players(state: AppState) -> None:
    """List the players online, one per line."""
    with state.msmp() as msmp:
        players = call(msmp, "minecraft:players")
    if not players:
        click.echo("No players online.")
        return
    for name in sorted((player["name"] for player in players), key=str.lower):
        click.echo(name)
