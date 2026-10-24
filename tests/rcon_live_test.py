"""Checks against a real, running server. Run with ``uv run pytest -m live``.

Reads your mctl config ($MCTL_CONFIG, else ~/.config/mctl/config.toml).
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from mctl.cli.state import AppState
from mctl.config import find_config
from mctl.rcon import Rcon

pytestmark = pytest.mark.live


@pytest.fixture
def rcon() -> Iterator[Rcon]:
    env = os.environ.get("MCTL_CONFIG")
    state = AppState(find_config(Path(env) if env else None))
    with state.rcon() as rcon:
        yield rcon


def test_list(rcon: Rcon) -> None:
    assert "players online" in rcon.command("list")


def test_long_reply_arrives_whole(rcon: Rcon) -> None:
    reply = rcon.command("help")

    assert len(reply.encode()) > 4096
    assert reply.startswith("/advancement")
    assert reply.count("/") > 100


def test_several_commands_on_one_connection(rcon: Rcon) -> None:
    for _ in range(3):
        assert rcon.command("time query gametime").startswith("The game time is ")
