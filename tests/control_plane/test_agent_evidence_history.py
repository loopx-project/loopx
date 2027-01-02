from __future__ import annotations

import json

import pytest

from loopx.control_plane.runtime.agent_evidence_history import (
    build_agent_scoped_evidence_log,
    project_evidence_log_read_receipts,
)


@pytest.mark.parametrize(
    "unsafe_summary",
    [
        "access_key=should-not-surface",
        "secret-key:should-not-surface",
        "sk=should-not-surface",
        "/private/tmp/owner-only/evidence.json",
    ],
)
def test_evidence_log_reuses_the_shared_public_safety_boundary(
    unsafe_summary: str,
) -> None:
    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=[
            {
                "agent_id": "codex-agent",
                "event_kind": "validation",
                "recorded_at": "2026-08-12T00:00:00Z",
                "summary": unsafe_summary,
            }
        ],
        history_runs=[],
    )

    assert unsafe_summary not in json.dumps(payload)
    assert payload["ledger"] == [
        {
            "source": "rollout_event_log",
            "recorded_at": "2026-08-12T00:00:00Z",
            "event_id": None,
            "event_kind": "validation",
            "agent_id": "codex-agent",
        }
    ]


def test_evidence_log_keeps_safe_compact_prose() -> None:
    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=[
            {
                "agent_id": "codex-agent",
                "event_kind": "validation",
                "recorded_at": "2026-08-12T00:00:00Z",
                "summary": "authorization token label is safe as prose",
            }
        ],
        history_runs=[],
    )

    assert payload["ledger"][0]["summary"] == (
        "authorization token label is safe as prose"
    )


def test_history_todo_filter_avoids_prefix_collisions() -> None:
    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=[],
        history_runs=[
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-18T00:00:00Z",
                "todo_id": "todo_abcd",
                "classification": "todo_abc follow-up after todo_abcd",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-18T01:00:00Z",
                "classification": "todo_abc completed",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-18T02:00:00Z",
                "todo_id": "todo_abc",
                "classification": "todo_abc completed",
            },
        ],
        todo_id="todo_abc",
    )

    assert payload["run_history_ref_count"] == 2
    assert [row["classification"] for row in payload["ledger"]] == [
        "todo_abc completed",
        "todo_abc completed",
    ]


def _completed_evidence_read(*, event_id, recorded_at):
    return {
        "event_kind": "evidence_log_read",
        "status": "completed",
        "goal_id": "public-goal",
        "agent_id": "codex-agent",
        "event_id": event_id,
        "recorded_at": recorded_at,
        "details": {"command": "loopx evidence-log"},
    }


def test_chronology_normalizes_offsets_for_receipts_ledger_and_frontier() -> None:
    receipt_events = [
        _completed_evidence_read(event_id="read-early", recorded_at="2026-08-18T10:00:00+08:00"),
        _completed_evidence_read(event_id="read-late", recorded_at="2026-08-18T03:00:00Z"),
        _completed_evidence_read(event_id="read-overflow", recorded_at="9999-12-31T23:59:59-23:59"),
    ]
    receipts = project_evidence_log_read_receipts(receipt_events)
    assert [row["event_id"] for row in receipts] == [
        "read-late",
        "read-early",
        "read-overflow",
    ]

    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=[],
        history_runs=[
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-18T10:00:00+08:00",
                "classification": "current-early",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-18T03:00:00Z",
                "classification": "current-late",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "other-agent",
                "generated_at": "2026-08-18T10:00:00+08:00",
                "classification": "other-early",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "other-agent",
                "generated_at": "2026-08-18T03:00:00Z",
                "classification": "other-late",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "other-agent",
                "generated_at": "not-a-timestamp",
                "classification": "other-malformed",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "not-a-timestamp",
                "classification": "current-malformed",
            },
        ],
    )

    assert [row["classification"] for row in payload["ledger"]] == [
        "current-late",
        "current-early",
        "current-malformed",
    ]
    assert payload["other_agent_frontier"]["items"][0]["classification"] == (
        "other-late"
    )


