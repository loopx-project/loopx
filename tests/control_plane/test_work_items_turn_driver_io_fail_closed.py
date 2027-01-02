"""Fail-closed regular-file I/O tests for Work-Items, Turn-Driver, and Scheduler adapters."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_sessions import (
    _read_codex_cli_session_document,
    _session_path,
    read_codex_user_config,
)
from loopx.control_plane.turn_driver.host_process_transport import (
    _read_host_process_record,
    prepare_host_process_record,
)
from loopx.control_plane.turn_driver.replan_successor_publication import (
    REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
    _load_replan_successor_locator_doc,
    _replan_successor_locator_path,
)
from loopx.control_plane.turn_driver.tiktoken_bundled_cache import (
    read_verified_tiktoken_cache,
    tiktoken_cache_filename,
)
from loopx.control_plane.work_items import work_item_regular_file_io
from loopx.control_plane.work_items.local_lease_record import read_lease
from loopx.control_plane.work_items.task_lease_acquire_adapter import (
    _authority_source_receipt,
)

posix_only = pytest.mark.skipif(
    os.name != "posix", reason="POSIX symlinks/hard links/FIFOs"
)


def test_work_item_regular_file_io_bounds_and_missing_semantics(tmp_path: Path) -> None:
    target = tmp_path / "state.md"
    missing = tmp_path / "missing.md"
    target.write_text("# State\n", encoding="utf-8")

    assert (
        work_item_regular_file_io.read_regular_file_text(
            target, max_bytes=64, label="state"
        )
        == "# State\n"
    )
    assert (
        work_item_regular_file_io.read_regular_file_text(
            missing, max_bytes=64, label="state", missing_ok=True
        )
        is None
    )
    with pytest.raises(OSError) as exc_info:
        work_item_regular_file_io.read_regular_file_bytes(
            target, max_bytes=3, label="state"
        )
    assert exc_info.value.errno == errno.EFBIG


@posix_only
def test_local_lease_record_rejects_dangling_live_hard_links_and_fifos(
    tmp_path: Path,
) -> None:
    assert read_lease(tmp_path / "absent.json") is None

    outside = tmp_path / "outside-lease.json"
    outside.write_text('{"owner": "agent-1"}\n', encoding="utf-8")

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "missing.json")
    live = tmp_path / "live.json"
    live.symlink_to(outside)
    hard = tmp_path / "hard.json"
    os.link(outside, hard)
    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)

    for candidate, expected_errno in (
        (dangling, errno.ELOOP),
        (live, errno.ELOOP),
        (hard, errno.EMLINK),
        (fifo, errno.EINVAL),
    ):
        with pytest.raises(OSError) as exc_info:
            read_lease(candidate)
        assert exc_info.value.errno == expected_errno


@posix_only
def test_host_process_record_marks_symlinks_hard_links_and_fifos_unreadable_and_refuses_init(
    tmp_path: Path,
) -> None:
    assert _read_host_process_record(tmp_path / "missing.json") is None

    outside = tmp_path / "outside.json"
    outside.write_text('{"phase": "finished"}\n', encoding="utf-8")

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "absent.json")
    live = tmp_path / "live.json"
    live.symlink_to(outside)
    hard = tmp_path / "hard.json"
    os.link(outside, hard)
    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)

    # Unreadable evidence must return {} (unattributable), never None (not_launched).
    for candidate in (dangling, live, hard, fifo):
        assert _read_host_process_record(candidate) == {}

    with pytest.raises(OSError, match="symbolic link"):
        prepare_host_process_record(dangling)


@posix_only
def test_codex_cli_session_document_marks_dangling_live_hard_links_and_fifos_malformed(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    lineage = {"goal_id": "goal-1", "agent_id": "agent-1", "todo_id": "todo-1"}
    session_path = _session_path(runtime_root, lineage, "todo")
    session_path.parent.mkdir(parents=True, exist_ok=True)

    assert _read_codex_cli_session_document(runtime_root, lineage=lineage) is None

    outside = tmp_path / "outside-session.json"
    outside.write_text('{"session_id": "sess-1"}\n', encoding="utf-8")

    session_path.symlink_to(tmp_path / "absent-session.json")
    assert _read_codex_cli_session_document(runtime_root, lineage=lineage) == {
        "malformed": True
    }
    session_path.unlink()

    session_path.symlink_to(outside)
    assert _read_codex_cli_session_document(runtime_root, lineage=lineage) == {
        "malformed": True
    }
    session_path.unlink()

    os.link(outside, session_path)
    assert _read_codex_cli_session_document(runtime_root, lineage=lineage) == {
        "malformed": True
    }
    session_path.unlink()

    os.mkfifo(session_path)
    assert _read_codex_cli_session_document(runtime_root, lineage=lineage) == {
        "malformed": True
    }


@posix_only
def test_replan_successor_locator_rejects_hard_links_and_fifos(tmp_path: Path) -> None:
    runtime_root = tmp_path / "runtime"
    locator = _replan_successor_locator_path(
        runtime_root, goal_id="goal-1", todo_id="todo_abcdef123456"
    )
    locator.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-locator.json"
    outside.write_text(
        json.dumps(
            {
                "schema_version": REPLAN_SUCCESSOR_LOCATOR_SCHEMA_VERSION,
                "goal_id": "goal-1",
                "todo_id": "todo_abcdef123456",
                "agent_id": "agent-1",
                "replan_obligation_id": "obl-1",
                "turn_key": "sha256:" + "a" * 64,
            }
        ),
        encoding="utf-8",
    )

    os.link(outside, locator)
    assert (
        _load_replan_successor_locator_doc(
            runtime_root, goal_id="goal-1", todo_id="todo_abcdef123456"
        )
        is None
    )
    locator.unlink()

    os.mkfifo(locator)
    assert (
        _load_replan_successor_locator_doc(
            runtime_root, goal_id="goal-1", todo_id="todo_abcdef123456"
        )
        is None
    )


@posix_only
def test_tiktoken_cache_codex_config_and_authority_receipt_reject_fifos_without_blocking(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "tiktoken"
    cache_dir.mkdir()
    fifo_cache = cache_dir / tiktoken_cache_filename("o200k_base")
    os.mkfifo(fifo_cache)
    assert read_verified_tiktoken_cache(cache_dir, encoding_name="o200k_base") is None

    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    assert read_codex_user_config(codex_home) == b""
    os.mkfifo(codex_home / "config.toml")
    with pytest.raises(OSError) as cfg_exc:
        read_codex_user_config(codex_home)
    assert cfg_exc.value.errno == errno.EINVAL

    fifo_registry = tmp_path / "registry.fifo"
    os.mkfifo(fifo_registry)
    with pytest.raises(OSError) as reg_exc:
        _authority_source_receipt("registry", fifo_registry)
    assert reg_exc.value.errno == errno.EINVAL
