from __future__ import annotations

import copy
import itertools
import json
from pathlib import Path

import pytest

from loopx.capabilities.benchmark_toolkit import (
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    build_benchmark_experiment_board,
    build_benchmark_four_arm_contract,
    compact_benchmark_four_arm_contract,
    default_benchmark_experiment_board_path,
    normalize_benchmark_experiment_board_row,
    preview_benchmark_experiment_board_reconcile,
    read_benchmark_experiment_board_rows,
    render_benchmark_experiment_board_markdown,
    upsert_benchmark_experiment_board_row,
)
from loopx.capabilities.catalog import (
    build_capability_detail_packet,
    render_capability_detail_markdown,
)
from loopx.cli import main
from tests.source_cli import run_source_cli

def _row(
    *,
    run_id: str,
    arm_id: str,
    arm_role: str,
    protocol_id: str,
    observed_at: str,
    f2p: int,
    comparison_anchor_run_id: str | None = None,
    claim_scope: str = "matched_study",
    status: str = "completed",
    score_countable: bool = True,
    fidelity: str = "qualified",
    insight_status: str = "complete",
    orchestrator_runtime: dict[str, str] | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "benchmark_id": "fixture-swe@1",
        "study_id": "native-goal-study",
        "case_id": "case-12",
        "run_id": run_id,
        "arm_id": arm_id,
        "arm_role": arm_role,
        "attempt": 1,
        "status": status,
        "observed_at": observed_at,
        "model_id": "solver-model-v1",
        "protocol_id": protocol_id,
        "comparison_protocol_id": "native-goal-corrected-v1",
        "claim_scope": claim_scope,
        "primary_metric": "feature_pass",
        "guardrail_metrics": ["preservation_pass", "reward"],
        "metrics": {
            "feature_pass": {
                "value": f2p,
                "total": 66,
                "higher_is_better": True,
            },
            "preservation_pass": {
                "value": 293,
                "total": 293,
                "higher_is_better": True,
            },
            "reward": {"value": 0, "higher_is_better": True},
        },
        "countability": {
            "integrity_qualified": score_countable,
            "official_result_present": status == "completed",
            "score_countable": score_countable,
        },
        "treatment_fidelity": fidelity,
        "effort": {
            "duration_ms": 1000,
            "agent_steps": 10,
            "estimated_cost_usd": 0.25,
        },
        "insight": {
            "status": insight_status,
            "classification": "boundary-mismatch",
            "artifact_ref": "case-12-insight.json",
        },
    }
    if comparison_anchor_run_id is not None:
        payload["comparison_anchor_run_id"] = comparison_anchor_run_id
    if orchestrator_runtime is not None:
        payload["orchestrator_runtime"] = orchestrator_runtime
    return payload


def _baseline(**overrides: object) -> dict[str, object]:
    payload = _row(
        run_id="baseline-12",
        arm_id="native-goal",
        arm_role="baseline",
        protocol_id="runner-v21",
        observed_at="2026-08-18T00:00:00+00:00",
        f2p=0,
        fidelity="not_applicable",
    )
    payload.update(overrides)
    return payload


def _uncounted_running_baseline():
    return _baseline(
        status="running",
        metrics={},
        countability={
            "integrity_qualified": False,
            "official_result_present": False,
            "score_countable": False,
        },
        insight={"status": "pending"},
    )


def _running_baseline(**overrides: object) -> dict[str, object]:
    payload = _uncounted_running_baseline()
    payload.update(overrides)
    return payload


def _qualified_treatment_run(baseline):
    return _baseline(
        run_id="candidate",
        arm_id="treatment",
        arm_role="treatment",
        treatment_fidelity="qualified",
        comparison_anchor_run_id=baseline["run_id"],
    )


@pytest.mark.parametrize(
    "before,after,higher,expected",
    [
        (50, 60, True, "regressed"),
        (50, 100, True, "flat"),
        (50, 120, True, "improved"),
        (50, 60, False, "improved"),
        (50, 100, False, "flat"),
        (50, 120, False, "regressed"),
    ],
)
def test_metric_direction_uses_ratio_scale(before, after, higher, expected):
    baseline = _baseline()
    candidate = _qualified_treatment_run(baseline)
    baseline["metrics"]["feature_pass"] = {
        "value": before,
        "total": 100,
        "higher_is_better": higher,
    }
    candidate["metrics"]["feature_pass"] = {
        "value": after,
        "total": 200,
        "higher_is_better": higher,
    }
    comparison = build_benchmark_experiment_board([baseline, candidate])["comparisons"][
        0
    ]
    metric = comparison["metric_deltas"]["feature_pass"]
    assert comparison["matched_pair_countable"] is True
    assert metric["delta"] == after - before
    assert metric["delta_rate"] == pytest.approx(after / 200 - before / 100)
    assert metric["direction"] == expected
    rendered = render_benchmark_experiment_board_markdown(
        build_benchmark_experiment_board([baseline, candidate])
    )
    assert f"{(after / 200 - before / 100) * 100:g} pp" in rendered


@pytest.mark.parametrize(
    "before,after,reason",
    [
        ({"value": 1000, "unit": "ms"}, {"value": 2, "unit": "s"}, "unit_mismatch"),
        ({"value": 1, "unit": "ms"}, {"value": 2}, "unit_mismatch"),
        (
            {"value": 1, "higher_is_better": True},
            {"value": 2, "higher_is_better": False},
            "direction_mismatch",
        ),
        ({"value": 1, "higher_is_better": True}, {"value": 2}, "direction_mismatch"),
        ({"value": 1, "total": 10}, {"value": 2}, "denominator_presence_mismatch"),
        (
            {"value": 1, "total": 10},
            {"value": 0, "total": 0},
            "non_positive_denominator",
        ),
    ],
)
def test_primary_metric_incompatibility_excludes_pair(before, after, reason):
    baseline = _baseline()
    candidate = _qualified_treatment_run(baseline)
    baseline["metrics"]["feature_pass"] = before
    candidate["metrics"]["feature_pass"] = after
    comparison = build_benchmark_experiment_board([baseline, candidate])["comparisons"][
        0
    ]
    assert comparison["matched_pair_countable"] is False
    assert "primary_metric_definition_mismatch" in comparison["reason_codes"]
    metric = comparison["metric_deltas"]["feature_pass"]
    assert metric["comparison_unavailable_reason"] == reason
    assert "delta" not in metric and "direction" not in metric