def test_build_agent_scoped_evidence_log_sanitizes_only_selected_rows_and_preserves_ties(
    monkeypatch,
) -> None:
    from loopx.control_plane.runtime import agent_evidence_history as history_mod

    safe_event_calls = 0
    safe_run_calls = 0
    orig_safe_event = history_mod._safe_rollout_event_row
    orig_safe_run = history_mod._safe_run_history_row

    def count_event(event):
        nonlocal safe_event_calls
        safe_event_calls += 1
        return orig_safe_event(event)

    def count_run(run):
        nonlocal safe_run_calls
        safe_run_calls += 1
        return orig_safe_run(run)

    monkeypatch.setattr(history_mod, "_safe_rollout_event_row", count_event)
    monkeypatch.setattr(history_mod, "_safe_run_history_row", count_run)

    rollout_events = [
        {
            "event_id": f"old-ev-{index}",
            "event_kind": "quota_spend",
            "agent_id": "codex-agent",
            "recorded_at": f"2026-08-01T00:{index:02d}:00Z",
            "summary": f"old event {index}",
        }
        for index in range(30)
    ] + [
        {
            "event_id": "tie-ev-first",
            "event_kind": "quota_spend",
            "agent_id": "codex-agent",
            "recorded_at": "2026-08-20T12:00:00Z",
            "summary": "first tied event",
        },
        {
            "event_id": "tie-ev-second",
            "event_kind": "quota_spend",
            "agent_id": "codex-agent",
            "recorded_at": "2026-08-20T12:00:00Z",
            "summary": "second tied event",
        },
    ]
    history_runs = (
        row
        for row in [
            *[
                {
                    "goal_id": "public-goal",
                    "agent_id": "codex-agent",
                    "generated_at": f"2026-08-02T00:{index:02d}:00Z",
                    "classification": f"old-run-{index}",
                }
                for index in range(20)
            ],
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-20T12:00:00Z",
                "classification": "tie-run-first",
            },
            {
                "goal_id": "public-goal",
                "agent_id": "codex-agent",
                "generated_at": "2026-08-20T12:00:00Z",
                "classification": "tie-run-second",
            },
            *[
                {
                    "goal_id": "public-goal",
                    "agent_id": f"peer-{index % 5}",
                    "generated_at": f"2026-08-10T00:{index:02d}:00Z",
                    "classification": f"peer-run-{index}",
                }
                for index in range(25)
            ],
        ]
    )

    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=rollout_events,
        history_runs=history_runs,
        limit=3,
    )

    assert payload["matched_count"] == 54
    assert payload["rollout_event_count"] == 32
    assert payload["run_history_ref_count"] == 22
    assert payload["ledger_count"] == 3
    assert payload["truncated"] is True
    # For equal timestamps, "run_history" sorts before "rollout_event_log" under
    # reverse=True, and within the same source earlier rows win stably.
    assert [
        (row["source"], row.get("classification") or row.get("event_id"))
        for row in payload["ledger"]
    ] == [
        ("run_history", "tie-run-first"),
        ("run_history", "tie-run-second"),
        ("rollout_event_log", "tie-ev-first"),
    ]
    assert payload["other_agent_frontier"]["item_count"] == 3
    assert [item["agent_id"] for item in payload["other_agent_frontier"]["items"]] == [
        "peer-4",
        "peer-3",
        "peer-2",
    ]
    # Only the 1 winning event and 2 winning runs + 3 frontier winners were sanitized.
    assert safe_event_calls == 1
    assert safe_run_calls == 5

    safe_event_calls = 0
    safe_run_calls = 0
    zero_limit = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=rollout_events,
        history_runs=[],
        limit=0,
    )
    assert zero_limit["matched_count"] == 32
    assert zero_limit["ledger"] == []
    assert zero_limit["truncated"] is True
    assert safe_event_calls == 0
    assert safe_run_calls == 0


@pytest.mark.parametrize("history_runs", [True, False])
def test_build_agent_scoped_evidence_log_snapshots_reused_stream_rows(
    history_runs: bool,
) -> None:
    def reused_event_rows():
        row = {
            "event_id": "event-2",
            "event_kind": "quota_spend",
            "agent_id": "codex-agent",
            "recorded_at": "2026-08-20T00:00:00Z",
            "summary": "second event",
        }
        yield row
        row.update(
            event_id="event-1",
            recorded_at="2026-08-19T00:00:00Z",
            summary="first event",
        )
        yield row

    def reused_run_rows():
        row = {
            "goal_id": "public-goal",
            "agent_id": "codex-agent",
            "generated_at": "2026-08-20T00:00:00Z",
            "classification": "run-2",
        }
        yield row
        row.update(
            generated_at="2026-08-19T00:00:00Z",
            classification="run-1",
        )
        yield row

    payload = build_agent_scoped_evidence_log(
        goal_id="public-goal",
        agent_id="codex-agent",
        rollout_events=[] if history_runs else reused_event_rows(),
        history_runs=reused_run_rows() if history_runs else [],
        limit=2,
    )

    assert [
        row.get("classification") or row.get("event_id") for row in payload["ledger"]
    ] == (["run-2", "run-1"] if history_runs else ["event-2", "event-1"])
    assert [row["recorded_at"] for row in payload["ledger"]] == [
        "2026-08-20T00:00:00Z",
        "2026-08-19T00:00:00Z",
    ]


