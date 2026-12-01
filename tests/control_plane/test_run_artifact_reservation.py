from __future__ import annotations

import errno
import multiprocessing
import os
from pathlib import Path

import pytest

from loopx.control_plane.runtime.run_artifacts import (
    create_exclusive_markdown,
    reserve_run_artifact_paths,
)


def _reserve_same_timestamp(args: tuple[str, str, str]) -> tuple[str, str]:
    runs_dir, stem, suffix = args
    json_path, markdown_path = reserve_run_artifact_paths(
        Path(runs_dir),
        stem,
        suffix,
    )
    return json_path.name, markdown_path.name


def test_run_artifact_reservation_is_atomic_across_processes(tmp_path: Path) -> None:
    worker_count = 8
    args = (str(tmp_path), "2026-07-17T07-49-27-08-00", "quota-monitor-poll")

    with multiprocessing.get_context("spawn").Pool(worker_count) as pool:
        paths = pool.map(_reserve_same_timestamp, [args] * worker_count)

    json_names = {json_name for json_name, _ in paths}
    markdown_names = {markdown_name for _, markdown_name in paths}
    assert len(json_names) == worker_count
    assert len(markdown_names) == worker_count
    assert {path.name for path in tmp_path.glob("*.json")} == json_names
    assert all((tmp_path / name).stat().st_size == 0 for name in json_names)


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable on this filesystem: {exc}")


def _hardlink_or_skip(source: Path, link: Path) -> None:
    try:
        os.link(source, link)
    except OSError as exc:
        pytest.skip(f"hard links are unavailable on this filesystem: {exc}")


def test_dangling_markdown_symlink_excludes_the_artifact_pair(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "leak.md"
    stem = "2026-09-16T00-00-00-00-00"
    link = tmp_path / f"{stem}.md"
    _symlink_or_skip(target, link)

    json_path, markdown_path = reserve_run_artifact_paths(tmp_path, stem)

    assert json_path.name == f"{stem}-2.json"
    assert markdown_path.name == f"{stem}-2.md"
    assert link.is_symlink()
    assert not target.exists()
    assert not (tmp_path / f"{stem}.json").exists()
    assert json_path.is_file()
    assert not markdown_path.exists()


def test_create_exclusive_markdown_does_not_follow_a_dangling_symlink(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "leak.md"
    link = tmp_path / "note.md"
    _symlink_or_skip(target, link)

    with pytest.raises(OSError) as raised:
        create_exclusive_markdown(link, "# leaked\n")

    assert raised.value.errno == errno.ELOOP
    assert not target.exists()
    assert link.is_symlink()


def test_create_exclusive_markdown_does_not_write_through_a_hard_link(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "sentinel.md"
    target.write_text("kept\n", encoding="utf-8")
    link = tmp_path / "note.md"
    _hardlink_or_skip(target, link)
    original = target.read_bytes()

    with pytest.raises(OSError) as raised:
        create_exclusive_markdown(link, "# leaked\n")

    assert raised.value.errno == errno.EEXIST
    assert target.read_bytes() == original
    assert os.stat(link).st_ino == os.stat(target).st_ino


def test_run_filename_facades_reuse_the_runtime_codec() -> None:
    from loopx import operator_gate, state_refresh
    from loopx.control_plane.runtime.run_artifacts import run_file_stem

    assert operator_gate.run_file_stem is run_file_stem
    assert state_refresh.run_file_stem is run_file_stem
    assert run_file_stem("2026-09-29T14:00:00.123+08:00") == "2026-09-29T14-00-00-123-08-00"
    assert run_file_stem("../🧪/2026-09-29/") == "2026-09-29"
