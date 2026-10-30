"""One mctl operation at a time per server, with ``fcntl.flock``.

The kernel releases a flock when its holder exists, however it exists (even ``kill -9``),
so there are no stale locks to clean up."""

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class LockError(Exception):
    """Another mctl command holds the lock."""


@contextmanager
def server_lock(path: Path, operation: str) -> Iterator[None]:
    """Hold the lock at ``path`` for the block, or fail if it's taken."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            holder = os.pread(fd, 200, 0).decode(errors="replace").strip()
            raise LockError(
                f"another mctl command is running ({holder or 'unknown'});"
                " try again when it finishes"
            ) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{operation}, pid {os.getpid()}\n".encode(), 0)
        yield
    finally:
        os.close(fd)
