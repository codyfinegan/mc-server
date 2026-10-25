import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fake_msmp import FakeMsmpServer
from fake_rcon import FakeRconServer

MINIMAL_TOML = """\
[server]
dir = "/srv/minecraft"
start_command = "./run.sh"
"""


@pytest.fixture
def minimal_toml() -> str:
    """The smallest valid config, for tests to extend."""
    return MINIMAL_TOML


@pytest.fixture
def write_config(tmp_path: Path) -> Callable[[str], Path]:
    """Return a function that writes TOML to tmp_path/config.toml."""

    def write(text: str) -> Path:
        path = tmp_path / "config.toml"
        path.write_text(text)
        return path

    return write


@pytest.fixture
def rcon_server() -> Iterator[FakeRconServer]:
    """A fake RCON server on a free localhost port, password ``secret``."""
    server = FakeRconServer()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture
def msmp_server() -> Iterator[FakeMsmpServer]:
    """A fake management server on a free localhost port."""
    server = FakeMsmpServer()
    server.start()
    yield server
    server.stop()
