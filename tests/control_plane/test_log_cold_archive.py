from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.control_plane.runtime.log_cold_archive import (
    LOG_COLD_ARCHIVE_MANIFEST_SCHEMA,
    archive_goal_runtime_logs,
    rollout_archive_dir,
    run_index_archive_dir,
)
from loopx.file_lock import (
    LockAcquireTimeoutError,
    exclusive_cross_runtime_file_lock,
    exclusive_run_index_lock,
)
from loopx.history import load_index_snapshot
from loopx.control_plane.work_items.replan_context_codec import project_replan_context
from loopx.quota import build_quota_should_run
from loopx.rollout_event_log import (
    append_rollout_event,
    build_rollout_event,
    load_rollout_events,
    rollout_event_log_path,
)
from loopx.status import collect_status
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_source_fixture,
)


def _iso_hours_ago(now: datetime, hours: float) -> str:
    return (now - timedelta(hours=hours)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _setup_goal_workspace(
    tmp_path: Path,
    *,
    window_hours: int = 24,
    max_runs_per_window: int = 10,
) -> tuple[Path, Path, str]:
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    state_file = project_dir / "STATE.md"
    state_file.write_text(
        "# Demo Goal\n\n## Objective\n\nKeep runtime logs bounded safely.\n\n"
        "## User Todo\n\n"
        "- [ ] Keep active todo receipts live <!-- loopx:todo_id=todo_active_1;status=open -->\n\n"
        "## Agent Todo\n\n## Next Action\n\n- Continue bounded work.\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    registry_path = project_dir / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    goal_id = "demo-archive-goal"
    registry_payload = {
        "schema_version": "loopx_registry_v1",
        "common_runtime_root": str(runtime_root),
        "goals": [
            {
                "id": goal_id,
                "display_name": "Demo Archive Goal",
                "status": "active",
                "repo": str(project_dir),
                "state_file": str(state_file),
                "objective": "Keep runtime logs bounded safely.",
                "coordination": {
                    "registered_agents": [
                        {"id": "codex", "role": "worker"},
                    ],
                },
                "quota": {
                    "window_hours": window_hours,
                    "max_runs_per_window": max_runs_per_window,
                },
            }
        ],
    }
    registry_path.write_text(json.dumps(registry_payload, indent=2) + "\n", encoding="utf-8")
    initialize_canonical_source_fixture(runtime_root, goal_id, state_path=state_file)
    return registry_path, runtime_root, goal_id


def _populate_aged_and_active_logs(
    runtime_root: Path,
    goal_id: str,
    *,
    now: datetime,
    old_runs: int = 80,
    active_runs: int = 4,
    old_rollouts: int = 120,
    active_rollouts: int = 6,
) -> dict[str, object]:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    rollout_path = rollout_event_log_path(runtime_root, goal_id)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    rollout_path.parent.mkdir(parents=True, exist_ok=True)

    run_rows: list[dict[str, object]] = []
    # Aged spend events well outside retention window
    for i in range(old_runs):
        ts = _iso_hours_ago(now, 24 * 40 - i * 4)
        run_rows.append(
            {
                "generated_at": ts,
                "goal_id": goal_id,
                "classification": "quota_slot_spent",
                "agent_id": "codex",
                "quota_slots": 1,
                "run_id": f"old-spend-{i}",
                "json_path": f"runs/old-spend-{i}.json",
                "markdown_path": f"runs/old-spend-{i}.md",
            }
        )

    # Aged semantic anchor (latest agent_vision) linked to a turn_instance_id
    anchor_ts = _iso_hours_ago(now, 24 * 30)
    run_rows.append(
        {
            "generated_at": anchor_ts,
            "goal_id": goal_id,
            "classification": "progress",
            "agent_id": "codex",
            "turn_instance_id": "turn-anchor-1",
            "run_id": "run-anchor-1",
            "agent_vision": {
                "schema_version": "agent_vision_v0",
                "agent_id": "codex",
                "summary": "Stable vision anchor",
            },
            "json_path": "runs/anchor-1.json",
            "markdown_path": "runs/anchor-1.md",
        }
    )

    # Aged evidence delivery row well beyond the 18-run periodic replan lookback
    # so it is genuinely moved to the cold archive segment!
    archived_ev_ts = _iso_hours_ago(now, 24 * 35)
    run_rows.append(
        {
            "generated_at": archived_ev_ts,
            "goal_id": goal_id,
            "classification": "progress",
            "agent_id": "codex",
            "todo_id": "todo_archived_ev",
            "delivery_outcome": "validated_progress",
            "progress_observation": {
                "schema_version": "typed_progress_observation_v0",
                "result_class": "advanced",
                "work_item_id": "todo_archived_ev",
                "evidence_ids": ["ev-archived-1"],
                "fingerprint": "fp-archived-1",
            },
            "recommended_action": "archived evidence step",
            "json_path": "runs/archived-ev.json",
            "markdown_path": "runs/archived-ev.md",
        }
    )
    for i in range(20):
        ts = _iso_hours_ago(now, 24 * 20 - i * 4)
        run_rows.append(
            {
                "generated_at": ts,
                "goal_id": goal_id,
                "classification": "progress",
                "agent_id": "codex",
                "run_id": f"aged-progress-{i}",
                "json_path": f"runs/aged-progress-{i}.json",
                "markdown_path": f"runs/aged-progress-{i}.md",
            }
        )

    # Active-window quota spends + progress runs
    for i in range(active_runs):
        ts = _iso_hours_ago(now, 6 - i)
        run_rows.append(
            {
                "generated_at": ts,
                "goal_id": goal_id,
                "classification": "quota_slot_spent",
                "agent_id": "codex",
                "quota_slots": 1,
                "turn_instance_id": f"turn-active-{i}",
                "run_id": f"active-spend-{i}",
                "json_path": f"runs/active-spend-{i}.json",
                "markdown_path": f"runs/active-spend-{i}.md",
            }
        )
    latest_ts = _iso_hours_ago(now, 1)
    run_rows.append(
        {
            "generated_at": latest_ts,
            "goal_id": goal_id,
            "classification": "progress",
            "agent_id": "codex",
            "todo_id": "todo_active_1",
            "turn_instance_id": "turn-active-latest",
            "delivery_outcome": "validated_progress",
            "progress_observation": {
                "schema_version": "typed_progress_observation_v0",
                "result_class": "advanced",
                "work_item_id": "todo_active_1",
                "evidence_ids": ["ev-active-latest"],
                "fingerprint": "fp-active-latest",
            },
            "recommended_action": "active latest step",
            "json_path": "runs/active-latest.json",
            "markdown_path": "runs/active-latest.md",
        }
    )

    index_path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in run_rows) + "\n",
        encoding="utf-8",
    )

    rollout_events: list[dict[str, object]] = []
    for i in range(old_rollouts):
        ts = _iso_hours_ago(now, 24 * 40 - i * 3)
        rollout_events.append(
            build_rollout_event(
                goal_id=goal_id,
                event_kind="quota_should_run",
                summary=f"aged poll {i}",
                recorded_at=ts,
                agent_id="codex",
                status="ok",
            )
        )
    # Aged rollout event tied to the retained anchor turn_instance_id -> must stay via cross-log ref!
    rollout_events.append(
        build_rollout_event(
            goal_id=goal_id,
            event_kind="refresh_state",
            summary="anchor turn writeback",
            recorded_at=anchor_ts,
            agent_id="codex",
            status="ok",
            details={"turn_instance_id": "turn-anchor-1"},
        )
    )
    # Aged rollout event tied to open todo_active_1 -> must stay via active_todo!
    rollout_events.append(
        build_rollout_event(
            goal_id=goal_id,
            event_kind="todo_update",
            summary="active todo update",
            recorded_at=_iso_hours_ago(now, 24 * 25),
            agent_id="codex",
            todo_id="todo_active_1",
            status="open",
        )
    )
    for i in range(active_rollouts):
        ts = _iso_hours_ago(now, 6 - i * 0.5)
        rollout_events.append(
            build_rollout_event(
                goal_id=goal_id,
                event_kind="quota_should_run",
                summary=f"active poll {i}",
                recorded_at=ts,
                agent_id="codex",
                status="ok",
            )
        )

    rollout_path.write_text(
        "\n".join(json.dumps(ev, ensure_ascii=False) for ev in rollout_events) + "\n",
        encoding="utf-8",
    )

    return {
        "index_path": index_path,
        "rollout_path": rollout_path,
        "total_runs": len(run_rows),
        "total_rollouts": len(rollout_events),
    }


