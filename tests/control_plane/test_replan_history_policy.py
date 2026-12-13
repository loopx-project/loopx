"""Independent invariants for the public history-to-replan boundary."""

from __future__ import annotations

from loopx.status import (
    autonomous_replan_obligation_from_runs,
    autonomous_replan_periodic_review_from_runs,
)
from loopx.control_plane.work_items.progress_observation import typed_progress_repeat_trigger

AGENT = "history-worker"


def run(n: int, *, turn: str | None = None, agent: str = AGENT) -> dict:
    value = {
        "agent_id": agent,
        "generated_at": f"2026-09-22T00:00:{n:02d}Z",
        "classification": "bounded_delivery",
    }
    if turn is not None:
        value["turn_instance_id"] = turn
    return value


def observation() -> dict:
    return {"schema_version": "typed_progress_observation_v0",
            "result_class": "unchanged", "surface_id": "surface-fixture",
            "evidence_ids": ["evidence-fixture"]}


def monitor(n: int, *, turn: str | None = None, agent: str = AGENT) -> dict:
    return {**run(n, turn=turn, agent=agent), "classification": "quota_monitor_poll",
            "todo_id": "todo_monitor_fixture",
            "monitor_target": {"target_id": "target-fixture", "agent_id": agent,
                               "monitor_mode": "due_monitor_observed_without_material_transition"}}


def obligation(rows: list[dict]) -> dict | None:
    return autonomous_replan_obligation_from_runs(rows, agent_todos=None, agent_id=AGENT)


def test_periodic_review_counts_work_turns_not_retry_records() -> None:
    assert obligation([run(n, turn="one-turn") for n in range(30, 0, -1)]) is None


def test_monitor_repeat_counts_work_turns_not_retry_records() -> None:
    assert obligation([monitor(n, turn="one-poll") for n in range(6, 0, -1)]) is None


def test_progress_ack_ends_repeat_window() -> None:
    ack = {**run(3), "autonomous_replan_ack": {
        "recorded": True, "semantic_delta": {"accepted": True}}}
    rows = [ack, {**run(2), "progress_observation": observation()},
            {**run(1), "progress_observation": observation()}]
    assert typed_progress_repeat_trigger(rows, agent_id=AGENT) is None
    assert obligation(rows) is None


def test_neutral_accounting_does_not_interrupt_equivalent_progress() -> None:
    rows = [{**run(3), "progress_observation": observation()},
            {**run(2), "classification": "quota_slot_voided"},
            {**run(1), "progress_observation": observation()}]
    result = obligation(rows)
    assert result is not None
    assert result["triggers"][0]["kind"] == "typed_progress_repeat"


def test_peer_ack_does_not_discharge_current_lane() -> None:
    rows = [{**run(3, agent="peer"), "autonomous_replan_ack": {
        "recorded": True, "semantic_delta": {"accepted": True}}},
        {**run(2), "progress_observation": observation()},
        {**run(1), "progress_observation": observation()}]
    assert obligation(rows) is not None


def test_default_periodic_threshold_six_distinct_turns_retain_periodic_identity() -> None:
    rows = [run(n, turn=f"turn-{n}") for n in range(6, 0, -1)]
    first = obligation(rows)
    assert first is not None
    trigger = first["triggers"][0]
    assert trigger["kind"] == "periodic_review_due"
    assert trigger["run_count"] == 6
    assert trigger["latest_generated_at"] == rows[0]["generated_at"]
    assert trigger["oldest_counted_generated_at"] == rows[-1]["generated_at"]
    assert obligation(rows) == first


def test_periodic_review_ignores_quiet_polls_but_counts_material_transitions() -> None:
    quiet = [
        {**monitor(n, turn=f"quiet-{n}"),
         "monitor_target": {"target_id": "watch", "agent_id": AGENT,
                            "monitor_mode": ("due_monitor_observed_without_material_transition"
                                             if n > 38 else "monitor_quiet_until_material_transition")},
         "monitor_event": {"material_change": False}}
        for n in range(40, 20, -1)
    ]
    work = [run(n, turn=f"work-{n}") for n in range(5, 0, -1)]

    def periodic(rows: list[dict]) -> dict | None:
        return autonomous_replan_periodic_review_from_runs(rows, agent_todos=None)
    assert periodic(quiet) is None
    assert periodic(quiet + work) is None
    material = {**monitor(41, turn="material-41"),
                "monitor_target": {"target_id": "watch", "agent_id": AGENT,
                                   "monitor_mode": "due_monitor_material_transition"},
                "monitor_event": {"material_change": True}}
    assert periodic([material] + quiet + work)["triggers"][0]["kind"] == "periodic_review_due"


