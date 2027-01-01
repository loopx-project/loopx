from __future__ import annotations

import pytest

from loopx.control_plane.work_items.progress_observation import (
    build_replan_action_packet,
    build_replan_context,
    normalize_progress_observation,
    semantic_delta_from_writeback,
    typed_progress_repeat_trigger,
)

AGENT_ID = "codex-progress-agent"


def _observation(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "schema_version": "typed_progress_observation_v0",
        "work_item_id": "todo-progress",
        "surface_id": "surface-auth",
        "hypothesis_id": "hypothesis-boundary",
        "probe_kind": "probe-route-map",
        "result_class": "unchanged",
        "evidence_ids": ["evidence-route-map"],
    }
    value.update(overrides)
    return value


def _run(
    generated_at: str,
    observation: dict[str, object],
    *,
    turn_instance_id: str | None = None,
) -> dict[str, object]:
    run: dict[str, object] = {
        "generated_at": generated_at,
        "agent_id": AGENT_ID,
        "progress_observation": normalize_progress_observation(observation),
    }
    if turn_instance_id:
        run["turn_instance_id"] = turn_instance_id
    return run


def test_repeat_observation_uses_bound_execution_deltas_without_changing_review() -> None:
    from loopx.control_plane.work_items.replan_history_codec import project_replan_history
    from loopx.status import autonomous_replan_obligation_from_runs

    def delivery(turn: str) -> dict:
        row = _run("2026-12-01T00:00:00Z", _observation(work_item_id="todo_check"), turn_instance_id=turn)
        row.update(classification="validated_progress", todo_id="todo_check", settlement_identity={
            "todo_id": "todo_check", "agent_id": AGENT_ID, "turn_instance_id": turn,
        })
        return row

    runs = [delivery("turn-b"), delivery("turn-a")]
    original = project_replan_history(runs, agent_id=AGENT_ID)
    before = autonomous_replan_obligation_from_runs(runs, agent_todos=None, agent_id=AGENT_ID)
    assert original and original["kind"] == "typed_progress_repeat"
    for row in runs:
        row["progress_observation"]["execution_delta"] = {
            "activity": "execution", "todo_revision": "rev1",
            "artifact_before": "a" * 64, "artifact_after": "a" * 64,
            "validation_before": "b" * 64, "validation_after": "b" * 64,
            "unblocked_count": 0,
        }
    current = project_replan_history(runs, agent_id=AGENT_ID)
    assert current
    observation = current.pop("stall_observation")
    assert current == original
    assert observation["would_pause"] is True
    assert observation["decision"]["todo_id"] == "todo_check"
    assert observation["turn_ids"] == ["turn-a", "turn-b"]
    after = autonomous_replan_obligation_from_runs(runs, agent_todos=None, agent_id=AGENT_ID)
    assert before and after
    assert after["triggers"][0].pop("stall_observation") == observation
    assert after == before
    runs[0]["progress_observation"]["execution_delta"]["validation_after"] = "unknown"
    assert project_replan_history(runs, agent_id=AGENT_ID) == original


def test_normalization_rejects_prose_in_semantic_identifiers() -> None:
    with pytest.raises(ValueError, match="opaque"):
        normalize_progress_observation(
            _observation(surface_id="look at the same route again")
        )


def test_two_equivalent_typed_observations_trigger_replan_without_text() -> None:
    runs = [
        _run("2026-08-13T01:01:00Z", _observation()),
        _run("2026-08-13T01:00:00Z", _observation()),
    ]

    trigger = typed_progress_repeat_trigger(runs, agent_id=AGENT_ID)

    assert trigger is not None
    assert trigger["kind"] == "typed_progress_repeat"
    assert trigger["run_count"] == 2
    assert trigger["progress_baseline"]["surface_id"] == "surface-auth"


def test_same_turn_retry_does_not_trigger_replan() -> None:
    runs = [
        _run(
            "2026-08-13T01:01:01Z",
            _observation(),
            turn_instance_id="turn-retry",
        ),
        _run(
            "2026-08-13T01:01:00Z",
            _observation(),
            turn_instance_id="turn-retry",
        ),
    ]

    assert typed_progress_repeat_trigger(runs, agent_id=AGENT_ID) is None


