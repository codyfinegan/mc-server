import json
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from mctl.restic import (
    BackupResult,
    Restic,
    ResticError,
    Retention,
    Snapshot,
    run_restic,
)

SUMMARY = {
    "message_type": "summary",
    "files_new": 2,
    "files_changed": 1,
    "files_unmodified": 30,
    "data_added": 4096,
    "snapshot_id": "7c6c7359c1125f83",
}


def exit_error(code: int, message: str) -> str:
    return json.dumps({"message_type": "exit_error", "code": code, "message": message})


class FakeRun:
    """Plays back one scripted result per restic call, and records the calls."""

    def __init__(self, *results: tuple[int, str, str]) -> None:
        self.results = list(results)
        self.calls: list[tuple[list[str], dict[str, str], Path | None]] = []

    def __call__(
        self, args: Sequence[str], env: Mapping[str, str], cwd: Path | None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(args), dict(env), cwd))
        code, stdout, stderr = self.results.pop(0) if self.results else (0, "", "")
        return subprocess.CompletedProcess(list(args), code, stdout, stderr)

    @property
    def args(self) -> list[list[str]]:
        return [args for args, _, _ in self.calls]


def restic(*results: tuple[int, str, str]) -> tuple[Restic, FakeRun]:
    run = FakeRun(*results)
    return Restic("s3:example/bucket", Path("/home/m/.config/mctl/pw"), run), run


# --- environment ---------------------------------------------------------------


def test_repository_and_password_go_in_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_PROFILE", "minecraft")
    r, run = restic()

    r.check()

    _, env, _ = run.calls[0]
    assert env["RESTIC_REPOSITORY"] == "s3:example/bucket"
    assert env["RESTIC_PASSWORD_FILE"] == "/home/m/.config/mctl/pw"
    assert env["AWS_PROFILE"] == "minecraft"  # credentials still reach restic


# --- errors --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "message"),
    [
        (10, "the repository doesn't exist yet; run 'mctl backup init'"),
        (11, "the repository is locked by another restic; try again when it finishes"),
        (12, "wrong password: check [restic] password_file"),
    ],
)
def test_known_exit_codes(code: int, message: str) -> None:
    r, _ = restic((code, "", exit_error(code, "Fatal: something technical")))

    with pytest.raises(ResticError) as exc:
        r.snapshots("world:ccs3")

    assert str(exc.value) == f"restic snapshots failed: {message}"


def test_other_failure_uses_restics_json_message() -> None:
    r, _ = restic((1, "", exit_error(1, "Fatal: no matching ID found for prefix x")))

    with pytest.raises(ResticError) as exc:
        r.restore("x", Path("/tmp/out"))

    assert str(exc.value) == "restic restore failed: no matching ID found for prefix x"


def test_other_failure_uses_the_last_stderr_line() -> None:
    r, _ = restic((1, "", "loading indexes...\nFatal: disk full\n\n"))

    with pytest.raises(ResticError, match="restic prune failed: disk full$"):
        r.prune()


def test_failure_with_only_non_fatal_json_on_stderr() -> None:
    stderr = json.dumps({"message_type": "error", "error": {"message": "x"}})
    r, _ = restic((1, "", stderr + "\n"))

    with pytest.raises(ResticError) as exc:
        r.check()

    assert str(exc.value) == f"restic check failed: {stderr}"


def test_failure_with_no_message() -> None:
    r, _ = restic((1, "", ""))

    with pytest.raises(ResticError, match="restic check failed: unknown error$"):
        r.check()


def test_restic_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")

    with pytest.raises(ResticError, match=r"restic isn't installed \(apt install"):
        run_restic(["version"], {"PATH": "/nonexistent"}, None)


def test_run_restic_runs_in_the_given_folder(tmp_path: Path) -> None:
    fake = tmp_path / "bin" / "restic"
    fake.parent.mkdir()
    fake.write_text('#!/bin/sh\necho "$PWD $*"\n')
    fake.chmod(0o755)

    result = run_restic(["backup", "ccs3"], {"PATH": str(fake.parent)}, tmp_path)

    assert result.stdout == f"{tmp_path} backup ccs3\n"


