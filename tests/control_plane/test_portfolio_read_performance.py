"""Unit and parity tests for Wave 2B portfolio read performance caches."""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

import loopx.control_plane.goals.peer_coordination_digest_source as peer_digest_module
import loopx.goal_portfolio as portfolio
from loopx.control_plane.coordination.canonical_snapshot import read_canonical_snapshot
from loopx.control_plane.coordination.coordination_state_contract_generated import (
    LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_RESULT_SCHEMA,
)
from loopx.control_plane.effect_runtime import (
    _REQUEST_RUNTIME_REVISION,
    effect_runtime_request_scope,
)
from loopx.control_plane.runtime.index_snapshot_cache import clear_index_snapshot_cache
from loopx.control_plane.runtime.read_scope_cache import (
    active_portfolio_read_cache,
    portfolio_read_cache_scope,
)
from loopx.control_plane.runtime.run_context_retention import (
    compact_goal_semantic_history,
    goal_semantic_history_from_runs,
)
from loopx.history import load_index_snapshot
from loopx.status import compact_run

NOW = datetime(2026, 9, 10, 6, tzinfo=timezone.utc)


def _write_index(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


def _fake_snapshot_page(
    *,
    goal_id: str,
    todos: list[dict[str, Any]],
    leases: list[dict[str, Any]] | None = None,
    include_leases: bool = False,
    revision: str = "rev-1",
) -> dict[str, Any]:
    lease_rows = leases or []
    page: dict[str, Any] = {
        "schema_version": LOCAL_COORDINATION_TODO_SNAPSHOT_PAGE_RESULT_SCHEMA,
        "status": "page",
        "source_authority": "local_sqlite",
        "decision_read_from_provider": True,
        "legacy_fallback_used": False,
        "snapshot": {
            "goal_id": goal_id,
            "store_identity": "store-1",
            "provider_revision": revision,
            "cursor": "cur-1",
            "query_sha256": "a" * 64,
            "todo_count": len(todos),
            "lease_count": len(lease_rows) if include_leases else 0,
        },
        "metadata": {
            "todo_read_model": {"records_sha256": "b" * 64},
        },
        "todos": todos,
        "next": None,
    }
    if include_leases:
        page["leases"] = lease_rows
    return page


def _synthetic_status(goal_id: str, *, stamp: str = "2026-09-10T05:00:00Z") -> dict[str, Any]:
    delivery = {
        "goal_id": goal_id,
        "agent_id": "worker",
        "todo_id": f"todo-{goal_id}",
        "generated_at": stamp,
        "delivery_outcome": "outcome_progress",
        "progress_observation": {
            "schema_version": "typed_progress_observation_v0",
            "result_class": "advanced",
            "work_item_id": f"todo-{goal_id}",
            "evidence_ids": [f"ev-{goal_id}"],
        },
    }
    history = compact_goal_semantic_history(
        goal_semantic_history_from_runs([delivery]), compact_run=compact_run
    )
    return {
        "ok": True,
        "run_history": {
            "goals": [
                {
                    "id": goal_id,
                    "latest_status_run": delivery,
                    "latest_runs": [delivery],
                    "semantic_history": history,
                }
            ]
        },
    }


def test_load_index_snapshot_cache_hit_invalidation_mutation_and_bypass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_index_snapshot_cache()
    index_path = tmp_path / "goals" / "alpha" / "runs" / "index.jsonl"
    artifact_json = tmp_path / "run-1.json"

    # Missing file is never cached.
    missing = load_index_snapshot(index_path, include_artifact_status=False)
    assert missing.records == []
    assert missing.digest is None

    row1: dict[str, object] = {
        "generated_at": "2026-09-10T05:00:00Z",
        "run_id": "run-1",
        "classification": "progress",
        "agent_id": "worker",
        "json_path": str(artifact_json),
        "markdown_path": str(tmp_path / "run-1.md"),
    }
    _write_index(index_path, [row1])

    loads_calls = 0
    real_loads = json.loads

    def counting_loads(text: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(
        "loopx.control_plane.runtime.index_snapshot_cache.json.loads",
        counting_loads,
    )

    first = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    assert len(first.records) == 1
    # Mutating the returned record from the cache-miss read must not pollute cache.
    first.records[0]["mutated_first"] = True

    second = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    assert second.digest == first.digest
    assert "mutated_first" not in second.records[0]
    second.records[0]["mutated_second"] = True

    third = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    assert "mutated_second" not in third.records[0]

    # include_artifact_status=True always bypasses the cache and checks disk freshly.
    full_before = load_index_snapshot(index_path, include_artifact_status=True)
    assert loads_calls == 2
    assert full_before.records[0]["json_exists"] is False
    artifact_json.write_text("{}\n", encoding="utf-8")
    full_after = load_index_snapshot(index_path, include_artifact_status=True)
    assert loads_calls == 3
    assert full_after.records[0]["json_exists"] is True

    # Appending to the index file changes stat and invalidates the cache automatically.
    row2: dict[str, object] = {
        "generated_at": "2026-09-10T05:01:00Z",
        "run_id": "run-2",
        "classification": "progress",
        "agent_id": "worker",
    }
    with index_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row2) + "\n")

    updated = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 5
    assert [r["run_id"] for r in updated.records] == ["run-1", "run-2"]
    assert updated.digest != first.digest