def test_same_turn_retry_and_prior_distinct_turn_trigger_replan() -> None:
    runs = [
        _run(
            "2026-08-13T01:02:01Z",
            _observation(),
            turn_instance_id="turn-current",
        ),
        _run(
            "2026-08-13T01:02:00Z",
            _observation(),
            turn_instance_id="turn-current",
        ),
        _run(
            "2026-08-13T01:00:00Z",
            _observation(),
            turn_instance_id="turn-prior",
        ),
    ]

    trigger = typed_progress_repeat_trigger(runs, agent_id=AGENT_ID)

    assert trigger is not None
    assert trigger["latest_generated_at"] == "2026-08-13T01:02:01Z"
    assert trigger["oldest_counted_generated_at"] == "2026-08-13T01:00:00Z"


def test_settlement_identity_turn_id_deduplicates_retries() -> None:
    runs = [
        {
            **_run("2026-08-13T01:01:01Z", _observation()),
            "settlement_identity": {"turn_instance_id": "turn-retry"},
        },
        {
            **_run("2026-08-13T01:01:00Z", _observation()),
            "settlement_identity": {"turn_instance_id": "turn-retry"},
        },
    ]

    assert typed_progress_repeat_trigger(runs, agent_id=AGENT_ID) is None


def test_conflicting_turn_id_sources_do_not_deduplicate_retries() -> None:
    runs = [
        {
            **_run(
                "2026-08-13T01:01:01Z",
                _observation(),
                turn_instance_id="turn-direct",
            ),
            "settlement_identity": {"turn_instance_id": "turn-settled"},
        },
        {
            **_run(
                "2026-08-13T01:01:00Z",
                _observation(),
                turn_instance_id="turn-direct",
            ),
            "settlement_identity": {"turn_instance_id": "turn-settled"},
        },
    ]

    assert typed_progress_repeat_trigger(runs, agent_id=AGENT_ID) is not None


def test_invalid_turn_ids_do_not_deduplicate_retries() -> None:
    runs = [
        _run(
            "2026-08-13T01:01:01Z",
            _observation(),
            turn_instance_id="turn with prose",
        ),
        _run(
            "2026-08-13T01:01:00Z",
            _observation(),
            turn_instance_id="turn with prose",
        ),
    ]

    assert typed_progress_repeat_trigger(runs, agent_id=AGENT_ID) is not None


def test_text_changes_cannot_hide_an_equivalent_typed_repeat() -> None:
    runs = [
        {
            **_run("2026-08-13T01:01:00Z", _observation()),
            "classification": "completely_different_words",
            "recommended_action": "Use new wording.",
        },
        {
            **_run("2026-08-13T01:00:00Z", _observation()),
            "classification": "source_audit_progress",
            "recommended_action": "Repeat old wording.",
        },
    ]

    assert typed_progress_repeat_trigger(runs, agent_id=AGENT_ID) is not None


@pytest.mark.parametrize("history_source", ["coverage", "window", "trigger_window"])
@pytest.mark.parametrize("evidence_id", ["evidence-route-map", "evidence-readback"])
def test_known_blocker_does_not_become_new_under_another_work_item(
    history_source: str, evidence_id: str,
) -> None:
    prior = normalize_progress_observation(
        _observation(result_class="blocked", blocker_id="blocker-permission")
    )
    obligation = {
        "obligation_id": "replan-0123456789abcdef",
        "triggers": [{"kind": "vision_acceptance_gap"}],
    }
    if history_source == "coverage":
        obligation["replan_context"] = build_replan_context(
            obligation, goal_id="goal-fixture", agent_id=AGENT_ID,
            newest_first_runs=[_run("2026-08-13T01:00:00Z", prior)],
        )
    elif history_source == "window":
        obligation["progress_window"] = [prior]
    else:
        obligation["triggers"][0]["progress_window"] = [prior]
    current = normalize_progress_observation(_observation(
        result_class="blocked", blocker_id="blocker-permission",
        work_item_id="replan-0123456789abcdef", evidence_ids=[evidence_id],
    ))
    result = semantic_delta_from_writeback(
        obligation=obligation, progress_observation=current,
    )
    assert result["accepted"] is False
    assert "new_concrete_blocker" not in result["satisfying_outcomes"]

    # A genuinely different blocker can be established by the same evidence.
    novel = semantic_delta_from_writeback(
        obligation=obligation,
        progress_observation={**current, "blocker_id": "blocker-runtime"},
    )
    assert novel["satisfying_outcomes"] == ["new_concrete_blocker"]


