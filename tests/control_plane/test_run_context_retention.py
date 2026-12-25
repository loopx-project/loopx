from __future__ import annotations

from copy import deepcopy

from loopx.control_plane.runtime.run_context_retention import (
    GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION,
    compact_goal_semantic_history,
    goal_semantic_history_from_runs,
    latest_runs_with_agent_context,
)
from loopx.control_plane.status.agent_lane_projection import (
    compact_agent_lane_status_payload_for_display,
)
from loopx.status import compact_run

AGENT_ID = "quality-agent"
OTHER_AGENT_ID = "other-agent"


def _run(
    generated_at: str,
    *,
    agent_id: str = AGENT_ID,
    classification: str = "state_refreshed",
    **fields: object,
) -> dict[str, object]:
    return {
        "generated_at": generated_at,
        "goal_id": "semantic-goal",
        "agent_id": agent_id,
        "classification": classification,
        **fields,
    }


def _checkpoint(
    *,
    decision: str,
    delivery_outcome: str | None = None,
) -> dict[str, object]:
    triggers = []
    if delivery_outcome:
        triggers.append(
            {
                "kind": "material_delivery_outcome",
                "delivery_outcome": delivery_outcome,
            }
        )
    return {
        "schema_version": "vision_checkpoint_v0",
        "agent_id": AGENT_ID,
        "required": True,
        "satisfied": True,
        "decision": decision,
        "triggers": triggers,
    }


def _agent_context(history: dict[str, object], agent_id: str) -> dict[str, object]:
    return next(
        context
        for context in history["agents"]  # type: ignore[index]
        if context["agent_id"] == agent_id
    )


def test_semantic_history_uses_independent_agent_slots() -> None:
    runs = [
        _run(
            "2026-08-09T00:05:00Z",
            vision_checkpoint=_checkpoint(decision="not_required"),
        ),
        _run(
            "2026-08-09T00:04:00Z",
            classification="quota_slot_spent",
        ),
        _run(
            "2026-08-09T00:03:00Z",
            classification="human_reward_recorded",
            human_reward={"decision": "correct_direction"},
        ),
        _run(
            "2026-08-09T00:02:00Z",
            classification="milestone_closeout",
            delivery_outcome="outcome_progress",
            vision_checkpoint=_checkpoint(
                decision="unchanged_with_reason",
                delivery_outcome="outcome_progress",
            ),
        ),
        _run(
            "2026-08-09T00:01:00Z",
            agent_vision={
                "agent_id": AGENT_ID,
                "state": "vision_replanned",
                "vision_patch": {"acceptance_summary": "Prove the outcome."},
            },
            autonomous_replan_ack={
                "recorded": True,
                "semantic_delta": {
                    "accepted": True,
                    "outcomes": ["fresh_vision_path_outcome"],
                },
            },
        ),
        _run(
            "2026-08-09T00:00:00Z",
            agent_id=OTHER_AGENT_ID,
            agent_vision={
                "agent_id": OTHER_AGENT_ID,
                "state": "vision_replanned",
                "vision_patch": {"acceptance_summary": "Other lane."},
            },
        ),
    ]

    semantic_history = goal_semantic_history_from_runs(runs)
    context = _agent_context(semantic_history, AGENT_ID)

    assert semantic_history["schema_version"] == GOAL_SEMANTIC_HISTORY_SCHEMA_VERSION
    assert context["latest_vision_checkpoint_run"] is runs[0]
    assert context["latest_outcome_vision_checkpoint_run"] is runs[3]
    assert context["latest_material_milestone_run"] is runs[3]
    assert context["latest_agent_vision_run"] is runs[4]
    assert context["latest_autonomous_replan_ack_run"] is runs[4]
    assert semantic_history["latest_owner_correction_run"] is runs[2]
    assert (
        _agent_context(semantic_history, OTHER_AGENT_ID)["latest_agent_vision_run"]
        is runs[5]
    )


