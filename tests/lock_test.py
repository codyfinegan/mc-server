import fcntl
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from mctl.lock import LockError, server_lock

HOLDER = """
import sys, time
from pathlib import Path
from mctl.lock import server_lock

with server_lock(Path(sys.argv[1]), sys.argv[2]):
    print("holding", flush=True)
    time.sleep(float(sys.argv[3]))
"""


@pytest.fixture
def lock_path(tmp_path: Path) -> Path:
    return tmp_path / ".mctl.lock"


def hold_in_another_process(
    lock_path: Path, operation: str, seconds: float = 30
) -> subprocess.Popen[str]:
    """Start a process that takes the lock, and wait until it has it."""
    process = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(lock_path), operation, str(seconds)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    assert process.stdout.readline() == "holding\n"
    return process


@pytest.fixture
def holder(lock_path: Path) -> Iterator[subprocess.Popen[str]]:
    process = hold_in_another_process(lock_path, "server restart --in 30m")
    yield process
    process.kill()
    process.wait()


def test_free_lock_records_the_operation(lock_path: Path) -> None:
    with server_lock(lock_path, "server stop"):
        assert lock_path.read_text() == f"server stop, pid {os.getpid()}\n"


def test_replaces_the_previous_holders_note(lock_path: Path) -> None:
    lock_path.write_text("backup create --a-much-longer-note, pid 1\n")

    with server_lock(lock_path, "server stop"):
        assert lock_path.read_text() == f"server stop, pid {os.getpid()}\n"


def test_refused_while_another_process_holds_it(
    lock_path: Path, holder: subprocess.Popen[str]
) -> None:
    with pytest.raises(LockError) as exc, server_lock(lock_path, "server stop"):
        pytest.fail("should not get the lock")

    assert str(exc.value) == (
        f"another mctl command is running (server restart --in 30m, pid {holder.pid});"
        " try again when it finishes"
    )


def test_refusal_leaves_the_holders_note(
    lock_path: Path, holder: subprocess.Popen[str]
) -> None:
    with pytest.raises(LockError), server_lock(lock_path, "server stop"):
        pass

    assert lock_path.read_text() == f"server restart --in 30m, pid {holder.pid}\n"


def test_freed_when_the_holder_is_killed(lock_path: Path) -> None:
    process = hold_in_another_process(lock_path, "backup create")
    process.send_signal(signal.SIGKILL)
    process.wait()

    with server_lock(lock_path, "server stop"):
        assert lock_path.read_text().startswith("server stop")


def test_freed_when_the_holder_exits(lock_path: Path) -> None:
    process = hold_in_another_process(lock_path, "backup create", seconds=0)
    assert process.wait() == 0

    with server_lock(lock_path, "server stop"):
        pass


def test_freed_after_the_block(lock_path: Path) -> None:
    with server_lock(lock_path, "first"):
        pass

    with server_lock(lock_path, "second"):
        assert lock_path.read_text().startswith("second")


def test_freed_when_the_block_raises(lock_path: Path) -> None:
    with pytest.raises(RuntimeError), server_lock(lock_path, "first"):
        raise RuntimeError("boom")

    with server_lock(lock_path, "second"):
        pass


def test_refused_within_the_same_process(lock_path: Path) -> None:
    with server_lock(lock_path, "outer"):
        with pytest.raises(LockError, match=r"\(outer, pid \d+\)"):
            with server_lock(lock_path, "inner"):
                pass


def test_holder_that_has_not_written_yet(lock_path: Path) -> None:
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)

        with pytest.raises(LockError, match=r"running \(unknown\)"):
            with server_lock(lock_path, "server stop"):
                pass
    finally:
        os.close(fd)


def test_file_is_kept_afterwards(lock_path: Path) -> None:
    with server_lock(lock_path, "server stop"):
        pass

    assert lock_path.exists()


def test_new_file_mode(lock_path: Path) -> None:
    umask = os.umask(0)
    os.umask(umask)

    with server_lock(lock_path, "server stop"):
        pass

    assert lock_path.stat().st_mode & 0o777 == 0o644 & ~umask


def test_missing_folder_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        with server_lock(tmp_path / "missing" / ".mctl.lock", "server stop"):
            pass
