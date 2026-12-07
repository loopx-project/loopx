"""Focused contract tests for extracted turn_driver.host_result_validation."""
from __future__ import annotations

from pathlib import Path

from loopx.control_plane.turn_driver import executor, host_candidate
from loopx.control_plane.turn_driver.host_result_validation import (
    HOST_AGENT_VISION_JSON_MAX_CHARS,
    HOST_PATH_DELTA_MODES,
    HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS,
    HOST_RESULT_FIELDS,
    HOST_RESULT_TEXT_LIMITS,
    HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS,
    MATERIAL_HOST_RESULT_KINDS,
    _bounded_public_evidence,
    _normalize_host_path_delta,
    validate_loopx_turn_host_result,
)
from loopx.control_plane.turn_driver.transaction import (
    LOOPX_TURN_RESULT_SCHEMA_VERSION,
    TRANSACTION_PHASES,
)


def _base_plan(turn_key: str = "tk-01") -> dict[str, object]:
    return {
        "goal_id": "g-test",
        "agent_id": "a-test",
        "transaction": {"turn_key": turn_key},
    }


def _valid_material_result(turn_key: str = "tk-01") -> dict[str, object]:
    return {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": turn_key,
        "result_kind": "validated_progress",
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "classification": "agent_lane_progress",
        "recommended_action": "Continue verification",
        "next_action": "Continue verification",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "No change to active vision",
        "path_delta_mode": "unchanged",
        "summary": "Verified extracted module.",
    }


def test_executor_reexports_all_host_result_validation_symbols() -> None:
    assert executor.validate_loopx_turn_host_result is validate_loopx_turn_host_result
    assert executor._bounded_public_evidence is _bounded_public_evidence
    assert executor._normalize_host_path_delta is _normalize_host_path_delta
    assert executor.HOST_AGENT_VISION_JSON_MAX_CHARS == HOST_AGENT_VISION_JSON_MAX_CHARS
    assert executor.HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS == HOST_PROGRESS_OBSERVATION_JSON_MAX_CHARS
    assert executor.HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS == HOST_REWARD_MEMORY_REFLECTION_JSON_MAX_CHARS
    assert executor.HOST_PATH_DELTA_MODES is HOST_PATH_DELTA_MODES
    assert executor.HOST_RESULT_TEXT_LIMITS is HOST_RESULT_TEXT_LIMITS
    assert executor.MATERIAL_HOST_RESULT_KINDS is MATERIAL_HOST_RESULT_KINDS
    assert executor.HOST_RESULT_FIELDS is HOST_RESULT_FIELDS


def test_bounded_public_evidence_validates_bounds_and_public_safety() -> None:
    errors: list[str] = []
    field = next(iter(host_candidate.HOST_RESULT_EVIDENCE_LIMITS))
    parsed = _bounded_public_evidence({field: ["  pytest: 12 passed  "]}, field, required=True, errors=errors)
    assert parsed == ["pytest: 12 passed"]
    assert errors == []

    missing_errors: list[str] = []
    assert _bounded_public_evidence({}, field, required=True, errors=missing_errors) is None
    assert any("required" in err for err in missing_errors)

    blank_errors: list[str] = []
    assert _bounded_public_evidence({field: ["   "]}, field, required=False, errors=blank_errors) is None
    assert any("non-empty" in err for err in blank_errors)

    bad_type_errors: list[str] = []
    assert _bounded_public_evidence({field: "not-a-list"}, field, required=False, errors=bad_type_errors) is None
    assert any("array of strings" in err for err in bad_type_errors)

    private_path_errors: list[str] = []
    assert (
        _bounded_public_evidence({field: ["/Users/example/private/secret.txt"]}, field, required=False, errors=private_path_errors)
        is None
    )
    assert private_path_errors