@pytest.mark.parametrize(
    "agent_vision",
    [
        None,
        {"state": "active", "path_delta": {"outcome": "continue"}},
        {
            "state": "active",
            "vision_patch": {"acceptance_summary": "Keep exploring."},
            "path_delta": {
                "outcome": "continue",
                "evidence_refs": ["evidence-open-path"],
            },
        },
        {"state": "no_followup", "path_delta": {"outcome": "continue"}},
        {"state": "active", "path_delta": {"outcome": "stop"}},
    ],
)
def test_no_followup_writeback_requires_terminal_vision_and_path(
    agent_vision: dict[str, object] | None,
) -> None:
    obligation = {
        "obligation_id": "replan-0123456789abcdef",
        "satisfying_semantic_outcomes": ["coverage_backed_no_followup"],
    }
    if agent_vision is not None and "vision_patch" in agent_vision:
        # Supply current stride for an evidence-linked proposal so that the
        # refusal independently tests the inconsistent terminal disposition.
        obligation["replan_context"] = build_replan_context(
            obligation, goal_id="goal-progress", agent_id=AGENT_ID, newest_first_runs=[],
        )
        stride = build_replan_action_packet(obligation)["stride_control"]["minimal_example"]
        agent_vision = {**agent_vision, "stride_decision": stride}
    delta = semantic_delta_from_writeback(
        obligation=obligation,
        progress_observation=_observation(
            result_class="no_followup",
            coverage_scope_id="scope-public-entrypoints",
        ),
        agent_vision=agent_vision,
    )

    assert delta["accepted"] is False
    assert delta["reason_code"] == "no_followup_vision_path_inconsistent"
    assert "coverage_backed_no_followup" not in delta["outcomes"]


def test_no_followup_writeback_accepts_consistent_terminal_vision_and_path() -> None:
    delta = semantic_delta_from_writeback(
        obligation={
            "obligation_id": "replan-terminal-consistency",
            "satisfying_semantic_outcomes": ["coverage_backed_no_followup"],
        },
        progress_observation=_observation(
            result_class="no_followup",
            coverage_scope_id="scope-public-entrypoints",
        ),
        agent_vision={"state": "no_followup", "path_delta": {"outcome": "stop"}},
    )

    assert delta["accepted"] is True
    assert delta["satisfying_outcomes"] == ["coverage_backed_no_followup"]


