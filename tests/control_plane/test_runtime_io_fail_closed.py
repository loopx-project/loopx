"""Adversarial fail-closed regular-file I/O tests for control_plane.runtime."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.goals.active_state_metadata import parse_state_frontmatter
from loopx.control_plane.runtime import runtime_projection_writer
from loopx.control_plane.runtime.promotion_readiness import (
    PROMOTION_READINESS_CLASSIFICATION,
    PROMOTION_READINESS_RUNTIME_INDEX,
    latest_promotion_readiness_event,
)
from loopx.control_plane.runtime.run_artifacts import (
    next_run_artifact_paths,
    reserve_run_artifact_paths,
)
from loopx.control_plane.runtime.run_index_rebuild import (
    apply_reviewed_collision_rebuild,
    build_collision_rebuild_plan,
    collision_review_groups,
    iter_physical_index_lines_with_offsets,
    read_index_rows,
    stream_duplicate_index_groups,
)
from loopx.control_plane.runtime.run_index_source import (
    TurnHistorySource,
    read_run_index_snapshot,
    run_index_source_revision,
)
from loopx.control_plane.runtime.runtime_regular_file_io import (
    atomic_write_regular_bytes,
    open_regular_binary_read,
    path_present,
    read_regular_bytes,
    read_regular_text,
)
from loopx.control_plane.runtime.stale_latest_run import (
    stale_latest_run_projection_warning,
)
from loopx.control_plane.runtime.status_projection_cache import (
    STATUS_PROJECTION_CACHE_SCHEMA_VERSION,
    cached_goal_run_index_is_current,
    load_status_projection_cache,
    status_projection_cache_metadata,
    write_status_projection_cache,
)
from loopx.control_plane.runtime.time import now_utc_iso, parse_timestamp


def _symlink_or_skip(target: Path, link: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError as exc:
        pytest.skip(f"symlinks unavailable: {exc}")


def _hardlink_or_skip(source: Path, link: Path) -> None:
    try:
        os.link(source, link)
    except OSError as exc:
        pytest.skip(f"hard links unavailable: {exc}")


def _mkfifo_or_skip(fifo_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("mkfifo unavailable on this platform")
    try:
        os.mkfifo(fifo_path)
    except OSError as exc:
        pytest.skip(f"mkfifo unavailable: {exc}")


def test_runtime_regular_file_io_rejects_symlinks_hardlinks_fifos_and_oversized(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("sentinel\n", encoding="utf-8")

    link = tmp_path / "symlink.txt"
    _symlink_or_skip(outside, link)
    with pytest.raises(OSError):
        open_regular_binary_read(link)
    with pytest.raises(OSError):
        atomic_write_regular_bytes(link, b"clobber")
    assert outside.read_text(encoding="utf-8") == "sentinel\n"

    dangling_target = tmp_path / "dangling-target.txt"
    dangling = tmp_path / "dangling.txt"
    _symlink_or_skip(dangling_target, dangling)
    assert path_present(dangling) is True
    with pytest.raises(OSError):
        atomic_write_regular_bytes(dangling, b"created")
    assert not dangling_target.exists()

    hard = tmp_path / "hard.txt"
    _hardlink_or_skip(outside, hard)
    with pytest.raises(OSError):
        read_regular_bytes(hard, max_bytes=1024, require_single_link=True)
    with pytest.raises(OSError):
        atomic_write_regular_bytes(hard, b"clobber", require_single_link=True)
    assert outside.read_text(encoding="utf-8") == "sentinel\n"

    sized = tmp_path / "sized.txt"
    sized.write_text("x" * 128, encoding="utf-8")
    with pytest.raises(OSError) as exc_info:
        read_regular_text(sized, max_bytes=32)
    assert exc_info.value.errno == errno.EFBIG
    assert read_regular_text(sized, max_bytes=256) == "x" * 128

    fifo = tmp_path / "pipe"
    _mkfifo_or_skip(fifo)
    with pytest.raises(OSError):
        open_regular_binary_read(fifo)
    with pytest.raises(OSError):
        atomic_write_regular_bytes(fifo, b"pipe-data")


def test_status_projection_cache_fails_closed_on_symlinks_hardlinks_and_fifos(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text('{"goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    meta = status_projection_cache_metadata(
        registry_path=registry,
        runtime_root=runtime_root,
        limit=5,
        include_task_graph=False,
        goal_id="goal-a",
        max_age_seconds=300,
    )
    cache_path = Path(str(meta["path"]))
    cache_path.parent.mkdir(parents=True, exist_ok=True)

    outside = tmp_path / "outside-cache.json"
    outside_record = {
        "schema_version": STATUS_PROJECTION_CACHE_SCHEMA_VERSION,
        "generated_at": now_utc_iso(),
        "payload": {"projection_envelope": {}},
    }
    outside.write_text(json.dumps(outside_record), encoding="utf-8")

    # Symlink cache entry -> miss_reason=unreadable and write refuses clobber.
    _symlink_or_skip(outside, cache_path)
    loaded, read_meta = load_status_projection_cache(
        registry_path=registry,
        runtime_root=runtime_root,
        limit=5,
        include_task_graph=False,
        goal_id="goal-a",
        max_age_seconds=300,
    )
    assert loaded is None
    assert read_meta["miss_reason"] == "unreadable"
    with pytest.raises(OSError):
        write_status_projection_cache(
            registry_path=registry,
            runtime_root=runtime_root,
            limit=5,
            include_task_graph=False,
            goal_id="goal-a",
            payload={"hello": "world"},
            max_age_seconds=300,
        )
    assert json.loads(outside.read_text(encoding="utf-8")) == outside_record
    cache_path.unlink()

    # Dangling symlink -> miss_reason=unreadable (not missing) and write refuses.
    dangling_target = tmp_path / "dangling-cache-target.json"
    _symlink_or_skip(dangling_target, cache_path)
    loaded, read_meta = load_status_projection_cache(
        registry_path=registry,
        runtime_root=runtime_root,
        limit=5,
        include_task_graph=False,
        goal_id="goal-a",
        max_age_seconds=300,
    )
    assert loaded is None
    assert read_meta["miss_reason"] == "unreadable"
    with pytest.raises(OSError):
        write_status_projection_cache(
            registry_path=registry,
            runtime_root=runtime_root,
            limit=5,
            include_task_graph=False,
            goal_id="goal-a",
            payload={"hello": "world"},
            max_age_seconds=300,
        )
    assert not dangling_target.exists()
    cache_path.unlink()

    # Hard-linked cache entry -> unreadable and write refuses.
    _hardlink_or_skip(outside, cache_path)
    loaded, read_meta = load_status_projection_cache(
        registry_path=registry,
        runtime_root=runtime_root,
        limit=5,
        include_task_graph=False,
        goal_id="goal-a",
        max_age_seconds=300,
    )
    assert loaded is None
    assert read_meta["miss_reason"] == "unreadable"
    with pytest.raises(OSError):
        write_status_projection_cache(
            registry_path=registry,
            runtime_root=runtime_root,
            limit=5,
            include_task_graph=False,
            goal_id="goal-a",
            payload={"hello": "world"},
            max_age_seconds=300,
        )
    cache_path.unlink()

    # Symlinked or FIFO run index fails closed in cached_goal_run_index_is_current.
    runs_dir = runtime_root / "goals" / "goal-a" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    real_index = tmp_path / "real-index.jsonl"
    real_index.write_text('{"generated_at":"2026-12-26T00:00:00Z"}\n', encoding="utf-8")
    index_link = runs_dir / "index.jsonl"
    _symlink_or_skip(real_index, index_link)
    import hashlib

    real_digest = f"sha256:{hashlib.sha256(real_index.read_bytes()).hexdigest()}"
    payload = {"run_history": {"goals": [{"id": "goal-a", "index_digest": real_digest}]}}
    assert cached_goal_run_index_is_current(payload, runtime_root=runtime_root, goal_id="goal-a") is False
    index_link.unlink()

    _mkfifo_or_skip(index_link)
    assert cached_goal_run_index_is_current(payload, runtime_root=runtime_root, goal_id="goal-a") is False


def test_runtime_projection_writer_and_run_artifacts_reject_symlinks_and_fifos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs_dir = tmp_path / "runtime" / "goals" / "goal-p" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)

    # Dangling JSON symlink must be excluded by next_run_artifact_paths & reserve_run_artifact_paths.
    stem = "2026-12-26T01-00-00Z"
    outside_json = tmp_path / "outside-reserved.json"
    _symlink_or_skip(outside_json, runs_dir / f"{stem}.json")
    preview_json, preview_md = next_run_artifact_paths(runs_dir, stem)
    assert preview_json.name == f"{stem}-2.json"
    assert preview_md.name == f"{stem}-2.md"
    reserved_json, reserved_md = reserve_run_artifact_paths(runs_dir, stem)
    assert reserved_json.name == f"{stem}-2.json"
    assert reserved_md.name == f"{stem}-2.md"
    assert not outside_json.exists()

    # has_complete_runtime_projection fails closed on symlinked or FIFO index.jsonl.
    real_index = tmp_path / "other-index.jsonl"
    real_index.write_text("{}\n", encoding="utf-8")
    index_path = runs_dir / "index.jsonl"
    _symlink_or_skip(real_index, index_path)
    with pytest.raises(OSError):
        runtime_projection_writer.has_complete_runtime_projection(
            index_path,
            runs_dir=runs_dir,
            goal_id="goal-p",
            marker_field="m",
            identity_fields=("a",),
            identity=("1",),
        )
    index_path.unlink()

    _mkfifo_or_skip(index_path)
    with pytest.raises(OSError):
        runtime_projection_writer.has_complete_runtime_projection(
            index_path,
            runs_dir=runs_dir,
            goal_id="goal-p",
            marker_field="m",
            identity_fields=("a",),
            identity=("1",),
        )
    index_path.unlink()

    # If reserved json_path is swapped to a symlink before write, writer fails closed without clobbering target.
    outside_target = tmp_path / "outside-proj.json"
    outside_target.write_text("keep-me\n", encoding="utf-8")
    swapped_json = runs_dir / "swapped.json"
    swapped_md = runs_dir / "swapped.md"
    _symlink_or_skip(outside_target, swapped_json)
    monkeypatch.setattr(
        runtime_projection_writer,
        "reserve_unique_run_paths",
        lambda *_args, **_kwargs: (swapped_json, swapped_md),
    )
    with pytest.raises(OSError):
        runtime_projection_writer.write_compact_runtime_projection(
            target_runtime_root=tmp_path / "runtime",
            goal_id="goal-p",
            record={"generated_at": "2026-12-26T01:00:00Z", "m": {"a": "1"}},
            index_record={"goal_id": "goal-p", "m": {"a": "1"}},
            marker_field="m",
            identity_fields=("a",),
            markdown_renderer=lambda _r: "# proj",
            dry_run=False,
        )
    assert outside_target.read_text(encoding="utf-8") == "keep-me\n"


def test_run_index_rebuild_and_source_fail_closed_on_symlinks_hardlinks_and_fifos(
    tmp_path: Path,
) -> None:
    real_index = tmp_path / "real.jsonl"
    row1 = {
        "goal_id": "g",
        "generated_at": "2026-12-26T01:00:00Z",
        "json_path": str(tmp_path / "shared.json"),
        "markdown_path": str(tmp_path / "shared.md"),
        "classification": "validated_progress",
        "todo_id": "todo_1",
    }
    row2 = {
        "goal_id": "g",
        "generated_at": "2026-12-26T01:00:00Z",
        "json_path": str(tmp_path / "shared.json"),
        "markdown_path": str(tmp_path / "shared.md"),
        "classification": "validated_completion",
        "todo_id": "todo_2",
    }
    real_index.write_text(
        json.dumps(row1) + "\n" + json.dumps(row2) + "\n",
        encoding="utf-8",
    )

    # Symlinked index is refused by run_index_source and run_index_rebuild.
    link_index = tmp_path / "link.jsonl"
    _symlink_or_skip(real_index, link_index)
    assert run_index_source_revision(link_index) is None
    with pytest.raises(OSError):
        read_run_index_snapshot(
            link_index,
            tolerate_undecodable=False,
            skip_invalid_encoding=False,
            observe_source_revision=True,
        )
    with pytest.raises(OSError):
        list(iter_physical_index_lines_with_offsets(link_index))
    with pytest.raises(OSError):
        stream_duplicate_index_groups(link_index)
    with pytest.raises(OSError):
        read_index_rows(link_index)

    # TurnHistorySource.verified fails closed if index is replaced with a symlink.
    snap = read_run_index_snapshot(
        real_index,
        tolerate_undecodable=False,
        skip_invalid_encoding=False,
        observe_source_revision=True,
    )
    source = TurnHistorySource(entry=(link_index, snap))
    with pytest.raises(OSError):
        source.verified(link_index)

    # Hard-linked index is refused by apply_reviewed_collision_rebuild.
    groups = collision_review_groups(real_index, "g")
    assert len(groups) == 1
    plan = build_collision_rebuild_plan(
        groups,
        goal_filter="g",
        total_collision_group_count=1,
        truncated=False,
    )
    hard_alias = tmp_path / "hard-alias.jsonl"
    _hardlink_or_skip(real_index, hard_alias)
    with pytest.raises(OSError):
        apply_reviewed_collision_rebuild(plan, plan_sha256=str(plan["plan_sha256"]))
    hard_alias.unlink()

    # FIFO is rejected without blocking.
    fifo = tmp_path / "fifo.jsonl"
    _mkfifo_or_skip(fifo)
    assert run_index_source_revision(fifo) is None
    with pytest.raises(OSError):
        read_run_index_snapshot(
            fifo,
            tolerate_undecodable=False,
            skip_invalid_encoding=False,
            observe_source_revision=False,
        )
    with pytest.raises(OSError):
        read_index_rows(fifo)


def test_promotion_readiness_and_stale_latest_run_fail_closed_on_symlinks_and_fifos(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    runtime_index = runtime_root / PROMOTION_READINESS_RUNTIME_INDEX
    runtime_index.parent.mkdir(parents=True, exist_ok=True)
    outside_ledger = tmp_path / "outside-ledger.jsonl"
    outside_ledger.write_text(
        json.dumps(
            {
                "classification": PROMOTION_READINESS_CLASSIFICATION,
                "generated_at": "2026-12-26T02:00:00Z",
                "recommended_action": "leaked-symlink-ledger",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _symlink_or_skip(outside_ledger, runtime_index)
    result = latest_promotion_readiness_event(runtime_root)
    assert result["available"] is False
    runtime_index.unlink()

    _mkfifo_or_skip(runtime_index)
    result = latest_promotion_readiness_event(runtime_root)
    assert result["available"] is False

    # stale_latest_run ignores symlinked or FIFO ACTIVE_GOAL_STATE.md without hanging.
    real_state = tmp_path / "real_state.md"
    real_state.write_text(
        "---\nstatus: active\nupdated_at: 2026-12-26T05:00:00Z\n---\n\n# State\n",
        encoding="utf-8",
    )
    state_link = tmp_path / "ACTIVE_GOAL_STATE.md"
    _symlink_or_skip(real_state, state_link)
    warning = stale_latest_run_projection_warning(
        {"registry_member": True, "state_file": str(state_link)},
        {"generated_at": "2026-12-26T01:00:00Z", "classification": "state_refreshed"},
        agent_lane_progress_scope="agent_lane",
        resolve_goal_local_path=lambda raw, _g: Path(str(raw)),
        parse_state_frontmatter=parse_state_frontmatter,
        parse_timestamp=parse_timestamp,
    )
    assert warning is None
    state_link.unlink()

    _mkfifo_or_skip(state_link)
    warning = stale_latest_run_projection_warning(
        {"registry_member": True, "state_file": str(state_link)},
        {"generated_at": "2026-12-26T01:00:00Z", "classification": "state_refreshed"},
        agent_lane_progress_scope="agent_lane",
        resolve_goal_local_path=lambda raw, _g: Path(str(raw)),
        parse_state_frontmatter=parse_state_frontmatter,
        parse_timestamp=parse_timestamp,
    )
    assert warning is None
