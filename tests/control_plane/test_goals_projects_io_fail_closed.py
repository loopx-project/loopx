"""Fail-closed regular-file I/O tests for Goals, Projects, Inbox, and Post-Writeback."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane import regular_file_io
from loopx.control_plane.goals.acceptance_verification import _acceptance_pins_match
from loopx.control_plane.goals.botmux_binding_store import (
    BOTMUX_RUNTIME_BINDING_SCHEMA_VERSION,
    read_botmux_runtime_binding,
)
from loopx.control_plane.goals.deletion_recovery import _recovery_images
from loopx.control_plane.goals.peer_coordination_digest_source import (
    PEER_COORDINATION_CURSOR_SCHEMA,
    peer_coordination_cursor_path,
    read_peer_coordination_cursor_state,
)
from loopx.control_plane.goals.source_session_recreation import _read_recreation_journal
from loopx.control_plane.goals.source_session_registration import _read_journal
from loopx.control_plane.goals.source_session_turn_effects import (
    _admission_directory,
    _admission_paths,
    read_source_turn_effect_gate,
    source_turn_effect_gate_path,
)
from loopx.control_plane.hook_runtime.post_writeback import (
    post_writeback_receipt_snapshot,
)
from loopx.control_plane.operator_inbox_binding import local_private_config_snapshot
from loopx.control_plane.post_writeback_composition_retry import (
    append_composition_retry_receipt,
    build_composition_retry_receipt,
    composition_retry_receipt_log_path,
    pending_composition_retry_receipts,
    settle_composition_retry_receipt,
)
from loopx.control_plane.projects.registry_codec import project_registry_transaction

posix_only = pytest.mark.skipif(os.name != "posix", reason="POSIX symlinks/hard links/FIFOs")


def _retry_receipt() -> dict[str, Any]:
    return build_composition_retry_receipt(
        goal_id="goal-1",
        event_kind="todo_complete",
        identity={
            "agent_id": "agent-1",
            "todo_id": "todo-1",
            "turn_instance_id": "turn-1",
            "effect_id": "goal-1:agent-1:todo-1:turn-1",
        },
        state_version="2026-12-26T00:00:00Z",
        committed_at="2026-12-26T00:00:00Z",
        hook_identities=[
            {
                "hook_id": "hook.one",
                "capability_id": "cap-one",
                "policy_version": "v0",
            }
        ],
        error_code="source_projection_failed",
    )


def test_regular_file_io_reads_bounded_file_and_handles_missing(tmp_path: Path) -> None:
    target = tmp_path / "sample.txt"
    missing = tmp_path / "missing.txt"
    target.write_text("hello-loopx", encoding="utf-8")

    assert (
        regular_file_io.read_regular_file_text(
            target, max_bytes=64, label="sample"
        )
        == "hello-loopx"
    )
    assert (
        regular_file_io.read_regular_file_text(
            missing, max_bytes=64, label="sample", missing_ok=True
        )
        is None
    )
    with pytest.raises(FileNotFoundError):
        regular_file_io.read_regular_file_bytes(missing, max_bytes=64, label="sample")
    with pytest.raises(OSError) as exc_info:
        regular_file_io.read_regular_file_bytes(target, max_bytes=4, label="sample")
    assert exc_info.value.errno == errno.EFBIG


@posix_only
def test_regular_file_io_rejects_symlinks_hard_links_directories_and_fifos(
    tmp_path: Path,
) -> None:
    real = tmp_path / "real.json"
    real.write_text('{"ok": true}\n', encoding="utf-8")
    live_link = tmp_path / "live.json"
    live_link.symlink_to(real)
    dangling_link = tmp_path / "dangling.json"
    dangling_link.symlink_to(tmp_path / "absent.json")
    hard_link = tmp_path / "hard.json"
    os.link(real, hard_link)
    directory = tmp_path / "dir.json"
    directory.mkdir()
    fifo = tmp_path / "pipe.json"
    os.mkfifo(fifo)

    for link in (live_link, dangling_link):
        with pytest.raises(OSError) as exc_info:
            regular_file_io.read_regular_file_bytes(
                link, max_bytes=1024, label="artifact", missing_ok=True
            )
        assert exc_info.value.errno == errno.ELOOP

    with pytest.raises(OSError) as hard_exc:
        regular_file_io.read_regular_file_bytes(
            hard_link, max_bytes=1024, label="artifact", allow_hard_links=False
        )
    assert hard_exc.value.errno == errno.EMLINK
    assert (
        regular_file_io.read_regular_file_bytes(
            hard_link, max_bytes=1024, label="artifact", allow_hard_links=True
        )
        == b'{"ok": true}\n'
    )

    for non_reg in (directory, fifo):
        with pytest.raises(OSError) as non_reg_exc:
            regular_file_io.read_regular_file_bytes(
                non_reg, max_bytes=1024, label="artifact"
            )
        assert non_reg_exc.value.errno == errno.EINVAL


@posix_only
def test_acceptance_pins_reject_fifo_and_oversized_verifier(tmp_path: Path) -> None:
    verifier = tmp_path / "verify.py"
    verifier.write_bytes(b"print('ok')\n")
    digest = hashlib.sha256(verifier.read_bytes()).hexdigest()
    assert _acceptance_pins_match([{"path": "verify.py", "sha256": digest}], tmp_path)

    fifo = tmp_path / "verify.fifo"
    os.mkfifo(fifo)
    assert not _acceptance_pins_match(
        [{"path": "verify.fifo", "sha256": digest}], tmp_path
    )


@posix_only
def test_source_turn_effect_gate_and_admissions_reject_symlinks_and_hard_links(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    goal_id = "goal-1"
    gate_path = source_turn_effect_gate_path(registry, goal_id)
    gate_path.parent.mkdir(parents=True, exist_ok=True)

    assert read_source_turn_effect_gate(registry, goal_id) is None

    # Dangling symlink must fail closed rather than looking absent.
    gate_path.symlink_to(tmp_path / "missing-gate.json")
    with pytest.raises(ValueError, match="source Turn effect gate is unreadable"):
        read_source_turn_effect_gate(registry, goal_id)
    gate_path.unlink()

    outside = tmp_path / "outside-gate.json"
    outside.write_text('{"state": "open"}\n', encoding="utf-8")
    gate_path.symlink_to(outside)
    with pytest.raises(ValueError, match="source Turn effect gate is unreadable"):
        read_source_turn_effect_gate(registry, goal_id)
    gate_path.unlink()

    os.link(outside, gate_path)
    with pytest.raises(ValueError, match="source Turn effect gate is unreadable"):
        read_source_turn_effect_gate(registry, goal_id)
    gate_path.unlink()

    gate_path.write_text('{"state": "open"}\n', encoding="utf-8")
    assert read_source_turn_effect_gate(registry, goal_id) == {"state": "open"}

    adm_dir = _admission_directory(registry, goal_id)
    outside_dir = tmp_path / "outside-admissions"
    outside_dir.mkdir()
    adm_dir.symlink_to(outside_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="must not be a symbolic link"):
        _admission_paths(registry, goal_id)


@posix_only
def test_registration_recreation_and_botmux_readers_fail_closed_on_dangling_and_hard_links(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps(
            {
                "schema_version": BOTMUX_RUNTIME_BINDING_SCHEMA_VERSION,
                "bindings": {},
            }
        ),
        encoding="utf-8",
    )

    for label, reader in (
        ("reg", _read_journal),
        ("rec", _read_recreation_journal),
        ("botmux", read_botmux_runtime_binding),
    ):
        dangling = tmp_path / f"{label}-dangling.json"
        dangling.symlink_to(tmp_path / f"{label}-absent.json")
        with pytest.raises(OSError) as dangling_exc:
            reader(dangling)
        assert dangling_exc.value.errno == errno.ELOOP

        linked = tmp_path / f"{label}-hard.json"
        os.link(outside, linked)
        with pytest.raises(OSError) as hard_exc:
            reader(linked)
        assert hard_exc.value.errno == errno.EMLINK


@posix_only
def test_peer_coordination_cursor_ignores_symlink_and_hard_link_targets(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    cursor_path = peer_coordination_cursor_path(
        runtime_root, goal_id="goal-1", agent_id="agent-1"
    )
    cursor_path.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside-cursor.json"
    outside.write_text(
        json.dumps(
            {
                "schema_version": PEER_COORDINATION_CURSOR_SCHEMA,
                "goal_id": "goal-1",
                "agent_id": "agent-1",
                "seen_opportunity_ids": ["opp-secret"],
                "delivered_turn_ids": ["turn-secret"],
            }
        ),
        encoding="utf-8",
    )

    cursor_path.symlink_to(outside)
    assert read_peer_coordination_cursor_state(
        runtime_root, goal_id="goal-1", agent_id="agent-1"
    ) == ([], [])
    cursor_path.unlink()

    os.link(outside, cursor_path)
    assert read_peer_coordination_cursor_state(
        runtime_root, goal_id="goal-1", agent_id="agent-1"
    ) == ([], [])


@posix_only
def test_post_writeback_receipt_snapshot_rejects_dangling_live_and_hard_links(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "missing.json"
    assert post_writeback_receipt_snapshot(missing) == "missing"

    outside = tmp_path / "outside.json"
    outside.write_bytes(b'{"status":"returned"}\n')
    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "absent.json")
    live = tmp_path / "live.json"
    live.symlink_to(outside)
    hard = tmp_path / "hard.json"
    os.link(outside, hard)

    for candidate, expected_errno in (
        (dangling, errno.ELOOP),
        (live, errno.ELOOP),
        (hard, errno.EMLINK),
    ):
        with pytest.raises(OSError) as exc_info:
            post_writeback_receipt_snapshot(candidate)
        assert exc_info.value.errno == expected_errno


@posix_only
def test_composition_retry_journal_rejects_symlinks_and_hard_links_on_read_append_and_settle(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    journal_path = composition_retry_receipt_log_path(runtime_root, "goal-1")
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    receipt = _retry_receipt()

    outside = tmp_path / "outside-target.jsonl"
    outside.write_text(json.dumps(receipt) + "\n", encoding="utf-8")
    before = outside.read_text(encoding="utf-8")

    # Live symlink: read, append, and settle all fail closed without mutating outside.
    journal_path.symlink_to(outside)
    with pytest.raises(RuntimeError, match="composition retry receipt journal is unreadable"):
        pending_composition_retry_receipts(runtime_root, "goal-1")
    with pytest.raises(OSError) as append_exc:
        append_composition_retry_receipt(journal_path, receipt)
    assert append_exc.value.errno == errno.ELOOP
    with pytest.raises(OSError) as settle_exc:
        settle_composition_retry_receipt(
            journal_path,
            goal_id="goal-1",
            event_kind="todo_complete",
            identity=receipt["identity"],
            state_version=receipt["state_version"],
            committed_at=receipt["committed_at"],
            hook_identities=receipt["hooks"],
        )
    assert settle_exc.value.errno == errno.ELOOP
    assert outside.read_text(encoding="utf-8") == before
    journal_path.unlink()

    # Dangling symlink: read, append, and settle all fail closed.
    journal_path.symlink_to(tmp_path / "absent.jsonl")
    with pytest.raises(RuntimeError, match="composition retry receipt journal is unreadable"):
        pending_composition_retry_receipts(runtime_root, "goal-1")
    with pytest.raises(OSError) as dangling_append:
        append_composition_retry_receipt(journal_path, receipt)
    assert dangling_append.value.errno == errno.ELOOP
    with pytest.raises(OSError) as dangling_settle:
        settle_composition_retry_receipt(
            journal_path,
            goal_id="goal-1",
            event_kind="todo_complete",
            identity=receipt["identity"],
            state_version=receipt["state_version"],
            committed_at=receipt["committed_at"],
            hook_identities=receipt["hooks"],
        )
    assert dangling_settle.value.errno == errno.ELOOP
    journal_path.unlink()

    # Hard link: read, append, and settle all fail closed.
    os.link(outside, journal_path)
    with pytest.raises(RuntimeError, match="composition retry receipt journal is unreadable"):
        pending_composition_retry_receipts(runtime_root, "goal-1")
    with pytest.raises(OSError) as hard_append:
        append_composition_retry_receipt(journal_path, receipt)
    assert hard_append.value.errno == errno.EMLINK
    assert outside.read_text(encoding="utf-8") == before


@posix_only
def test_operator_inbox_binding_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    project = tmp_path / "project"
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True)
    fifo = cfg_dir / "inbox.json"
    os.mkfifo(fifo)

    assert (
        local_private_config_snapshot(
            project=project, config_path=".loopx/config/inbox.json"
        )
        is None
    )


@posix_only
def test_registry_backup_preimage_and_deletion_recovery_reject_redirected_backups(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    raw = json.dumps({"schema_version": "0.1", "goals": [{"id": "goal-1"}]}).encode(
        "utf-8"
    )
    registry.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()

    backup_dir = registry.parent / "backups" / "registry-preimages"
    backup_dir.mkdir(parents=True, mode=0o700)
    backup_target = backup_dir / f"{registry.name}.{digest}.bak"
    backup_target.symlink_to(tmp_path / "absent.bak")

    with project_registry_transaction(registry, operation="test_backup") as tx:
        with pytest.raises(OSError, match="redirected"):
            tx.backup_preimage()
    backup_target.unlink()

    outside_backup = tmp_path / "outside.bak"
    outside_backup.write_bytes(raw)
    os.chmod(outside_backup, 0o600)
    os.link(outside_backup, backup_target)
    with project_registry_transaction(registry, operation="test_backup_hardlink") as tx:
        with pytest.raises(OSError) as hard_exc:
            tx.backup_preimage()
        assert (
            hard_exc.value.errno == errno.EMLINK
            or "regular owned leaf" in str(hard_exc.value)
        )

    symlink_backup = tmp_path / "deletion-backup-link.bak"
    symlink_backup.symlink_to(outside_backup)
    record: Any = {
        "schema_version": "loopx_goal_deletion_recovery_v1",
        "goal_id": "goal-1",
        "state_fingerprint": "0" * 64,
        "source_basis": {},
        "source_registry": str(registry),
        "declared_source_registry": str(registry),
        "target_registry": str(registry),
        "source_available": True,
        "same_registry": True,
        "snapshots": [
            {
                "registry_path": str(registry),
                "backup_path": str(symlink_backup),
                "preimage_sha256": digest,
            }
        ],
    }
    with pytest.raises(OSError) as rec_exc:
        _recovery_images(record)
    assert rec_exc.value.errno == errno.ELOOP
