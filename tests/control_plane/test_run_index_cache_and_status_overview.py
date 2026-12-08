from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.chat.status_api import (
    _compact_goal_overview_projection,
    _run_status_singleflight,
)
from loopx.control_plane.runtime.run_index_cache import (
    clear_run_index_cache,
    load_cached_run_index,
)
from loopx.history import load_index_snapshot
from loopx.quota import goal_quota_with_spend_ledger


def _write_lines(path: Path, rows: list[dict[str, object]], *, trailing_newline: bool = True) -> None:
    text = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
    if trailing_newline and rows:
        text += "\n"
    path.write_bytes(text.encode("utf-8"))


def _age_file(path: Path, seconds: float = 2.0) -> None:
    past = time.time() - seconds
    os.utime(path, (past, past))


def test_run_index_cache_exact_hit_append_and_mutation_boundaries(tmp_path: Path) -> None:
    clear_run_index_cache()
    index_path = tmp_path / "index.jsonl"
    rows = [
        {
            "generated_at": "2026-12-08T10:00:00Z",
            "classification": "validated_progress",
            "json_path": "r1.json",
            "goal_id": "goal-alpha",
        },
        {
            "generated_at": "2026-12-08T10:05:00Z",
            "classification": "validated_progress",
            "json_path": "r2.json",
            "goal_id": "goal-alpha",
        },
    ]
    _write_lines(index_path, rows)
    _age_file(index_path)

    first = load_cached_run_index(index_path)
    assert first is not None
    assert len(first.records) == 2
    expected_digest = f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"
    assert first.digest == expected_digest

    # 1. Exact stat hit returns the same cached instance outside the racy window.
    second = load_cached_run_index(index_path)
    assert second is first

    # 2. load_index_snapshot returns shallow copies so caller mutation never corrupts cache.
    snap = load_index_snapshot(index_path, include_artifact_status=False)
    snap.records[0]["classification"] = "mutated_by_caller"
    assert first.records[0]["classification"] == "validated_progress"

    # 3. Append-only growth updates incrementally and matches full SHA-256 + duplicate merge.
    appended_rows = [
        {
            "generated_at": "2026-12-08T10:05:00Z",
            "classification": "validated_progress",
            "json_path": "r2.json",
            "goal_id": "goal-alpha",
            "summary": "merged-update",
        },
        {
            "generated_at": "2026-12-08T10:10:00Z",
            "classification": "validated_progress",
            "json_path": "r3.json",
            "goal_id": "goal-alpha",
        },
    ]
    with index_path.open("ab") as fh:
        for row in appended_rows:
            fh.write((json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
    _age_file(index_path)

    third = load_cached_run_index(index_path)
    assert third is not None
    assert third is not first
    assert len(third.records) == 3
    assert third.raw_count == 4
    assert third.records[1]["summary"] == "merged-update"
    assert third.digest == f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"
    # Earlier cached snapshot stayed immutable.
    assert "summary" not in first.records[1]

    # 4. In-place prefix rewrite (same size or larger) invalidates cleanly via tail verification.
    rewritten = [
        {
            "generated_at": "2026-12-08T09:00:00Z",
            "classification": "rewritten_prefix",
            "json_path": "r0.json",
            "goal_id": "goal-alpha",
        },
        *rows,
        *appended_rows,
    ]
    _write_lines(index_path, rewritten)
    fourth = load_cached_run_index(index_path)
    assert fourth is not None
    assert fourth.records[0]["classification"] == "rewritten_prefix"
    assert fourth.digest == f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"

    # 5. Truncation / atomic replace with new inode reloads cleanly.
    replacement = tmp_path / "index.jsonl.tmp"
    _write_lines(replacement, [rows[0]])
    replacement.replace(index_path)
    fifth = load_cached_run_index(index_path)
    assert fifth is not None
    assert len(fifth.records) == 1
    assert fifth.digest == f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"

    # 6. Non-newline-terminated prefix falls back cleanly on subsequent append.
    _write_lines(index_path, [rows[0]], trailing_newline=False)
    _age_file(index_path)
    sixth = load_cached_run_index(index_path)
    assert sixth is not None
    assert sixth.ends_with_newline is False
    with index_path.open("ab") as fh:
        fh.write(("\n" + json.dumps(rows[1]) + "\n").encode("utf-8"))
    seventh = load_cached_run_index(index_path)
    assert seventh is not None
    assert len(seventh.records) == 2
    assert seventh.digest == f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"


def test_run_index_cache_racy_mtime_window_never_serves_stale_overwrite(tmp_path: Path) -> None:
    clear_run_index_cache()
    index_path = tmp_path / "index.jsonl"
    row_a = {"generated_at": "2026-12-08T10:00:00Z", "classification": "alpha_state", "json_path": "a.json"}
    row_b = {"generated_at": "2026-12-08T10:00:00Z", "classification": "bravo_state", "json_path": "a.json"}
    assert len(json.dumps(row_a)) == len(json.dumps(row_b))
    _write_lines(index_path, [row_a])
    first = load_cached_run_index(index_path)
    assert first is not None
    assert first.records[0]["classification"] == "alpha_state"

    # Immediate same-size overwrite within 50ms racy window must observe the new bytes.
    _write_lines(index_path, [row_b])
    second = load_cached_run_index(index_path)
    assert second is not None
    assert second.records[0]["classification"] == "bravo_state"


def test_quota_spend_ledger_sorted_desc_matches_unsorted_parity() -> None:
    now = datetime(2026, 12, 8, 12, 0, 0, tzinfo=timezone.utc)
    goal = {"id": "goal-q", "quota": {"max_runs_per_window": 10, "window_hours": 24}}
    runs_desc = [
        # Future clock-skew row (must be skipped, NOT break early!)
        {
            "goal_id": "goal-q",
            "generated_at": "2026-12-08T13:00:00Z",
            "classification": "quota_slot_spent",
            "quota_event": {"event_type": "quota_slot_spent", "run_generated_at": "future", "slots": 1},
        },
        # Non-spend row inside window
        {
            "goal_id": "goal-q",
            "generated_at": "2026-12-08T11:30:00Z",
            "classification": "validated_progress",
        },
        # Valid spend inside 24h window
        {
            "goal_id": "goal-q",
            "generated_at": "2026-12-08T11:00:00Z",
            "classification": "quota_slot_spent",
            "quota_event": {"event_type": "quota_slot_spent", "run_generated_at": "r1", "slots": 2},
        },
        # Spend outside 24h window
        {
            "goal_id": "goal-q",
            "generated_at": "2026-12-06T10:00:00Z",
            "classification": "quota_slot_spent",
            "quota_event": {"event_type": "quota_slot_spent", "run_generated_at": "old", "slots": 3},
        },
        # Undated row at end
        {
            "goal_id": "goal-q",
            "generated_at": None,
            "classification": "quota_slot_spent",
        },
    ]
    unsorted = goal_quota_with_spend_ledger(goal, runs_desc, now=now, runs_sorted_desc=False)
    sorted_fast = goal_quota_with_spend_ledger(goal, runs_desc, now=now, runs_sorted_desc=True)
    assert sorted_fast == unsorted
    assert sorted_fast["spent_slots"] == 2


def test_status_singleflight_coalesces_concurrent_and_refreshes_sequential() -> None:
    server = SimpleNamespace()
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def producer() -> tuple[int, dict[str, object]]:
        nonlocal calls
        calls += 1
        started.set()
        release.wait(timeout=5.0)
        return 200, {"ok": True, "call": calls}

    results: list[tuple[int, dict[str, object]]] = []
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            results.append(_run_status_singleflight(server, ("goal-1", None, False, ("goal-overview",)), producer))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for t in threads:
        t.start()
    assert started.wait(timeout=5.0)
    time.sleep(0.05)
    release.set()
    for t in threads:
        t.join(timeout=5.0)

    assert not errors
    assert calls == 1
    assert len(results) == 5
    assert all(r == (200, {"ok": True, "call": 1}) for r in results)

    # Sequential request after completion runs fresh (zero TTL staleness).
    next_res = _run_status_singleflight(
        server,
        ("goal-1", None, False, ("goal-overview",)),
        lambda: (200, {"ok": True, "call": 2}),
    )
    assert next_res == (200, {"ok": True, "call": 2})

    # Producer error propagates cleanly to all concurrent waiters and clears slot.
    err_started = threading.Event()
    err_release = threading.Event()

    def failing() -> tuple[int, dict[str, object]]:
        err_started.set()
        err_release.wait(timeout=5.0)
        raise RuntimeError("boom")

    caught: list[str] = []

    def fail_worker() -> None:
        try:
            _run_status_singleflight(server, ("goal-err",), failing)
        except RuntimeError as exc:
            caught.append(str(exc))

    fthreads = [threading.Thread(target=fail_worker) for _ in range(3)]
    for t in fthreads:
        t.start()
    assert err_started.wait(timeout=5.0)
    time.sleep(0.03)
    err_release.set()
    for t in fthreads:
        t.join(timeout=5.0)
    assert caught == ["boom", "boom", "boom"]
    assert _run_status_singleflight(server, ("goal-err",), lambda: (200, {"ok": True})) == (200, {"ok": True})


def test_compact_goal_overview_projection_strips_bloat_and_preserves_contract() -> None:
    huge_note = "x" * 200_000
    full_projection = {
        "ok": True,
        "goal_filter": "goal-alpha",
        "workspace_registry_revision": "rev-1",
        "todo_index": {"items": [{"todo_id": "t1", "note": huge_note}]},
        "agent_management_projection": {"agents": [{"id": "a1"}]},
        "attention_queue": {
            "available": True,
            "item_count": 1,
            "goal_filter": "goal-alpha",
            "goal_filter_applied": True,
            "items": [
                {
                    "goal_id": "goal-alpha",
                    "status": "active_state_agent_todo",
                    "activation_state": "active",
                    "waiting_on": "agent",
                    "recommended_action": "Continue active task",
                    "project_asset": {"huge": huge_note},
                    "user_todos": {
                        "open_count": 1,
                        "done_count": 2,
                        "total_count": 3,
                        "items": [{"todo_id": "u1", "text": "Review PR", "status": "open", "note": huge_note}],
                    },
                    "agent_todos": {
                        "open_count": 2,
                        "done_count": 5,
                        "total_count": 7,
                        "items": [
                            {
                                "todo_id": "m1",
                                "text": "Monitor PRs",
                                "title": "PR Monitor",
                                "status": "open",
                                "done": False,
                                "task_class": "continuous_monitor",
                                "claimed_by": "review-a",
                                "cadence": "5m",
                                "next_due_at": "2026-12-08T16:00:00Z",
                                "last_checked_at": "2026-12-08T15:55:00Z",
                                "watch_only": True,
                                "note": huge_note,
                                "evidence": huge_note,
                            }
                        ],
                    },
                }
            ],
        },
        "run_history": {
            "available": True,
            "goal_count": 1,
            "run_count": 25000,
            "goals": [
                {
                    "id": "goal-alpha",
                    "display_name": "Alpha Goal",
                    "latest_runs": [{"summary": huge_note}],
                    "host_thread_activity": {
                        "schema_version": "loopx_host_thread_activity_v0",
                        "observed_at": "2026-12-08T15:55:00Z",
                        "completeness": "complete",
                        "threads": [{"agent_id": "review-a", "host_surface": "codex-app", "state": "turn_open"}],
                    },
                }
            ],
            "recent_runs": [{"summary": huge_note}],
        },
        "goal_channel_notification_projection": {
            "goals": [{"goal_id": "goal-alpha", "configured": True, "enabled": True, "target_ref": "chat_1"}]
        },
    }

    compact = _compact_goal_overview_projection(full_projection, goal_id="goal-alpha")
    encoded = json.dumps(compact, ensure_ascii=False)
    assert len(encoded) < 4096
    assert "todo_index" not in compact
    assert "agent_management_projection" not in compact
    row = compact["attention_queue"]["items"][0]
    assert row["goal_channel_projection"] == {"display_name": "Alpha Goal"}
    assert "project_asset" not in row
    assert "note" not in row["user_todos"]["items"][0]
    assert "note" not in row["agent_todos"]["items"][0]
    assert row["agent_todos"]["items"][0]["task_class"] == "continuous_monitor"
    assert row["agent_todos"]["items"][0]["cadence"] == "5m"
    assert "latest_runs" not in compact["run_history"]["goals"][0]
    assert compact["run_history"]["goals"][0]["host_thread_activity"]["completeness"] == "complete"
    assert compact["goal_channel_notification_projection"]["goals"][0]["target_ref"] == "chat_1"


def test_status_singleflight_separates_default_and_explicit_goal_id_queries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request
    from loopx.chat import status_api
    from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

    runtime = tmp_path / "runtime"
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-alpha",
                        "repo": str(repo),
                        "state_file": str(repo / "ACTIVE_GOAL_STATE.md"),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    started = threading.Event()
    release = threading.Event()
    collect_calls = 0
    calls_lock = threading.Lock()

    def slow_collect_status(**kwargs: object) -> dict[str, object]:
        nonlocal collect_calls
        with calls_lock:
            collect_calls += 1
            first_call = collect_calls == 1
        if first_call:
            started.set()
            release.wait(timeout=5.0)
        return {
            "ok": True,
            "goal_filter": kwargs.get("goal_id"),
            "attention_queue": {"available": True, "item_count": 0, "items": []},
            "run_history": {"available": True, "goal_count": 0, "run_count": 0, "goals": []},
        }

    monkeypatch.setattr(status_api, "collect_status", slow_collect_status)

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root = runtime
    server.scan_roots = [repo]
    server.selected_goal_id = "goal-alpha"
    server.limit = 10
    server.verbose = False
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        def fetch_json(path: str) -> dict[str, object]:
            with urllib.request.urlopen(f"{base_url}{path}", timeout=5.0) as resp:
                return json.loads(resp.read().decode("utf-8"))

        responses: dict[str, dict[str, object]] = {}

        def fetch_default() -> None:
            responses["default"] = fetch_json("/status.json")

        def fetch_explicit() -> None:
            responses["explicit"] = fetch_json("/status.json?goal_id=goal-alpha")

        t_default = threading.Thread(target=fetch_default)
        t_explicit = threading.Thread(target=fetch_explicit)
        t_default.start()
        assert started.wait(timeout=5.0)
        t_explicit.start()
        time.sleep(0.05)
        release.set()
        t_default.join(timeout=5.0)
        t_explicit.join(timeout=5.0)

        standalone_explicit = fetch_json("/status.json?goal_id=goal-alpha")
        assert "workspace_registry_revision" not in responses["default"]
        assert responses["explicit"]["workspace_registry_revision"] == standalone_explicit["workspace_registry_revision"]
        assert isinstance(responses["explicit"]["workspace_registry_revision"], str)
        assert responses["explicit"]["workspace_registry_revision"]
    finally:
        server.shutdown()
        server.server_close()