def test_rejected_replan_feedback_survives_compaction_and_semantic_history() -> None:
    run = _run(
        "2026-08-09T00:06:00Z",
        classification="replan_noop",
        autonomous_replan_noop={
            "classification": "replan_noop",
            "requested_classification": "successor_replan_recorded",
        },
        autonomous_replan_ack={
            "recorded": False,
            "delta_contract": {
                "rejected_claims": [
                    {
                        "kind": "watch_lane_continuation",
                        "reason": "monitor is missing expires_at, resume_when, or watch_only",
                    }
                ]
            },
        },
    )

    compacted = compact_run(run)
    history = goal_semantic_history_from_runs([compacted])
    context = _agent_context(history, AGENT_ID)

    assert compacted["replan_ack_feedback"]["rejected_claims"][0]["kind"] == (
        "watch_lane_continuation"
    )
    assert context["latest_replan_ack_feedback_run"] is compacted


def test_rejected_ack_does_not_shadow_older_accepted_semantic_ack() -> None:
    accepted = _run(
        "2026-08-09T00:05:00Z",
        autonomous_replan_ack={
            "recorded": True,
            "semantic_delta": {
                "accepted": True,
                "outcomes": ["fresh_vision_path_outcome"],
            },
        },
    )
    rejected = _run(
        "2026-08-09T00:06:00Z",
        classification="replan_noop",
        autonomous_replan_ack={"recorded": False},
        replan_ack_feedback={
            "schema_version": "replan_ack_feedback_v0",
            "reason": "the attempted delta did not satisfy the obligation",
        },
    )

    context = _agent_context(
        goal_semantic_history_from_runs([rejected, accepted]),
        AGENT_ID,
    )

    assert context["latest_autonomous_replan_ack_run"] is accepted
    assert context["latest_replan_ack_feedback_run"] is rejected


def test_in_flight_todo_binding_survives_run_compaction() -> None:
    compacted = compact_run(
        _run(
            "2026-08-09T00:07:00Z",
            todo_id="todo_current001",
            delivery_outcome="outcome_progress",
            vision_checkpoint={
                "schema_version": "vision_checkpoint_v0",
                "agent_id": AGENT_ID,
                "required": False,
                "satisfied": True,
                "decision": "not_required",
                "delivery_boundary": "in_flight_continuation",
                "triggers": [
                    {
                        "kind": "in_flight_continuation",
                        "todo_id": "todo_current001",
                    }
                ],
            },
        )
    )

    assert compacted["todo_id"] == "todo_current001"
    assert compacted["vision_checkpoint"]["delivery_boundary"] == (
        "in_flight_continuation"
    )
    assert compacted["vision_checkpoint"]["triggers"] == [
        {"kind": "in_flight_continuation", "todo_id": "todo_current001"}
    ]


def test_unchanged_vision_revision_survives_run_compaction() -> None:
    compacted = compact_run(
        _run(
            "2026-08-09T00:08:00Z",
            delivery_outcome="outcome_progress",
            vision_checkpoint={
                "schema_version": "vision_checkpoint_v0",
                "agent_id": AGENT_ID,
                "required": True,
                "satisfied": True,
                "decision": "unchanged_with_reason",
                "unchanged_reason": "The evidence-linked route remains current.",
                "continuity_basis": {
                    "kind": "existing_vision_unchanged",
                    "vision_generated_at": "2026-08-09T00:05:00Z",
                    "private_extra": "drop-me",
                },
                "triggers": [
                    {
                        "kind": "material_delivery_outcome",
                        "delivery_outcome": "outcome_progress",
                    }
                ],
            },
        )
    )

    assert compacted["vision_checkpoint"]["continuity_basis"] == {
        "kind": "existing_vision_unchanged",
        "vision_generated_at": "2026-08-09T00:05:00Z",
    }


