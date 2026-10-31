"""``mctl server`` commands."""

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import click

from mctl.cli.state import AppState
from mctl.countdown import (
    Cancelled,
    cancel_on_signals,
    describe,
    parse_duration,
    run_countdown,
)
from mctl.doctor import Status, check_tls
from mctl.lifecycle import (
    REAL_CLOCK,
    Clock,
    LifecycleError,
    MsmpConnection,
    ServerControl,
)
from mctl.lock import LockError, server_lock
from mctl.msmp import MsmpCallError, MsmpError
from mctl.screen import Screen, ScreenError

CLOCK: Clock = REAL_CLOCK
"""The clock for countdowns and waits; tests swap in a fake."""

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


class Duration(click.ParamType[int, object]):
    """A ``--in`` value such as ``30m``, ``1h30m`` or ``45s``, as seconds."""

    name = "duration"

    def convert(
        self, value: object, param: click.Parameter | None, ctx: click.Context | None
    ) -> int:
        if isinstance(value, int):
            return value
        try:
            return parse_duration(str(value))
        except ValueError as e:
            self.fail(str(e), param, ctx)


@server_group.command()
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=180,
    show_default=True,
    help="Seconds to wait for the server to be ready.",
)
@click.pass_obj
def start(state: AppState, timeout: int) -> None:
    """Start the server in screen and wait until it's ready."""
    _preflight(state)
    with _locked(state, "server start"), _errors():
        _control(state).start(timeout)
    click.echo("Server started.")


@server_group.command()
@click.option("--in", "delay", type=Duration(), help="Count down first, e.g. 30m.")
@click.option(
    "--timeout",
    type=click.IntRange(min=1),
    default=60,
    show_default=True,
    help="Seconds to wait for the server to exit.",
)
@click.option(
    "--kill",
    is_flag=True,
    help="If it still hasn't exited, kill its screen session (unsaved work is lost).",
)
@click.pass_obj
def stop(state: AppState, delay: int | None, timeout: int, kill: bool) -> None:
    """Stop the server. It saves the world first."""
    control = _control(state)
    with _locked(state, _operation("server stop", delay)), _errors():
        if delay is not None:
            _require_running(control)
            _count_down(control.connect, delay, "stopping", "Stop")
        _stop(control, timeout, kill)
    click.echo("Server stopped.")


@server_group.command()
@click.option("--in", "delay", type=Duration(), help="Count down first, e.g. 30m.")
@click.option(
    "--stop-timeout",
    type=click.IntRange(min=1),
    default=60,
    show_default=True,
    help="Seconds to wait for the server to exit.",
)
@click.option(
    "--start-timeout",
    type=click.IntRange(min=1),
    default=180,
    show_default=True,
    help="Seconds to wait for it to be ready again.",
)
@click.option(
    "--kill",
    is_flag=True,
    help="If it doesn't exit, kill its screen session (unsaved work is lost).",
)
@click.pass_obj
def restart(
    state: AppState,
    delay: int | None,
    stop_timeout: int,
    start_timeout: int,
    kill: bool,
) -> None:
    """Stop the server, then start it again."""
    _preflight(state)  # don't stop a server that then can't start
    control = _control(state)
    with _locked(state, _operation("server restart", delay)), _errors():
        if delay is not None:
            _require_running(control)
            _count_down(control.connect, delay, "restarting", "Restart")
        _stop(control, stop_timeout, kill)
        control.start(start_timeout)
    click.echo("Server restarted.")


@server_group.command()
@click.pass_obj
def attach(state: AppState) -> None:
    """Open the server console. Detach with Ctrl-A D; Ctrl-C stops the server."""
    try:
        args = Screen(state.settings.server.screen_session).attach_args()
    except ScreenError as e:
        raise click.ClickException(str(e)) from e
    os.execvp(args[0], args)


def _control(state: AppState) -> ServerControl:
    server = state.settings.server
    return ServerControl(
        Screen(server.screen_session),
        state.msmp_connector(),
        server.dir,
        server.start_command,
        CLOCK,
    )


def _preflight(state: AppState) -> None:
    """Refuse settings that would stop the server from booting."""
    check = check_tls(state.server_properties)
    if check.status is Status.FAIL:
        raise click.ClickException(f"{check.name} {check.detail}")


def _require_running(control: ServerControl) -> None:
    if not control.screen.running():
        raise click.ClickException("the server isn't running")


def _stop(control: ServerControl, timeout: int, kill: bool) -> None:
    try:
        control.stop(timeout)
    except LifecycleError as e:
        if not (kill and control.screen.running()):
            raise
        click.echo(f"Warning: {e}; killing its screen session", err=True)
        control.kill()


def _count_down(
    connect: Callable[[], MsmpConnection], seconds: int, doing: str, noun: str
) -> None:
    def announce(remaining: int) -> None:
        message = f"Server {doing} in {describe(remaining)}"
        click.echo(message)
        _say(connect, message)

    try:
        with cancel_on_signals():
            run_countdown(seconds, announce, CLOCK)
    except Cancelled as e:
        _say(connect, f"{noun} cancelled")
        raise click.ClickException(f"{noun.lower()} {e}") from e


def _say(connect: Callable[[], MsmpConnection], text: str) -> None:
    """Announce ``text`` in game; a failure is a warning, not an abort."""
    try:
        with connect() as msmp:
            msmp.call(
                "minecraft:server/system_message",
                {"message": {"message": {"literal": text}, "overlay": False}},
            )
    except MsmpError as e:
        click.echo(f"Warning: couldn't announce in game: {e}", err=True)


def _operation(command: str, delay: int | None) -> str:
    return command if delay is None else f"{command} --in {describe(delay)}"


@contextmanager
def _locked(state: AppState, operation: str) -> Iterator[None]:
    try:
        with server_lock(state.settings.server.dir / ".mctl.lock", operation):
            yield
    except LockError as e:
        raise click.ClickException(str(e)) from e


@contextmanager
def _errors() -> Iterator[None]:
    """Report lifecycle and screen failures as ordinary command errors."""
    try:
        yield
    except (LifecycleError, ScreenError) as e:
        raise click.ClickException(str(e)) from e
