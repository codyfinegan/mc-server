import click

from mctl.cli.state import AppState, call


@click.command("say")
@click.argument("message", nargs=-1, required=True)
@click.pass_obj
def say_command(state: AppState, message: tuple[str, ...]) -> None:
    """Send MESSAGE to every player as a system message."""
    text = " ".join(message)
    with state.msmp() as msmp:
        sent = call(
            msmp,
            "minecraft:server/system_message",
            {"message": {"message": {"literal": text}, "overlay": False}},
        )
    # Broadcast reports sent=true even with nobody online; false means the
    # server refused the message
    if not sent:
        raise click.ClickException("the server didn't send the message")