def test_default_delivery_boundary_is_implicit_after_run_compaction() -> None:
    compacted = compact_run(
        _run(
            "2026-08-09T00:07:00Z",
            delivery_outcome="outcome_progress",
            vision_checkpoint={
                "schema_version": "vision_checkpoint_v0",
                "agent_id": AGENT_ID,
                "required": True,
                "satisfied": True,
                "decision": "satisfied",
                "delivery_boundary": "semantic_closeout",
            },
        )
    )

    assert "delivery_boundary" not in compacted["vision_checkpoint"]


def test_retirement_prevents_stale_vision_selection() -> None:
    runs = [
        _run(
            "2026-08-09T00:02:00Z",
            vision_checkpoint=_checkpoint(decision="retired_or_superseded"),
        ),
        _run(
            "2026-08-09T00:01:00Z",
            agent_vision={
                "agent_id": AGENT_ID,
                "state": "vision_replanned",
                "vision_patch": {"acceptance_summary": "Stale vision."},
            },
        ),
    ]

    context = _agent_context(goal_semantic_history_from_runs(runs), AGENT_ID)

    assert context["vision_retired_at"] == "2026-08-09T00:02:00Z"
    assert "latest_agent_vision_run" not in context


def test_recent_runs_are_strictly_bounded() -> None:
    runs = [
        _run(
            f"2026-08-09T00:00:{second:02d}Z",
            classification="quota_slot_spent",
        )
        for second in range(40)
    ]

    assert latest_runs_with_agent_context(runs, limit=30) == runs[:30]
    assert latest_runs_with_agent_context(runs, limit=0) == []


def test_explicit_lane_decision_keeps_source_identity_beyond_recent_history() -> None:
    from loopx.control_plane.goals.goal_frontier.semantic_history import latest_lane_recommendation_from_status

    decision = _run("2026-08-09T00:01:00Z", json_path="runs/decision.json",
        recommended_action_resolution={"schema_version": "refresh_recommendation_v0",
            "recommended_action_source": "explicit_arg", "recommended_action": "Choose another method."})
    runs = [
        _run(f"2026-08-09T00:02:{second:02d}Z") for second in reversed(range(40))
    ] + [
        _run("2026-08-09T00:01:30Z", agent_id=OTHER_AGENT_ID,
            recommended_action_resolution={"recommended_action_source": "explicit_arg",
                "recommended_action": "Review the independent route."}),
        decision,
        _run("2026-08-09T00:00:00Z",
            recommended_action_resolution={"step_revision": "old-step"}),
    ]
    history = compact_goal_semantic_history(goal_semantic_history_from_runs(runs), compact_run=compact_run)
    assert _agent_context(history, AGENT_ID)["latest_lane_step_run"]["json_path"] == "runs/decision.json"
    status = {"run_history": {"goals": [{"id": "semantic-goal",
        "semantic_history": history, "latest_runs": latest_runs_with_agent_context(runs, limit=1)}]}}
    resolution = latest_lane_recommendation_from_status(status, goal_id="semantic-goal", agent_id=AGENT_ID)
    assert resolution["recommended_action_source"] == "explicit_arg"
    assert "step_revision" not in resolution
    assert resolution["journal_source"] == {
        "generated_at": decision["generated_at"], "json_path": "runs/decision.json"}
    assert resolution["agent_id"] == AGENT_ID and resolution["goal_id"] == "semantic-goal"