def test_incompatible_auxiliary_metric_preserves_primary_pair():
    baseline = _baseline()
    candidate = _qualified_treatment_run(baseline)
    candidate["metrics"]["preservation_pass"]["unit"] = "seconds"
    comparison = build_benchmark_experiment_board([baseline, candidate])["comparisons"][
        0
    ]
    assert comparison["matched_pair_countable"] is True
    assert comparison["metric_deltas"]["feature_pass"]["direction"] == "flat"
    assert (
        comparison["metric_deltas"]["preservation_pass"][
            "comparison_unavailable_reason"
        ]
        == "unit_mismatch"
    )
    # Historical scalar rows need not acquire optional metadata to remain readable.
    baseline["metrics"]["feature_pass"] = {"value": 1}
    candidate["metrics"]["feature_pass"] = {"value": 2}
    comparison = build_benchmark_experiment_board([baseline, candidate])["comparisons"][
        0
    ]
    assert comparison["matched_pair_countable"] is True
    assert comparison["metric_deltas"]["feature_pass"] == {
        "baseline_value": 1,
        "candidate_value": 2,
        "delta": 1.0,
    }


def _four_arm_board(rows):
    return build_benchmark_experiment_board(
        rows,
        four_arm_contract=_four_arm_contract(),
    )


def test_factorial_ratio_interaction_uses_one_scale():
    rows = _four_arm_rows()
    for row, value, total in zip(rows, [50, 60, 50, 55], [100, 200, 100, 100]):
        row["metrics"]["preservation_pass"] = {
            "value": value,
            "total": total,
            "higher_is_better": True,
        }
    contrast = _four_arm_board(rows)["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is True
    interaction = contrast["interaction_contrast"]["metric_contrasts"][
        "preservation_pass"
    ]
    assert interaction["difference_in_differences"] == -5
    assert interaction["difference_in_differences_rate"] == pytest.approx(0.25)
    assert interaction["direction"] == "improved"
    # Two individually compatible effects still cannot be subtracted across units.
    for row in rows[2:]:
        row["metrics"]["preservation_pass"]["unit"] = "different-unit"
    contrast = _four_arm_board(rows)["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is True
    assert contrast["interaction_contrast"]["metric_contrasts"][
        "preservation_pass"
    ] == {
        "comparison_unavailable_reason": "unit_mismatch",
    }


def test_factorial_zero_primary_denominator_is_not_countable():
    rows = _four_arm_rows()
    for row in rows:
        row["metrics"]["feature_pass"].update(value=0, total=0)
    contrast = _four_arm_board(rows)["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is False
    assert "primary_metric_definition_mismatch" in contrast["reason_codes"]


@pytest.mark.parametrize("total", [None, 1e-308])
def test_non_finite_comparison_does_not_publish_a_direction(total):
    baseline = _baseline()
    candidate = _qualified_treatment_run(baseline)
    for row, value in [(baseline, -1e308), (candidate, 1e308)]:
        row["metrics"]["feature_pass"] = {"value": value, "higher_is_better": True}
        if total is not None:
            row["metrics"]["feature_pass"].update(
                value=1 if row is baseline else 2, total=total
            )
    comparison = build_benchmark_experiment_board([baseline, candidate])["comparisons"][
        0
    ]
    assert comparison["matched_pair_countable"] is False
    assert comparison["metric_deltas"]["feature_pass"] == {
        "baseline_value": baseline["metrics"]["feature_pass"]["value"],
        "candidate_value": candidate["metrics"]["feature_pass"]["value"],
        "comparison_unavailable_reason": "non_finite_difference",
    }


@pytest.mark.parametrize("metric_name", ["feature_pass", "preservation_pass"])
def test_factorial_non_finite_raw_interaction_is_unavailable(metric_name):
    rows = _four_arm_rows()
    for row, value in zip(rows, [1e308, 0, 0, 1e308]):
        row["metrics"][metric_name] = {
            "value": value,
            "total": 1e308,
            "higher_is_better": True,
        }
    contrast = _four_arm_board(rows)["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is (metric_name != "feature_pass")
    assert contrast["interaction_contrast"]["metric_contrasts"][metric_name] == {
        "comparison_unavailable_reason": "non_finite_difference",
    }


def _four_arm_contract() -> dict[str, object]:
    return compact_benchmark_four_arm_contract(
        build_benchmark_four_arm_contract(
            base_goal_text="Complete the requested task.",
            domain_hint="Independently validate every public requirement.",
            hint_id="swe_hint",
            domain_hint_independent_of_loopx=True,
        )
    )


def _four_arm_rows() -> list[dict[str, object]]:
    runner_revision = "0123456789abcdef"
    loopx_runtime = {
        "provider_id": "loopx",
        "version": "0.6.0",
        "revision": "abcdef0123456789",
    }
    goal_plain = _baseline(
        run_id="goal-plain-12",
        arm_id="goal_plain",
        runner_revision=runner_revision,
    )
    goal_plain["metrics"] = {
        **goal_plain["metrics"],
        "feature_pass": {
            "value": 10,
            "total": 66,
            "higher_is_better": True,
        },
    }
    loopx_plain = _row(
        run_id="loopx-plain-12",
        arm_id="loopx_plain",
        arm_role="treatment",
        protocol_id="loopx-plain-v1",
        observed_at="2026-08-18T00:10:00+00:00",
        f2p=14,
        comparison_anchor_run_id="goal-plain-12",
        orchestrator_runtime=loopx_runtime,
    )
    goal_hint = _row(
        run_id="goal-hint-12",
        arm_id="goal_swe_hint",
        arm_role="control",
        protocol_id="goal-hint-v1",
        observed_at="2026-08-18T00:20:00+00:00",
        f2p=13,
        comparison_anchor_run_id="goal-plain-12",
    )
    loopx_hint = _row(
        run_id="loopx-hint-12",
        arm_id="loopx_swe_hint",
        arm_role="treatment",
        protocol_id="loopx-hint-v1",
        observed_at="2026-08-18T00:30:00+00:00",
        f2p=20,
        comparison_anchor_run_id="goal-hint-12",
        orchestrator_runtime=loopx_runtime,
    )
    for row in (loopx_plain, goal_hint, loopx_hint):
        row["runner_revision"] = runner_revision
    return [goal_plain, loopx_plain, goal_hint, loopx_hint]


def _connected_goal_registries(tmp_path: Path) -> tuple[Path, Path]:
    project = tmp_path / "canonical-project"
    source_registry = project / ".loopx" / "registry.json"
    source_registry.parent.mkdir(parents=True)
    goal = {
        "id": "fixture-goal",
        "objective": "Run a public benchmark study.",
        "repo": str(project),
    }
    source_registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "source-runtime"),
                "goals": [goal],
            }
        ),
        encoding="utf-8",
    )
    global_registry = tmp_path / "shared-runtime" / "registry.global.json"
    global_registry.parent.mkdir(parents=True)
    global_registry.write_text(
        json.dumps(
            {
                "registry_role": "global-local",
                "common_runtime_root": str(global_registry.parent),
                "goals": [{**goal, "source_registry": str(source_registry)}],
            }
        ),
        encoding="utf-8",
    )
    return project, global_registry


