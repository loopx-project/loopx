from datetime import datetime, timezone

from loopx.control_plane.work_items.repair_delta import (
    repair_delta_kinds_have_accountable_progress,
    validate_repair_delta_claims,
)


def _summary(*items: dict) -> dict:
    return {"items": list(items)}


def _validate(
    kind: str,
    *,
    items: tuple[dict, ...],
    advancement_policy: str = "as_needed",
    summary: dict | None = None,
    selected_todo_id: str | None = None,
    newest_first_runs: list[dict] | None = None,
) -> tuple[list[str], list[dict], list[dict]]:
    return validate_repair_delta_claims(
        [kind],
        agent_todo_summary=summary or _summary(*items),
        agent_id="quality-agent",
        advancement_policy=advancement_policy,
        next_action_changed=False,
        vision_patch_written=False,
        observed_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
        selected_todo_id=selected_todo_id,
        newest_first_runs=newest_first_runs,
    )


def _blocker_ack(evidence: dict) -> dict:
    return {
        "agent_id": "quality-agent",
        "autonomous_replan_ack": {
            "recorded": True,
            "delta_contract": {
                "delta_present": True,
                "delta_kinds": ["blocker"],
                "auto_evidence": [evidence],
            },
        },
    }


def test_watch_only_replan_delta_is_not_accountable_progress() -> None:
    assert repair_delta_kinds_have_accountable_progress(
        ["user_gate", "monitor_target", "active_state_next_action"]
    ) is False
    assert repair_delta_kinds_have_accountable_progress(
        ["active_state_next_action", "runnable_todo_set"]
    ) is True


def test_runnable_todo_claim_requires_scoped_advancement() -> None:
    accepted, evidence, rejected = _validate(
        "runnable_todo_set",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "advancement_task",
                "claimed_by": "other-agent",
            },
            {
                "todo_id": "todo_deferred12345",
                "status": "open",
                "task_class": "advancement_task",
                "claimed_by": "quality-agent",
                "resume_when": "todo_done:todo_dependency123",
                "resume_ready": False,
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == "no scoped open advancement todo exists"


def test_runnable_todo_claim_records_todo_evidence() -> None:
    accepted, evidence, rejected = _validate(
        "runnable_todo_set",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "advancement_task",
                "claimed_by": "quality-agent",
            },
        ),
    )

    assert accepted == ["runnable_todo_set"]
    assert evidence[0]["todo_ids"] == ["todo_123456789abc"]
    assert rejected == []


