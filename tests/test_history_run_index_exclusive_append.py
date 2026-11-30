"""Run-index append must not publish history bytes through a link.

``append_run_index_record`` is the durable writer for
``goals/<goalId>/runs/index.jsonl``. A same-uid hard link or symlink planted
on that name must fail closed, and the external inode must stay unchanged.
"""

from __future__ import annotations

import errno
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from loopx.control_plane.runtime.runtime_projection_writer import (
    write_compact_runtime_projection,
)
from loopx.history import append_run_index_record, write_reserved_run_artifacts

GOAL_ID = "goal-index-link"
GENERATED_AT = "2026-09-16T00:00:00+00:00"
SENTINEL = b'{"kept":true}\n'
RECORD = {"goal_id": GOAL_ID, "kind": "settlement"}


def _exclusive_regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode) and info.st_nlink == 1


def _runs(tmp_path: Path) -> Path:
    runs = tmp_path / "goals" / GOAL_ID / "runs"
    runs.mkdir(parents=True)
    return runs


def _outside_sentinel(tmp_path: Path, name: str = "sentinel.jsonl") -> Path:
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    sentinel = outside / name
    sentinel.write_bytes(SENTINEL)
    os.chmod(sentinel, 0o600)
    return sentinel


def _link_or_skip(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except OSError as exc:
        pytest.skip(f"hard links are unavailable on this filesystem: {exc}")


def _symlink_or_skip(target: Path, destination: Path) -> None:
    try:
        os.symlink(target, destination)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable on this filesystem: {exc}")


def _require_refusal(action: Callable[[], None], sentinel: Path, original: bytes) -> None:
    identity = os.lstat(sentinel)
    caught: OSError | None = None
    try:
        action()
    except OSError as exc:
        caught = exc
    leaked = sentinel.read_bytes() != original
    assert caught is not None and not leaked, (
        f"append treated as success={caught is None}; sentinel_changed={leaked}; "
        f"sentinel={sentinel.read_bytes()!r}"
    )
    assert caught.errno in {errno.ELOOP, errno.EINVAL}
    after = os.lstat(sentinel)
    assert (after.st_dev, after.st_ino, after.st_nlink) == (
        identity.st_dev,
        identity.st_ino,
        identity.st_nlink,
    )


def test_hard_linked_index_append_fails_closed(tmp_path: Path) -> None:
    sentinel = _outside_sentinel(tmp_path)
    index = _runs(tmp_path) / "index.jsonl"
    _link_or_skip(sentinel, index)
    assert os.stat(index).st_nlink == 2

    _require_refusal(lambda: append_run_index_record(index, RECORD), sentinel, SENTINEL)
    assert os.lstat(index).st_ino == os.lstat(sentinel).st_ino


def test_symlinked_index_append_fails_closed(tmp_path: Path) -> None:
    sentinel = _outside_sentinel(tmp_path)
    index = _runs(tmp_path) / "index.jsonl"
    _symlink_or_skip(sentinel, index)
    assert index.is_symlink()

    _require_refusal(lambda: append_run_index_record(index, RECORD), sentinel, SENTINEL)
    assert index.is_symlink()
    assert os.lstat(index).st_ino != os.lstat(sentinel).st_ino


def test_dangling_index_symlink_does_not_create_the_external_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "created-by-append.jsonl"
    index = _runs(tmp_path) / "index.jsonl"
    _symlink_or_skip(target, index)

    with pytest.raises(OSError) as raised:
        append_run_index_record(index, RECORD)

    assert raised.value.errno in {errno.ELOOP, errno.EINVAL}
    assert not target.exists()
    assert index.is_symlink()
    assert not index.exists()


def test_reserved_artifact_writer_does_not_append_through_a_hard_link(tmp_path: Path) -> None:
    sentinel = _outside_sentinel(tmp_path)
    runs = _runs(tmp_path)
    index = runs / "index.jsonl"
    _link_or_skip(sentinel, index)

    def append() -> None:
        write_reserved_run_artifacts(
            runs_dir=runs,
            generated_at=GENERATED_AT,
            record={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
            index_record={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
            payload={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
            render_markdown=lambda _payload: "# record\n",
        )

    _require_refusal(append, sentinel, SENTINEL)


def test_compact_projection_does_not_append_through_a_symlink(tmp_path: Path) -> None:
    sentinel = _outside_sentinel(tmp_path)
    runtime = tmp_path / "runtime"
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True)
    _symlink_or_skip(sentinel, index)
    marker = {
        "source_generated_at": GENERATED_AT,
        "source_projection_sha256_16": "0123456789abcdef",
    }

    def append() -> None:
        write_compact_runtime_projection(
            target_runtime_root=runtime,
            goal_id=GOAL_ID,
            record={"generated_at": GENERATED_AT, "shared_runtime_projection": marker},
            index_record={
                "goal_id": GOAL_ID,
                "kind": "projection",
                "shared_runtime_projection": marker,
            },
            marker_field="shared_runtime_projection",
            identity_fields=("source_generated_at", "source_projection_sha256_16"),
            markdown_renderer=lambda _record: "# projection\n",
            dry_run=False,
        )

    _require_refusal(append, sentinel, SENTINEL)


def test_missing_index_is_created_as_an_exclusive_private_file(tmp_path: Path) -> None:
    index = _runs(tmp_path) / "index.jsonl"

    append_run_index_record(index, {"goal_id": GOAL_ID, "note": "结算"})

    info = os.lstat(index)
    assert _exclusive_regular(info)
    if os.name != "nt":
        assert stat.S_IMODE(info.st_mode) == 0o600
    text = index.read_text(encoding="utf-8")
    assert json.loads(text) == {"goal_id": GOAL_ID, "note": "结算"}
    assert text.count("\n") == 1
    assert "结算" in text


def test_existing_exclusive_index_keeps_its_mode(tmp_path: Path) -> None:
    index = _runs(tmp_path) / "index.jsonl"
    index.write_bytes(b'{"goal_id":"goal-index-link"}\n')
    os.chmod(index, 0o640)

    append_run_index_record(index, RECORD)

    assert stat.S_IMODE(os.lstat(index).st_mode) == 0o640
    assert os.lstat(index).st_nlink == 1


def test_dangling_markdown_symlink_is_not_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "leaked.md"
    runs = _runs(tmp_path)
    link = runs / "2026-09-16T00-00-00-00-00.md"
    _symlink_or_skip(target, link)

    write_reserved_run_artifacts(
        runs_dir=runs,
        generated_at=GENERATED_AT,
        record={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
        index_record={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
        payload={"goal_id": GOAL_ID, "generated_at": GENERATED_AT},
        render_markdown=lambda _payload: "# record\n",
    )

    assert not target.exists()
    assert link.is_symlink()
    written = [path for path in runs.glob("*.md") if not path.is_symlink()]
    assert [path.name for path in written] == ["2026-09-16T00-00-00-00-00-2.md"]
    assert written[0].read_text(encoding="utf-8").startswith("# record\n")
    index_bytes = (runs / "index.jsonl").read_bytes()
    assert b"leaked.md" not in index_bytes
    assert str(target).encode() not in index_bytes
    assert (runs / "2026-09-16T00-00-00-00-00-2.json").is_file()
    assert not (runs / "2026-09-16T00-00-00-00-00.json").exists()


def test_compact_projection_does_not_follow_a_dangling_markdown_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "leaked.md"
    runtime = tmp_path / "runtime"
    runs = runtime / "goals" / GOAL_ID / "runs"
    runs.mkdir(parents=True)
    link = runs / "2026-09-16T00-00-00-00-00.md"
    _symlink_or_skip(target, link)
    marker = {
        "source_generated_at": GENERATED_AT,
        "source_projection_sha256_16": "0123456789abcdef",
    }

    result = write_compact_runtime_projection(
        target_runtime_root=runtime,
        goal_id=GOAL_ID,
        record={"generated_at": GENERATED_AT, "shared_runtime_projection": marker},
        index_record={
            "goal_id": GOAL_ID,
            "kind": "projection",
            "shared_runtime_projection": marker,
        },
        marker_field="shared_runtime_projection",
        identity_fields=("source_generated_at", "source_projection_sha256_16"),
        markdown_renderer=lambda _record: "# projection\n",
        dry_run=False,
    )

    assert result["readback_verified"] is True
    assert not target.exists()
    assert link.is_symlink()
    assert (runs / "2026-09-16T00-00-00-00-00-2.md").read_text(encoding="utf-8").startswith(
        "# projection\n"
    )


def test_exclusive_index_keeps_newline_repair_and_appends(tmp_path: Path) -> None:
    index = _runs(tmp_path) / "index.jsonl"
    index.write_bytes(b'{"goal_id":"goal-index-link"}')
    os.chmod(index, 0o600)

    append_run_index_record(index, RECORD, allow_nan=False)

    rows = [json.loads(line) for line in index.read_text(encoding="utf-8").splitlines()]
    assert rows == [
        {"goal_id": GOAL_ID},
        RECORD,
    ]
    assert os.lstat(index).st_nlink == 1