@pytest.mark.parametrize("scope", ["benchmark_id", "study_id", "case_id"])
def test_board_resolves_reused_run_ids_within_the_persisted_scope(scope: str) -> None:
    baseline = _baseline()
    treatment = _row(
        run_id="treatment",
        arm_id="loopx",
        arm_role="treatment",
        protocol_id="runner-v21",
        observed_at="2026-08-18T00:01:00+00:00",
        f2p=20,
        comparison_anchor_run_id=baseline["run_id"],
    )
    other_baseline, other_treatment = copy.deepcopy(baseline), copy.deepcopy(treatment)
    other_baseline[scope] = other_treatment[scope] = "z-other"
    other_baseline["metrics"]["feature_pass"]["value"] = 60
    other_treatment["metrics"]["feature_pass"]["value"] = 65
    rows = [baseline, treatment, other_baseline, other_treatment]
    for ordering in itertools.permutations(rows):
        board = build_benchmark_experiment_board(ordering)
        assert board["summary"]["matched_pair_countable_count"] == 2
        assert [
            c["metric_deltas"]["feature_pass"]["delta"] for c in board["comparisons"]
        ] == [20, 5]
    if scope != "case_id":
        filtered = build_benchmark_experiment_board(rows, **{scope: baseline[scope]})
        assert filtered["comparisons"] == board["comparisons"][:1]


def test_board_never_falls_back_to_an_anchor_in_another_case() -> None:
    baseline = _baseline(case_id="other-case")
    treatment = _row(
        run_id="treatment",
        arm_id="loopx",
        arm_role="treatment",
        protocol_id="runner-v21",
        observed_at="2026-08-18T00:01:00+00:00",
        f2p=20,
        comparison_anchor_run_id=baseline["run_id"],
    )
    comparison = build_benchmark_experiment_board([baseline, treatment])["comparisons"][
        0
    ]
    assert comparison["reason_codes"] == ["comparison_anchor_run_missing"]
    assert comparison["metric_deltas"] == {}


def test_board_rejects_duplicate_full_run_identities() -> None:
    baseline = _baseline()
    conflicting = copy.deepcopy(baseline)
    conflicting["metrics"]["feature_pass"]["value"] = 60
    with pytest.raises(ValueError, match="duplicate experiment-board run identity"):
        build_benchmark_experiment_board([baseline, conflicting])


def test_row_rejects_raw_or_path_like_fields() -> None:
    raw_field = _baseline(raw_trajectory="private content")
    with pytest.raises(ValueError, match="unsupported fields"):
        normalize_benchmark_experiment_board_row(raw_field)

    path_ref = _baseline()
    path_ref["insight"] = {
        "status": "complete",
        "artifact_ref": "/private/case-12-insight.json",
    }
    with pytest.raises(ValueError, match="public-safe token"):
        normalize_benchmark_experiment_board_row(path_ref)


def test_row_rejects_illegal_role_and_countability_states() -> None:
    baseline_with_anchor = _baseline(comparison_anchor_run_id="other-run")
    with pytest.raises(ValueError, match="baseline rows cannot name"):
        normalize_benchmark_experiment_board_row(baseline_with_anchor)

    standard_without_anchor = _row(
        run_id="control-12",
        arm_id="loop-control",
        arm_role="control",
        protocol_id="runner-v23",
        observed_at="2026-08-18T00:20:00+00:00",
        f2p=64,
    )
    with pytest.raises(ValueError, match="non-baseline rows must name"):
        normalize_benchmark_experiment_board_row(standard_without_anchor)

    explore_with_study_claim = _row(
        run_id="explore-12",
        arm_id="combined-critic",
        arm_role="explore",
        protocol_id="runner-v23",
        observed_at="2026-08-18T00:40:00+00:00",
        f2p=66,
        comparison_anchor_run_id="control-12",
    )
    with pytest.raises(ValueError, match="explore rows must use diagnostic_only"):
        normalize_benchmark_experiment_board_row(explore_with_study_claim)

    running_countable = _baseline(status="running")
    with pytest.raises(ValueError, match="score_countable requires completed"):
        normalize_benchmark_experiment_board_row(running_countable)

    unqualified_countable = _baseline(
        countability={
            "integrity_qualified": False,
            "official_result_present": True,
            "score_countable": True,
        }
    )
    with pytest.raises(ValueError, match="requires integrity_qualified"):
        normalize_benchmark_experiment_board_row(unqualified_countable)


@pytest.mark.parametrize("anchor_role", ["control", "treatment"])
@pytest.mark.parametrize("fidelity", ["failed", "pending"])
def test_explore_pair_requires_qualified_standard_anchor(
    anchor_role: str, fidelity: str
) -> None:
    baseline = _baseline()
    anchor = _qualified_treatment_run(baseline)
    anchor.update(arm_role=anchor_role, treatment_fidelity=fidelity)
    explore = {
        **anchor,
        "arm_role": "explore",
        "arm_id": "explore",
        "run_id": "probe",
        "claim_scope": "diagnostic_only",
        "comparison_anchor_run_id": anchor["run_id"],
        "treatment_fidelity": "qualified",
    }

    board = build_benchmark_experiment_board([baseline, anchor, explore])
    pair = next(c for c in board["comparisons"] if c["candidate_run_id"] == "probe")
    assert board["summary"]["score_countable_run_count"] == 3
    assert pair["matched_pair_countable"] is False
    assert pair["reason_codes"] == ["comparison_anchor_treatment_fidelity_not_qualified"]
    assert board["summary"]["comparison_claim_scope_counts"]["diagnostic_only"] == {
        "all": 1,
        "matched_pair_countable": 0,
    }