def test_agent_lane_status_keeps_only_selected_semantic_context() -> None:
    raw_history = goal_semantic_history_from_runs(
        [
            _run(
                "2026-08-09T00:02:00Z",
                agent_vision={
                    "agent_id": AGENT_ID,
                    "state": "vision_replanned",
                    "vision_patch": {"acceptance_summary": "Current lane."},
                },
            ),
            _run(
                "2026-08-09T00:01:00Z",
                agent_id=OTHER_AGENT_ID,
                agent_vision={
                    "agent_id": OTHER_AGENT_ID,
                    "state": "vision_replanned",
                    "vision_patch": {"acceptance_summary": "Other lane."},
                },
            ),
        ]
    )
    semantic_history = compact_goal_semantic_history(
        raw_history,
        compact_run=lambda run: deepcopy(run),
    )
    payload: dict[str, object] = {
        "run_history": {
            "available": True,
            "goal_count": 1,
            "run_count": 2,
            "recent_runs": [],
            "goals": [
                {
                    "id": "semantic-goal",
                    "semantic_history": semantic_history,
                }
            ],
        }
    }

    compact_agent_lane_status_payload_for_display(payload, agent_id=AGENT_ID)

    run_history = payload["run_history"]
    assert isinstance(run_history, dict)
    goals = run_history["goals"]
    assert isinstance(goals, list)
    contexts = goals[0]["semantic_history"]["agents"]
    assert [context["agent_id"] for context in contexts] == [AGENT_ID]


def test_newer_non_replan_outcome_skips_older_blocked_replan_qualification(monkeypatch) -> None:
    from loopx.control_plane.work_items import autonomous_replan_ack as codec

    calls: list[tuple[str, int]] = []
    real = codec.effect_runtime_result

    def observe(method: str, params: dict[str, object], **kwargs: object) -> object:
        calls.append((method, len(params["runs"])))  # type: ignore[arg-type]
        return real(method, params, **kwargs)

    monkeypatch.setattr(codec, "effect_runtime_result", observe)
    newest_material = _run(
        "2026-08-09T00:10:00Z",
        delivery_outcome="outcome_progress",
        vision_checkpoint=_checkpoint(
            decision="unchanged_with_reason",
            delivery_outcome="outcome_progress",
        ),
    )
    older_replan = _run(
        "2026-08-09T00:01:00Z",
        replan_obligation_id="replan-old001",
        delivery_outcome="outcome_gap",
        vision_checkpoint=_checkpoint(
            decision="unchanged_with_reason",
            delivery_outcome="outcome_gap",
        ),
    )

    history = goal_semantic_history_from_runs([newest_material] + [older_replan] * 20)
    context = _agent_context(history, AGENT_ID)
    assert calls == []
    assert context["latest_outcome_vision_checkpoint_run"] is newest_material
    assert context["latest_material_milestone_run"] is newest_material


def test_agent_id_whitespace_does_not_fall_through_to_nested_fields() -> None:
    whitespace_agent = _run(
        "2026-08-09T00:05:00Z",
        agent_id="   ",
        vision_checkpoint=_checkpoint(decision="not_required"),
    )
    empty_agent = _run(
        "2026-08-09T00:04:00Z",
        agent_id="",
        vision_checkpoint=_checkpoint(decision="not_required"),
    )
    history = goal_semantic_history_from_runs([whitespace_agent, empty_agent])
    context = _agent_context(history, AGENT_ID)
    assert context["latest_vision_checkpoint_run"] is empty_agent


def test_latest_runs_with_agent_context_handles_unattributed_prefix_before_lane() -> None:
    from loopx.control_plane.work_items.autonomous_replan_ack import (
        AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
    )

    unattributed = [
        {
            "generated_at": f"2026-08-09T00:{idx // 60:02d}:{idx % 60:02d}Z",
            "goal_id": "semantic-goal",
            "classification": "state_refreshed",
        }
        for idx in reversed(range(AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK + 5))
    ]
    lane_run = _run("2026-08-09T00:00:00Z", agent_id=AGENT_ID)
    runs = [*unattributed, lane_run]

    window = latest_runs_with_agent_context(runs, limit=2, agent_lane_id=AGENT_ID)
    assert len(window) == AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK
    assert window[0] is unattributed[0]
    assert window[-1] is unattributed[AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK - 1]
    assert latest_runs_with_agent_context(unattributed, limit=2, agent_lane_id=AGENT_ID) == unattributed[:2]