def test_load_index_snapshot_isolates_nested_dict_and_list_mutations_on_miss_and_hit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_index_snapshot_cache()
    index_path = tmp_path / "goals" / "nested" / "runs" / "index.jsonl"
    original_row: dict[str, Any] = {
        "generated_at": "2026-09-10T05:00:00Z",
        "run_id": "run-nested-1",
        "classification": "progress",
        "agent_id": "worker",
        "ack_outcomes": {
            "todo_ack": {
                "status": "accepted",
                "tags": ["canonical", "verified"],
                "details": {"attempt": 1},
            },
            "events": [
                {"channel": "receipt", "state": "ok", "codes": [200, 201]},
            ],
        },
        "progress_observation": {
            "result_class": "advanced",
            "evidence_ids": ["ev-1", "ev-2"],
        },
    }
    _write_index(index_path, [original_row])

    loads_calls = 0
    real_loads = json.loads

    def counting_loads(text: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal loads_calls
        loads_calls += 1
        return real_loads(text, *args, **kwargs)

    monkeypatch.setattr(
        "loopx.control_plane.runtime.index_snapshot_cache.json.loads",
        counting_loads,
    )

    # First read (cache miss): mutate nested dicts, nested lists, and dicts inside lists.
    first = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    first_rec: dict[str, Any] = first.records[0]
    first_rec["ack_outcomes"]["todo_ack"]["status"] = "mutated_miss"
    first_rec["ack_outcomes"]["todo_ack"]["tags"].append("mutated_miss_tag")
    first_rec["ack_outcomes"]["todo_ack"]["details"]["attempt"] = 99
    first_rec["ack_outcomes"]["events"][0]["state"] = "mutated_miss_event"
    first_rec["ack_outcomes"]["events"][0]["codes"].append(500)
    first_rec["ack_outcomes"]["events"].append({"channel": "injected"})
    first_rec["progress_observation"]["evidence_ids"].clear()

    # Second read (cache hit): must match original disk row; then mutate nested containers again.
    second = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    assert second.digest == first.digest
    assert second.records[0] == original_row

    second_rec: dict[str, Any] = second.records[0]
    second_rec["ack_outcomes"]["todo_ack"]["status"] = "mutated_hit"
    second_rec["ack_outcomes"]["todo_ack"]["tags"][0] = "mutated_hit_tag"
    second_rec["ack_outcomes"]["todo_ack"]["details"]["extra"] = True
    second_rec["ack_outcomes"]["events"][0]["state"] = "mutated_hit_event"
    second_rec["ack_outcomes"]["events"][0]["codes"].clear()
    second_rec["progress_observation"]["evidence_ids"].append("ev-injected")

    # Third read (cache hit): must still match original disk row and uncached disk read.
    third = load_index_snapshot(index_path, include_artifact_status=False)
    assert loads_calls == 1
    assert third.digest == first.digest
    assert third.records[0] == original_row

    direct = load_index_snapshot(index_path, include_artifact_status=True)
    assert loads_calls == 2
    assert direct.digest == first.digest
    direct_clean = {
        k: v
        for k, v in direct.records[0].items()
        if k not in ("json_exists", "markdown_exists")
    }
    assert third.records[0] == direct_clean


def test_load_index_snapshot_isolates_duplicate_merged_nested_records(
    tmp_path: Path,
) -> None:
    clear_index_snapshot_cache()
    index_path = tmp_path / "goals" / "merged" / "runs" / "index.jsonl"
    row_initial: dict[str, Any] = {
        "generated_at": "2026-09-10T05:00:00Z",
        "run_id": "run-dup-1",
        "agent_id": "worker",
        "ack_outcomes": {"todo_ack": {"status": "pending", "tags": ["v1"]}},
    }
    row_update: dict[str, Any] = {
        "generated_at": "2026-09-10T05:00:00Z",
        "run_id": "run-dup-1",
        "agent_id": "worker",
        "ack_outcomes": {"todo_ack": {"status": "accepted", "tags": ["v2"]}},
    }
    _write_index(index_path, [row_initial, row_update])

    miss = load_index_snapshot(index_path, include_artifact_status=False)
    assert len(miss.records) == 1
    miss_rec: dict[str, Any] = miss.records[0]
    miss_rec["ack_outcomes"]["todo_ack"]["tags"].append("corrupted")

    hit = load_index_snapshot(index_path, include_artifact_status=False)
    hit_rec: dict[str, Any] = hit.records[0]
    assert hit_rec["ack_outcomes"] == {
        "todo_ack": {"status": "accepted", "tags": ["v2"]}
    }
    hit_rec["ack_outcomes"]["todo_ack"]["status"] = "corrupted-hit"

    hit_again = load_index_snapshot(index_path, include_artifact_status=False)
    assert hit_again.records[0]["ack_outcomes"] == {
        "todo_ack": {"status": "accepted", "tags": ["v2"]}
    }


def test_load_index_snapshot_preserves_strict_unicode_error_and_never_caches_damage(
    tmp_path: Path,
) -> None:
    clear_index_snapshot_cache()
    index_path = tmp_path / "goals" / "broken" / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(b'{"run_id":"ok"}\n\xff\xfe\n')

    with pytest.raises(UnicodeDecodeError):
        load_index_snapshot(index_path, include_artifact_status=False)

    tolerated = load_index_snapshot(
        index_path, include_artifact_status=False, tolerate_undecodable=True
    )
    assert tolerated.undecodable_count == 1
    assert tolerated.invalid_count == 1
    assert len(tolerated.records) == 1

    # Strict read still raises after tolerated read (error was never cached).
    with pytest.raises(UnicodeDecodeError):
        load_index_snapshot(index_path, include_artifact_status=False)

    skipped = load_index_snapshot(
        index_path, include_artifact_status=False, skip_invalid_encoding=True
    )
    assert skipped.undecodable_count == 0
    assert skipped.invalid_count == 1


def test_portfolio_read_cache_scope_deduplicates_canonical_snapshot_and_isolates_mutations() -> None:
    rpc_calls: list[dict[str, Any]] = []
    revision_counter = {"n": 0}

    def fake_rpc(method: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        rpc_calls.append({"method": method, "payload": payload})
        revision_counter["n"] += 1
        lease_ids = payload.get("lease_todo_ids")
        if lease_ids is not None:
            todos: list[dict[str, Any]] = []
            leases = [{"todo_id": tid, "holder": {"agent": "a1"}} for tid in lease_ids]
        else:
            todos = [{"todo_id": "t1", "meta": {"tag": "initial"}}]
            leases = [{"todo_id": "t1", "holder": {"agent": "a1"}}] if payload["include_leases"] else []
        return _fake_snapshot_page(
            goal_id=payload["goal_id"],
            todos=todos,
            leases=leases,
            include_leases=bool(payload["include_leases"]),
            revision=f"rev-{revision_counter['n']}",
        )

    # Outside scope: never cached.
    out1 = read_canonical_snapshot(
        rpc=fake_rpc,
        runtime_root="/tmp/rt",
        goal_id="alpha",
        include_leases=False,
        projection_readback=None,
        timeout=5.0,
    )
    out2 = read_canonical_snapshot(
        rpc=fake_rpc,
        runtime_root="/tmp/rt",
        goal_id="alpha",
        include_leases=False,
        projection_readback=None,
        timeout=5.0,
    )
    assert len(rpc_calls) == 2
    assert out1["provider_revision"] != out2["provider_revision"]

    rpc_calls.clear()
    with portfolio_read_cache_scope():
        first = read_canonical_snapshot(
            rpc=fake_rpc,
            runtime_root="/tmp/rt",
            goal_id="alpha",
            include_leases=True,
            projection_readback=None,
            timeout=5.0,
        )
        assert len(rpc_calls) == 1
        # Deep mutation of returned payload must not corrupt cached entry.
        first["todos"][0]["meta"]["tag"] = "mutated"
        first["leases"][0]["holder"]["agent"] = "mutated"

        second = read_canonical_snapshot(
            rpc=fake_rpc,
            runtime_root="/tmp/rt",
            goal_id="alpha",
            include_leases=True,
            projection_readback=None,
            timeout=5.0,
        )
        assert len(rpc_calls) == 1
        assert second["todos"][0]["meta"]["tag"] == "initial"
        assert second["leases"][0]["holder"]["agent"] == "a1"

        # Normalized sorted lease_todo_ids share the same key.
        lease1 = read_canonical_snapshot(
            rpc=fake_rpc,
            runtime_root="/tmp/rt",
            goal_id="alpha",
            include_leases=True,
            projection_readback=None,
            timeout=5.0,
            lease_todo_ids={"t2", "t1"},
        )
        lease2 = read_canonical_snapshot(
            rpc=fake_rpc,
            runtime_root="/tmp/rt",
            goal_id="alpha",
            include_leases=True,
            projection_readback=None,
            timeout=5.0,
            lease_todo_ids={"t1", "t2"},
        )
        assert len(rpc_calls) == 2
        assert lease1 == lease2

        # Failed RPC payloads are never cached.
        failed_calls = {"n": 0}

        def failing_rpc(method: str, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            failed_calls["n"] += 1
            return {"status": "unavailable", "reason_code": "transient_err"}

        f1 = read_canonical_snapshot(
            rpc=failing_rpc,
            runtime_root="/tmp/rt",
            goal_id="beta",
            include_leases=False,
            projection_readback=None,
            timeout=5.0,
        )
        f2 = read_canonical_snapshot(
            rpc=failing_rpc,
            runtime_root="/tmp/rt",
            goal_id="beta",
            include_leases=False,
            projection_readback=None,
            timeout=5.0,
        )
        assert f1["status"] == "unavailable"
        assert f2["status"] == "unavailable"
        assert failed_calls["n"] == 2

    # After context exit, cache is cleared (zero cross-request staleness).
    after = read_canonical_snapshot(
        rpc=fake_rpc,
        runtime_root="/tmp/rt",
        goal_id="alpha",
        include_leases=True,
        projection_readback=None,
        timeout=5.0,
    )
    assert len(rpc_calls) == 3
    assert after["provider_revision"] != first["provider_revision"]


def test_portfolio_read_cache_scope_deduplicates_shared_goal_work_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root = tmp_path / "runtime"
    calls = {"n": 0}
    fail_mode = {"active": False}

    def fake_effect_runtime_result(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        assert method == "goal.shared_goal_work_source.read"
        calls["n"] += 1
        if fail_mode["active"]:
            return {"ok": False, "reason_code": "transient_err"}
        return {
            "ok": True,
            "goal_id": payload["goal_id"],
            "observed_at": "2026-09-10T05:00:00Z",
            "canonical_basis": {
                "source_authority": "local_sqlite",
                "provider_revision": f"rev-{calls['n']}",
                "records_sha256": "c" * 64,
            },
            "items": [
                {
                    "todo_id": "t1",
                    "status": "open",
                    "claimed_by": "worker",
                    "priority": "P1",
                    "lease": {"todo_id": "t1", "holder": {"agent": "worker"}},
                }
            ],
        }

    monkeypatch.setattr(
        peer_digest_module, "effect_runtime_result", fake_effect_runtime_result
    )

    with portfolio_read_cache_scope():
        first = peer_digest_module._read_shared_goal_work_source(
            goal_id="alpha", runtime_root=runtime_root
        )
        assert isinstance(first, dict)
        assert calls["n"] == 1
        # Mutate returned items & canonical_basis deeply on cache-miss read.
        first["items"][0]["lease"]["holder"]["agent"] = "mutated"
        first["items"].append({"todo_id": "injected"})
        first["canonical_basis"]["provider_revision"] = "corrupted"

        second = peer_digest_module._read_shared_goal_work_source(
            goal_id="alpha", runtime_root=runtime_root
        )
        assert isinstance(second, dict)
        assert calls["n"] == 1
        assert second is not first
        assert len(second["items"]) == 1
        assert second["items"][0]["lease"]["holder"]["agent"] == "worker"
        assert second["canonical_basis"]["provider_revision"] == "rev-1"

        # Mutate cache-hit read and verify third hit stays clean.
        second["items"][0]["lease"]["holder"]["agent"] = "mutated-hit"
        second_repeat = peer_digest_module._read_shared_goal_work_source(
            goal_id="alpha", runtime_root=runtime_root
        )
        assert isinstance(second_repeat, dict)
        assert calls["n"] == 1
        assert second_repeat["items"][0]["lease"]["holder"]["agent"] == "worker"

        # Non-ok responses are never cached.
        fail_mode["active"] = True
        assert (
            peer_digest_module._read_shared_goal_work_source(
                goal_id="beta", runtime_root=runtime_root
            )
            is None
        )
        assert (
            peer_digest_module._read_shared_goal_work_source(
                goal_id="beta", runtime_root=runtime_root
            )
            is None
        )
        assert calls["n"] == 3
        fail_mode["active"] = False

    # After context exit, a fresh read occurs.
    third = peer_digest_module._read_shared_goal_work_source(
        goal_id="alpha", runtime_root=runtime_root
    )
    assert isinstance(third, dict)
    assert calls["n"] == 4
    assert third["canonical_basis"]["provider_revision"] == "rev-4"


def test_build_goal_portfolio_parallel_parity_ordering_and_scope_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "goals": [
                    {"id": "alpha", "coordination": {"registered_agents": ["worker"]}},
                    {"id": "beta", "coordination": {"registered_agents": ["worker"]}},
                    {"id": "gamma", "coordination": {"registered_agents": ["worker"]}},
                    {"id": "delta", "coordination": {"registered_agents": ["worker"]}},
                    {"id": "secret-unrequested", "coordination": {"registered_agents": ["worker"]}},
                    {
                        "id": "stopped-goal",
                        "activation": {"state": "stopped"},
                        "coordination": {"registered_agents": ["worker"]},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )

    lock = threading.Lock()
    read_goals: list[str] = []
    worker_threads: set[int] = set()
    worker_caches: list[int] = []
    worker_revisions: list[int] = []

    def fake_collect_status(**kwargs: Any) -> dict[str, Any]:
        goal_id = kwargs["goal_id"]
        # Reverse sleep durations so later-sorted goals finish first.
        delays = {"alpha": 0.04, "beta": 0.025, "gamma": 0.01, "delta": 0.0}
        time.sleep(delays.get(goal_id, 0.0))
        cache = active_portfolio_read_cache()
        revision = _REQUEST_RUNTIME_REVISION.get()
        with lock:
            read_goals.append(goal_id)
            worker_threads.add(threading.get_ident())
            if cache is not None:
                worker_caches.append(id(cache))
            if revision is not None:
                worker_revisions.append(id(revision))
        return _synthetic_status(goal_id)

    monkeypatch.setattr(portfolio, "collect_status", fake_collect_status)
    monkeypatch.setattr(
        portfolio,
        "build_quota_should_run",
        lambda *args, **kwargs: {
            "ok": True,
            "agent_identity": {"agent_id": kwargs["agent_id"]},
            "waiting_on": "codex",
            "normal_delivery_allowed": True,
            "selected_todo": {
                "todo_id": f"todo-{kwargs['goal_id']}",
                "goal_id": kwargs["goal_id"],
                "status": "open",
                "role": "agent",
            },
        },
    )

    target_ids = ["delta", "alpha", "gamma", "beta", "stopped-goal"]
    with effect_runtime_request_scope():
        parent_revision_id = id(_REQUEST_RUNTIME_REVISION.get())
        parallel_result = portfolio.build_goal_portfolio(
            registry_path=registry_path,
            goal_ids=target_ids,
            include_stopped=False,
            limit=8,
            now=NOW,
        )

    # Strict scope isolation: unrequested and stopped goals are never read.
    assert set(read_goals) == {"alpha", "beta", "gamma", "delta"}
    assert "secret-unrequested" not in read_goals
    assert "stopped-goal" not in read_goals
    # Deterministic sorted selected ordering despite out-of-order completion.
    assert [row["goal_id"] for row in parallel_result["goals"]] == [
        "alpha",
        "beta",
        "delta",
        "gamma",
        "stopped-goal",
    ]
    # Parallel execution used multiple threads, shared parent runtime revision,
    # and gave each goal its own isolated read cache.
    assert len(worker_threads) > 1
    assert set(worker_revisions) == {parent_revision_id}
    assert len(set(worker_caches)) == 4

    # Compare against serial per-goal execution for exact output parity.
    serial_rows = []
    for goal_id in ["alpha", "beta", "delta", "gamma", "stopped-goal"]:
        single = portfolio.build_goal_portfolio(
            registry_path=registry_path,
            goal_ids=[goal_id],
            include_stopped=False,
            limit=8,
            now=NOW,
        )
        serial_rows.append(single["goals"][0])
    assert parallel_result["goals"] == serial_rows