def test_board_keeps_standard_and_explore_lanes_and_compares_explicit_anchor() -> None:
    baseline = _baseline()
    treatment = _row(
        run_id="control-12",
        arm_id="loop-control",
        arm_role="control",
        protocol_id="runner-v23",
        observed_at="2026-08-18T00:20:00+00:00",
        f2p=64,
        comparison_anchor_run_id="baseline-12",
        orchestrator_runtime={
            "provider_id": "loopx",
            "version": "0.5.2",
            "revision": "0123456789abcdef",
        },
    )
    explore = _row(
        run_id="explore-12",
        arm_id="combined-critic",
        arm_role="explore",
        protocol_id="runner-v23",
        observed_at="2026-08-18T00:40:00+00:00",
        f2p=66,
        comparison_anchor_run_id="control-12",
        claim_scope="diagnostic_only",
    )

    board = build_benchmark_experiment_board([baseline, treatment, explore])

    assert board["summary"]["arm_role_counts"] == {
        "baseline": 1,
        "control": 1,
        "explore": 1,
        "treatment": 0,
    }
    assert board["summary"]["matched_pair_countable_count"] == 2
    assert board["summary"]["orchestrator_runtime_counts"] == {
        "loopx@0.5.2@0123456789abcdef": 1,
        "none": 2,
    }
    assert board["summary"]["comparison_arm_role_counts"] == {
        "control": {"all": 1, "matched_pair_countable": 1},
        "explore": {"all": 1, "matched_pair_countable": 1},
        "treatment": {"all": 0, "matched_pair_countable": 0},
    }
    assert board["summary"]["comparison_claim_scope_counts"] == {
        "diagnostic_only": {"all": 1, "matched_pair_countable": 1},
        "inventory_only": {"all": 0, "matched_pair_countable": 0},
        "matched_study": {"all": 1, "matched_pair_countable": 1},
    }
    rendered = render_benchmark_experiment_board_markdown(board)
    assert "- Countable matched-study comparisons: `1`" in rendered
    assert "- Countable diagnostic-only comparisons: `1`" in rendered
    comparisons = {item["candidate_arm_role"]: item for item in board["comparisons"]}
    assert comparisons["control"]["metric_deltas"]["feature_pass"]["delta"] == 64
    assert comparisons["control"]["metric_deltas"]["feature_pass"]["direction"] == (
        "improved"
    )
    assert comparisons["control"]["warning_codes"] == [
        "exact_protocol_revision_differs"
    ]
    assert board["runs"][1]["orchestrator_runtime"] == {
        "provider_id": "loopx",
        "revision": "0123456789abcdef",
        "version": "0.5.2",
    }
    assert "loopx@0.5.2:0123456789ab" in rendered
    assert comparisons["explore"]["claim_scope"] == "diagnostic_only"
    assert comparisons["explore"]["comparison_anchor_arm_role"] == "control"
    assert comparisons["explore"]["metric_deltas"]["feature_pass"]["delta"] == 2
    assert board["agent_guidance"]["required_sequence"][0] == (
        "read_board_before_launch_or_case_selection"
    )


