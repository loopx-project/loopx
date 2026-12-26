"""Fail-closed regular-file I/O tests for Quota and Heartbeat Python adapters."""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.heartbeat.automation_upgrade import (
    _read_manifest_text,
    recover_offline,
)
from loopx.control_plane.heartbeat.prompt_upgrade_hook import _read_receipts
from loopx.control_plane.quota import quota_regular_file_io
from loopx.control_plane.quota.error_codes import QuotaCommandValidationError
from loopx.control_plane.quota.host_poll_receipts import (
    HOST_POLL_RECEIPT_SCHEMA_VERSION,
    read_host_poll_receipt_observation,
)
from loopx.control_plane.quota.monitor_poll_lease_transport import (
    _find_monitor_poll_turn,
    _index_digest,
    _monitor_poll_receipt_path,
    _receipt_proof,
)

posix_only = pytest.mark.skipif(
    os.name != "posix", reason="POSIX symlinks/hard links/FIFOs"
)


def test_quota_regular_file_io_reads_and_hashes_bounded_file(tmp_path: Path) -> None:
    target = tmp_path / "payload.json"
    missing = tmp_path / "missing.json"
    target.write_text('{"ok": true}\n', encoding="utf-8")

    assert (
        quota_regular_file_io.read_regular_file_text(
            target, max_bytes=64, label="payload"
        )
        == '{"ok": true}\n'
    )
    assert (
        quota_regular_file_io.read_regular_file_text(
            missing, max_bytes=64, label="payload", missing_ok=True
        )
        is None
    )
    assert (
        quota_regular_file_io.hash_regular_file_sha256(
            missing, label="payload", missing_ok=True
        )
        is None
    )
    assert len(
        quota_regular_file_io.hash_regular_file_sha256(target, label="payload") or ""
    ) == 64

    with pytest.raises(OSError) as exc_info:
        quota_regular_file_io.read_regular_file_bytes(
            target, max_bytes=4, label="payload"
        )
    assert exc_info.value.errno == errno.EFBIG


@posix_only
def test_host_poll_receipt_observation_marks_symlinks_hard_links_and_fifos_unreadable(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text(
        json.dumps(
            {
                "schema_version": HOST_POLL_RECEIPT_SCHEMA_VERSION,
                "goal_id": "goal-1",
                "agent_id": "agent-1",
                "poll_count": 3,
                "last_poll_at": "2026-12-26T00:00:00Z",
                "expected_continuation": True,
                "last_decision_action": "normal_run",
            }
        ),
        encoding="utf-8",
    )

    assert read_host_poll_receipt_observation(tmp_path / "absent.json") == {
        "read_status": "missing",
        "receipt": None,
    }

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "missing-target.json")
    live = tmp_path / "live.json"
    live.symlink_to(outside)
    hard = tmp_path / "hard.json"
    os.link(outside, hard)
    fifo = tmp_path / "fifo.json"
    os.mkfifo(fifo)

    for candidate in (dangling, live, hard, fifo):
        obs = read_host_poll_receipt_observation(candidate, expected_goal_id="goal-1")
        assert obs == {"read_status": "unreadable", "receipt": None}