def test_replan_noops_preserve_the_original_work_obligation_identity() -> None:
    work = [run(n, turn=f"work-{n}") for n in range(6, 0, -1)]
    original = obligation(work)
    assert original is not None
    for classification in ("replan_noop", "repair_noop"):
        noops = [{**run(21, turn=f"review-{n}"), "classification": classification,
                  "generated_at": f"2026-09-22T00:01:{n % 60:02d}Z",
                  "health_check": f"Still considering the same question, wording {n}"}
                 for n in range(200)]
        assert obligation(noops) is None
        assert obligation(noops + work[:-1]) is None
        repeated = obligation(noops + work)
        assert repeated is not None
        assert repeated["obligation_id"] == original["obligation_id"]
        assert repeated["triggers"] == original["triggers"]
        typed_noops = [{**row, "progress_observation": observation()} for row in noops]
        assert obligation(typed_noops) is None, "a control no-op cannot manufacture a progress-repeat duty"
        assert obligation(typed_noops + work)["obligation_id"] == original["obligation_id"]


def test_six_distinct_polls_retain_dead_monitor_contract() -> None:
    result = obligation([monitor(n, turn=f"poll-{n}") for n in range(6, 0, -1)])
    assert result is not None
    assert result["triggers"][0]["kind"] == "dead_monitor_repeat"
    assert result["dead_monitor_detector"]["run_count"] == 6


def test_watch_only_state_reaches_the_history_policy_owner() -> None:
    rows = [monitor(n, turn=f"poll-{n}") for n in range(6, 0, -1)]
    for watch_only in (True, "true", False, "false", None):
        todos = {"monitor_open_items": [{"todo_id": "todo_monitor_fixture",
                 "target_key": "target-fixture", "claimed_by": AGENT,
                 "watch_only": watch_only}]}
        result = autonomous_replan_obligation_from_runs(rows, agent_todos=todos, agent_id=AGENT)
        if watch_only in (True, "true"):
            assert result is None
        else:
            assert result["triggers"][0]["kind"] == "dead_monitor_repeat"


def test_genuinely_unknown_work_still_breaks_progress_streak() -> None:
    rows = [{**run(3), "progress_observation": observation()}, run(2),
            {**run(1), "progress_observation": observation()}]
    assert obligation(rows) is None


def test_ack_needs_accepted_semantic_evidence() -> None:
    ack = {**run(3), "autonomous_replan_ack": {"recorded": True}}
    rows = [ack, {**run(2), "progress_observation": observation()},
            {**run(1), "progress_observation": observation()}]
    assert obligation(rows) is not None


def test_retry_identity_is_scoped_to_agent() -> None:
    rows = [{**run(3, turn="shared", agent="peer"), "progress_observation": observation()},
            {**run(2, turn="shared"), "progress_observation": observation()},
            {**run(1, turn="prior"), "progress_observation": observation()}]
    result = obligation(rows)
    assert result is not None and result["agent_id"] == AGENT


def test_future_monitor_expiry_must_cover_the_due_instant() -> None:
    from test_goal_vision_blocked_successor import (
        _blocked_wait_polls, _monitor_blocked_advancement_items, _quota_with_replan_runs,
    )
    for expiry, suppressed in [
        ("2026-07-16T00:01:00Z", False),
        ("2099-01-01T00:00:00Z", False),
        ("2099-01-01T00:00:00.000001Z", True),
    ]:
        items = _monitor_blocked_advancement_items(next_due_at="2099-01-01T00:00:00Z")
        items[0]["expires_at"] = expiry
        guard = _quota_with_replan_runs(_blocked_wait_polls(), extra_agent_items=items)
        kinds = [row["kind"] for row in (guard.get("autonomous_replan_obligation") or {}).get("triggers", [])]
        assert ("blocked_successor_no_progress_repeat" not in kinds) is suppressed


def test_codec_keeps_prose_out_of_the_history_decision_request(monkeypatch) -> None:
    import json
    from loopx.control_plane.work_items import replan_history_codec as replan_history

    requests = []
    def capture(method, params):
        requests.append((method, params))
        return {"schema_version": "replan_history_result_v0", "trigger": None}
    monkeypatch.setattr(replan_history, "effect_runtime_result", capture)
    prose = "private-unconsumed-prose" * 10000
    rows = [{**monitor(2), "prompt": prose, "summary": prose}, monitor(1)]
    replan_history.project_replan_history(rows, agent_id=AGENT)
    assert len(requests) == 1
    assert requests[0][0] == "work_item.replan_history.project"
    encoded = json.dumps(requests[0][1])
    assert prose not in encoded
    assert len(encoded) < 5000
    assert requests[0][1]["todos"]["resume"] is None


def test_cadence_codec_ignores_legacy_strategy_without_reclassifying_or_scaling(monkeypatch, tmp_path) -> None:
    from loopx.control_plane.work_items import replan_history_codec as codec

    requests = []
    def project(params, context):
        requests.append(params)
        return {"schema_version": "replan_history_result_v0", "trigger": None}
    monkeypatch.setattr(codec, "_project_admitted_replan_request", project)
    goal = {"id": "fixture", "execution_profile": {"replan_after_effective_turns": 6,
                                                   "stride_strategy": "off"}}
    context = codec.effective_turn_cadence_context(goal, tmp_path)
    codec.project_replan_history(effective_turn_cadence=context)
    assert requests[-1]["periodic_threshold"] == 6
    assert "stride_strategy" not in requests[-1]
    del goal["execution_profile"]["stride_strategy"]
    codec.project_replan_history(effective_turn_cadence=codec.effective_turn_cadence_context(goal, tmp_path))
    assert requests[-1]["periodic_threshold"] == 6
    assert "stride_strategy" not in requests[-1]