def test_cold_archive_preserves_status_quota_cross_log_consistency_and_archive_readback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    registry_path, runtime_root, goal_id = _setup_goal_workspace(
        tmp_path, window_hours=48, max_runs_per_window=10
    )
    seeded = _populate_aged_and_active_logs(runtime_root, goal_id, now=now)
    index_path = seeded["index_path"]
    rollout_path = seeded["rollout_path"]
    assert isinstance(index_path, Path)
    assert isinstance(rollout_path, Path)

    pre_status = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=goal_id,
        limit=10,
    )
    pre_should_run = build_quota_should_run(
        pre_status,
        goal_id=goal_id,
        agent_id="codex",
        runtime_root=runtime_root,
    )
    pre_goal = pre_status["run_history"]["goals"][0]
    pre_quota = pre_goal["quota"]
    pre_semantic = pre_goal["semantic_history"]

    # Dry-run via CLI must report archive candidates without modifying files.
    pre_index_bytes = index_path.read_bytes()
    pre_rollout_bytes = rollout_path.read_bytes()
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "history",
            "archive-logs",
            "--goal-id",
            goal_id,
            "--retain-days",
            "0",
            "--retain-min-records",
            "5",
        ]
    )
    assert rc == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["dry_run"] is True
    assert dry_payload["executed"] is False
    assert dry_payload["goals"][0]["effective_retain_hours"] >= 49.0  # window_hours(48) + 1h floor!
    assert index_path.read_bytes() == pre_index_bytes
    assert rollout_path.read_bytes() == pre_rollout_bytes

    # Execute archival via CLI.
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "history",
            "archive-logs",
            "--goal-id",
            goal_id,
            "--retain-days",
            "0",
            "--retain-min-records",
            "5",
            "--execute",
        ]
    )
    assert rc == 0
    exec_payload = json.loads(capsys.readouterr().out)
    assert exec_payload["ok"] is True
    assert exec_payload["executed"] is True
    run_info = exec_payload["goals"][0]["run_index"]
    rollout_info = exec_payload["goals"][0]["rollout_event_log"]
    assert run_info["verified_readback"] is True
    assert rollout_info["verified_readback"] is True
    assert run_info["archived_record_count"] > 50
    assert rollout_info["archived_record_count"] > 100
    assert run_info["after_bytes"] < run_info["before_bytes"]
    assert rollout_info["after_bytes"] < rollout_info["before_bytes"]

    # Cross-log consistency: anchor turn_instance_id and active_todo_1 rollout events stayed active!
    active_rollouts = load_rollout_events(rollout_path)
    assert any(
        (ev.get("details") or {}).get("turn_instance_id") == "turn-anchor-1"
        for ev in active_rollouts
    )
    assert any(ev.get("todo_id") == "todo_active_1" for ev in active_rollouts)

    # Behavioral parity: collect_status and quota should-run match pre-archive state!
    post_status = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=goal_id,
        limit=10,
    )
    post_should_run = build_quota_should_run(
        post_status,
        goal_id=goal_id,
        agent_id="codex",
        runtime_root=runtime_root,
    )
    post_goal = post_status["run_history"]["goals"][0]
    assert post_goal["quota"] == pre_quota
    assert post_should_run["should_run"] == pre_should_run["should_run"]
    assert post_should_run["reason"] == pre_should_run["reason"]
    assert post_goal["semantic_history"]["agents"] == pre_semantic["agents"]

    # Explicit historical archive readback recovers the exact full history!
    active_snap = load_index_snapshot(index_path, include_artifact_status=False)
    full_snap = load_index_snapshot(
        index_path, include_artifact_status=False, include_archives=True
    )
    assert active_snap.raw_count < int(seeded["total_runs"])
    assert full_snap.raw_count == int(seeded["total_runs"])

    full_rollouts = load_rollout_events(rollout_path, include_archives=True)
    assert len(full_rollouts) == int(seeded["total_rollouts"])

    # CLI `loopx history --include-archives` returns complete historical count.
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "history",
            "--goal-id",
            goal_id,
            "--include-archives",
            "--limit",
            "200",
        ]
    )
    assert rc == 0
    hist_payload = json.loads(capsys.readouterr().out)
    assert hist_payload["ok"] is True
    assert hist_payload["run_count"] == int(seeded["total_runs"])

    # Historical `--evidence-ref` readback resolves an archived evidence row automatically!
    assert not any(
        rec.get("todo_id") == "todo_archived_ev" for rec in active_snap.records
    ), "todo_archived_ev should have been moved to cold archive"
    pre_replan = project_replan_context(
        goal_id=goal_id,
        agent_id="codex",
        runs=(),
        source_status={
            "run_history": hist_payload,
            "registry": str(registry_path),
            "runtime_root": str(runtime_root),
            "include_archives": True,
        },
    )
    archived_refs = [
        item["evidence_ref"]
        for item in pre_replan.get("evidence", [])
        if item.get("summary") == "archived evidence step"
    ]
    assert archived_refs, "expected archived evidence item in replan_context with include_archives=True"
    rc = main(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "history",
            "--goal-id",
            goal_id,
            "--agent-id",
            "codex",
            "--evidence-ref",
            str(archived_refs[0]),
        ]
    )
    assert rc == 0
    ev_payload = json.loads(capsys.readouterr().out)
    assert ev_payload["ok"] is True
    assert ev_payload["evidence"]["recommended_action"] == "archived evidence step"


