import os
import signal
from collections.abc import Callable

import pytest

from mctl.countdown import (
    CANCEL_SIGNALS,
    DEFAULT_MARKS,
    Cancelled,
    cancel_on_signals,
    describe,
    parse_duration,
    run_countdown,
    schedule,
)
from mctl.lifecycle import Clock


class FakeClock:
    """Time that moves only when something sleeps (or a test pushes it on)."""

    def __init__(self, start: float = 1000.0) -> None:
        self.time = start
        self.slept: list[float] = []

    def now(self) -> float:
        return self.time

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.time += seconds

    def clock(self) -> Clock:
        return Clock(now=self.now, sleep=self.sleep)


def recorder(clock: FakeClock) -> tuple[list[tuple[int, float]], Callable[[int], None]]:
    """An ``announce`` that records (remaining, time) pairs."""
    calls: list[tuple[int, float]] = []
    return calls, lambda remaining: calls.append((remaining, clock.time))


# --- parse_duration ------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("30m", 1800),
        ("1h30m", 5400),
        ("1h30m15s", 5415),
        ("1h15s", 3615),
        ("45s", 45),
        ("2h", 7200),
        ("90m", 5400),
        (" 10M ", 600),
        ("1H", 3600),
    ],
)
def test_parse_duration(text: str, seconds: int) -> None:
    assert parse_duration(text) == seconds


@pytest.mark.parametrize(
    "text", ["30", "", "  ", "m", "1m30", "-5m", "1.5h", "30 m", "5m1h", "1d", "m5"]
)
def test_parse_duration_rejects(text: str) -> None:
    with pytest.raises(ValueError) as exc:
        parse_duration(text)

    assert str(exc.value) == (f"{text!r} isn't a duration; use e.g. 30m, 1h30m or 45s")


@pytest.mark.parametrize("text", ["0s", "0m", "0h0m0s"])
def test_parse_duration_rejects_zero(text: str) -> None:
    with pytest.raises(ValueError, match="the duration must be more than 0"):
        parse_duration(text)


# --- describe ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "text"),
    [
        (5400, "1 hour 30 minutes"),
        (3600, "1 hour"),
        (7200, "2 hours"),
        (3661, "1 hour 1 minute 1 second"),
        (120, "2 minutes"),
        (61, "1 minute 1 second"),
        (59, "59 seconds"),
        (1, "1 second"),
        (0, "0 seconds"),
    ],
)
def test_describe(seconds: int, text: str) -> None:
    assert describe(seconds) == text


# --- schedule ------------------------------------------------------------------


def test_schedule_30_minutes() -> None:
    assert schedule(1800) == [1800, 900, 600, 300, 120, 60, 30, 10, 5, 4, 3, 2, 1]


def test_schedule_starts_with_the_total_off_the_marks() -> None:
    assert schedule(75) == [75, 60, 30, 10, 5, 4, 3, 2, 1]


def test_schedule_does_not_repeat_a_mark_equal_to_the_total() -> None:
    assert schedule(60) == [60, 30, 10, 5, 4, 3, 2, 1]


def test_schedule_shorter_than_every_mark() -> None:
    assert schedule(1, marks=(10, 5)) == [1]


def test_schedule_sorts_custom_marks() -> None:
    assert schedule(100, marks=(5, 60, 30)) == [100, 60, 30, 5]


def test_default_marks_count_down() -> None:
    assert list(DEFAULT_MARKS) == sorted(DEFAULT_MARKS, reverse=True)
    assert DEFAULT_MARKS[-1] == 1


# --- run_countdown -------------------------------------------------------------


def test_announces_on_time_then_waits_out_the_end() -> None:
    clock = FakeClock()
    calls, announce = recorder(clock)

    run_countdown(10, announce, clock.clock(), marks=(5, 1))

    assert calls == [(10, 1000.0), (5, 1005.0), (1, 1009.0)]
    assert clock.slept == [5.0, 4.0, 1.0]
    assert clock.time == 1010.0


def test_finishes_exactly_at_the_deadline() -> None:
    clock = FakeClock()
    _, announce = recorder(clock)

    run_countdown(1800, announce, clock.clock())

    assert clock.time == 2800.0
    assert sum(clock.slept) == 1800.0