def test_board_projects_explicit_four_arm_conditional_effects_and_interaction() -> None:
    board = build_benchmark_experiment_board(
        _four_arm_rows(),
        four_arm_contract=_four_arm_contract(),
    )

    assert board["summary"]["factorial_contrast_count"] == 1
    assert board["summary"]["factorial_contrast_countable_count"] == 1
    contrast = board["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is True
    assert contrast["reason_codes"] == []
    effects = {
        item["effect"]: item["metric_deltas"]["feature_pass"]["delta"]
        for item in contrast["conditional_effects"]
    }
    assert effects == {
        "loopx_without_domain_hint": 4,
        "domain_hint_without_loopx": 3,
        "loopx_with_domain_hint": 7,
    }
    interaction = contrast["interaction_contrast"]["metric_contrasts"]["feature_pass"]
    assert interaction["difference_in_differences"] == 3
    assert interaction["direction"] == "improved"
    assert interaction["difference_in_differences_rate"] == pytest.approx(3 / 66)

    standard = {item["candidate_arm_id"]: item for item in board["comparisons"]}
    assert standard["loopx_swe_hint"]["matched_pair_countable"] is False
    assert standard["loopx_swe_hint"]["reason_codes"] == [
        "standard_arm_anchor_is_not_baseline"
    ]
    assert "Countable factorial contrasts: `1`" in (
        render_benchmark_experiment_board_markdown(board)
    )


def test_factorial_projection_fails_closed_on_ambiguous_or_misaligned_cells() -> None:
    rows = _four_arm_rows()
    duplicate = dict(rows[1])
    duplicate["run_id"] = "loopx-plain-12-r2"
    duplicate["observed_at"] = "2026-08-18T00:11:00+00:00"
    rows.append(duplicate)
    board = _four_arm_board(rows)
    contrast = board["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is False
    assert contrast["reason_codes"] == ["cell_has_ambiguous_score_countable_runs"]
    cells = {item["arm_id"]: item for item in contrast["cells"]}
    assert cells["loopx_plain"]["reason_codes"] == ["ambiguous_score_countable_runs"]

    rows = _four_arm_rows()
    rows[3]["comparison_anchor_run_id"] = "goal-plain-12"
    rows[3]["runner_revision"] = "different-revision"
    board = _four_arm_board(rows)
    contrast = board["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is False
    assert contrast["reason_codes"] == [
        "cell_comparison_anchor_run_mismatch",
        "runner_revision_mismatch",
    ]
    cells = {item["arm_id"]: item for item in contrast["cells"]}
    assert cells["loopx_swe_hint"]["reason_codes"] == ["comparison_anchor_run_mismatch"]

    rows = _four_arm_rows()
    rows[3]["orchestrator_runtime"] = {
        "provider_id": "loopx",
        "version": "0.6.0",
        "revision": "different-revision",
    }
    rows[3]["metrics"]["feature_pass"]["total"] = 67
    board = _four_arm_board(rows)
    contrast = board["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is False
    assert contrast["reason_codes"] == [
        "loopx_orchestrator_runtime_mismatch",
        "primary_metric_definition_mismatch",
    ]

    rows = _four_arm_rows()
    shared_runtime = rows[1]["orchestrator_runtime"]
    rows[0]["orchestrator_runtime"] = shared_runtime
    rows[2]["orchestrator_runtime"] = shared_runtime
    board = _four_arm_board(rows)
    contrast = board["factorial_contrasts"][0]
    assert contrast["factorial_contrast_countable"] is False
    assert contrast["reason_codes"] == ["factor_runtime_cohorts_not_distinct"]

    contract = _four_arm_contract()
    contract["primary_comparisons"][0]["effect"] = "mislabelled_effect"
    with pytest.raises(
        ValueError, match="primary comparisons do not match factor design"
    ):
        build_benchmark_experiment_board(
            _four_arm_rows(),
            four_arm_contract=contract,
        )


def test_locked_jsonl_upsert_updates_one_stable_run_row(tmp_path: Path) -> None:
    ledger = tmp_path / "experiment-board.jsonl"
    running = _uncounted_running_baseline()
    first = upsert_benchmark_experiment_board_row(ledger, running)
    second = upsert_benchmark_experiment_board_row(
        ledger, _baseline(arm_id="corrected-native-goal")
    )
    rows = read_benchmark_experiment_board_rows(ledger)

    assert first["write"]["status"] == "inserted"
    assert second["write"]["status"] == "updated"
    assert second["write"]["path_recorded"] is False
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"
    assert rows[0]["arm_id"] == "corrected-native-goal"
    assert "domain_state_key" not in rows[0]


def test_row_rejects_incomplete_or_path_like_orchestrator_runtime() -> None:
    missing_revision = _baseline(orchestrator_runtime={"provider_id": "loopx"})
    with pytest.raises(ValueError, match="orchestrator_runtime.revision"):
        normalize_benchmark_experiment_board_row(missing_revision)

    path_revision = _baseline(
        orchestrator_runtime={
            "provider_id": "loopx",
            "revision": "/private/runtime",
        }
    )
    with pytest.raises(ValueError, match="compact public-safe token"):
        normalize_benchmark_experiment_board_row(path_revision)


def test_upsert_rejects_stale_transition_after_terminal_state(tmp_path: Path) -> None:
    ledger = tmp_path / "experiment-board.jsonl"
    upsert_benchmark_experiment_board_row(ledger, _baseline())

    stale_running = _uncounted_running_baseline()
    with pytest.raises(ValueError, match="cannot move from completed to running"):
        upsert_benchmark_experiment_board_row(ledger, stale_running)

    rows = read_benchmark_experiment_board_rows(ledger)
    assert len(rows) == 1
    assert rows[0]["status"] == "completed"


def test_upsert_promotes_runner_invalid_after_terminal_adjudication(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "experiment-board.jsonl"
    runner_invalid = _running_baseline(
        status="runner_invalid",
        observed_at="2026-08-18T00:10:00+00:00",
    )
    completed = _baseline(observed_at="2026-08-18T00:20:00+00:00")

    upsert_benchmark_experiment_board_row(ledger, runner_invalid)
    receipt = upsert_benchmark_experiment_board_row(ledger, completed)
    rows = read_benchmark_experiment_board_rows(ledger)

    assert receipt["write"]["status"] == "updated"
    assert rows == [normalize_benchmark_experiment_board_row(completed)]


def test_upsert_does_not_demote_completed_to_runner_invalid(tmp_path: Path) -> None:
    ledger = tmp_path / "experiment-board.jsonl"
    upsert_benchmark_experiment_board_row(ledger, _baseline())
    runner_invalid = _running_baseline(status="runner_invalid")

    with pytest.raises(
        ValueError, match="cannot move from completed to runner_invalid"
    ):
        upsert_benchmark_experiment_board_row(ledger, runner_invalid)


def test_reconcile_promotes_terminal_and_skips_late_nonterminal_source() -> None:
    canonical = _running_baseline(observed_at="2026-08-18T00:10:00+00:00")
    source_running = _running_baseline(
        observed_at="2026-08-18T00:20:00+00:00",
        arm_id="provider-running",
    )
    source_terminal = _baseline(
        observed_at="2026-08-18T00:30:00+00:00",
        arm_id="provider-terminal",
    )
    stale_late_running = _running_baseline(
        observed_at="2026-08-18T00:40:00+00:00",
        arm_id="stale-provider",
    )

    rows, receipt = preview_benchmark_experiment_board_reconcile(
        [canonical],
        [stale_late_running, source_terminal, source_running],
    )

    assert rows == [normalize_benchmark_experiment_board_row(source_terminal)]
    assert receipt == {
        "source_row_count": 3,
        "candidate_run_count": 1,
        "inserted": 0,
        "updated": 1,
        "unchanged": 0,
        "stale_skipped": 1,
    }

    repeated, repeated_receipt = preview_benchmark_experiment_board_reconcile(
        rows,
        [stale_late_running, source_terminal, source_running],
    )
    assert repeated == rows
    assert repeated_receipt["unchanged"] == 1
    assert repeated_receipt["stale_skipped"] == 2


def test_reconcile_rejects_conflicting_terminal_sources() -> None:
    completed = _baseline(observed_at="2026-08-18T00:30:00+00:00")
    runner_invalid = _running_baseline(
        status="runner_invalid",
        observed_at="2026-08-18T00:40:00+00:00",
    )

    with pytest.raises(ValueError, match="conflicting terminal states"):
        preview_benchmark_experiment_board_reconcile(
            [],
            [completed, runner_invalid],
        )


def test_reconcile_rejects_older_terminal_conflict_with_canonical_row() -> None:
    canonical = _baseline(observed_at="2026-08-18T00:40:00+00:00")
    older_runner_invalid = _running_baseline(
        status="runner_invalid",
        observed_at="2026-08-18T00:30:00+00:00",
    )

    with pytest.raises(ValueError, match="conflicting terminal states"):
        preview_benchmark_experiment_board_reconcile(
            [canonical],
            [older_runner_invalid],
        )


def test_cli_previews_then_writes_and_reads_board(tmp_path: Path) -> None:
    row_path = tmp_path / "row.json"
    row_path.write_text(json.dumps(_baseline()), encoding="utf-8")
    command = [
        "benchmark",
        "experiment-board-upsert",
        "--goal-id",
        "fixture-goal",
        "--project",
        str(tmp_path),
        "--row-json",
        str(row_path),
        "--format",
        "json",
    ]

    preview = run_source_cli(command, check=True)
    preview_payload = json.loads(preview.stdout)
    ledger = default_benchmark_experiment_board_path(
        project=tmp_path, goal_id="fixture-goal"
    )
    assert preview_payload["write"]["status"] == "preview_inserted"
    assert preview_payload["write"]["write_performed"] is False
    assert preview_payload["row"] == normalize_benchmark_experiment_board_row(_baseline())
    assert "runs" not in preview_payload
    assert not ledger.exists()

    executed = run_source_cli([*command, "--execute"], check=True)
    executed_payload = json.loads(executed.stdout)
    assert executed_payload["write"]["status"] == "inserted"
    assert executed_payload["row"] == preview_payload["row"]
    assert executed_payload["path_recorded"] is False
    assert str(tmp_path) not in executed.stdout
    assert ledger.exists()

    shown = run_source_cli(
        [
            "benchmark",
            "experiment-board-show",
            "--goal-id",
            "fixture-goal",
            "--project",
            str(tmp_path),
            "--format",
            "json",
        ],
        check=True,
    )
    shown_payload = json.loads(shown.stdout)
    assert shown_payload["summary"]["run_count"] == 1
    assert shown_payload["agent_guidance"]["next_action"] == (
        "close_running_rows_or_review_matched_comparisons"
    )


@pytest.mark.parametrize("execute", [False, True])
def test_cli_upsert_returns_exact_row_without_board_growth(tmp_path: Path, execute: bool) -> None:
    ledger = default_benchmark_experiment_board_path(project=tmp_path, goal_id="fixture-goal")
    ledger.parent.mkdir(parents=True, exist_ok=True)
    # Run ids may repeat across cases. Preserve an uncountable zero exactly.
    candidate = _baseline()
    candidate["countability"] = {
        "integrity_qualified": False, "official_result_present": True, "score_countable": False,
    }
    rows = [_baseline(case_id=f"case-{index}") for index in range(1000)]
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    original = ledger.read_bytes()
    row_path = tmp_path / "candidate.json"
    row_path.write_text(json.dumps(candidate), encoding="utf-8")
    command = ["benchmark", "experiment-board-upsert", "--goal-id", "fixture-goal",
               "--project", str(tmp_path), "--row-json", str(row_path), "--format", "json"]
    if execute:
        command.append("--execute")
    result = run_source_cli(command)
    payload = json.loads(result.stdout)
    assert payload["row"] == normalize_benchmark_experiment_board_row(candidate)
    assert payload["write"]["row_count"] == 1000
    assert payload["write"]["write_performed"] is execute
    assert "experiment-board-show" in payload["read_hint"]
    assert "runs" not in payload and "summary" not in payload
    assert len(result.stdout.encode()) < 6000  # One complete row, not 1000 rows.
    if execute:
        observed = read_benchmark_experiment_board_rows(ledger)
        assert len(observed) == 1000
        assert all(row["countability"]["score_countable"] is (row["case_id"] != "case-12")
                   for row in observed)
    else:
        assert ledger.read_bytes() == original
    full = json.loads(run_source_cli([*command, "--include-board"]).stdout)
    assert full["summary"]["run_count"] == 1000
    assert len(full["runs"]) == 1000
    assert full["write"]["write_performed"] is execute


def test_cli_compact_upsert_rejects_invalid_transition_without_writing(tmp_path: Path) -> None:
    ledger = default_benchmark_experiment_board_path(project=tmp_path, goal_id="fixture-goal")
    upsert_benchmark_experiment_board_row(ledger, _baseline())
    before = ledger.read_bytes()
    row_path = tmp_path / "row.json"
    row_path.write_text(json.dumps(_running_baseline()), encoding="utf-8")
    result = run_source_cli([
        "benchmark", "experiment-board-upsert", "--goal-id", "fixture-goal",
        "--project", str(tmp_path), "--row-json", str(row_path), "--execute", "--format", "json",
    ], check=False)
    assert result.returncode != 0
    assert "benchmark run status cannot move from completed to running" in result.stderr
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("execute", [False, True])
def test_cli_identifies_missing_guardrails_and_allows_correction(
    tmp_path: Path, execute: bool,
) -> None:
    ledger = default_benchmark_experiment_board_path(project=tmp_path, goal_id="fixture-goal")
    row_path = tmp_path / "row.json"
    row = _baseline()
    del row["metrics"]["reward"]
    row_path.write_text(json.dumps(row), encoding="utf-8")
    command = ["benchmark", "experiment-board-upsert", "--goal-id", "fixture-goal",
               "--project", str(tmp_path), "--row-json", str(row_path), "--format", "json"]
    if execute:
        command.append("--execute")

    rejected = run_source_cli(command, check=False)
    assert rejected.returncode == 2
    assert "official result is missing declared guardrail metrics" in rejected.stderr
    assert not ledger.exists()

    row_path.write_text(json.dumps(_baseline()), encoding="utf-8")
    corrected = json.loads(run_source_cli(command).stdout)
    assert corrected["row"]["metrics"]["reward"]["value"] == 0
    assert corrected["write"]["write_performed"] is execute
    assert ledger.exists() is execute


@pytest.mark.parametrize("failure", ["missing_file", "invalid_json", "unknown_field", "non_object"])
def test_cli_keeps_untrusted_input_errors_generic(tmp_path: Path, failure: str) -> None:
    private_text = "private-input-marker"
    row_path = tmp_path / (private_text + ".json")
    if failure == "invalid_json":
        row_path.write_text('{"' + private_text + '":', encoding="utf-8")
    elif failure == "unknown_field":
        row_path.write_text(json.dumps(_baseline(**{private_text: "secret"})), encoding="utf-8")
    elif failure == "non_object":
        row_path.write_text(json.dumps([private_text]), encoding="utf-8")
    ledger = default_benchmark_experiment_board_path(project=tmp_path, goal_id="fixture-goal")
    result = run_source_cli([
        "benchmark", "experiment-board-upsert", "--goal-id", "fixture-goal",
        "--project", str(tmp_path), "--row-json", str(row_path), "--execute", "--format", "json",
    ], check=False)
    assert result.returncode == 2
    assert "invalid benchmark experiment board input" in result.stderr
    assert private_text not in result.stderr
    assert str(tmp_path) not in result.stderr
    assert not ledger.exists()


def test_cli_show_projects_factorial_contrast_from_explicit_contract(
    tmp_path: Path,
) -> None:
    ledger = default_benchmark_experiment_board_path(
        project=tmp_path, goal_id="fixture-goal"
    )
    for row in _four_arm_rows():
        upsert_benchmark_experiment_board_row(ledger, row)
    contract_path = tmp_path / "four-arm-contract.json"
    contract_path.write_text(json.dumps(_four_arm_contract()), encoding="utf-8")

    shown = run_source_cli(
        [
            "benchmark",
            "experiment-board-show",
            "--goal-id",
            "fixture-goal",
            "--project",
            str(tmp_path),
            "--four-arm-contract-json",
            str(contract_path),
            "--format",
            "json",
        ],
        check=True,
    )

    payload = json.loads(shown.stdout)
    assert payload["summary"]["factorial_contrast_countable_count"] == 1
    assert (
        payload["factorial_contrasts"][0]["interaction_contrast"]["metric_contrasts"][
            "feature_pass"
        ]["difference_in_differences"]
        == 3
    )


def test_cli_reconciles_provider_ledgers_without_recording_paths(
    tmp_path: Path,
) -> None:
    source_running = tmp_path / "provider-a.jsonl"
    source_terminal = tmp_path / "provider-b.jsonl"
    upsert_benchmark_experiment_board_row(
        source_running,
        _running_baseline(observed_at="2026-08-18T00:10:00+00:00"),
    )
    upsert_benchmark_experiment_board_row(
        source_terminal,
        _baseline(observed_at="2026-08-18T00:20:00+00:00"),
    )
    command = [
        "benchmark",
        "experiment-board-reconcile",
        "--goal-id",
        "fixture-goal",
        "--project",
        str(tmp_path),
        "--source-ledger",
        str(source_running),
        "--source-ledger",
        str(source_terminal),
        "--format",
        "json",
    ]
    ledger = default_benchmark_experiment_board_path(
        project=tmp_path, goal_id="fixture-goal"
    )

    preview = run_source_cli(command, check=True)
    preview_payload = json.loads(preview.stdout)
    assert preview_payload["summary"]["run_count"] == 1
    assert preview_payload["write"]["status"] == "preview_reconciled"
    assert preview_payload["write"]["inserted"] == 1
    assert not ledger.exists()

    executed = run_source_cli([*command, "--execute"], check=True)
    executed_payload = json.loads(executed.stdout)
    assert executed_payload["write"]["status"] == "reconciled"
    assert executed_payload["write"]["write_performed"] is True
    assert executed_payload["runs"][0]["status"] == "completed"
    assert str(tmp_path) not in executed.stdout
    assert read_benchmark_experiment_board_rows(ledger)[0]["status"] == "completed"


def test_cli_omitted_project_routes_board_to_registered_goal_repo(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, global_registry = _connected_goal_registries(tmp_path)
    unrelated = tmp_path / "linked-worktree"
    unrelated.mkdir()
    row_path = tmp_path / "row.json"
    row_path.write_text(json.dumps(_baseline()), encoding="utf-8")
    monkeypatch.chdir(unrelated)

    assert (
        main(
            [
                "--registry",
                str(global_registry),
                "benchmark",
                "experiment-board-upsert",
                "--goal-id",
                "fixture-goal",
                "--row-json",
                str(row_path),
                "--execute",
                "--format",
                "json",
            ]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    ledger = default_benchmark_experiment_board_path(
        project=project,
        goal_id="fixture-goal",
    )

    assert payload["write"]["row_count"] == 1
    assert ledger.is_file()
    assert not (unrelated / ".loopx").exists()


def test_cli_explicit_project_cannot_override_registered_goal_repo(
    tmp_path: Path,
    capsys,
) -> None:
    project, global_registry = _connected_goal_registries(tmp_path)
    stale_project = tmp_path / "stale-linked-worktree"
    stale_project.mkdir()
    row_path = tmp_path / "row.json"
    row_path.write_text(json.dumps(_baseline()), encoding="utf-8")

    with pytest.raises(SystemExit):
        main(
            [
                "--registry",
                str(global_registry),
                "benchmark",
                "experiment-board-upsert",
                "--goal-id",
                "fixture-goal",
                "--project",
                str(stale_project),
                "--row-json",
                str(row_path),
                "--execute",
                "--format",
                "json",
            ]
        )

    assert "--project must match the canonical connected goal repository" in (
        capsys.readouterr().err
    )
    assert not default_benchmark_experiment_board_path(
        project=project,
        goal_id="fixture-goal",
    ).exists()
    assert not (stale_project / ".loopx").exists()


def test_capability_show_teaches_agents_to_use_the_board() -> None:
    packet = build_capability_detail_packet("benchmark-toolkit")
    capability = packet["capability"]
    usage = capability["agent_usage"]
    rendered = render_capability_detail_markdown(packet)

    assert usage["required_sequence"][0] == (
        "read_experiment_board_before_launch_or_case_selection"
    )
    assert "experiment-board-show" in usage["board_commands"]["read"]
    assert "experiment-board-upsert" in usage["board_commands"]["write"]
    assert "experiment-board-reconcile" in usage["board_commands"]["reconcile"]
    assert "## Agent Usage" in rendered
    assert "read_experiment_board_before_launch_or_case_selection" in rendered


def test_experiment_board_reexport_identity_parity() -> None:
    import loopx.capabilities.benchmark_toolkit as toolkit
    from loopx.capabilities.benchmark_toolkit import (
        experiment_board,
        experiment_identity,
        public_trajectory,
        runtime_observation,
    )

    identity_symbols = (
        "_INSIGHT_STATUSES",
        "_as_map",
        "_as_list",
        "_strip_domain_state_key",
        "_reject_unknown_fields",
        "_optional_token",
        "_artifact_ref",
        "_finite_number",
        "_non_negative_int",
        "_timestamp",
        "_metric_map",
        "_countability",
        "_insight",
        "_orchestrator_runtime",
        "_orchestrator_runtime_key",
    )
    for name in identity_symbols:
        assert getattr(experiment_board, name) is getattr(experiment_identity, name), name

    runtime_symbols = (
        "BenchmarkExperimentBoardValidationError",
        "_RUN_STATUSES",
        "_RUN_STATUS_TRANSITIONS",
        "_TERMINAL_RUN_STATUSES",
        "benchmark_run_status_is_terminal",
        "_validate_benchmark_run_status_transition",
        "_benchmark_experiment_board_observed_at",
        "_advance_reconciled_benchmark_experiment_board_row",
        "_select_reconciled_benchmark_experiment_board_row",
    )
    for name in runtime_symbols:
        assert getattr(experiment_board, name) is getattr(runtime_observation, name), name

    markdown_symbols = (
        "_format_metric",
        "_format_orchestrator_runtime",
        "_join_codes",
        "_render_table_section",
        "render_benchmark_experiment_board_markdown",
    )
    for name in markdown_symbols:
        assert getattr(experiment_board, name) is getattr(public_trajectory, name), name

    assert (
        toolkit.BenchmarkExperimentBoardValidationError
        is runtime_observation.BenchmarkExperimentBoardValidationError
    )
    assert (
        toolkit.render_benchmark_experiment_board_markdown
        is public_trajectory.render_benchmark_experiment_board_markdown
    )


def test_moved_experiment_identity_field_validators_characterization() -> None:
    from types import MappingProxyType

    from loopx.capabilities.benchmark_toolkit import experiment_identity as ei

    assert ei._as_map(MappingProxyType({"a": 1})) == {"a": 1}
    assert ei._as_map("not-a-map") == {}
    assert ei._as_list(["x", 1]) == ["x", 1]
    assert ei._as_list("not-a-list") == []

    original = {"run_id": "run-1", "domain_state_key": {"run_id": "run-1"}}
    stripped = ei._strip_domain_state_key(original)
    assert stripped == {"run_id": "run-1"}
    assert "domain_state_key" in original

    ei._reject_unknown_fields({"a": 1}, allowed={"a", "b"}, field="row")
    with pytest.raises(ValueError, match="row contains unsupported fields: extra"):
        ei._reject_unknown_fields({"a": 1, "extra": 2}, allowed={"a"}, field="row")

    assert ei._optional_token(None, field="version") is None
    assert ei._optional_token("", field="version") is None
    with pytest.raises(ValueError, match="compact public-safe token"):
        ei._optional_token("  ", field="version")
    assert ei._optional_token(" v1.0 ", field="version") == "v1.0"
    assert ei._artifact_ref("case-1.json", field="artifact_ref") == "case-1.json"
    with pytest.raises(ValueError, match="compact public-safe token"):
        ei._artifact_ref("dir/case-1.json", field="artifact_ref")

    assert ei._finite_number(3, field="val", non_negative=True) == 3
    with pytest.raises(TypeError, match="val must be numeric"):
        ei._finite_number(True, field="val")
    with pytest.raises(ValueError, match="val must be finite"):
        ei._finite_number(float("inf"), field="val")
    with pytest.raises(ValueError, match="val must be non-negative"):
        ei._finite_number(-1, field="val", non_negative=True)

    assert ei._non_negative_int(0, field="attempt") == 0
    with pytest.raises(ValueError, match="attempt must be a non-negative integer"):
        ei._non_negative_int(True, field="attempt")
    with pytest.raises(ValueError, match="attempt must be a non-negative integer"):
        ei._non_negative_int(-1, field="attempt")

    assert ei._timestamp("2026-08-18T00:00:00+00:00", field="observed_at") == (
        "2026-08-18T00:00:00+00:00"
    )
    with pytest.raises(ValueError, match="observed_at must be an ISO-8601 timestamp"):
        ei._timestamp("not-a-ts", field="observed_at")
    with pytest.raises(ValueError, match="observed_at must include a timezone"):
        ei._timestamp("2026-08-18T00:00:00", field="observed_at")

    metrics = ei._metric_map(
        {
            "zeta": {"value": 2, "total": 4, "unit": "cases", "higher_is_better": True},
            "alpha": {"value": 1},
        }
    )
    assert list(metrics) == ["alpha", "zeta"]
    with pytest.raises(ValueError, match="at most 16 entries"):
        ei._metric_map({f"m{i}": {"value": i} for i in range(17)})
    with pytest.raises(ValueError, match="metrics.alpha.value is required"):
        ei._metric_map({"alpha": {}})
    with pytest.raises(ValueError, match="higher_is_better must be boolean"):
        ei._metric_map({"alpha": {"value": 1, "higher_is_better": "yes"}})

    assert ei._countability(
        {
            "score_countable": True,
            "integrity_qualified": True,
            "official_result_present": True,
        }
    ) == {
        "integrity_qualified": True,
        "official_result_present": True,
        "score_countable": True,
    }
    with pytest.raises(TypeError, match="countability.score_countable must be boolean"):
        ei._countability(
            {
                "integrity_qualified": True,
                "official_result_present": True,
                "score_countable": "yes",
            }
        )

    assert ei._insight(None) == {"status": "pending"}
    assert ei._insight({"status": "complete", "artifact_ref": "note.json"}) == {
        "status": "complete",
        "artifact_ref": "note.json",
    }
    with pytest.raises(ValueError, match="insight.status is unsupported"):
        ei._insight({"status": "bogus"})

    assert ei._orchestrator_runtime({}) is None
    runtime = ei._orchestrator_runtime(
        {"provider_id": "loopx", "version": "0.5.2", "revision": "abc123"}
    )
    assert runtime == {"provider_id": "loopx", "revision": "abc123", "version": "0.5.2"}
    assert ei._orchestrator_runtime_key({}) == "none"
    assert ei._orchestrator_runtime_key({"orchestrator_runtime": runtime}) == (
        "loopx@0.5.2@abc123"
    )


def test_moved_runtime_observation_lifecycle_and_reconcile_characterization() -> None:
    from loopx.capabilities.benchmark_toolkit import runtime_observation as ro

    for status in ("completed", "runner_invalid", "cancelled"):
        assert ro.benchmark_run_status_is_terminal(status) is True
    for status in ("planned", "running", "unknown", None, 1):
        assert ro.benchmark_run_status_is_terminal(status) is False

    ro._validate_benchmark_run_status_transition(
        {"status": "runner_invalid"}, {"status": "completed"}
    )
    with pytest.raises(
        ro.BenchmarkExperimentBoardValidationError,
        match="cannot move from completed to running",
    ):
        ro._validate_benchmark_run_status_transition(
            {"status": "completed"}, {"status": "running"}
        )

    running = normalize_benchmark_experiment_board_row(
        _running_baseline(observed_at="2026-08-18T00:10:00+00:00")
    )
    completed = normalize_benchmark_experiment_board_row(
        _baseline(observed_at="2026-08-18T00:20:00+00:00")
    )
    assert ro._benchmark_experiment_board_observed_at(running).year == 2026

    assert ro._advance_reconciled_benchmark_experiment_board_row(running, running) == (
        running,
        False,
    )
    older_completed = normalize_benchmark_experiment_board_row(
        _baseline(observed_at="2026-08-18T00:05:00+00:00")
    )
    assert ro._advance_reconciled_benchmark_experiment_board_row(
        completed, older_completed
    ) == (completed, True)

    same_ts_other = normalize_benchmark_experiment_board_row(
        _running_baseline(observed_at="2026-08-18T00:10:00+00:00", arm_id="alt-arm")
    )
    with pytest.raises(ValueError, match="same observed_at timestamp"):
        ro._advance_reconciled_benchmark_experiment_board_row(running, same_ts_other)

    cancelled = normalize_benchmark_experiment_board_row(
        _running_baseline(status="cancelled", observed_at="2026-08-18T00:30:00+00:00")
    )
    with pytest.raises(ValueError, match="conflicting terminal states"):
        ro._advance_reconciled_benchmark_experiment_board_row(completed, cancelled)

    with pytest.raises(ValueError, match="requires source rows"):
        ro._select_reconciled_benchmark_experiment_board_row(None, [])
    with pytest.raises(ValueError, match="requires source rows"):
        ro.reconcile_normalized_benchmark_experiment_board_rows([running], [])

    new_case = normalize_benchmark_experiment_board_row(
        _baseline(case_id="case-99", run_id="run-99", observed_at="2026-08-18T00:25:00+00:00")
    )
    merged, counts = ro.reconcile_normalized_benchmark_experiment_board_rows(
        [running], [completed, new_case]
    )
    assert [row["case_id"] for row in merged] == ["case-12", "case-99"]
    assert merged[0]["status"] == "completed"
    assert counts == {
        "source_row_count": 2,
        "candidate_run_count": 2,
        "inserted": 1,
        "updated": 1,
        "unchanged": 0,
        "stale_skipped": 0,
    }


def test_moved_public_trajectory_markdown_rendering_characterization() -> None:
    from loopx.capabilities.benchmark_toolkit import public_trajectory as pt

    assert pt._format_metric(None) == "n/a"
    assert pt._format_metric({}) == "n/a"
    assert pt._format_metric({"value": 3}) == "3"
    assert pt._format_metric({"value": 3, "total": 10}) == "3/10"

    assert pt._format_orchestrator_runtime(None) == "n/a"
    assert pt._format_orchestrator_runtime(
        {"provider_id": "loopx", "revision": "0123456789abcdef"}
    ) == "loopx:0123456789ab"
    assert pt._format_orchestrator_runtime(
        {"provider_id": "loopx", "version": "1.2", "revision": "0123456789abcdef"}
    ) == "loopx@1.2:0123456789ab"

    assert pt._join_codes([]) == "none"
    assert pt._join_codes("not-a-list") == "none"
    assert pt._join_codes(["a", "b"]) == "a, b"

    empty_table = pt._render_table_section("Empty", ["ColA", "ColB"], ["---", "---"], [])
    assert empty_table[-1] == "| n/a | n/a |"

    empty_rendered = pt.render_benchmark_experiment_board_markdown(
        build_benchmark_experiment_board([])
    )
    assert "- Runs: `0`" in empty_rendered
    assert "- next: `upsert_first_run_row`" in empty_rendered

    four_arm_rendered = pt.render_benchmark_experiment_board_markdown(
        build_benchmark_experiment_board(
            _four_arm_rows(), four_arm_contract=_four_arm_contract()
        )
    )
    assert "pp |" in four_arm_rendered
    assert "## Runs" in four_arm_rendered
    assert "## Comparisons" in four_arm_rendered
    assert "## Factorial Contrasts" in four_arm_rendered
    assert "## Agent Lifecycle" in four_arm_rendered