# --- init ----------------------------------------------------------------------


def test_init() -> None:
    r, run = restic((0, '{"message_type":"initialized"}\n', ""))

    r.init()

    assert run.args == [["init", "--json"]]


def test_init_when_already_initialised() -> None:
    r, _ = restic(
        (1, "", "Fatal: create repository at x failed: config file already exists\n")
    )

    with pytest.raises(ResticError, match="^the repository is already initialised$"):
        r.init()


def test_init_other_failure() -> None:
    r, _ = restic((1, "", "Fatal: create repository at x failed: permission denied\n"))

    with pytest.raises(ResticError, match="restic init failed: .*permission denied"):
        r.init()


# --- backup --------------------------------------------------------------------


def test_backup_runs_from_the_server_folder(tmp_path: Path) -> None:
    r, run = restic((0, json.dumps(SUMMARY) + "\n", ""))

    r.backup(tmp_path / "ccs3", ["mctl", "world:ccs3", "mc:26.3"])

    args, _, cwd = run.calls[0]
    assert args == [
        "backup",
        "--json",
        "--tag",
        "mctl",
        "--tag",
        "world:ccs3",
        "--tag",
        "mc:26.3",
        "ccs3",
    ]
    assert cwd == tmp_path


def test_backup_result() -> None:
    progress = json.dumps({"message_type": "status", "percent_done": 0.5})
    r, _ = restic((0, f"{progress}\nnot json\n{json.dumps(SUMMARY)}\n", ""))

    result = r.backup(Path("/srv/ccs3"), [])

    assert result == BackupResult(
        snapshot_id="7c6c7359c1125f83",
        files_new=2,
        files_changed=1,
        files_unmodified=30,
        bytes_added=4096,
        unreadable=(),
    )


def test_backup_with_unreadable_files_is_saved_but_incomplete() -> None:
    errors = "\n".join(
        json.dumps(m)
        for m in [
            {"message_type": "error", "item": "/srv/ccs3/level.dat", "error": {}},
            {"message_type": "error", "error": {"message": "no item"}},
            {"message_type": "error", "item": "/srv/ccs3/stats/x.json", "error": {}},
        ]
    )
    r, _ = restic((3, json.dumps(SUMMARY), errors))

    result = r.backup(Path("/srv/ccs3"), [])

    assert result.unreadable == ("/srv/ccs3/level.dat", "/srv/ccs3/stats/x.json")


def test_backup_skips_json_that_is_not_a_message() -> None:
    r, _ = restic((0, f"[1, 2]\n42\n{json.dumps(SUMMARY)}\n", ""))

    assert r.backup(Path("/srv/ccs3"), []).snapshot_id == "7c6c7359c1125f83"


def test_backup_without_a_summary() -> None:
    r, _ = restic((0, '{"message_type":"status"}\n', ""))

    with pytest.raises(ResticError, match="didn't report a summary"):
        r.backup(Path("/srv/ccs3"), [])


def test_backup_failure() -> None:
    r, _ = restic((10, "", exit_error(10, "Fatal: repository does not exist")))

    with pytest.raises(ResticError, match="restic backup failed: .*mctl backup init"):
        r.backup(Path("/srv/ccs3"), [])


# --- snapshots -----------------------------------------------------------------


def test_snapshots() -> None:
    listing: list[dict[str, Any]] = [
        {"id": "aaa1", "short_id": "aaa", "time": "t1", "tags": ["mctl", "world:ccs3"]},
        {"id": "bbb2", "short_id": "bbb", "time": "t2", "tags": None},
    ]
    r, run = restic((0, json.dumps(listing), ""))

    assert r.snapshots("world:ccs3") == [
        Snapshot("aaa1", "aaa", "t1", ("mctl", "world:ccs3")),
        Snapshot("bbb2", "bbb", "t2", ()),
    ]
    assert run.args == [["snapshots", "--json", "--tag", "world:ccs3"]]