def test_crash_overlap_deduplication_and_tampered_archive_fail_closed(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    registry_path, runtime_root, goal_id = _setup_goal_workspace(tmp_path)
    seeded = _populate_aged_and_active_logs(
        runtime_root, goal_id, now=now, old_runs=25, old_rollouts=25
    )
    index_path = seeded["index_path"]
    rollout_path = seeded["rollout_path"]
    assert isinstance(index_path, Path)
    assert isinstance(rollout_path, Path)

    pre_index_bytes = index_path.read_bytes()
    pre_rollout_bytes = rollout_path.read_bytes()

    result = archive_goal_runtime_logs(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=goal_id,
        retain_days=1,
        retain_min_records=3,
        execute=True,
    )
    assert result["executed"] is True

    # Simulate crash after manifest update but BEFORE active-file replacement by
    # restoring the original pre-truncation active files alongside the new archive.
    index_path.write_bytes(pre_index_bytes)
    rollout_path.write_bytes(pre_rollout_bytes)

    dedup_index = load_index_snapshot(
        index_path, include_artifact_status=False, include_archives=True
    )
    assert dedup_index.raw_count == int(seeded["total_runs"])
    dedup_rollouts = load_rollout_events(rollout_path, include_archives=True)
    assert len(dedup_rollouts) == int(seeded["total_rollouts"])

    # Tamper 1 byte in a cold archive segment -> readback MUST fail closed!
    idx_archive = run_index_archive_dir(index_path)
    manifest = json.loads((idx_archive / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == LOG_COLD_ARCHIVE_MANIFEST_SCHEMA
    seg_path = idx_archive / manifest["segments"][0]["segment_file"]
    seg_bytes = bytearray(seg_path.read_bytes())
    seg_bytes[0] = ord(" ") if seg_bytes[0] != ord(" ") else ord("{")
    seg_path.write_bytes(bytes(seg_bytes))

    with pytest.raises(ValueError, match="sha256 integrity mismatch"):
        load_index_snapshot(
            index_path, include_artifact_status=False, include_archives=True
        )

    # Also verify rollout cold archive tamper fails closed!
    r_archive = rollout_archive_dir(rollout_path)
    r_manifest = json.loads((r_archive / "manifest.json").read_text(encoding="utf-8"))
    r_seg_path = r_archive / r_manifest["segments"][0]["segment_file"]
    r_seg_path.write_bytes(r_seg_path.read_bytes()[:-5])

    with pytest.raises(ValueError, match="byte size mismatch"):
        load_rollout_events(rollout_path, include_archives=True)


def test_cold_archive_lock_safety_and_concurrent_append_preservation(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    registry_path, runtime_root, goal_id = _setup_goal_workspace(tmp_path)
    seeded = _populate_aged_and_active_logs(
        runtime_root, goal_id, now=now, old_runs=25, old_rollouts=25
    )
    index_path = seeded["index_path"]
    rollout_path = seeded["rollout_path"]
    assert isinstance(index_path, Path)
    assert isinstance(rollout_path, Path)

    # 1. Timeout fail-closed when another holder keeps the rollout lock held.
    with exclusive_cross_runtime_file_lock(rollout_path, operation="test_blocker"):
        with pytest.raises(LockAcquireTimeoutError):
            archive_goal_runtime_logs(
                registry_path=registry_path,
                runtime_root_override=str(runtime_root),
                goal_id=goal_id,
                target="rollout",
                retain_days=1,
                retain_min_records=3,
                execute=True,
                lock_timeout_seconds=0.15,
            )

    # 2. Concurrent writer holding exclusive_run_index_lock appends a new row,
    #    releases lock -> archival waits and preserves the newly appended row!
    lock_acquired = threading.Event()
    writer_errors: list[BaseException] = []
    concurrent_run_id = "concurrent-live-append-1"

    def writer() -> None:
        try:
            with exclusive_run_index_lock(index_path, operation="test_concurrent_writer"):
                lock_acquired.set()
                time.sleep(0.25)
                row = {
                    "generated_at": _iso_hours_ago(now, 0.1),
                    "goal_id": goal_id,
                    "classification": "progress",
                    "agent_id": "codex",
                    "run_id": concurrent_run_id,
                    "json_path": "runs/concurrent-live.json",
                    "markdown_path": "runs/concurrent-live.md",
                }
                with index_path.open("ab") as handle:
                    handle.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
                    handle.flush()
        except BaseException as exc:  # pragma: no cover - assertion below reports failure
            writer_errors.append(exc)
            lock_acquired.set()

    thread = threading.Thread(target=writer)
    thread.start()
    assert lock_acquired.wait(timeout=5.0)
    try:
        res = archive_goal_runtime_logs(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root),
            goal_id=goal_id,
            target="runs",
            retain_days=1,
            retain_min_records=3,
            execute=True,
        )
    finally:
        thread.join(timeout=5.0)
    assert not writer_errors
    assert res["executed"] is True

    active_records = load_index_snapshot(index_path, include_artifact_status=False).records
    assert any(rec.get("run_id") == concurrent_run_id for rec in active_records)

    # New appends AFTER archival continue seamlessly on both logs.
    post_event = build_rollout_event(
        goal_id=goal_id,
        event_kind="validation",
        summary="post-archive append",
        recorded_at=_iso_hours_ago(now, 0.05),
        agent_id="codex",
        status="passed",
    )
    append_rollout_event(rollout_path, post_event)
    assert any(ev.get("event_id") == post_event["event_id"] for ev in load_rollout_events(rollout_path))


def test_cold_archive_rejects_corrupt_or_symlink_active_logs_without_mutation(
    tmp_path: Path,
) -> None:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    registry_path, runtime_root, goal_id = _setup_goal_workspace(tmp_path)
    seeded = _populate_aged_and_active_logs(
        runtime_root, goal_id, now=now, old_runs=15, old_rollouts=15
    )
    index_path = seeded["index_path"]
    rollout_path = seeded["rollout_path"]
    assert isinstance(index_path, Path)
    assert isinstance(rollout_path, Path)

    # Corrupt active runs/index.jsonl with bad JSON -> fail closed, file untouched.
    corrupt_bytes = index_path.read_bytes() + b"{not-json\n"
    index_path.write_bytes(corrupt_bytes)
    with pytest.raises(ValueError, match="not valid JSON"):
        archive_goal_runtime_logs(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root),
            goal_id=goal_id,
            target="runs",
            retain_days=1,
            retain_min_records=3,
            execute=True,
        )
    assert index_path.read_bytes() == corrupt_bytes
    assert not run_index_archive_dir(index_path).exists()

    # Replace rollout log with a symlink -> fail closed, target untouched.
    real_target = tmp_path / "external-rollout.jsonl"
    real_target.write_bytes(rollout_path.read_bytes())
    rollout_path.unlink()
    os.symlink(real_target, rollout_path)
    with pytest.raises(ValueError, match="symlink"):
        archive_goal_runtime_logs(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root),
            goal_id=goal_id,
            target="rollout",
            retain_days=1,
            retain_min_records=3,
            execute=True,
        )
    assert not rollout_archive_dir(rollout_path).exists()