def test_long_history_keeps_evidence_beyond_rpc_limit() -> None:
    # A retry flood is not twenty turns. The second distinct observation is
    # deliberately older than the entire flood; tail/window truncation loses it.
    repeated = {**run(2, turn="retried-turn"), "progress_observation": observation()}
    rows = [repeated] * 12000 + [{**run(1, turn="older-turn"),
                                "progress_observation": observation()}]
    result = obligation(rows)
    assert result is not None
    trigger = result["triggers"][0]
    assert trigger["kind"] == "typed_progress_repeat"
    assert trigger["run_count"] == 2
    assert trigger["oldest_counted_generated_at"] == rows[-1]["generated_at"]


def test_streak_codec_carries_one_clock_for_all_monitor_facts(monkeypatch) -> None:
    from datetime import datetime, timezone
    from loopx.control_plane.work_items import replan_history_codec as codec

    calls, clocks = [], []
    observed = datetime(2030, 1, 1, tzinfo=timezone.utc)

    def clock():
        clocks.append(True)
        return observed

    def capture(method, params):
        calls.append((method, params))
        return {"schema_version": "replan_history_result_v0", "trigger": None}

    monkeypatch.setattr(codec, "now_utc", clock)
    monkeypatch.setattr(codec, "effect_runtime_result", capture)
    items = [{"todo_id": f"todo_monitor_{i}", "claimed_by": AGENT,
              "consecutive_no_change": "8", "expires_at": "2030-01-01T00:00:00Z"}
             for i in range(8)]
    codec.project_replan_history(operation="monitor_streak", agent_todos={"monitor_open_items": items})
    assert clocks == [True]
    assert len(calls) == 1 and calls[0][0] == "work_item.replan_history.project"
    params = calls[0][1]
    assert params["observed_at"] == observed.timestamp()
    assert len(params["todos"]["monitors"]) == 8
    assert all(row["expires_at"] == params["observed_at"] for row in params["todos"]["monitors"])


def test_snapshot_transport_is_private_compact_and_always_removed(monkeypatch) -> None:
    import json
    import os
    from pathlib import Path
    import pytest
    from loopx.control_plane.work_items import replan_history_codec as codec
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected

    original = codec.effect_runtime_result
    snapshots = []
    def inspect(method, params):
        assert method == "work_item.replan_history.project_snapshot"
        assert len(json.dumps(params)) < 1024
        path = Path(params["path"])
        snapshots.append(path)
        assert path.is_file()
        if os.name != "nt":
            assert path.stat().st_mode & 0o077 == 0
            assert path.parent.stat().st_mode & 0o077 == 0
        return original(method, params)
    # Force both request forms over the exact same semantic fixture.
    rows = [{**run(2), "progress_observation": observation()},
            {**run(1), "progress_observation": observation()}]
    expected = codec.project_replan_history(rows, agent_id=AGENT)
    monkeypatch.setattr(codec, "MAX_REQUEST_BYTES", 1)
    monkeypatch.setattr(codec, "effect_runtime_result", inspect)
    assert codec.project_replan_history(rows, agent_id=AGENT) == expected
    assert all(not path.parent.exists() for path in snapshots)

    def reject(method, params):
        snapshots.append(Path(params["path"]))
        raise EffectRuntimeRejected("synthetic rejection")
    monkeypatch.setattr(codec, "effect_runtime_result", reject)
    with pytest.raises(ValueError, match="synthetic rejection"):
        codec.project_replan_history(rows, agent_id=AGENT)
    assert all(not path.parent.exists() for path in snapshots)


def test_codec_omits_unused_monitor_and_observed_at_on_non_poll_rows(monkeypatch) -> None:
    from loopx.control_plane.work_items import replan_history_codec as codec

    captured = []

    def capture(method, params):
        captured.append((method, params))
        return {"schema_version": "replan_history_result_v0", "trigger": None}

    monkeypatch.setattr(codec, "effect_runtime_result", capture)
    rows = [
        run(3, turn="work-3"),
        monitor(2, turn="poll-2"),
        {**run(1, turn="work-1"), "agent_id": None, "monitor_target": {"agent_id": AGENT}},
    ]
    codec.project_replan_history(rows, agent_id=AGENT)
    assert len(captured) == 1
    wire_runs = captured[0][1]["runs"]
    assert wire_runs[0]["monitor"] is None
    assert wire_runs[0]["observed_at"] is None
    assert isinstance(wire_runs[1]["monitor"], dict)
    assert wire_runs[1]["monitor"]["target_id"] == "target-fixture"
    assert isinstance(wire_runs[1]["observed_at"], float)
    # Non-poll row lacking top-level agent_id still resolves agent_id via monitor_target.
    assert wire_runs[2]["agent_id"] == AGENT
    assert wire_runs[2]["monitor"] is None