def test_large_history_uses_bounded_projection_snapshot_for_both_selectors(monkeypatch) -> None:
    import json
    import pytest
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    padding = "汉" * 650
    runs = [
        _run(
            f"2026-08-09T{idx // 3600:02d}:{(idx // 60) % 60:02d}:{idx % 60:02d}Z",
            agent_id=AGENT_ID,
            classification="progress",
            todo_id=f"todo_{idx:04d}",
            summary=padding,
        )
        for idx in reversed(range(4500))
    ]
    early_record = runs[-2]
    early_record["agent_vision"] = {
        "agent_id": AGENT_ID,
        "state": "vision_replanned",
        "vision_patch": {"acceptance_summary": "Preserve early vision across >8 MiB history."},
    }
    early_record["autonomous_replan_ack"] = {
        "recorded": True,
        "semantic_delta": {"accepted": True, "outcomes": ["fresh_vision_path_outcome"]},
    }
    assert len(json.dumps(runs, ensure_ascii=False).encode("utf-8")) > effect_runtime.MAX_REQUEST_BYTES

    small_window = latest_runs_with_agent_context(runs[:2], limit=2, agent_lane_id=AGENT_ID)
    assert len(small_window) == 2 and small_window[0] is runs[0] and small_window[1] is runs[1]

    window = latest_runs_with_agent_context(runs, limit=3, agent_lane_id=AGENT_ID)
    assert len(window) >= 3
    assert window[:3] == runs[:3]
    assert window[0] is runs[0]

    semantic_history = goal_semantic_history_from_runs(runs)
    context = _agent_context(semantic_history, AGENT_ID)
    assert context["latest_agent_vision_run"] is early_record
    assert context["latest_autonomous_replan_ack_run"] is early_record

    # An oversized *consumed* input still uses the snapshot path in both selectors.
    wide = [{**run, "classification": padding} for run in runs]
    assert latest_runs_with_agent_context(wide, limit=3, agent_lane_id=AGENT_ID)[0] is wide[0]
    assert _agent_context(goal_semantic_history_from_runs(wide), AGENT_ID)["latest_agent_vision_run"] is wide[-2]

    monkeypatch.setattr(effect_runtime, "MAX_LOCAL_SNAPSHOT_BYTES", effect_runtime.MAX_REQUEST_BYTES + 1024)
    # Unused display and evidence text must not be serialized just to select indexes.
    assert latest_runs_with_agent_context(runs, limit=3, agent_lane_id=AGENT_ID)[0] is runs[0]
    assert _agent_context(goal_semantic_history_from_runs(runs), AGENT_ID)["latest_agent_vision_run"] is early_record
    for select in (goal_semantic_history_from_runs, lambda rows: latest_runs_with_agent_context(
        rows, limit=3, agent_lane_id=AGENT_ID,
    )):
        with pytest.raises(EffectRuntimeRejected) as exc_info:
            select(wide)
        assert exc_info.value.diagnostic_code == "request_too_large"


def test_selectors_leave_nested_material_on_original_rows(monkeypatch) -> None:
    import json
    from loopx.control_plane.runtime import run_context_retention as retention

    calls = []
    real = retention.effect_runtime_projection_result

    def observe(method, params, **kwargs):
        calls.append(params["operation"])
        assert "local-only" not in json.dumps(params)
        return real(method, params, **kwargs)

    monkeypatch.setattr(retention, "effect_runtime_projection_result", observe)
    detail = {"note": "local-only"}
    latest = _run("2026-08-09T00:10:00Z", agent_id=OTHER_AGENT_ID)
    old = _run(
        "2026-08-09T00:01:00Z", agent_id="",
        agent_vision={"agent_id": AGENT_ID, "vision_patch": detail},
        human_reward=detail, replan_ack_feedback=detail,
        monitor_event={"monitor_target": {"agent_id": AGENT_ID, **detail}},
    )
    history = goal_semantic_history_from_runs([latest, old])
    context = _agent_context(history, AGENT_ID)
    assert history["latest_owner_correction_run"] is old
    assert context["latest_replan_ack_feedback_run"] is old
    assert context["latest_agent_vision_run"] is old
    assert latest_runs_with_agent_context([latest, old], limit=1, agent_lane_id=AGENT_ID)[1] is old
    assert calls == ["select_semantic_history", "select_latest_runs_window"]


