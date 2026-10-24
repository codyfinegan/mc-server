"""``mctl run``."""

import click

from mctl.cli.state import AppState
from mctl.rcon import RconError


@click.command("run", context_settings={"ignore_unknown_options": True})
@click.argument("command", nargs=-1, required=True)
@click.pass_obj
def run_command(state: AppState, command: tuple[str, ...]) -> None:
    """Run a console COMMAND over RCON and print the reply.

    The server reports command errors as ordinary text, so this exits 0
    whenever the server replied.

    \b
    Example:
        mctl run time query gametime
    """
    with state.rcon() as rcon:
        try:
            reply = rcon.command(" ".join(command))
        except RconError as e:
            raise click.ClickException(f"RCON: {e}") from e
        if reply:
            click.echo(reply)