def test_agent_evidence_history_uses_o1_rpc_and_accepts_containers_and_enums(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import copy
    from enum import Enum
    from loopx.control_plane.runtime import agent_evidence_history

    class KindEnum(str, Enum):
        VALIDATION = "validation"

    calls: list[tuple[str, str]] = []
    real_rpc = agent_evidence_history.effect_runtime_projection_result

    def spy_rpc(method: str, params: dict) -> object:
        calls.append((method, str(params.get("operation"))))
        return real_rpc(method, params)

    monkeypatch.setattr(
        agent_evidence_history, "effect_runtime_projection_result", spy_rpc
    )

    events = [
        {
            "agent_id": "codex-agent",
            "event_kind": KindEnum.VALIDATION,
            "recorded_at": f"2026-08-18T0{index}:00:00Z",
            "summary": f"Check {index}",
            "causality": {"refs": {"r1", "r2"}},
        }
        for index in range(5)
    ]
    before = copy.deepcopy(events)
    for kinds_container in (["validation"], ("validation",), {"validation"}, frozenset({KindEnum.VALIDATION})):
        calls.clear()
        payload = build_agent_scoped_evidence_log(
            goal_id="public-goal",
            agent_id="codex-agent",
            rollout_events=events,
            history_runs=[],
            event_kinds=kinds_container,
        )
        assert calls == [("runtime.agent_evidence_history.project", "build_evidence_log")]
        assert events == before
        assert payload["rollout_event_count"] == 5
        assert payload["event_kinds"] == ["validation"]

    calls.clear()
    receipts = project_evidence_log_read_receipts(
        [_completed_evidence_read(event_id=f"r-{i}", recorded_at=f"2026-08-18T0{i}:00:00Z") for i in range(6)]
    )
    assert calls == [("runtime.agent_evidence_history.project", "project_read_receipts")]
    assert len(receipts) == 6


def test_build_agent_scoped_evidence_logs_batch_and_uppercase_todo_normalization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.runtime import agent_evidence_history
    from loopx.control_plane.runtime.agent_evidence_history import (
        build_agent_scoped_evidence_logs_batch,
    )

    calls: list[tuple[str, str]] = []
    real_rpc = agent_evidence_history.effect_runtime_projection_result

    def spy_rpc(method: str, params: dict) -> object:
        calls.append((method, str(params.get("operation"))))
        return real_rpc(method, params)

    monkeypatch.setattr(
        agent_evidence_history, "effect_runtime_projection_result", spy_rpc
    )

    # Whole-field uppercase TODO_ABC matches todo_abc while todo_abcd does not.
    todo_runs = [
        {
            "goal_id": "goal-norm",
            "agent_id": "agent-a",
            "generated_at": "2026-08-18T01:00:00Z",
            "classification": "TODO_ABC",
        },
        {
            "goal_id": "goal-norm",
            "agent_id": "agent-a",
            "generated_at": "2026-08-18T02:00:00Z",
            "classification": "todo_abc",
        },
        {
            "goal_id": "goal-norm",
            "agent_id": "agent-a",
            "generated_at": "2026-08-18T03:00:00Z",
            "classification": "todo_abcd",
        },
    ]
    todo_log = build_agent_scoped_evidence_log(
        goal_id="goal-norm",
        agent_id="agent-a",
        rollout_events=[],
        history_runs=todo_runs,
        todo_id="todo_abc",
    )
    assert todo_log["run_history_ref_count"] == 2
    assert [row["classification"] for row in todo_log["ledger"]] == ["todo_abc", "TODO_ABC"]

    # Supervisor batching: 1 peer vs 10 peers both take exactly 1 RPC and match single-agent output.
    peers = [f"peer-{idx:02d}" for idx in range(10)]
    rollout_events = [
        {
            "agent_id": peers[idx % 10],
            "event_kind": "validation",
            "recorded_at": f"2026-08-18T00:{idx // 60:02d}:{idx % 60:02d}Z",
            "summary": f"Rollout event {idx}",
        }
        for idx in range(100)
    ]
    history_runs = [
        {
            "goal_id": "goal-sup",
            "agent_id": peers[idx % 10],
            "generated_at": f"2026-08-18T01:{idx:02d}:00Z",
            "classification": f"run-{idx}",
        }
        for idx in range(30)
    ] + [
        {
            "goal_id": "other-goal",
            "agent_id": peers[0],
            "generated_at": "2026-08-18T09:00:00Z",
            "classification": "cross-goal-ignored",
        }
    ]

    for peer_slice in (peers[:1], peers):
        calls.clear()
        batched = build_agent_scoped_evidence_logs_batch(
            goal_id="goal-sup",
            agent_ids=peer_slice,
            rollout_events=rollout_events,
            history_runs=history_runs,
            limit=6,
        )
        assert calls == [("runtime.agent_evidence_history.project", "build_evidence_logs_batch")]
        assert list(batched.keys()) == peer_slice
        for peer in peer_slice:
            single = build_agent_scoped_evidence_log(
                goal_id="goal-sup",
                agent_id=peer,
                rollout_events=rollout_events,
                history_runs=history_runs,
                limit=6,
            )
            assert batched[peer] == single
            assert all(row.get("goal_id", "goal-sup") == "goal-sup" for row in batched[peer]["ledger"])
            assert batched[peer]["other_agent_frontier"]["item_count"] == 3

    # Empty history still returns valid empty envelopes per peer in 1 RPC.
    calls.clear()
    empty_batch = build_agent_scoped_evidence_logs_batch(
        goal_id="goal-sup",
        agent_ids=peers[:2],
        rollout_events=[],
        history_runs=[],
        limit=6,
    )
    assert calls == [("runtime.agent_evidence_history.project", "build_evidence_logs_batch")]
    assert all(log["matched_count"] == 0 and log["other_agent_frontier"]["item_count"] == 0 for log in empty_batch.values())


def test_uppercase_todo_id_in_list_and_receipt_python_whitespace_parity() -> None:
    from loopx.control_plane.runtime.agent_evidence_history import (
        build_agent_scoped_evidence_logs_batch,
        evidence_log_read_receipt,
    )

    history_runs = [
        {
            "goal_id": "goal-list",
            "agent_id": "agent-1",
            "generated_at": "2026-08-18T02:00:00Z",
            "recommended_action": ["TODO_ABCDEF123456"],
        },
        {
            "goal_id": "goal-list",
            "agent_id": "agent-1",
            "todo_id": "todo_other9999999",
            "generated_at": "2026-08-18T03:00:00Z",
            "recommended_action": ["TODO_ABCDEF123456"],
        },
    ]

    single = build_agent_scoped_evidence_log(
        goal_id="goal-list",
        agent_id="agent-1",
        todo_id="todo_abcdef123456",
        rollout_events=[],
        history_runs=history_runs,
        limit=6,
    )
    batched = build_agent_scoped_evidence_logs_batch(
        goal_id="goal-list",
        agent_ids=["agent-1"],
        todo_id="todo_abcdef123456",
        rollout_events=[],
        history_runs=history_runs,
        limit=6,
    )["agent-1"]
    assert len(single["ledger"]) == 1
    assert single["ledger"][0]["recorded_at"] == "2026-08-18T02:00:00Z"
    assert batched == single

    base_event = {
        "event_kind": "evidence_log_read",
        "goal_id": "goal-list",
        "agent_id": "agent-1",
        "event_id": "ev-1",
        "recorded_at": "2026-08-18T02:00:00Z",
        "details": {"command": "loopx evidence-log"},
    }
    assert evidence_log_read_receipt({**base_event, "status": "\ufeffcompleted"}) is None
    nel_receipt = evidence_log_read_receipt({**base_event, "status": "\u0085completed"})
    assert nel_receipt is not None
    assert nel_receipt["status"] == "completed"


def test_build_agent_scoped_evidence_logs_batch_50_member_tie_and_empty_history_parity() -> None:
    from loopx.control_plane.runtime.agent_evidence_history import (
        build_agent_scoped_evidence_logs_batch,
    )

    agents = [f"agent-{idx:02d}" for idx in range(50)]
    rollout_events = [
        {
            "event_id": f"ev-{idx:04d}",
            "event_kind": "turn_completed",
            "status": "completed",
            "goal_id": "goal-50",
            "agent_id": agents[idx % 50],
            "recorded_at": f"2026-12-20T00:{idx // 60:02d}:{idx % 60:02d}Z",
            "summary": f"Step {idx}",
        }
        for idx in range(400)
    ]
    history_runs = [
        {
            "goal_id": "goal-50",
            "agent_id": agents[idx % 50],
            "generated_at": f"2026-12-20T01:{(idx // 3) // 60:02d}:{(idx // 3) % 60:02d}Z",
            "classification": f"progress-{idx}",
            "recommended_action": f"Action {idx}",
        }
        for idx in range(80)
    ]

    for runs in (history_runs, []):
        batched = build_agent_scoped_evidence_logs_batch(
            goal_id="goal-50",
            agent_ids=agents,
            rollout_events=rollout_events,
            history_runs=runs,
            limit=6,
        )
        assert list(batched.keys()) == agents
        for agent_id in agents:
            single = build_agent_scoped_evidence_log(
                goal_id="goal-50",
                agent_id=agent_id,
                rollout_events=rollout_events,
                history_runs=runs,
                limit=6,
            )
            assert batched[agent_id] == single