@posix_only
def test_monitor_poll_transport_rejects_symlinks_hard_links_and_fifos(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    goal_id = "goal-1"
    effect_id = "quota-monitor-poll:goal-1:agent-1:turn-1"
    tx_path = _monitor_poll_receipt_path(runtime_root, goal_id, effect_id)
    tx_path.parent.mkdir(parents=True, exist_ok=True)

    # Truly missing receipt -> (False, None).
    assert _receipt_proof(
        runtime_root=runtime_root, goal_id=goal_id, effect_id=effect_id
    ) == (False, None)

    outside = tmp_path / "outside-tx.json"
    outside.write_text(
        json.dumps({"effect_id": effect_id, "status": "prepared"}), encoding="utf-8"
    )

    # Dangling symlink must raise QuotaCommandValidationError, never look absent.
    tx_path.symlink_to(tmp_path / "absent-tx.json")
    with pytest.raises(QuotaCommandValidationError, match="cannot be read"):
        _receipt_proof(runtime_root=runtime_root, goal_id=goal_id, effect_id=effect_id)
    tx_path.unlink()

    # Live symlink & hard link must fail closed.
    tx_path.symlink_to(outside)
    with pytest.raises(QuotaCommandValidationError, match="cannot be read"):
        _receipt_proof(runtime_root=runtime_root, goal_id=goal_id, effect_id=effect_id)
    tx_path.unlink()

    os.link(outside, tx_path)
    with pytest.raises(QuotaCommandValidationError, match="cannot be read"):
        _receipt_proof(runtime_root=runtime_root, goal_id=goal_id, effect_id=effect_id)
    tx_path.unlink()

    # Run index digest and scan fail closed on symlinks/hard links/FIFOs.
    index_path = tmp_path / "index.jsonl"
    outside_index = tmp_path / "outside-index.jsonl"
    outside_index.write_text(
        json.dumps(
            {
                "classification": "quota_monitor_poll",
                "goal_id": goal_id,
                "agent_id": "agent-1",
                "turn_instance_id": "turn-1",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    index_path.symlink_to(tmp_path / "missing-index.jsonl")
    with pytest.raises(OSError) as idx_exc:
        _index_digest(index_path)
    assert idx_exc.value.errno == errno.ELOOP
    assert (
        _find_monitor_poll_turn(
            index_path, goal_id=goal_id, agent_id="agent-1", turn_instance_id="turn-1"
        )
        is None
    )
    index_path.unlink()

    os.link(outside_index, index_path)
    with pytest.raises(OSError) as hard_idx_exc:
        _index_digest(index_path)
    assert hard_idx_exc.value.errno == errno.EMLINK
    assert (
        _find_monitor_poll_turn(
            index_path, goal_id=goal_id, agent_id="agent-1", turn_instance_id="turn-1"
        )
        is None
    )
    index_path.unlink()

    os.mkfifo(index_path)
    with pytest.raises(OSError) as fifo_exc:
        _index_digest(index_path)
    assert fifo_exc.value.errno == errno.EINVAL
    assert (
        _find_monitor_poll_turn(
            index_path, goal_id=goal_id, agent_id="agent-1", turn_instance_id="turn-1"
        )
        is None
    )


@posix_only
def test_heartbeat_automation_manifest_and_deferred_receipt_reject_symlinks_hard_links_and_fifos(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.toml"
    outside.write_text('id = "auto-1"\nprompt = "hello"\n', encoding="utf-8")

    # Manifest reader rejects symlinks, hard links, FIFOs, and oversized files.
    auto_dir = tmp_path / "automations" / "auto-1"
    auto_dir.mkdir(parents=True)
    manifest = auto_dir / "automation.toml"

    manifest.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink automation stores"):
        _read_manifest_text(manifest)
    manifest.unlink()

    os.link(outside, manifest)
    with pytest.raises(OSError) as hard_exc:
        _read_manifest_text(manifest)
    assert hard_exc.value.errno == errno.EMLINK
    manifest.unlink()

    os.mkfifo(manifest)
    with pytest.raises(OSError) as fifo_exc:
        _read_manifest_text(manifest)
    assert fifo_exc.value.errno == errno.EINVAL
    manifest.unlink()

    manifest.write_bytes(b"a" * 260_000)
    with pytest.raises(ValueError, match="exceeds the supported offline size"):
        _read_manifest_text(manifest)
    manifest.unlink()

    # recover_offline rejects hard-linked backup journal.
    backups = tmp_path / "loopx-automation-backups"
    backups.mkdir()
    outside_journal = tmp_path / "outside-journal.json"
    outside_journal.write_text("{}", encoding="utf-8")
    journal = backups / "auto-1.json"
    os.link(outside_journal, journal)
    with pytest.raises(OSError) as journal_hard_exc:
        recover_offline(home=tmp_path, automation_id="auto-1")
    assert journal_hard_exc.value.errno == errno.EMLINK

    # Deferred prompt upgrade receipts reject dangling/live symlinks and hard links.
    receipt_missing = tmp_path / "missing-receipt.json"
    assert _read_receipts(receipt_missing) == {}

    dangling_receipt = tmp_path / "dangling-receipt.json"
    dangling_receipt.symlink_to(tmp_path / "absent-receipt.json")
    with pytest.raises(OSError) as dangling_exc:
        _read_receipts(dangling_receipt)
    assert dangling_exc.value.errno == errno.ELOOP

    hard_receipt = tmp_path / "hard-receipt.json"
    os.link(outside_journal, hard_receipt)
    with pytest.raises(OSError) as hard_rec_exc:
        _read_receipts(hard_receipt)
    assert hard_rec_exc.value.errno == errno.EMLINK