def test_slow_announcements_do_not_add_drift() -> None:
    clock = FakeClock()
    calls: list[tuple[int, float]] = []

    def slow(remaining: int) -> None:
        calls.append((remaining, clock.time))
        clock.time += 0.4  # e.g. reconnecting to send the message

    run_countdown(10, slow, clock.clock(), marks=(5, 1))

    assert calls == [(10, 1000.0), (5, 1005.0), (1, 1009.0)]
    assert clock.time == 1010.0


def overrunning(clock: FakeClock, by: float) -> tuple[list[int], Callable[[int], None]]:
    """An ``announce`` whose first call takes ``by`` seconds."""
    calls: list[int] = []

    def announce(remaining: int) -> None:
        calls.append(remaining)
        if len(calls) == 1:
            clock.time += by

    return calls, announce


def test_announcement_slower_than_the_gap_skips_the_wait() -> None:
    clock = FakeClock()
    calls, announce = overrunning(clock, by=2.5)  # past the 2 and 1 marks

    run_countdown(3, announce, clock.clock(), marks=(2, 1))

    assert calls == [3, 2, 1]
    assert clock.slept == [0.5]  # only what's left until the deadline
    assert clock.time == 1003.0


def test_announcement_past_the_deadline_skips_the_final_wait() -> None:
    clock = FakeClock()
    calls, announce = overrunning(clock, by=3.5)

    run_countdown(3, announce, clock.clock(), marks=(2, 1))

    assert calls == [3, 2, 1]
    assert clock.slept == []
    assert clock.time == 1003.5


def test_short_countdown_announces_once() -> None:
    clock = FakeClock()
    calls, announce = recorder(clock)

    run_countdown(1, announce, clock.clock())

    assert calls == [(1, 1000.0)]
    assert clock.slept == [1.0]


def test_announce_error_stops_the_countdown() -> None:
    clock = FakeClock()

    def broken(remaining: int) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        run_countdown(10, broken, clock.clock(), marks=(5,))

    assert clock.slept == []


# --- cancel_on_signals ---------------------------------------------------------


@pytest.mark.parametrize("sig", CANCEL_SIGNALS, ids=lambda sig: sig.name)
def test_signal_cancels(sig: signal.Signals) -> None:
    with pytest.raises(Cancelled) as exc, cancel_on_signals():
        os.kill(os.getpid(), sig)
        signal.sigtimedwait([], 0)  # give Python a chance to run the handler

    assert exc.value.signal_name == sig.name
    assert str(exc.value) == f"cancelled by {sig.name}"


def test_cancels_a_running_countdown() -> None:
    clock = FakeClock()
    calls: list[int] = []

    def announce(remaining: int) -> None:
        calls.append(remaining)
        if remaining == 5:
            os.kill(os.getpid(), signal.SIGHUP)

    with pytest.raises(Cancelled), cancel_on_signals():
        run_countdown(10, announce, clock.clock(), marks=(5, 1))

    assert calls == [10, 5]


def test_handlers_restored_after_the_block() -> None:
    before = {sig: signal.getsignal(sig) for sig in CANCEL_SIGNALS}

    with cancel_on_signals():
        assert all(signal.getsignal(sig) != before[sig] for sig in CANCEL_SIGNALS)

    assert {sig: signal.getsignal(sig) for sig in CANCEL_SIGNALS} == before


def test_handlers_restored_after_cancel() -> None:
    before = signal.getsignal(signal.SIGTERM)

    with pytest.raises(Cancelled), cancel_on_signals():
        os.kill(os.getpid(), signal.SIGTERM)
        signal.sigtimedwait([], 0)

    assert signal.getsignal(signal.SIGTERM) == before


def test_only_the_given_signals() -> None:
    before_int = signal.getsignal(signal.SIGINT)

    with cancel_on_signals([signal.SIGUSR1]):
        assert signal.getsignal(signal.SIGINT) == before_int
        with pytest.raises(Cancelled, match="SIGUSR1"):
            os.kill(os.getpid(), signal.SIGUSR1)
            signal.sigtimedwait([], 0)