def test_host_projects_evidence_context_and_minimal_action_packet() -> None:
    runs = [
        _run("2026-08-13T01:01:00Z", _observation()),
        _run("2026-08-13T01:00:00Z", _observation()),
    ]
    trigger = typed_progress_repeat_trigger(runs, agent_id=AGENT_ID)
    assert trigger is not None
    obligation = {
        "obligation_id": "replan-0123456789abcdef",
        "triggers": [trigger],
    }

    context = build_replan_context(
        obligation,
        goal_id="goal-progress",
        agent_id=AGENT_ID,
        newest_first_runs=runs,
    )
    enriched = {**obligation, "replan_context": context}
    packet = build_replan_action_packet(enriched)

    assert context["evidence_source"] == "compact_run_history"
    assert context["delivery"] == "host_projected"
    assert context["delivery_receipt"]["status"] == "delivered"
    assert context["coverage_ledger"][0]["fingerprint"] == trigger[
        "progress_fingerprint"
    ]
    assert set(packet) == {
        "schema_version",
        "decision",
        "obligation_id",
        "uncovered_frontier",
        "required_outcome",
        "writeback_contract",
        "allowed_terminal",
        "planning_guidance",
        "stride_control",
    }
    assert 0 < len(packet["planning_guidance"]) <= 3
    assert all(
        isinstance(instruction, str) and instruction
        for instruction in packet["planning_guidance"]
    )
    no_followup = packet["writeback_contract"]["no_followup_requirements"]
    assert "agent_vision.stride_decision" in packet["writeback_contract"]["required_fields"]
    assert packet["stride_control"]["reference_context_id"] == context["context_id"]
    assert packet["stride_control"]["reference_obligation_id"] == obligation["obligation_id"]
    assert "--progress-result-class" in no_followup["cli_args"]
    assert no_followup["vision_fields"] == {
        "state": "no_followup",
        "path_delta.outcome": "stop",
    }
    assert no_followup["preserve"] == ["vision_patch"]
    assert packet["allowed_terminal"] == [
        "exploration_exhausted",
        "blocked",
        "no_followup",
    ]


@pytest.mark.parametrize("result_class", ["exploration_exhausted", "no_followup"])
def test_terminal_codec_fingerprint_distinguishes_evidence_changes(result_class: str) -> None:
    baseline = normalize_progress_observation(_observation(
        result_class=result_class, coverage_scope_id="scope-public-entrypoints",
        coverage_complete=True,
    ))
    repeated = normalize_progress_observation(dict(baseline))
    evidence_only = normalize_progress_observation({
        **baseline, "evidence_ids": ["evidence-new-output"],
    })
    assert baseline["fingerprint"] == repeated["fingerprint"]
    assert baseline["fingerprint"] != evidence_only["fingerprint"]


def test_malformed_progress_window_rows_do_not_fail_typed_writeback() -> None:
    delta = semantic_delta_from_writeback(
        obligation={
            "progress_baseline": _observation(),
            "progress_window": [{"bogus": True}, "text"],
        },
        progress_observation=_observation(
            result_class="advanced", probe_kind="probe-permission-graph",
        ),
    )
    assert delta["accepted"] is True
    assert delta["satisfying_outcomes"] == ["new_probe_family"]


def test_semantic_delta_from_writeback_shares_effect_runtime_request_scope_and_unwind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    fingerprint_calls = 0
    original_fp = effect_runtime._runtime_fingerprint

    def counting_fingerprint() -> str:
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return original_fp()

    rpc_calls = 0
    original_req = effect_runtime.effect_runtime_request

    def counting_req(method: str, params: dict, **kwargs):
        nonlocal rpc_calls
        rpc_calls += 1
        return original_req(method, params, **kwargs)

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fingerprint)
    monkeypatch.setattr(effect_runtime, "effect_runtime_request", counting_req)

    prior = normalize_progress_observation(
        _observation(result_class="blocked", blocker_id="blocker-permission")
    )
    current = normalize_progress_observation(_observation(
        result_class="blocked",
        blocker_id="blocker-runtime",
        work_item_id="replan-0123456789abcdef",
        evidence_ids=["evidence-readback"],
    ))
    delta = semantic_delta_from_writeback(
        obligation={
            "obligation_id": "replan-0123456789abcdef",
            "progress_window": [prior],
            "triggers": [{"kind": "vision_acceptance_gap"}],
        },
        progress_observation=current,
    )
    assert delta["accepted"] is True
    assert delta["satisfying_outcomes"] == ["new_concrete_blocker"]
    assert rpc_calls >= 2
    assert fingerprint_calls == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    def failing_req(*_args, **_kwargs):
        raise RuntimeError("synthetic progress observation failure")

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", failing_req)
    with pytest.raises(RuntimeError, match="synthetic progress observation failure"):
        semantic_delta_from_writeback(
            obligation={
                "obligation_id": "replan-0123456789abcdef",
                "progress_window": [prior],
                "triggers": [{"kind": "vision_acceptance_gap"}],
            },
            progress_observation=current,
        )
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
