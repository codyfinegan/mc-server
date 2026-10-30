"""Countdowns before a timed stop or restart, so players get warnings.

The countdown runs in the foreground. Ctrl-C, SIGHUP (the SSH session dropped) and SIGTERM all cancel
it in the same way, so a lost terminal can never leave a half-done restart:
The caller announces the cancel and changes nothing."""

import re
import signal
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from types import FrameType

from mctl.lifecycle import REAL_CLOCK, Clock

DEFAULT_MARKS = (3600, 1800, 900, 600, 300, 120, 60, 30, 10, 5, 4, 3, 2, 1)
"""Seconds-remaining points to announce at, after the opening announcement."""

CANCEL_SIGNALS = (signal.SIGINT, signal.SIGHUP, signal.SIGTERM)

_DURATION = re.compile(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?")


class Cancelled(Exception):
    """The countdown was interrupted by a signal; nothing should happen next."""

    def __init__(self, signal_name: str) -> None:
        super().__init__(f"cancelled by {signal_name}")
        self.signal_name = signal_name


def parse_duration(text: str) -> int:
    """``"30m"``, ``"`1h30m"``, ``"45s"`` -> seconds. A unit is required."""
    match = _DURATION.fullmatch(text.strip().lower())
    if not text.strip() or match is None:
        raise ValueError(f"{text!r} isn't a duration; use e.g. 30m, 1h30m or 45s")
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    total = hours * 3600 + minutes * 60 + seconds
    if total == 0:
        raise ValueError("the duration must be more than 0")
    return total


def describe(seconds: int) -> str:
    """``5400`` -> ``"1 hour 30 minutes"``."""
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    parts = [
        f"{count} {unit}{'' if count == 1 else 's'}"
        for count, unit in ((hours, "hour"), (minutes, "minute"), (secs, "second"))
        if count
    ]
    return " ".join(parts) or "0 seconds"


def schedule(total: int, marks: Sequence[int] = DEFAULT_MARKS) -> list[int]:
    """When to announce, as seconds remaining: the start, then each mark below it."""
    return [total, *sorted((mark for mark in marks if mark < total), reverse=True)]


def run_countdown(
    total: int,
    announce: Callable[[int], None],
    clock: Clock = REAL_CLOCK,
    marks: Sequence[int] = DEFAULT_MARKS,
) -> None:
    """Call ``announce(remaining)`` at each scheduled point, then wait out the rest.
    Waits are measured from one deadline, so slow announcements don't add drift."""
    deadline = clock.now() + total
    for remaining in schedule(total, marks):
        wait = deadline - remaining - clock.now()
        if wait > 0:
            clock.sleep(wait)
        announce(remaining)
    rest = deadline - clock.now()
    if rest > 0:
        clock.sleep(rest)


@contextmanager
def cancel_on_signals(
    signals: Sequence[signal.Signals] = CANCEL_SIGNALS,
) -> Iterator[None]:
    """Turn the given signals into ``Cancelled`` while the block runs"""

    def handler(signum: int, frame: FrameType | None) -> None:
        raise Cancelled(signal.Signals(signum).name)

    previous = {sig: signal.signal(sig, handler) for sig in signals}
    try:
        yield
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)
