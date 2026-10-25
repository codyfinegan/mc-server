"""Checks against a real, running server. Run with ``uv run pytest -m live``.

Reads your mctl config ($MCTL_CONFIG, else ~/.config/mctl/config.toml); the
server needs the management API on, with TLS off.
"""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from mctl.cli.state import AppState
from mctl.config import find_config
from mctl.msmp import Msmp, MsmpCallError

pytestmark = pytest.mark.live


@pytest.fixture
def msmp() -> Iterator[Msmp]:
    env = os.environ.get("MCTL_CONFIG")
    state = AppState(find_config(Path(env) if env else None))
    with state.msmp() as msmp:
        yield msmp


def test_server_offers_every_required_method(msmp: Msmp) -> None:
    assert msmp.missing_methods() == set()


def test_status(msmp: Msmp) -> None:
    status = msmp.call("minecraft:server/status")

    assert status["started"] is True
    assert status["version"]["name"]


def test_players_is_a_list(msmp: Msmp) -> None:
    assert isinstance(msmp.call("minecraft:players"), list)


def test_unknown_method(msmp: Msmp) -> None:
    with pytest.raises(MsmpCallError) as exc:
        msmp.call("minecraft:mctl/does-not-exist")

    assert exc.value.code == -32601


def test_save_then_saved_notification(msmp: Msmp) -> None:
    assert msmp.call("minecraft:server/save", {"flush": True}) is True
    assert msmp.wait_for("minecraft:notification/server/saved", timeout=30) is None