def test_no_snapshots() -> None:
    r, _ = restic((0, "", ""))

    assert r.snapshots("world:ccs3") == []


# --- forget, prune, check ------------------------------------------------------


def test_retention_flags() -> None:
    assert Retention(last=14, weekly=4).flags() == [
        "--keep-last",
        "14",
        "--keep-weekly",
        "4",
    ]
    assert Retention(daily=7, monthly=6).flags() == [
        "--keep-daily",
        "7",
        "--keep-monthly",
        "6",
    ]
    assert Retention().flags() == []


def test_forget_one_group_for_the_world() -> None:
    groups = [
        {"keep": [{}, {}], "remove": [{}, {}, {}]},
        {"keep": [{}], "remove": None},
    ]
    r, run = restic((0, json.dumps(groups), ""))

    removed = r.forget("world:ccs3", Retention(last=2))

    assert removed == 3
    assert run.args == [
        [
            "forget",
            "--json",
            "--tag",
            "world:ccs3",
            "--group-by",
            "",
            "--keep-last",
            "2",
        ]
    ]


def test_forget_with_nothing_to_remove() -> None:
    r, _ = restic((0, "", ""))

    assert r.forget("world:ccs3", Retention(daily=7)) == 0


def test_forget_needs_a_rule() -> None:
    r, run = restic()

    with pytest.raises(ResticError, match="no keep rule is set"):
        r.forget("world:ccs3", Retention())

    assert run.calls == []


def test_prune_and_check() -> None:
    r, run = restic()

    r.prune()
    r.check()

    assert run.args == [["prune"], ["check"]]


# --- restore -------------------------------------------------------------------


def test_restore_whole_snapshot() -> None:
    r, run = restic()

    r.restore("latest", Path("/srv/out"))

    assert run.args == [["restore", "latest", "--target", "/srv/out"]]


def test_restore_one_folder() -> None:
    r, run = restic()

    r.restore("7c6c7359", Path("/srv/out"), inside="/ccs3/region")

    assert run.args == [["restore", "7c6c7359:/ccs3/region", "--target", "/srv/out"]]


# --- against the real restic ---------------------------------------------------


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("restic") is None, reason="restic isn't installed")
def test_real_restic_round_trip(tmp_path: Path) -> None:
    world = tmp_path / "server" / "ccs3"
    (world / "region").mkdir(parents=True)
    (world / "region" / "r.0.0.mca").write_bytes(b"region data" * 1000)
    (world / "level.dat").write_bytes(b"level")
    password = tmp_path / "pw"
    password.write_text("test-password")
    r = Restic(str(tmp_path / "repo"), password)

    with pytest.raises(ResticError, match="mctl backup init"):
        r.snapshots("world:ccs3")
    r.init()
    with pytest.raises(ResticError, match="already initialised"):
        r.init()

    first = r.backup(world, ["mctl", "world:ccs3"])
    for _ in range(2):
        r.backup(world, ["mctl", "world:ccs3"])
    assert first.files_new == 2
    assert len(r.snapshots("world:ccs3")) == 3
    assert r.snapshots("world:other") == []

    assert r.forget("world:ccs3", Retention(last=1)) == 2
    r.prune()
    r.check()

    r.restore("latest", tmp_path / "whole")
    assert (tmp_path / "whole" / "ccs3" / "level.dat").read_bytes() == b"level"
    r.restore("latest", tmp_path / "region", inside="/ccs3/region")
    assert sorted(p.name for p in (tmp_path / "region").iterdir()) == ["r.0.0.mca"]

    wrong = tmp_path / "wrong"
    wrong.write_text("nope")
    with pytest.raises(ResticError, match="wrong password"):
        Restic(str(tmp_path / "repo"), wrong).snapshots("world:ccs3")