def test_semantic_slots_share_one_vision_projection_without_full_run_fanout(monkeypatch) -> None:
    from loopx.control_plane.runtime import run_context_retention as retention

    calls = []
    real = retention.effect_runtime_projection_result

    def observe(method, params, **kwargs):
        calls.append(params["operation"])
        assert "private-unrelated-field" not in str(params)
        return real(method, params, **kwargs)

    agents = []
    expected = []
    for i in range(20):
        agent = f"worker-{i}"
        run = _run(
            "2026-08-09T00:10:00Z", agent_id=agent,
            agent_vision={"agent_id": agent, "vision_patch": {"acceptance_summary": str(i)}, "extra": "unused"},
            vision_checkpoint={"agent_id": agent, "satisfied": False, "delivery_boundary": "semantic_closeout"},
            note="private-unrelated-field", run_id=str(i), todo_id="current",
            recommended_action_resolution={"step_revision": "rev"} if i else {},
            json_path="runs/step.json",
            autonomous_replan_ack={"recorded": True, "semantic_delta": {"accepted": bool(i)}},
            delivery_outcome="outcome_progress", progress_observation={"evidence_ids": [str(i)]},
        )
        slots = ("latest_lane_step_run", "latest_autonomous_replan_ack_run",
                 "latest_agent_vision_run", "latest_outcome_vision_checkpoint_run",
                 "latest_vision_checkpoint_run", "latest_material_milestone_run", "latest_evidence_delivery_run")
        agents.append({"agent_id": agent, **dict.fromkeys(slots, run)})
        full = compact_run(run)
        expected.append({"agent_id": agent, **{
            slot: {key: full[key] for key in retention.SEMANTIC_CONTEXT_RUN_PAYLOAD_FIELDS[slot] if key in full}
            for slot in slots
        }})

    def unexpected(run):
        raise AssertionError("A retained slot should not project an entire run")

    monkeypatch.setattr(retention, "effect_runtime_projection_result", observe)
    result = compact_goal_semantic_history({"agents": agents}, compact_run=unexpected)
    assert result and result["agents"] == expected
    assert calls == ["compact_semantic_visions"]
    assert "json_path" not in result["agents"][0]["latest_lane_step_run"]
    assert "autonomous_replan_ack" not in result["agents"][0]["latest_autonomous_replan_ack_run"]
    assert result["agents"][1]["latest_lane_step_run"]["json_path"] == "runs/step.json"
    first = result["agents"][0]
    first["latest_agent_vision_run"]["agent_vision"].clear()
    assert first["latest_outcome_vision_checkpoint_run"]["agent_vision"]["agent_id"] == "worker-0"


def test_vision_batch_preserves_order_across_size_refusal_and_rejects_malformed_results(monkeypatch):
    import pytest
    from loopx.control_plane.runtime import run_context_retention as retention

    original = retention._evaluate
    packets = [{"agent_vision": {"agent_id": agent}} for agent in (AGENT_ID, OTHER_AGENT_ID)]

    def limited(operation, payload):
        if len(payload["runs"]) > 1:
            raise retention.EffectRuntimeRejected("size", diagnostic_code="request_too_large")
        return original(operation, payload)

    monkeypatch.setattr(retention, "_evaluate", limited)
    assert retention._project_visions(packets) == packets
    for bad in ([], [None, {}], [{"vision_checkpoint": {}}, {}], [{"agent_vision": False}, {}]):
        monkeypatch.setattr(retention, "_evaluate", lambda *args: {"runs": bad})
        with pytest.raises(ValueError, match="Invalid retained vision"):
            retention._project_visions(packets)


