"""Back up and restore with restic: a thin wrapper over its command line.

Facts this relies on (restic 0.18):

- Exit codes: 3 = snapshot saved but some files couldn't be read, 10 = no
  repository, 11 = locked by another restic, 12 = wrong password. With
  ``--json``, per-file errors and the fatal error are JSON lines on stderr.
- A snapshot stores paths as they were given. So mctl backs up ``ccs3`` from
  inside the server folder, never ``/srv/mc/ccs3``: the snapshot then holds
  ``/ccs3/region/...`` wherever the server lives, and one folder restores with
  ``latest:/ccs3/region``.
- ``forget`` keeps N *per host and path* unless told otherwise, so mctl filters
  by the world's tag and uses one group.
"""

import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Run = Callable[
    [Sequence[str], Mapping[str, str], Path | None], subprocess.CompletedProcess[str]
]

INCOMPLETE = 3
_FATAL = {
    10: "the repository doesn't exist yet; run 'mctl backup init'",
    11: "the repository is locked by another restic; try again when it finishes",
    12: "wrong password: check [restic] password_file",
}


class ResticError(Exception):
    """restic failed, or isn't installed."""


@dataclass(frozen=True)
class Retention:
    """restic's keep rules; restic applies every one that's set, together."""

    last: int | None = None
    daily: int | None = None
    weekly: int | None = None
    monthly: int | None = None

    def flags(self) -> list[str]:
        rules = (
            ("--keep-last", self.last),
            ("--keep-daily", self.daily),
            ("--keep-weekly", self.weekly),
            ("--keep-monthly", self.monthly),
        )
        return [part for flag, n in rules if n is not None for part in (flag, str(n))]


@dataclass(frozen=True)
class Snapshot:
    id: str
    short_id: str
    time: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class BackupResult:
    snapshot_id: str
    files_new: int
    files_changed: int
    files_unmodified: int
    bytes_added: int
    unreadable: tuple[str, ...]
    """Files restic couldn't read; the snapshot is saved without them."""


def run_restic(
    args: Sequence[str], env: Mapping[str, str], cwd: Path | None
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["restic", *args],
            env=env,
            cwd=cwd,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as e:
        raise ResticError("restic isn't installed (apt install restic)") from e


class Restic:
    def __init__(
        self, repository: str, password_file: Path, run: Run = run_restic
    ) -> None:
        self._env = {
            **os.environ,
            "RESTIC_REPOSITORY": repository,
            "RESTIC_PASSWORD_FILE": str(password_file),
        }
        self._run = run

    def init(self) -> None:
        try:
            self._call(["init", "--json"])
        except ResticError as e:
            if "already exists" in str(e):
                raise ResticError("the repository is already initialised") from e
            raise

    def backup(self, folder: Path, tags: Sequence[str]) -> BackupResult:
        """Back up ``folder``; inside the snapshot it is ``/<folder name>``."""
        tag_flags = [part for tag in tags for part in ("--tag", tag)]
        result = self._call(
            ["backup", "--json", *tag_flags, folder.name],
            allowed={INCOMPLETE},
            cwd=folder.parent,
        )
        summary = next(
            (
                m
                for m in _json_lines(result.stdout)
                if m.get("message_type") == "summary"
            ),
            None,
        )
        if summary is None:
            raise ResticError("restic backup didn't report a summary")
        return BackupResult(
            snapshot_id=summary["snapshot_id"],
            files_new=summary["files_new"],
            files_changed=summary["files_changed"],
            files_unmodified=summary["files_unmodified"],
            bytes_added=summary["data_added"],
            unreadable=tuple(
                m["item"]
                for m in _json_lines(result.stderr)
                if m.get("message_type") == "error" and "item" in m
            ),
        )

    def snapshots(self, tag: str) -> list[Snapshot]:
        result = self._call(["snapshots", "--json", "--tag", tag])
        return [
            Snapshot(s["id"], s["short_id"], s["time"], tuple(s.get("tags") or ()))
            for s in json.loads(result.stdout or "[]")
        ]

    def forget(self, tag: str, retention: Retention) -> int:
        """Forget snapshots of ``tag`` beyond ``retention``; returns how many."""
        flags = retention.flags()
        if not flags:
            raise ResticError("no keep rule is set, so nothing would be kept")
        result = self._call(
            ["forget", "--json", "--tag", tag, "--group-by", "", *flags]
        )
        groups = json.loads(result.stdout or "[]")
        return sum(len(group.get("remove") or ()) for group in groups)

    def prune(self) -> None:
        self._call(["prune"])

    def check(self) -> None:
        self._call(["check"])

    def restore(self, snapshot: str, target: Path, inside: str | None = None) -> None:
        """Restore ``snapshot`` (or the folder ``inside`` it) into ``target``."""
        source = snapshot if inside is None else f"{snapshot}:{inside}"
        self._call(["restore", source, "--target", str(target)])

    def _call(
        self,
        args: list[str],
        allowed: frozenset[int] | set[int] = frozenset(),
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        result = self._run(args, self._env, cwd)
        if result.returncode == 0 or result.returncode in allowed:
            return result
        reason = _FATAL.get(result.returncode) or _last_error(result.stderr)
        raise ResticError(f"restic {args[0]} failed: {reason}")


def _json_lines(text: str) -> list[dict[str, Any]]:
    messages = []
    for line in text.splitlines():
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            messages.append(message)
    return messages


def _last_error(stderr: str) -> str:
    for message in reversed(_json_lines(stderr)):
        if message.get("message_type") == "exit_error":
            return str(message.get("message", "")).removeprefix("Fatal: ")
    lines = [line for line in stderr.splitlines() if line.strip()]
    return lines[-1].removeprefix("Fatal: ") if lines else "unknown error"