def test_runnable_todo_claim_rejects_excluded_agent() -> None:
    accepted, evidence, rejected = _validate(
        "runnable_todo_set",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "advancement_task",
                "excluded_agents": ["quality-agent"],
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == "no scoped open advancement todo exists"


def test_runnable_todo_claim_rejects_removed_continuation_policy() -> None:
    accepted, evidence, rejected = _validate(
        "runnable_todo_set",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "advancement_task",
                "removed_continuation_policy": "review_handoff",
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == "no scoped open advancement todo exists"


def test_watch_claim_requires_bounded_schedule() -> None:
    accepted, evidence, rejected = _validate(
        "watch_lane_continuation",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "continuous_monitor",
                "claimed_by": "quality-agent",
                "target_key": "review",
                "cadence": "30m",
                "next_due_at": "2026-08-01T13:00:00Z",
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert "watch_only monitors are liveness-only" in rejected[0]["reason"]


def test_watch_only_monitor_cannot_ack_replan() -> None:
    accepted, evidence, rejected = _validate(
        "watch_lane_continuation",
        items=(
            {
                "todo_id": "todo_watch_only123",
                "status": "open",
                "task_class": "continuous_monitor",
                "claimed_by": "quality-agent",
                "target_key": "review",
                "cadence": "30m",
                "next_due_at": "2026-08-01T13:00:00Z",
                "watch_only": "true",
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert "liveness-only" in rejected[0]["reason"]


def test_watch_claim_requires_non_repeating_vision_and_records_evidence() -> None:
    monitor = {
        "todo_id": "todo_123456789abc",
        "status": "open",
        "task_class": "continuous_monitor",
        "claimed_by": "quality-agent",
        "target_key": "review",
        "cadence": "30m",
        "next_due_at": "2026-08-01T13:00:00Z",
        "expires_at": "2026-08-02T13:00:00Z",
    }

    accepted, evidence, rejected = _validate(
        "watch_lane_continuation",
        items=(monitor,),
    )
    repeat_accepted, _, repeat_rejected = _validate(
        "watch_lane_continuation",
        items=(monitor,),
        advancement_policy="repeat_until_closed",
    )

    assert accepted == ["watch_lane_continuation"]
    assert evidence[0]["todo_ids"] == ["todo_123456789abc"]
    assert rejected == []
    assert repeat_accepted == []
    assert repeat_rejected[0]["reason"] == (
        "repeat_until_closed vision requires advancement"
    )


def test_watch_claim_rejects_malformed_or_expired_schedule() -> None:
    for monitor in (
        {
            "cadence": "whenever",
            "next_due_at": "not-a-time",
            "expires_at": "also-not-a-time",
        },
        {
            "cadence": "30m",
            "next_due_at": "2020-01-01T00:00:00Z",
            "expires_at": "2020-01-02T00:00:00Z",
        },
    ):
        accepted, evidence, rejected = _validate(
            "watch_lane_continuation",
            items=(
                {
                    "todo_id": "todo_123456789abc",
                    "status": "open",
                    "task_class": "continuous_monitor",
                    "claimed_by": "quality-agent",
                    "target_key": "review",
                    **monitor,
                },
            ),
        )

        assert accepted == []
        assert evidence == []
        assert rejected


def test_watch_claim_rejects_satisfied_resume_condition() -> None:
    accepted, evidence, rejected = _validate(
        "watch_lane_continuation",
        items=(
            {
                "todo_id": "todo_123456789abc",
                "status": "open",
                "task_class": "continuous_monitor",
                "claimed_by": "quality-agent",
                "target_key": "review",
                "cadence": "30m",
                "next_due_at": "2026-08-01T13:00:00Z",
                "resume_when": "todo_done:todo_dependency123",
                "resume_ready": True,
            },
        ),
    )

    assert accepted == []
    assert evidence == []
    assert rejected


def test_watch_claim_accepts_unresolved_resume_condition() -> None:
    accepted, evidence, rejected = _validate(
        "watch_lane_continuation",
        items=(
            {
                "todo_id": "todo_resume_bound123",
                "status": "open",
                "task_class": "continuous_monitor",
                "claimed_by": "quality-agent",
                "target_key": "review",
                "cadence": "30m",
                "next_due_at": "2026-08-01T13:00:00Z",
                "resume_when": "todo_done:todo_dependency123",
                "resume_ready": False,
            },
        ),
    )

    assert accepted == ["watch_lane_continuation"]
    assert evidence[0]["todo_ids"] == ["todo_resume_bound123"]
    assert rejected == []


def test_successor_claim_requires_real_scoped_transition() -> None:
    source = {
        "todo_id": "todo_source123456",
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
    }
    accepted, evidence, rejected = _validate(
        "successor_or_supersede",
        items=(source,),
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == (
        "no completed todo links a scoped open advancement successor"
    )

    successor = {
        "todo_id": "todo_successor123",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
    }
    source["successor_todo_ids"] = [successor["todo_id"]]
    accepted, evidence, rejected = _validate(
        "successor_or_supersede",
        items=(source, successor),
    )

    assert accepted == ["successor_or_supersede"]
    assert evidence[0]["todo_ids"] == [source["todo_id"], successor["todo_id"]]
    assert rejected == []


def test_repeated_blocker_fingerprint_is_rejected() -> None:
    blocker = {
        "todo_id": "todo_blocker1234",
        "status": "open",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "same dependency is still unavailable",
        "evidence": "probe-result-v1",
    }
    accepted, evidence, rejected = _validate(
        "blocker",
        items=(blocker,),
        selected_todo_id="todo_selected123",
    )
    assert accepted == ["blocker"]
    assert rejected == []
    assert evidence[0]["stall_fingerprint"]

    accepted, _, rejected = _validate(
        "blocker",
        items=(blocker,),
        selected_todo_id="todo_selected123",
        newest_first_runs=[_blocker_ack(evidence[0])],
    )
    assert accepted == []
    assert "repeated stall fingerprint" in rejected[0]["reason"]


def test_stall_fingerprint_prefers_the_selected_todo_causal_blocker() -> None:
    unrelated = {
        "todo_id": "todo_aaa_unrelated",
        "status": "blocked",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "unrelated dependency remains unavailable",
        "evidence": "unrelated-probe",
    }
    selected = {
        "todo_id": "todo_selected123",
        "status": "blocked",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "selected dependency remains unavailable",
        "evidence": "selected-probe",
    }
    accepted, evidence, rejected = _validate(
        "blocker",
        items=(unrelated, selected),
        selected_todo_id=selected["todo_id"],
    )

    assert accepted == ["blocker"]
    assert rejected == []
    assert evidence[0]["blocker_todo_id"] == selected["todo_id"]


def test_repeated_stall_requires_a_new_runnable_direction() -> None:
    blocker = {
        "todo_id": "todo_blocker1234",
        "status": "open",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "same dependency is still unavailable",
        "evidence": "probe-result-v1",
    }
    old_direction = {
        "todo_id": "todo_old_direction",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "action_kind": "probe",
        "text": "Retry the same dependency probe.",
    }
    _, evidence, _ = _validate(
        "blocker",
        items=(blocker, old_direction),
        selected_todo_id="todo_selected123",
    )
    previous = _blocker_ack(evidence[0])

    accepted, _, rejected = _validate(
        "runnable_todo_set",
        items=(blocker, old_direction),
        selected_todo_id="todo_selected123",
        newest_first_runs=[previous],
    )
    assert accepted == []
    assert "different direction" in rejected[0]["reason"]

    new_direction = {
        "todo_id": "todo_new_direction",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "action_kind": "local_fallback",
        "text": "Validate a local fallback path.",
    }
    accepted, evidence, rejected = _validate(
        "runnable_todo_set",
        items=(blocker, old_direction, new_direction),
        selected_todo_id="todo_selected123",
        newest_first_runs=[previous],
    )
    assert accepted == ["runnable_todo_set"]
    assert evidence[0]["todo_ids"] == ["todo_new_direction"]
    assert rejected == []


def test_exploration_exhausted_requires_coverage_evidence() -> None:
    blocker = {
        "todo_id": "todo_exhausted123",
        "status": "open",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "action_kind": "exploration_exhausted",
        "reason": "all public fallback routes exhausted",
    }
    accepted, _, rejected = _validate(
        "exploration_exhausted",
        items=(blocker,),
    )
    assert accepted == []
    assert "coverage evidence" in rejected[0]["reason"]

    blocker["evidence"] = "coverage: routes-a-b-c"
    accepted, _, rejected = _validate(
        "exploration_exhausted",
        items=(blocker,),
    )
    assert accepted == ["exploration_exhausted"]
    assert rejected == []


def test_no_followup_claim_requires_complete_source_and_local_closure() -> None:
    item = {
        "todo_id": "todo_source123456",
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
        "action_kind": "finish_slice",
        "no_followup": True,
    }
    accepted, evidence, rejected = _validate("no_followup", items=(item,))

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == (
        "no scoped completed todo has a validated local no-follow-up closure"
    )

    monitor = {
        "todo_id": "todo_monitor123456",
        "status": "open",
        "done": False,
        "task_class": "continuous_monitor",
        "claimed_by": "quality-agent",
    }
    summary = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": 2,
        "open_count": 1,
        "done_count": 1,
        "deferred_count": 0,
        "items": [item, monitor],
        "monitor_open_items": [monitor],
        "deferred_items": [],
        "deferred_resume_candidates": [],
        "monitor_due_count": 1,
        "monitor_schedule_gap_count": 0,
        "source_proof": {
            "schema_version": "todo_source_proof_v0",
            "role": "agent",
            "item_count": 2,
            "derived": True,
        },
    }
    accepted, evidence, rejected = _validate(
        "no_followup",
        items=(item, monitor),
        summary=summary,
    )

    assert accepted == ["no_followup"]
    assert evidence[0]["todo_ids"] == [item["todo_id"]]
    assert rejected == []


def test_no_followup_claim_rejects_other_agent_or_replan_required_todo() -> None:
    items = (
        {
            "todo_id": "todo_otheragent12",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "claimed_by": "other-agent",
            "no_followup": True,
        },
        {
            "todo_id": "todo_replan123456",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "claimed_by": "quality-agent",
            "no_followup": True,
            "route_continuation_replan_required": True,
        },
    )
    summary = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": 2,
        "open_count": 0,
        "done_count": 2,
        "deferred_count": 0,
        "items": list(items),
        "source_proof": {
            "schema_version": "todo_source_proof_v0",
            "role": "agent",
            "item_count": 2,
            "derived": True,
        },
    }

    accepted, evidence, rejected = _validate(
        "no_followup",
        items=items,
        summary=summary,
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["reason"] == (
        "no scoped completed todo has a validated local no-follow-up closure"
    )


def _completed_quality_todo(*, todo_id, completed_at):
    return {
        "todo_id": todo_id,
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "no_followup": True,
        "completed_at": completed_at,
    }


def test_no_followup_claim_uses_latest_scoped_local_closure() -> None:
    older = _completed_quality_todo(todo_id="todo_older1234567", completed_at="2026-07-01T00:00:00Z")
    latest = _completed_quality_todo(todo_id="todo_latest123456", completed_at="2026-08-01T00:00:00Z")
    summary = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": 2,
        "open_count": 0,
        "done_count": 2,
        "deferred_count": 0,
        "items": [older, latest],
    }

    accepted, evidence, rejected = _validate(
        "no_followup",
        items=(older, latest),
        summary=summary,
    )

    assert accepted == ["no_followup"]
    assert evidence[0]["todo_ids"] == [latest["todo_id"]]
    assert rejected == []


def test_no_followup_claim_rejects_stale_older_local_closure() -> None:
    older_no_followup = _completed_quality_todo(
        todo_id="todo_older1234567",
        completed_at="2026-07-01T00:00:00Z",
    )
    latest_without_closure = {
        "todo_id": "todo_latest123456",
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "completed_at": "2026-08-01T00:00:00Z",
    }
    summary = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": 2,
        "open_count": 0,
        "done_count": 2,
        "deferred_count": 0,
        "items": [older_no_followup, latest_without_closure],
    }

    accepted, evidence, rejected = _validate(
        "no_followup",
        items=(older_no_followup, latest_without_closure),
        summary=summary,
    )

    assert accepted == []
    assert evidence == []
    assert rejected[0]["kind"] == "no_followup"


def test_validate_rejects_unknown_and_deduplicates_repeated_claims() -> None:
    accepted, evidence, rejected = validate_repair_delta_claims(
        ["  user_gate ", "user_gate", "unknown_claim_kind"],
        agent_todo_summary=_summary(),
        agent_id="quality-agent",
        advancement_policy="as_needed",
        next_action_changed=False,
        vision_patch_written=False,
        observed_at=datetime(2026, 8, 1, tzinfo=timezone.utc),
    )

    assert accepted == ["user_gate"]
    assert evidence == []
    assert rejected == [{"kind": "unknown_claim_kind", "reason": "unknown repair_delta_kind"}]


def test_successor_claim_filters_old_direction_on_repeated_stall_and_records_fingerprint() -> None:
    blocker = {
        "todo_id": "todo_blocker1234",
        "status": "open",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "same dependency is still unavailable",
        "evidence": "probe-result-v1",
    }
    old_source = {
        "todo_id": "todo_old_src1234",
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
        "successor_todo_ids": ["todo_old_direction"],
    }
    old_direction = {
        "todo_id": "todo_old_direction",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "action_kind": "probe",
        "text": "Retry the same dependency probe.",
    }
    _, evidence, _ = _validate(
        "blocker",
        items=(blocker, old_source, old_direction),
        selected_todo_id="todo_selected123",
    )
    previous = _blocker_ack(evidence[0])

    new_source = {
        "todo_id": "todo_new_src1234",
        "status": "done",
        "done": True,
        "task_class": "advancement_task",
        "successor_todo_ids": ["todo_new_direction"],
    }
    new_direction = {
        "todo_id": "todo_new_direction",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": "quality-agent",
        "action_kind": "local_fallback",
        "text": "Validate a local fallback path.",
    }
    accepted, successor_evidence, rejected = _validate(
        "successor_or_supersede",
        items=(blocker, old_source, old_direction, new_source, new_direction),
        selected_todo_id="todo_selected123",
        newest_first_runs=[previous],
    )

    assert accepted == ["successor_or_supersede"]
    assert successor_evidence[0]["todo_ids"] == ["todo_new_src1234", "todo_new_direction"]
    assert successor_evidence[0]["resolves_stall_fingerprint"] == evidence[0]["stall_fingerprint"]
    assert rejected == []


def test_build_repair_delta_contract_treats_empty_vision_dict_as_unwritten() -> None:
    from loopx.control_plane.work_items.repair_delta import build_repair_delta_contract

    contract = build_repair_delta_contract(
        requested_delta_kinds=["goal_vision_patch"],
        active_state_next_action_update={"updated": False, "would_update": False},
        agent_vision={},
        existing_agent_vision=None,
        agent_todo_summary=_summary(),
        agent_id="quality-agent",
        dry_run=False,
    )

    assert contract["delta_present"] is False
    assert contract["delta_kinds"] == []
    assert contract["rejected_claims"] == [
        {"kind": "goal_vision_patch", "reason": "no vision patch was written"}
    ]


def test_repair_delta_bounds_oversized_run_history_without_request_too_large(
    monkeypatch,
) -> None:
    import json
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.work_items import repair_delta as repair_delta_mod

    assert "work_item.repair_delta.evaluate" in effect_runtime.LOCAL_SNAPSHOT_METHODS

    blocker = {
        "todo_id": "todo_blocker1234",
        "status": "open",
        "task_class": "blocker",
        "claimed_by": "quality-agent",
        "reason": "same dependency is still unavailable",
        "evidence": "probe-result-v1",
    }
    _, evidence, _ = _validate(
        "blocker",
        items=(blocker,),
        selected_todo_id="todo_selected123",
    )
    prior_ack = _blocker_ack(evidence[0])
    prior_ack["autonomous_replan_ack"]["delta_contract"]["auto_evidence"].append(
        {"kind": "goal_vision_patch", "large_unused_blob": "x" * 2048}
    )

    bulky_payload = "z" * 1900
    oversized_runs = [
        {
            "agent_id": "quality-agent",
            "classification": "state_refreshed",
            "uninspected_blob": bulky_payload,
        }
        for _ in range(5000)
    ]
    raw_bytes = len(json.dumps(oversized_runs).encode("utf-8"))
    assert raw_bytes > effect_runtime.MAX_REQUEST_BYTES

    captured_params: list[dict] = []
    real_projection = repair_delta_mod.effect_runtime_projection_result

    def spy_projection(method: str, params: dict):
        captured_params.append(params)
        return real_projection(method, params)

    monkeypatch.setattr(repair_delta_mod, "effect_runtime_projection_result", spy_projection)

    # Index 19 is inside the 20-run stall window, so a matching blocker must reject.
    runs_within_window = list(oversized_runs)
    runs_within_window[19] = prior_ack
    accepted, _, rejected = _validate(
        "blocker",
        items=(blocker,),
        selected_todo_id="todo_selected123",
        newest_first_runs=runs_within_window,
    )
    assert accepted == []
    assert "repeated stall fingerprint" in rejected[0]["reason"]
    assert len(captured_params[-1]["newest_first_runs"]) == 20
    assert len(json.dumps(captured_params[-1]).encode("utf-8")) < 16 * 1024

    # Index 20 is outside the 20-run stall window, matching TS runs.slice(0, 20).
    runs_outside_window = list(oversized_runs)
    runs_outside_window[20] = prior_ack
    accepted_outside, evidence_outside, rejected_outside = _validate(
        "blocker",
        items=(blocker,),
        selected_todo_id="todo_selected123",
        newest_first_runs=runs_outside_window,
    )
    assert accepted_outside == ["blocker"]
    assert evidence_outside[0]["stall_fingerprint"] == evidence[0]["stall_fingerprint"]
    assert rejected_outside == []

    # build_repair_delta_contract must also bound newest_first_runs while keeping Todo source_proof.
    done_item = _completed_quality_todo(
        todo_id="todo_done12345678",
        completed_at="2026-08-01T00:00:00Z",
    )
    summary_with_proof = {
        "schema_version": "todo_summary_v0",
        "source_section": "Agent Todo",
        "total_count": 1,
        "open_count": 0,
        "done_count": 1,
        "deferred_count": 0,
        "items": [done_item],
        "source_proof": {
            "schema_version": "todo_source_proof_v0",
            "role": "agent",
            "item_count": 1,
            "derived": True,
        },
    }
    contract = repair_delta_mod.build_repair_delta_contract(
        requested_delta_kinds=["no_followup"],
        active_state_next_action_update={"updated": False, "would_update": False},
        agent_vision={},
        existing_agent_vision=None,
        agent_todo_summary=summary_with_proof,
        agent_id="quality-agent",
        dry_run=False,
        newest_first_runs=runs_within_window,
    )
    assert contract["delta_present"] is True
    assert contract["delta_kinds"] == ["no_followup"]
    assert captured_params[-1]["agent_todo_summary"]["source_proof"] == summary_with_proof["source_proof"]