def test_normalize_host_path_delta_enforces_modes_and_journal_exclusivity() -> None:
    plan = _base_plan()

    errors: list[str] = []
    mode, vision = _normalize_host_path_delta(plan, {}, unchanged_reason="still valid", errors=errors)
    assert mode == "unchanged"
    assert vision is None
    assert errors == []

    missing_reason_errors: list[str] = []
    _normalize_host_path_delta(plan, {"path_delta_mode": "unchanged"}, unchanged_reason="", errors=missing_reason_errors)
    assert any("vision_unchanged_reason" in err for err in missing_reason_errors)

    replan_errors: list[str] = []
    _normalize_host_path_delta(
        plan,
        {"path_delta_mode": "material_replan"},
        unchanged_reason="conflict",
        errors=replan_errors,
    )
    assert any("material_replan requires agent_vision_json" in err for err in replan_errors)
    assert any("cannot also declare vision_unchanged_reason" in err for err in replan_errors)

    both_forms_errors: list[str] = []
    _normalize_host_path_delta(
        plan,
        {"path_delta_mode": "material_replan", "agent_vision": {}, "agent_vision_json": "{}"},
        unchanged_reason="",
        errors=both_forms_errors,
        from_journal=True,
    )
    assert any("cannot carry both packet forms" in err for err in both_forms_errors)

    # Mode vs outcome inconsistency is still reported even when other vision fields fail normalization.
    mismatch_replan_errors: list[str] = []
    _normalize_host_path_delta(
        plan,
        {
            "path_delta_mode": "material_replan",
            "agent_vision_json": '{"schema_version": "invalid", "path_delta": {"outcome": "continue"}}',
        },
        unchanged_reason="",
        errors=mismatch_replan_errors,
    )
    assert any("invalid agent_vision_json" in err for err in mismatch_replan_errors)
    assert any("material_replan goal_path_delta_v0 outcome must be replan" in err for err in mismatch_replan_errors)

    mismatch_unchanged_errors: list[str] = []
    _normalize_host_path_delta(
        plan,
        {
            "path_delta_mode": "unchanged",
            "agent_vision_json": '{"schema_version": "invalid", "path_delta": {"outcome": "replan"}}',
        },
        unchanged_reason="",
        errors=mismatch_unchanged_errors,
    )
    assert any("invalid agent_vision_json" in err for err in mismatch_unchanged_errors)
    assert any("unchanged goal_path_delta_v0 outcome must be continue or no_change" in err for err in mismatch_unchanged_errors)


def test_validate_loopx_turn_host_result_accepts_valid_and_rejects_contract_violations() -> None:
    plan = _base_plan("tk-99")
    verdict = validate_loopx_turn_host_result(plan, _valid_material_result("tk-99"))
    assert verdict["ok"] is True
    assert verdict["errors"] == []
    assert verdict["result"]["path_delta_mode"] == "unchanged"

    bad = validate_loopx_turn_host_result(
        plan,
        {
            **_valid_material_result("wrong-key"),
            "unexpected_field": "nope",
            "result_kind": "validated_completion",
            "completed_phases": ["host_execute"],
        },
        completion_lifecycle_configured=False,
    )
    assert bad["ok"] is False
    joined = " | ".join(bad["errors"])
    assert "unsupported host result fields: unexpected_field" in joined
    assert "turn_key does not match" in joined
    assert "validated_completion requires a todo lifecycle adapter" in joined
    assert "completed_phases must be host_execute, typed_result" in joined

    non_material_with_delta = validate_loopx_turn_host_result(
        plan,
        {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
            "turn_key": "tk-99",
            "result_kind": "no_op_stop",
            "completed_phases": list(TRANSACTION_PHASES[:2]),
            "path_delta_mode": "unchanged",
        },
    )
    assert non_material_with_delta["ok"] is False
    assert any("non-material host results cannot declare" in err for err in non_material_with_delta["errors"])


def test_turn_driver_executor_maintains_comfortable_headroom_below_ratchet() -> None:
    root = Path(__file__).resolve().parents[2]
    exec_lines = len((root / "loopx/control_plane/turn_driver/executor.py").read_text(encoding="utf-8").splitlines())
    val_lines = len((root / "loopx/control_plane/turn_driver/host_result_validation.py").read_text(encoding="utf-8").splitlines())
    assert exec_lines < 1800, f"turn_driver/executor.py grew too close to 2000-line ratchet: {exec_lines}"
    assert val_lines < 500, f"host_result_validation.py should stay cohesive and bounded: {val_lines}"