def test_lean_semantic_wire_projection_matches_full_wire_and_shrinks_payload() -> None:
    from enum import Enum
    import json
    from types import MappingProxyType
    from loopx.control_plane.runtime import run_context_retention as retention

    class OutcomeEnum(Enum):
        PROGRESS = "outcome_progress"
        GAP = "outcome_gap"

    class ObligationEnum(Enum):
        EMPTY = ""
        ACTIVE = "replan-ob-enum-1"

    observed_at = "2026-08-09T01:00:00Z"
    settlement_blob = {
        "schema_version": "settlement_identity_v0",
        "binding_kind": "todo",
        "goal_id": "semantic-goal",
        "agent_id": AGENT_ID,
        "turn_instance_id": "turn-001",
        "todo_id": "todo_aaaaaaaaaaaaaaaaaaaaaaaa",
        "replan_obligation_id": None,
    }
    runs: list[dict[str, object]] = [
        # Agent A appears first only on a quota bookkeeping row: must preserve [AGENT_ID, OTHER_AGENT_ID] order.
        _run(
            "2026-08-09T00:12:00Z",
            agent_id=AGENT_ID,
            classification="quota_slot_spent",
            settlement_identity=settlement_blob,
        ),
        # Agent B appears second with a semantic slot.
        _run(
            "2026-08-09T00:11:00Z",
            agent_id=OTHER_AGENT_ID,
            classification="state_refreshed",
            vision_checkpoint=_checkpoint(decision="not_required"),
            settlement_identity=settlement_blob,
            turn_instance_id="turn-other-1",
        ),
        # Repeated quota bookkeeping rows for already-seen Agent A collapse to {}.
        _run(
            "2026-08-09T00:10:00Z",
            agent_id=AGENT_ID,
            classification="quota_slot_spent",
            settlement_identity=settlement_blob,
            turn_instance_id="turn-quota-2",
        ),
        _run(
            "2026-08-09T00:09:30Z",
            agent_id=AGENT_ID,
            classification="quota_scheduler_noop",
            settlement_identity=settlement_blob,
        ),
        # Quota-prefixed row that DOES carry a semantic key (human_reward) must NOT collapse.
        _run(
            "2026-08-09T00:09:00Z",
            agent_id=AGENT_ID,
            classification="quota_slot_spent",
            human_reward={"decision": "correct_direction"},
        ),
        # Non-qualification outcome_gap row drops settlement_identity and non-progress progress_observation.
        _run(
            "2026-08-09T00:08:00Z",
            agent_id=AGENT_ID,
            classification="progress",
            todo_id="todo_bbbbbbbbbbbbbbbbbbbbbbbb",
            delivery_outcome=OutcomeEnum.GAP,
            replan_obligation_id=ObligationEnum.EMPTY,
            settlement_identity=settlement_blob,
            turn_instance_id="turn-gap-1",
            progress_observation={
                "schema_version": "typed_progress_observation_v0",
                "result_class": "blocked",
                "work_item_id": "todo_bbbbbbbbbbbbbbbbbbbbbbbb",
                "blocker_id": "blk-1",
                "evidence_ids": ["ev-1"],
                "fingerprint": "fp-unused",
            },
        ),
        # Non-qualification progress row with Enum outcome keeps evidence-delivery fields only.
        MappingProxyType(
            _run(
                "2026-08-09T00:07:00Z",
                agent_id=AGENT_ID,
                classification="progress",
                todo_id="todo_cccccccccccccccccccccccc",
                delivery_outcome=OutcomeEnum.PROGRESS,
                settlement_identity=settlement_blob,
                turn_instance_id="turn-prog-1",
                progress_observation={
                    "schema_version": "typed_progress_observation_v0",
                    "result_class": "advanced",
                    "work_item_id": "todo_cccccccccccccccccccccccc",
                    "evidence_ids": ["ev-prog-1"],
                    "fingerprint": "fp-drop-me",
                },
            )
        ),  # type: ignore[list-item]
        # Qualification-needed row (blocked_retry) keeps full qualification fields.
        _run(
            "2026-08-09T00:06:00Z",
            agent_id=AGENT_ID,
            classification="blocked_retry_recorded",
            todo_id="todo_dddddddddddddddddddddddd",
            turn_instance_id="turn-retry-1",
            delivery_outcome="outcome_gap",
            settlement_identity=settlement_blob,
            progress_observation={
                "schema_version": "typed_progress_observation_v0",
                "result_class": "blocked",
                "work_item_id": "todo_dddddddddddddddddddddddd",
                "blocker_id": "blk-retry",
                "evidence_ids": ["ev-retry"],
            },
            blocked_retry={
                "schema_version": "quota_blocked_retry_v0",
                "source": "turn_settlement",
                "todo_id": "todo_dddddddddddddddddddddddd",
                "observed_at": "2026-08-09T00:55:00Z",
                "due_at": "2026-08-09T01:10:00Z",
                "resume_when": "resume_at:2026-08-09T01:10:00Z",
            },
        ),
        # Qualification-needed row (truthy Enum replan_obligation_id) keeps full qualification fields.
        _run(
            "2026-08-09T00:05:00Z",
            agent_id=AGENT_ID,
            classification="autonomous_replan",
            replan_obligation_id=ObligationEnum.ACTIVE,
            turn_instance_id="turn-replan-1",
            delivery_outcome="outcome_gap",
            settlement_identity={
                "schema_version": "settlement_identity_v0",
                "binding_kind": "autonomous_replan",
                "goal_id": "semantic-goal",
                "agent_id": AGENT_ID,
                "turn_instance_id": "turn-replan-1",
                "todo_id": None,
                "replan_obligation_id": "replan-ob-enum-1",
            },
            vision_checkpoint={
                "schema_version": "vision_checkpoint_v0",
                "agent_id": AGENT_ID,
                "satisfied": True,
                "delivery_boundary": "semantic_closeout",
                "decision": "satisfied",
                "triggers": [{"kind": "material_delivery_outcome", "delivery_outcome": "outcome_gap"}],
            },
            autonomous_replan_ack={
                "schema_version": "autonomous_replan_ack_v0",
                "recorded": True,
                "semantic_delta": {
                    "schema_version": "replan_semantic_delta_v0",
                    "accepted": True,
                    "obligation_id": "replan-ob-enum-1",
                    "observation_fingerprint": "fp-replan-1",
                    "outcomes": ["new_concrete_blocker"],
                    "satisfying_outcomes": ["new_concrete_blocker"],
                },
            },
            progress_observation={
                "schema_version": "typed_progress_observation_v0",
                "result_class": "blocked",
                "work_item_id": "replan-ob-enum-1",
                "blocker_id": "blk-replan",
                "evidence_ids": ["ev-replan"],
                "fingerprint": "fp-replan-1",
            },
        ),
    ]

    lean_wired = retention._wire_semantic_runs(runs)
    full_wired = retention._wire_runs(runs, retention._SEMANTIC_FIELDS)

    lean_res = retention._evaluate(
        "select_semantic_history", {"runs": lean_wired, "observed_at": observed_at},
    )
    full_res = retention._evaluate(
        "select_semantic_history", {"runs": full_wired, "observed_at": observed_at},
    )
    assert lean_res == full_res
    assert [entry["agent_id"] for entry in lean_res["agents"]] == [AGENT_ID, OTHER_AGENT_ID]
    assert lean_wired[0] == {"agent_id": AGENT_ID}
    assert lean_wired[2] == {}
    assert lean_wired[3] == {}
    assert "human_reward" in lean_wired[4]
    assert "settlement_identity" not in lean_wired[5]
    assert "progress_observation" not in lean_wired[5]
    assert "fingerprint" not in lean_wired[6]["progress_observation"]
    assert "settlement_identity" in lean_wired[7]
    assert "settlement_identity" in lean_wired[8]
    assert len(json.dumps(lean_wired)) < len(json.dumps(full_wired))
