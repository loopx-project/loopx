from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from loopx.capabilities.benchmark_toolkit import (
    BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
    build_benchmark_four_arm_contract,
    build_benchmark_study_dashboard,
    build_benchmark_runtime_observation,
    build_benchmark_upload_envelope,
    compact_benchmark_four_arm_contract,
    normalize_benchmark_case_insight_projection,
    normalize_benchmark_study_manifest,
    normalize_benchmark_upload_envelope,
    read_benchmark_local_upload_records,
    read_benchmark_upload_receipt,
    simulate_benchmark_upload,
)
from tests.legacy_dashboard_paths import legacy_dashboard_dir
from tests.source_cli import run_source_cli

REPO_ROOT = Path(__file__).resolve().parents[2]


def _loopx_json(*args: str) -> dict[str, object]:
    result = run_source_cli(list(args), check=True)
    return json.loads(result.stdout)


def _requirement_metric(*, metric_name, role):
    return {
        "metric_name": metric_name,
        "role": role,
        "unit": "tests",
        "higher_is_better": True,
        "binary": False,
    }


def _manifest(*, four_arm: bool = False) -> dict[str, object]:
    factors = [{"factor_id": "orchestrator", "levels": ["goal", "loopx"]}]
    arms: list[dict[str, object]] = [
        {
            "arm_id": "goal_plain",
            "arm_role": "baseline",
            "factor_assignments": {"orchestrator": "goal"},
        },
        {
            "arm_id": "loopx_plain",
            "arm_role": "treatment",
            "factor_assignments": {"orchestrator": "loopx"},
        },
    ]
    if four_arm:
        factors.append({"factor_id": "domain_hint", "levels": ["none", "swe"]})
        arms = [
            {
                "arm_id": "goal_plain",
                "arm_role": "baseline",
                "factor_assignments": {
                    "orchestrator": "goal",
                    "domain_hint": "none",
                },
            },
            {
                "arm_id": "loopx_plain",
                "arm_role": "treatment",
                "factor_assignments": {
                    "orchestrator": "loopx",
                    "domain_hint": "none",
                },
            },
            {
                "arm_id": "goal_swe",
                "arm_role": "control",
                "factor_assignments": {
                    "orchestrator": "goal",
                    "domain_hint": "swe",
                },
            },
            {
                "arm_id": "loopx_swe",
                "arm_role": "treatment",
                "factor_assignments": {
                    "orchestrator": "loopx",
                    "domain_hint": "swe",
                },
            },
        ]
    return {
        "schema_version": BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
        "benchmark_id": "fixture-swe@1",
        "study_id": "factorial-v1" if four_arm else "paired-v1",
        "protocol_id": "solver-v1",
        "comparison_protocol_id": "comparison-v1",
        "case_set": {
            "case_set_id": "public-cases-v1",
            "case_ids": ["case-1", "case-2"],
        },
        "factors": factors,
        "arms": arms,
        "baseline_arm_id": "goal_plain",
        "metrics": [
            _requirement_metric(metric_name="requirements_passed", role="primary"),
            _requirement_metric(metric_name="regressions_passed", role="guardrail"),
            {
                "metric_name": "reward",
                "role": "guardrail",
                "higher_is_better": True,
                "binary": True,
            },
        ],
        "source_revisions": [
            {"component": "runner", "revision": "0123456789abcdef"},
            {"component": "task-set", "revision": "fedcba9876543210"},
        ],
        "labels": {"title": "Fictional software benchmark"},
        "extension_metadata": {"native_primary_name": "requirements_passed"},
        "privacy_classification": "public_safe",
    }


def _five_mode_manifest() -> dict[str, object]:
    manifest = _manifest()
    manifest["study_id"] = "five-mode-v1"
    levels = ["plain", "goal", "managed_a", "managed_b", "scheduled"]
    manifest["factors"] = [{"factor_id": "execution_mode", "levels": levels}]
    manifest["arms"] = [
        {
            "arm_id": level,
            "arm_role": (
                "baseline"
                if level == "plain"
                else "control"
                if level == "goal"
                else "treatment"
            ),
            "factor_assignments": {"execution_mode": level},
        }
        for level in levels
    ]
    manifest["baseline_arm_id"] = "plain"
    manifest["labels"] = {"title": "Fictional five-mode software benchmark"}
    return manifest


def _treatment_row(*, arm_id, feature, reward, anchor):
    return _row(
        arm_id=arm_id,
        arm_role="treatment",
        feature=feature,
        reward=reward,
        anchor=anchor,
    )


def _read_study_dashboard(manifest_path, store):
    return _loopx_json(
        "benchmark",
        "study-dashboard",
        "--manifest-json",
        str(manifest_path),
        "--store",
        str(store),
        "--format",
        "json",
    )


def test_ratio_comparisons_round_trip_and_rank_on_the_same_scale(tmp_path: Path):
    manifest = _manifest()
    manifest["factors"][0]["levels"].append("alternative")
    manifest["arms"].append(
        {
            "arm_id": "alternative",
            "arm_role": "treatment",
            "factor_assignments": {"orchestrator": "alternative"},
        }
    )
    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=50, reward=0)
    candidate = _treatment_row(arm_id="loopx_plain", feature=600, reward=1, anchor=baseline["run_id"])
    alternative = _treatment_row(arm_id="alternative", feature=9, reward=1, anchor=baseline["run_id"])
    store = tmp_path / "uploads.jsonl"
    for row, total in zip([baseline, candidate, alternative], [100, 1000, 10]):
        row["metrics"]["requirements_passed"]["total"] = total
        simulate_benchmark_upload(
            store,
            _envelope(
                row,
                record_kind="experiment_board_row",
                key=row["run_id"],
            ),
            execute=True,
        )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    packet = _read_study_dashboard(manifest_path, store)
    assert packet == build_benchmark_study_dashboard(
        manifest, read_benchmark_local_upload_records(store)
    )
    largest = packet["cases"][0]["largest_eligible_primary_contrast"]
    assert largest["candidate_arm_id"] == "alternative"
    assert largest["metric_deltas"]["requirements_passed"]["delta"] == -41
    assert largest["metric_deltas"]["requirements_passed"][
        "delta_rate"
    ] == pytest.approx(0.4)
    assert packet["contrasts"]["alternative"]["primary_metric_directions"] == {
        "improved": 1,
        "flat": 0,
        "regressed": 0,
    }


def test_dashboard_does_not_rank_mixed_comparison_scales():
    manifest = _manifest()
    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0)
    candidate = _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor=baseline["run_id"])
    scalar_baseline, scalar_candidate = (
        copy.deepcopy(baseline),
        copy.deepcopy(candidate),
    )
    scalar_baseline["run_id"] = "scalar-baseline"
    scalar_candidate["run_id"] = "scalar-candidate"
    scalar_candidate["comparison_anchor_run_id"] = scalar_baseline["run_id"]
    for row in [scalar_baseline, scalar_candidate]:
        del row["metrics"]["requirements_passed"]["total"]
    packet = build_benchmark_study_dashboard(
        manifest,
        [
            _envelope(row, record_kind="experiment_board_row", key=row["run_id"])
            for row in [baseline, candidate, scalar_baseline, scalar_candidate]
        ],
    )
    assert len(packet["cases"][0]["eligible_comparisons"]) == 2
    assert packet["cases"][0]["largest_eligible_primary_contrast"] is None


def test_unavailable_auxiliary_metric_is_not_counted_as_a_binary_transition():
    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0)
    candidate = _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor=baseline["run_id"])
    baseline["metrics"]["reward"]["total"] = 0
    packet = build_benchmark_study_dashboard(
        _manifest(),
        [
            _envelope(row, record_kind="experiment_board_row", key=row["run_id"])
            for row in [baseline, candidate]
        ],
    )
    contrast = packet["contrasts"]["loopx_plain"]
    assert contrast["matched_pair_denominator"] == 1
    assert contrast["primary_metric_directions"]["improved"] == 1
    assert contrast["binary_metric_transitions"]["reward"] == {
        "0_to_1": 0,
        "1_to_0": 0,
        "same": 0,
    }


def _feature_score(*, value, total):
    return {
        "value": value,
        "total": total,
        "unit": "tests",
        "higher_is_better": True,
    }


def _row(
    *,
    arm_id: str,
    arm_role: str,
    feature: int,
    reward: int,
    study_id: str = "paired-v1",
    anchor: str | None = None,
) -> dict[str, object]:
    run_id = f"{arm_id}-case-1"
    row: dict[str, object] = {
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "benchmark_id": "fixture-swe@1",
        "study_id": study_id,
        "case_id": "case-1",
        "run_id": run_id,
        "arm_id": arm_id,
        "arm_role": arm_role,
        "attempt": 1,
        "status": "completed",
        "observed_at": "2026-09-02T12:00:00+00:00",
        "model_id": "fixture-model-v1",
        "protocol_id": f"{arm_id}-protocol-v1",
        "comparison_protocol_id": "comparison-v1",
        "runner_revision": "0123456789abcdef",
        "claim_scope": "matched_study",
        "primary_metric": "requirements_passed",
        "guardrail_metrics": ["regressions_passed", "reward"],
        "metrics": {
            "requirements_passed": _feature_score(value=feature, total=10),
            "regressions_passed": _feature_score(value=20, total=20),
            "reward": {"value": reward, "higher_is_better": True},
        },
        "countability": {
            "integrity_qualified": True,
            "official_result_present": True,
            "score_countable": True,
        },
        "treatment_fidelity": "not_applicable"
        if arm_role == "baseline"
        else "qualified",
        "effort": {
            "duration_ms": 3600000,
            "agent_steps": 30,
            "goal_turns": 4,
            "token_count": 40000,
            "estimated_cost_usd": 0.5,
        },
        "insight": {"status": "complete", "classification": "contract_fit"},
    }
    if anchor is not None:
        row["comparison_anchor_run_id"] = anchor
    if arm_id.startswith("loopx"):
        row["orchestrator_runtime"] = {
            "provider_id": "loopx",
            "version": "0.6.0",
            "revision": "89abcdef01234567",
        }
    return row


def _insight(
    *,
    study_id: str = "paired-v1",
    run_id: str = "loopx_plain-case-1",
    outcome_status: str = "completed",
) -> dict[str, object]:
    return {
        "schema_version": BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
        "benchmark_id": "fixture-swe@1",
        "study_id": study_id,
        "case_id": "case-1",
        "run_id": run_id,
        "outcome_status": outcome_status,
        "failure_class": "none",
        "causal_summary": "The implementation preserved the declared API contract.",
        "expectedness": "expected",
        "implication": "Retain the independent contract check.",
        "next_probe": "Repeat on another public case family.",
        "confidence": "high",
        "evidence_refs": ["public-receipt:abc123"],
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
    }


def _envelope(
    payload: dict[str, object],
    *,
    record_kind: str,
    key: str,
    study_id: str = "paired-v1",
    supersedes: str | None = None,
    observed_at: str = "2026-09-02T12:00:00+00:00",
) -> dict[str, object]:
    return build_benchmark_upload_envelope(
        payload,
        record_kind=record_kind,
        producer_id="fixture-adapter",
        producer_version="1.0.0",
        benchmark_id="fixture-swe@1",
        study_id=study_id,
        idempotency_key=key,
        observed_at=observed_at,
        source_revision="0123456789abcdef",
        supersedes_record_id=supersedes,
    )


def _upload_default_insight_run(store: Path) -> dict[str, object]:
    run = _envelope(
        _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1"),
        record_kind="experiment_board_row",
        key="insight-run",
    )
    simulate_benchmark_upload(store, run, execute=True)
    return run


def _four_arm_contract() -> dict[str, object]:
    return compact_benchmark_four_arm_contract(
        build_benchmark_four_arm_contract(
            base_goal_text="Implement the public task.",
            domain_hint="Validate every public requirement independently.",
            hint_id="swe",
            domain_hint_independent_of_loopx=True,
        )
    )


def test_dashboard_preserves_provenance_for_case_local_run_ids() -> None:
    first = _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0)
    second = copy.deepcopy(first)
    second["case_id"] = "case-2"
    envelopes = [
        _envelope(first, record_kind="experiment_board_row", key="first"),
        _envelope(second, record_kind="experiment_board_row", key="second"),
    ]
    for ordering in (envelopes, envelopes[::-1]):
        packet = build_benchmark_study_dashboard(_manifest(), ordering)
        assert [r["upload_provenance"]["record_id"] for r in packet["runs"]] == [
            e["record_id"] for e in envelopes
        ]


@pytest.mark.parametrize("insights_last", [False, True])
def test_case_local_run_ids_round_trip_with_insights_and_supersession(
    tmp_path: Path,
    insights_last: bool,
) -> None:
    store = tmp_path / "uploads.jsonl"
    envelope_path = tmp_path / "envelope.json"

    def upload(envelope: dict[str, object]) -> dict[str, object]:
        if not insights_last:
            return simulate_benchmark_upload(store, envelope, execute=True)
        envelope_path.write_text(json.dumps(envelope), encoding="utf-8")
        return _loopx_json(
            "benchmark",
            "upload-local",
            "--envelope-json",
            str(envelope_path),
            "--store",
            str(store),
            "--execute",
            "--format",
            "json",
        )

    pending_insights = []
    treatments = []
    for case_id, score in (("case-1", 7), ("case-2", 8)):
        baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0)
        treatment = _treatment_row(arm_id="loopx_plain", feature=score, reward=0, anchor=baseline["run_id"])
        for row in (baseline, treatment):
            row["case_id"] = case_id
            envelope = _envelope(
                row,
                record_kind="experiment_board_row",
                key=f"{case_id}-{row['arm_id']}",
            )
            upload(envelope)
        treatments.append(envelope)
        insight = _insight()
        insight["case_id"] = case_id
        insight["failure_class"] = case_id
        envelope = _envelope(
            insight, record_kind="case_insight_projection", key=f"{case_id}-insight"
        )
        if insights_last:
            pending_insights.append(envelope)
        else:
            upload(envelope)
    for envelope in pending_insights:
        upload(envelope)

    packet = build_benchmark_study_dashboard(
        _manifest(), read_benchmark_local_upload_records(store)
    )
    assert packet["campaign"]["matched_pair_countable_count"] == 2
    assert packet["status"] == "complete"
    assert [
        case["largest_eligible_primary_contrast"]["metric_deltas"][
            "requirements_passed"
        ]["delta"]
        for case in packet["cases"]
    ] == [2, 3]
    for run in packet["runs"]:
        if run["arm_role"] == "treatment":
            assert run["redacted_insight"]["case_id"] == run["case_id"]
    arm = next(a for a in packet["arms"] if a["arm_id"] == "loopx_plain")
    assert arm["failure_class_counts"] == {"case-1": 1, "case-2": 1}

    corrected = copy.deepcopy(treatments[0]["payload"])
    corrected["metrics"]["requirements_passed"]["value"] = 9
    replacement = _envelope(
        corrected,
        record_kind="experiment_board_row",
        key="corrected-case-1",
        supersedes=treatments[0]["record_id"],
    )
    upload(replacement)
    replay = upload(replacement)
    assert replay["disposition"] == "replayed"
    packet = build_benchmark_study_dashboard(
        _manifest(), read_benchmark_local_upload_records(store)
    )
    selected = [r for r in packet["runs"] if r["arm_role"] == "treatment"]
    assert [r["metrics"]["requirements_passed"]["value"] for r in selected] == [9, 8]
    assert [r["upload_provenance"]["record_id"] for r in selected] == [
        replacement["record_id"],
        treatments[1]["record_id"],
    ]
    assert [r["redacted_insight"]["case_id"] for r in selected] == ["case-1", "case-2"]
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(_manifest()), encoding="utf-8")
    assert (
        _read_study_dashboard(manifest_path, store)
        == packet
    )


def test_two_arm_and_factorized_four_arm_manifests_validate() -> None:
    assert len(normalize_benchmark_study_manifest(_manifest())["arms"]) == 2
    assert (
        len(normalize_benchmark_study_manifest(_manifest(four_arm=True))["arms"]) == 4
    )
    assert len(normalize_benchmark_study_manifest(_five_mode_manifest())["arms"]) == 5


@pytest.mark.parametrize("mutation", ["assignment", "baseline", "metrics"])
def test_invalid_manifest_design_fails_closed(mutation: str) -> None:
    manifest = _manifest()
    if mutation == "assignment":
        manifest["arms"][1]["factor_assignments"] = {"orchestrator": "unknown"}
    elif mutation == "baseline":
        manifest["baseline_arm_id"] = "loopx_plain"
    else:
        manifest["metrics"][1]["metric_name"] = "requirements_passed"
    with pytest.raises(ValueError):
        normalize_benchmark_study_manifest(manifest)


def test_board_row_round_trips_through_upload_envelope() -> None:
    row = _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1")
    envelope = _envelope(row, record_kind="experiment_board_row", key="run-1")
    assert normalize_benchmark_upload_envelope(envelope)["payload"] == row


def test_envelope_rejects_identity_mismatch_unknown_kind_and_bad_digest() -> None:
    with pytest.raises(ValueError, match="benchmark_id"):
        build_benchmark_upload_envelope(
            _manifest(),
            record_kind="study_manifest",
            producer_id="fixture-adapter",
            producer_version="1.0.0",
            benchmark_id="another-benchmark",
            study_id="paired-v1",
            idempotency_key="manifest-v1",
            observed_at="2026-09-02T12:00:00+00:00",
            source_revision="0123456789abcdef",
        )
    with pytest.raises(ValueError, match="unsupported"):
        _envelope(_manifest(), record_kind="raw_trajectory", key="bad-kind")
    envelope = _envelope(_manifest(), record_kind="study_manifest", key="manifest-v1")
    envelope["payload_digest"] = "0" * 64
    with pytest.raises(ValueError, match="digest"):
        normalize_benchmark_upload_envelope(envelope)


def test_local_upload_preview_execute_replay_and_readback(tmp_path: Path) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    envelope = _envelope(_manifest(), record_kind="study_manifest", key="manifest-v1")
    preview = simulate_benchmark_upload(store, envelope)
    assert preview["disposition"] == "preview_accepted"
    assert preview["write_performed"] is False
    assert not store.exists()

    accepted = simulate_benchmark_upload(store, envelope, execute=True)
    assert accepted["disposition"] == "accepted"
    assert accepted["write_performed"] is True
    assert accepted["external_write_performed"] is False
    assert accepted["network_access_performed"] is False

    retry = copy.deepcopy(envelope)
    retry["observed_at"] = "2026-09-02T13:00:00+00:00"
    replay = simulate_benchmark_upload(store, retry, execute=True)
    assert replay["disposition"] == "replayed"
    assert replay["provider_revision"] == 1
    readback = read_benchmark_upload_receipt(store, record_id=envelope["record_id"])
    assert readback["payload_digest"] == envelope["payload_digest"]
    assert readback["provider_revision"] == 1
    assert read_benchmark_local_upload_records(store)[0]["envelope"] == envelope


def test_idempotency_key_reuse_with_different_payload_fails(tmp_path: Path) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    first = _envelope(_manifest(), record_kind="study_manifest", key="manifest-v1")
    simulate_benchmark_upload(store, first, execute=True)
    changed = _manifest()
    changed["labels"] = {"title": "Changed public title"}
    second = _envelope(changed, record_kind="study_manifest", key="manifest-v1")
    with pytest.raises(ValueError, match="different content"):
        simulate_benchmark_upload(store, second, execute=True)


def test_changed_board_row_requires_legal_explicit_supersession(tmp_path: Path) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    running = _row(arm_id="goal_plain", arm_role="baseline", feature=8, reward=0)
    running.update(
        status="running",
        metrics={},
        countability={
            "integrity_qualified": False,
            "official_result_present": False,
            "score_countable": False,
        },
        insight={"status": "pending"},
    )
    first = _envelope(running, record_kind="experiment_board_row", key="run-start")
    simulate_benchmark_upload(store, first, execute=True)
    terminal = _row(arm_id="goal_plain", arm_role="baseline", feature=8, reward=0)
    silent = _envelope(terminal, record_kind="experiment_board_row", key="run-terminal")
    with pytest.raises(ValueError, match="supersession"):
        simulate_benchmark_upload(store, silent, execute=True)
    corrected = _envelope(
        terminal,
        record_kind="experiment_board_row",
        key="run-terminal",
        supersedes=first["record_id"],
    )
    simulate_benchmark_upload(store, corrected, execute=True)
    rewrite = copy.deepcopy(terminal)
    rewrite["status"] = "cancelled"
    rewrite["metrics"] = {}
    rewrite["countability"] = {
        "integrity_qualified": False,
        "official_result_present": False,
        "score_countable": False,
    }
    rewrite["insight"] = {"status": "not_required"}
    illegal = _envelope(
        rewrite,
        record_kind="experiment_board_row",
        key="run-rewrite",
        supersedes=corrected["record_id"],
    )
    with pytest.raises(ValueError, match="cannot move"):
        simulate_benchmark_upload(store, illegal, execute=True)


def test_case_insight_supersession_preserves_run_identity(tmp_path: Path) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    _upload_default_insight_run(store)
    first = _envelope(
        _insight(), record_kind="case_insight_projection", key="insight-1"
    )
    simulate_benchmark_upload(store, first, execute=True)
    changed = _insight()
    changed["run_id"] = "another-run"
    replacement = _envelope(
        changed,
        record_kind="case_insight_projection",
        key="insight-2",
        supersedes=first["record_id"],
    )

    with pytest.raises(ValueError, match="preserve case and run identity"):
        simulate_benchmark_upload(store, replacement, execute=True)


def test_supersession_preserves_producer_and_immutable_study_identity(
    tmp_path: Path,
) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    first = _envelope(_manifest(), record_kind="study_manifest", key="manifest-v1")
    simulate_benchmark_upload(store, first, execute=True)

    changed = _manifest()
    changed["labels"] = {"title": "Changed public title"}
    replacement = _envelope(
        changed,
        record_kind="study_manifest",
        key="manifest-v2",
        supersedes=first["record_id"],
    )
    with pytest.raises(ValueError, match="immutable"):
        simulate_benchmark_upload(store, replacement, execute=True)
    duplicate_identity = _envelope(
        _manifest(), record_kind="study_manifest", key="manifest-v3"
    )
    with pytest.raises(ValueError, match="immutable"):
        simulate_benchmark_upload(store, duplicate_identity, execute=True)

    insight = _envelope(
        _insight(), record_kind="case_insight_projection", key="insight-v1"
    )
    _upload_default_insight_run(store)
    simulate_benchmark_upload(store, insight, execute=True)
    other_producer = build_benchmark_upload_envelope(
        _insight(),
        record_kind="case_insight_projection",
        producer_id="another-adapter",
        producer_version="1.0.0",
        benchmark_id="fixture-swe@1",
        study_id="paired-v1",
        idempotency_key="insight-v2",
        observed_at="2026-09-02T12:00:00+00:00",
        source_revision="0123456789abcdef",
        supersedes_record_id=insight["record_id"],
    )
    with pytest.raises(ValueError, match="identity"):
        simulate_benchmark_upload(store, other_producer, execute=True)


def test_redacted_insight_rejects_raw_fields_and_path_references() -> None:
    insight = _insight()
    insight["raw_trajectory"] = "private solver text"
    with pytest.raises(ValueError, match="unsupported fields"):
        normalize_benchmark_case_insight_projection(insight)
    insight = _insight()
    insight["evidence_refs"] = ["/tmp/private/trajectory.json"]
    with pytest.raises(ValueError, match="public-safe token"):
        normalize_benchmark_case_insight_projection(insight)
    insight = _insight(outcome_status="running")
    with pytest.raises(ValueError, match="must be terminal"):
        normalize_benchmark_case_insight_projection(insight)


def test_case_insight_upload_requires_exact_terminal_run(tmp_path: Path) -> None:
    store = tmp_path / "simulated-upload.jsonl"
    insight = _envelope(
        _insight(), record_kind="case_insight_projection", key="insight-v1"
    )
    with pytest.raises(ValueError, match="exact-run board record"):
        simulate_benchmark_upload(store, insight)

    running = _treatment_row(arm_id="loopx_plain", feature=0, reward=0, anchor="goal_plain-case-1")
    running.update(
        {
            "status": "running",
            "metrics": {},
            "countability": {
                "integrity_qualified": False,
                "official_result_present": False,
                "score_countable": False,
            },
            "treatment_fidelity": "pending",
            "effort": {},
            "insight": {"status": "pending"},
        }
    )
    running_envelope = _envelope(
        running, record_kind="experiment_board_row", key="run-start"
    )
    simulate_benchmark_upload(store, running_envelope, execute=True)
    with pytest.raises(ValueError, match="requires a terminal run"):
        simulate_benchmark_upload(store, insight)

    terminal_envelope = _envelope(
        _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1"),
        record_kind="experiment_board_row",
        key="run-terminal",
        supersedes=running_envelope["record_id"],
    )
    simulate_benchmark_upload(store, terminal_envelope, execute=True)
    accepted = simulate_benchmark_upload(store, insight, execute=True)
    assert accepted["disposition"] == "accepted"

    invalidated_run = copy.deepcopy(terminal_envelope["payload"])
    invalidated_run["insight"] = {"status": "not_required"}
    invalidation = _envelope(
        invalidated_run,
        record_kind="experiment_board_row",
        key="run-without-insight",
        supersedes=terminal_envelope["record_id"],
    )
    with pytest.raises(ValueError, match="complete post-run analysis"):
        simulate_benchmark_upload(store, invalidation)

    mismatch = _envelope(
        _insight(outcome_status="cancelled"),
        record_kind="case_insight_projection",
        key="insight-mismatch",
    )
    with pytest.raises(ValueError, match="outcome does not match"):
        simulate_benchmark_upload(store, mismatch)


@pytest.mark.parametrize("status", ["runner_invalid", "cancelled"])
def test_case_insight_upload_accepts_non_score_terminal_outcomes(
    tmp_path: Path, status: str
) -> None:
    store = tmp_path / f"{status}.jsonl"
    run = _row(
        arm_id="goal_plain", arm_role="baseline", feature=0, reward=0
    )
    run.update(
        {
            "status": status,
            "metrics": {},
            "countability": {
                "integrity_qualified": False,
                "official_result_present": False,
                "score_countable": False,
            },
        }
    )
    run_envelope = _envelope(
        run, record_kind="experiment_board_row", key=f"{status}-run"
    )
    insight_envelope = _envelope(
        _insight(run_id="goal_plain-case-1", outcome_status=status),
        record_kind="case_insight_projection",
        key=f"{status}-insight",
    )
    simulate_benchmark_upload(store, run_envelope, execute=True)
    assert simulate_benchmark_upload(store, insight_envelope, execute=True)[
        "disposition"
    ] == "accepted"


def test_dashboard_exposes_denominators_native_metrics_and_existing_comparisons() -> (
    None
):
    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=6, reward=0)
    treatment = _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1")
    records = [
        _envelope(baseline, record_kind="experiment_board_row", key="baseline"),
        _envelope(treatment, record_kind="experiment_board_row", key="treatment"),
        _envelope(_insight(), record_kind="case_insight_projection", key="insight"),
    ]
    dashboard = build_benchmark_study_dashboard(_manifest(), records)
    assert dashboard["status"] == "provisional"
    assert dashboard["campaign"]["intended_cell_denominator"] == 4
    assert dashboard["campaign"]["selected_score_countable_cell_count"] == 2
    assert dashboard["campaign"]["matched_pair_countable_count"] == 1
    assert dashboard["contrasts"]["loopx_plain"] == {
        "matched_pair_denominator": 1,
        "primary_metric_directions": {"improved": 1, "flat": 0, "regressed": 0},
        "binary_metric_transitions": {"reward": {"0_to_1": 1, "1_to_0": 0, "same": 0}},
    }
    loopx_arm = next(arm for arm in dashboard["arms"] if arm["arm_id"] == "loopx_plain")
    assert loopx_arm["metrics"]["requirements_passed"]["suite_micro_rate"] == 0.9
    assert loopx_arm["binary_outcomes"]["reward"]["success_rate"] == 1
    assert loopx_arm["effort"]["duration_ms"]["median"] == 3600000
    assert dashboard["cases"][0]["largest_eligible_primary_contrast"] is not None
    assert dashboard["runs"][1]["redacted_insight"]["confidence"] == "high"
    assert dashboard["runs"][1]["upload_provenance"]["producer_id"] == "fixture-adapter"
    assert dashboard["authority"]["manifest_changes_scores"] is False


@pytest.mark.parametrize("unrepresentable_sum", [False, True], ids=["finite", "overflow"])
def test_dashboard_sums_reported_effort_across_closed_attempts(
    tmp_path: Path, unrepresentable_sum: bool
) -> None:
    manifest_path = tmp_path / "study.json"
    manifest_path.write_text(json.dumps(_manifest()), encoding="utf-8")
    store = tmp_path / "uploads.jsonl"
    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=9, reward=1)
    baseline["effort"] = {
        "duration_ms": 60000, "token_count": 100, "estimated_cost_usd": 0.004,
    }
    retry = _treatment_row(
        arm_id="loopx_plain", feature=9, reward=1, anchor=baseline["run_id"]
    )
    retry["attempt"] = 2
    retry["effort"] = {"duration_ms": 60000, "token_count": 60, "estimated_cost_usd": 0.002}

    failed = {
        **retry,
        "run_id": "failed-first-attempt",
        "attempt": 1,
        "status": "runner_invalid",
        "metrics": {},
        "countability": {
            "integrity_qualified": False,
            "official_result_present": False,
            "score_countable": False,
        },
        "effort": {"duration_ms": 30000, "token_count": 90, "estimated_cost_usd": 0.003},
    }
    cancelled = {
        **failed,
        "case_id": "case-2",
        "run_id": "cancelled-attempt",
        "status": "cancelled",
        "effort": {"duration_ms": 0, "estimated_cost_usd": 0},
    }
    running = {
        **cancelled,
        "run_id": "in-flight-attempt",
        "attempt": 2,
        "status": "running",
        "effort": {"token_count": 999},
    }
    if unrepresentable_sum:
        # Each attempt fits in a browser Number, while the two amounts do not sum to one.
        for row in (failed, cancelled):
            row["effort"].update(token_count=10**308, estimated_cost_usd=1e308)
    for row in (baseline, failed, retry, cancelled, running):
        simulate_benchmark_upload(
            store,
            _envelope(row, record_kind="experiment_board_row", key=row["run_id"]),
            execute=True,
        )

    dashboard = _read_study_dashboard(manifest_path, store)
    assert dashboard["campaign"]["matched_pair_countable_count"] == 1
    baseline_arm, treatment_arm = dashboard["arms"]
    for arm in (baseline_arm, treatment_arm):
        assert arm["binary_outcomes"]["reward"] == {
            "success_count": 1, "case_denominator": 1, "success_rate": 1,
        }
    assert baseline_arm["effort"]["token_count"]["median"] == 100
    assert treatment_arm["effort"]["token_count"]["median"] == 60
    assert baseline_arm["terminal_effort"]["token_count"] == {
        "measured_run_count": 1, "observed_sum": 100,
    }
    assert (treatment_arm["terminal_run_count"], treatment_arm["run_count"]) == (3, 4)
    assert treatment_arm["terminal_effort"] == {
        "duration_ms": {"measured_run_count": 3, "observed_sum": 90000},
        "token_count": {
            "measured_run_count": 3 if unrepresentable_sum else 2,
            "observed_sum": None if unrepresentable_sum else 150,
        },
        "estimated_cost_usd": {
            "measured_run_count": 3,
            "observed_sum": None if unrepresentable_sum else 0.005,
        },
    }


def test_dashboard_rejects_a_store_manifest_from_another_design() -> None:
    records = [_envelope(_manifest(), record_kind="study_manifest", key="manifest-v1")]
    changed = _manifest()
    changed["labels"] = {"title": "A different declared study"}

    with pytest.raises(ValueError, match="manifest does not match"):
        build_benchmark_study_dashboard(changed, records)


def test_four_arm_dashboard_reuses_factorial_authority() -> None:
    rows = [
        _row(
            arm_id="goal_plain",
            arm_role="baseline",
            feature=5,
            reward=0,
            study_id="factorial-v1",
        ),
        _row(
            arm_id="loopx_plain",
            arm_role="treatment",
            feature=7,
            reward=0,
            study_id="factorial-v1",
            anchor="goal_plain-case-1",
        ),
        _row(
            arm_id="goal_swe",
            arm_role="control",
            feature=6,
            reward=0,
            study_id="factorial-v1",
            anchor="goal_plain-case-1",
        ),
        _row(
            arm_id="loopx_swe",
            arm_role="treatment",
            feature=10,
            reward=1,
            study_id="factorial-v1",
            anchor="goal_swe-case-1",
        ),
    ]
    records = [
        _envelope(
            row,
            record_kind="experiment_board_row",
            key=f"row-{index}",
            study_id="factorial-v1",
        )
        for index, row in enumerate(rows)
    ]
    records.append(
        _envelope(
            _insight(study_id="factorial-v1"),
            record_kind="case_insight_projection",
            key="factorial-insight",
            study_id="factorial-v1",
        )
    )
    dashboard = build_benchmark_study_dashboard(
        _manifest(four_arm=True),
        records,
        four_arm_contract=_four_arm_contract(),
    )
    assert dashboard["campaign"]["factorial_contrast_count"] == 1
    assert dashboard["campaign"]["factorial_contrast_countable_count"] == 1
    assert (
        dashboard["factorial_contrasts"][0]["interaction_contrast"]["metric_contrasts"][
            "requirements_passed"
        ]["difference_in_differences"]
        == 2
    )
    assert next(
        run
        for run in dashboard["runs"]
        if run["run_id"] == "loopx_plain-case-1"
    )["redacted_insight"]["confidence"] == "high"


def test_cli_local_simulation_flow(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    payload_path = tmp_path / "payload.json"
    envelope_path = tmp_path / "envelope.json"
    store = tmp_path / "store.jsonl"
    manifest_path.write_text(json.dumps(_five_mode_manifest()), encoding="utf-8")
    baseline = _row(
        arm_id="plain",
        arm_role="baseline",
        feature=6,
        reward=0,
        study_id="five-mode-v1",
    )
    payload_path.write_text(json.dumps(baseline), encoding="utf-8")

    validate = _loopx_json(
        "benchmark",
        "study-validate",
        "--manifest-json",
        str(manifest_path),
        "--format",
        "json",
    )
    assert validate["schema_version"] == BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION
    envelope = _loopx_json(
        "benchmark",
        "upload-envelope",
        "--payload-json",
        str(payload_path),
        "--record-kind",
        "experiment_board_row",
        "--producer-id",
        "fixture-adapter",
        "--producer-version",
        "1.0.0",
        "--benchmark-id",
        "fixture-swe@1",
        "--study-id",
        "five-mode-v1",
        "--idempotency-key",
        "baseline-case-1",
        "--observed-at",
        "2026-09-02T12:00:00+00:00",
        "--source-revision",
        "0123456789abcdef",
        "--format",
        "json",
    )
    envelope_path.write_text(json.dumps(envelope), encoding="utf-8")
    upload_args = [
        "benchmark",
        "upload-local",
        "--envelope-json",
        str(envelope_path),
        "--store",
        str(store),
        "--format",
        "json",
    ]
    assert _loopx_json(*upload_args)["write_performed"] is False
    _loopx_json(*upload_args, "--execute")
    readback = _loopx_json(
        "benchmark",
        "upload-readback",
        "--store",
        str(store),
        "--record-id",
        str(envelope["record_id"]),
        "--format",
        "json",
    )
    assert readback["disposition"] == "readback_verified"

    payload_path.write_text(
        json.dumps(_insight(study_id="five-mode-v1", run_id="plain-case-1")),
        encoding="utf-8",
    )
    insight_envelope = _loopx_json(
        "benchmark",
        "upload-envelope",
        "--payload-json",
        str(payload_path),
        "--record-kind",
        "case_insight_projection",
        "--producer-id",
        "fixture-adapter",
        "--producer-version",
        "1.0.0",
        "--benchmark-id",
        "fixture-swe@1",
        "--study-id",
        "five-mode-v1",
        "--idempotency-key",
        "insight-case-1",
        "--observed-at",
        "2026-09-02T12:01:00+00:00",
        "--source-revision",
        "0123456789abcdef",
        "--format",
        "json",
    )
    envelope_path.write_text(json.dumps(insight_envelope), encoding="utf-8")
    assert _loopx_json(*upload_args)["disposition"] == "preview_accepted"
    _loopx_json(*upload_args, "--execute")
    insight_readback = _loopx_json(
        "benchmark",
        "upload-readback",
        "--store",
        str(store),
        "--record-id",
        str(insight_envelope["record_id"]),
        "--format",
        "json",
    )
    assert insight_readback["payload_digest"] == insight_envelope["payload_digest"]
    packet = _read_study_dashboard(manifest_path, store)
    assert packet["campaign"]["intended_arm_count"] == 5
    assert packet["campaign"]["selected_score_countable_cell_count"] == 1
    assert packet["runs"][0]["redacted_insight"]["confidence"] == "high"
    assert packet["network_access_performed"] is False


def test_behavior_findings_do_not_change_study_score_projection():
    manifest = _manifest()
    run = _envelope(
        _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0),
        record_kind="experiment_board_row", key="baseline",
    )
    observation = json.loads(
        (REPO_ROOT / "examples/benchmark-behavior-finding.json").read_text()
    )
    observation.update(benchmark_id=manifest["benchmark_id"], study_id=manifest["study_id"])
    finding = _envelope(observation, record_kind="behavior_finding", key="finding")
    before = build_benchmark_study_dashboard(manifest, [run])
    after = build_benchmark_study_dashboard(manifest, [run, finding])
    assert before == after


def test_dashboard_projects_runtime_observations_into_the_campaign_block() -> None:
    """RFC §7: the runtime-observation record kind must reach the campaign block.

    The projection reads these counts straight off observations, so a payload
    naming a classification outside ``BenchmarkRuntimeClassification``, or a
    factorial count that disagrees with the list beside it, cannot come from this
    reducer. Both invariants are pinned here rather than asserted in prose.
    """

    from loopx.capabilities.benchmark_toolkit.runtime_observation import (
        BenchmarkRuntimeClassification,
    )

    baseline = _row(arm_id="goal_plain", arm_role="baseline", feature=6, reward=0)
    treatment = _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1")
    observations = [
        build_benchmark_runtime_observation(
            admission_active=True,
            job_receipt_state="resolved",
            runner_owner_state="alive",
        ),
        build_benchmark_runtime_observation(
            admission_active=True,
            job_receipt_state="resolved",
            runner_owner_state="absent_after_grace",
            terminal_result_present=True,
        ),
        build_benchmark_runtime_observation(
            admission_active=False,
            job_receipt_state="ambiguous",
            runner_owner_state="unknown",
        ),
    ]
    dashboard = build_benchmark_study_dashboard(
        _manifest(),
        [
            _envelope(baseline, record_kind="experiment_board_row", key="baseline"),
            _envelope(treatment, record_kind="experiment_board_row", key="treatment"),
            _envelope(_insight(), record_kind="case_insight_projection", key="insight"),
        ]
        + [
            _envelope(
                observation,
                record_kind="runtime_observation",
                key=f"observation-{index}",
            )
            for index, observation in enumerate(observations)
        ],
    )
    campaign = dashboard["campaign"]

    assert campaign["runtime_observation_count"] == 3
    counts = campaign["runtime_classification_counts"]
    assert counts == {
        "not_admitted": 1,
        "running_qualified": 1,
        "terminal_pending_reconcile": 1,
    }
    assert set(counts) <= {item.value for item in BenchmarkRuntimeClassification}
    assert sum(counts.values()) == campaign["runtime_observation_count"]
    assert campaign["factorial_contrast_count"] == len(dashboard["factorial_contrasts"])
    assert (
        campaign["factorial_contrast_countable_count"]
        <= campaign["factorial_contrast_count"]
    )
    assert dashboard["authority"]["factorial_comparison_source"] == (
        dashboard["factorial_contrasts"][0]["schema_version"]
        if dashboard["factorial_contrasts"]
        else None
    )


EXAMPLE_PATH = (
    legacy_dashboard_dir(REPO_ROOT) / "public/benchmark-study.example.json"
)
_EXAMPLE_BENCHMARK_ID = "example-swe@1"
_EXAMPLE_STUDY_ID = "four-arm-demo-v1"
_EXAMPLE_ARMS = (
    # arm_id, arm_role, orchestrator, domain_hint, protocol_id
    ("goal_plain", "baseline", "goal", "none", "goal-v1"),
    ("loopx_plain", "treatment", "loopx", "none", "loopx-v1"),
    ("goal_hint", "control", "goal", "swe", "goal-hint-v1"),
    ("loopx_hint", "treatment", "loopx", "swe", "loopx-hint-v1"),
)
_EXAMPLE_RUNS = (
    # run_id, case_id, arm_id, feature, reward, effort, hour, anchor_run_id
    ("run-goal-api", "api", "goal_plain", 10, 1, (3600000, 42, 120000), 12, None),
    ("run-loopx-api", "api", "loopx_plain", 10, 1, (7200000,), 14, "run-goal-api"),
    ("run-goal-state", "state", "goal_plain", 7, 0, (7200000,), 16, None),
    ("run-goal-hint-api", "api", "goal_hint", 10, 1, (4800000,), 17, "run-goal-api"),
    (
        "run-loopx-hint-api",
        "api",
        "loopx_hint",
        10,
        1,
        (7800000,),
        18,
        "run-goal-hint-api",
    ),
    (
        "run-goal-hint-state",
        "state",
        "goal_hint",
        9,
        0,
        (7200000,),
        19,
        "run-goal-state",
    ),
    ("run-loopx-state", "state", "loopx_plain", None, None, (), 20, "run-goal-state"),
    (
        "run-loopx-hint-state",
        "state",
        "loopx_hint",
        None,
        None,
        (),
        20,
        "run-goal-hint-state",
    ),
)
_EXAMPLE_CASES = {"api": "case-api-contract", "state": "case-state-transition"}
_EXAMPLE_INSIGHTS = {
    # run_id: (failure_class, summary, expectedness, implication, next_probe, evidence)
    "run-goal-api": (
        "none",
        "The implementation matched the declared public API from an external caller.",
        "expected",
        "Keep the external contract check.",
        "Repeat on the state-transition case.",
        "public-receipt:demo123",
    ),
    "run-goal-state": (
        "contract_miss",
        "The state transition missed part of the declared public contract.",
        "unexpected",
        "Check state transitions against the declared contract.",
        "Rerun with the hint arm on the same case.",
        "public-receipt:demo456",
    ),
    "run-goal-hint-state": (
        "edge_case_miss",
        "The hinted run passed most checks but missed one public edge case.",
        "mixed",
        "Add an edge-case probe to the hint.",
        "Repeat once the in-flight arms finish.",
        "public-receipt:demo789",
    ),
}


def _example_dashboard() -> dict[str, object]:
    """Project the shipped example from fixed, public, synthetic inputs."""

    def envelope(payload: dict[str, object], kind: str, key: str, observed_at: str):
        return build_benchmark_upload_envelope(
            payload,
            record_kind=kind,
            producer_id="example-adapter",
            producer_version="1.0.0",
            benchmark_id=_EXAMPLE_BENCHMARK_ID,
            study_id=_EXAMPLE_STUDY_ID,
            idempotency_key=key,
            observed_at=observed_at,
            source_revision="demo-source-1",
        )

    arm_by_id = {arm[0]: arm for arm in _EXAMPLE_ARMS}
    manifest = {
        "schema_version": BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
        "benchmark_id": _EXAMPLE_BENCHMARK_ID,
        "study_id": _EXAMPLE_STUDY_ID,
        "protocol_id": "solver-v1",
        "comparison_protocol_id": "paired-v1",
        "case_set": {
            "case_set_id": "public-demo-cases",
            "case_ids": list(_EXAMPLE_CASES.values()),
        },
        "factors": [
            {"factor_id": "orchestrator", "levels": ["goal", "loopx"]},
            {"factor_id": "domain_hint", "levels": ["none", "swe"]},
        ],
        "arms": [
            {
                "arm_id": arm_id,
                "arm_role": role,
                "factor_assignments": {"orchestrator": orch, "domain_hint": hint},
            }
            for arm_id, role, orch, hint, _protocol in _EXAMPLE_ARMS
        ],
        "baseline_arm_id": "goal_plain",
        "metrics": [
            _requirement_metric(metric_name="feature", role="primary"),
            _requirement_metric(metric_name="preservation", role="guardrail"),
            {
                "metric_name": "reward",
                "role": "guardrail",
                "higher_is_better": True,
                "binary": True,
            },
        ],
        "source_revisions": [{"component": "runner", "revision": "runner-demo-1"}],
        "labels": {"title": "Four-arm software-engineering study"},
        "extension_metadata": {},
        "privacy_classification": "public_safe",
    }
    records = []
    for run_id, case, arm_id, feature, reward, effort, hour, anchor in _EXAMPLE_RUNS:
        arm_id, role, _orch, _hint, protocol = arm_by_id[arm_id]
        observed_at = f"2026-09-02T{hour:02d}:00:00+00:00"
        running = feature is None
        insight = _EXAMPLE_INSIGHTS.get(run_id)
        row = {
            "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
            "benchmark_id": _EXAMPLE_BENCHMARK_ID,
            "study_id": _EXAMPLE_STUDY_ID,
            "case_id": _EXAMPLE_CASES[case],
            "run_id": run_id,
            "arm_id": arm_id,
            "arm_role": role,
            "attempt": 1,
            "status": "running" if running else "completed",
            "observed_at": observed_at,
            "model_id": "demo-model-v1",
            "protocol_id": protocol,
            "comparison_protocol_id": "paired-v1",
            "runner_revision": "runner-demo-1",
            "claim_scope": "matched_study",
            "primary_metric": "feature",
            "guardrail_metrics": ["preservation", "reward"],
            "metrics": {}
            if running
            else {
                "feature": _feature_score(value=feature, total=10),
                "preservation": _feature_score(value=20, total=20),
                "reward": {"value": reward, "higher_is_better": True},
            },
            "countability": {
                "integrity_qualified": True,
                "official_result_present": not running,
                "score_countable": not running,
            },
            "treatment_fidelity": "not_applicable"
            if role == "baseline"
            else "qualified",
            "effort": dict(
                zip(("duration_ms", "agent_steps", "token_count"), effort, strict=False)
            ),
        }
        if not running:
            row["insight"] = (
                {"status": "complete", "classification": insight[0]}
                if insight
                else {"status": "not_required"}
            )
        if anchor:
            row["comparison_anchor_run_id"] = anchor
        if arm_id.startswith("loopx"):
            row["orchestrator_runtime"] = {
                "provider_id": "loopx",
                "revision": "loopx-demo-1",
            }
        records.append(envelope(row, "experiment_board_row", run_id, observed_at))
        if insight:
            failure_class, summary, expectedness, implication, next_probe, evidence = (
                insight
            )
            records.append(
                envelope(
                    {
                        "schema_version": BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
                        "benchmark_id": _EXAMPLE_BENCHMARK_ID,
                        "study_id": _EXAMPLE_STUDY_ID,
                        "case_id": _EXAMPLE_CASES[case],
                        "run_id": run_id,
                        "outcome_status": "completed",
                        "failure_class": failure_class,
                        "causal_summary": summary,
                        "expectedness": expectedness,
                        "implication": implication,
                        "next_probe": next_probe,
                        "confidence": "high",
                        "evidence_refs": [evidence],
                        "privacy_classification": "public_safe",
                        "producer_redaction_attested": True,
                    },
                    "case_insight_projection",
                    f"insight-{run_id}",
                    observed_at,
                )
            )
    for index in range(2):
        records.append(
            envelope(
                build_benchmark_runtime_observation(
                    admission_active=True,
                    job_receipt_state="resolved",
                    runner_owner_state="alive",
                ),
                "runtime_observation",
                f"observation-{index}",
                "2026-09-02T20:05:00+00:00",
            )
        )
    return build_benchmark_study_dashboard(manifest, records)


def test_shipped_dashboard_example_is_the_projection_of_its_fixed_inputs() -> None:
    """The default dashboard payload is what the reducer emits, not hand-edited.

    Regenerate with ``LOOPX_REGENERATE_BENCHMARK_EXAMPLE=1`` after changing the
    fixed inputs above or the projection, then review the diff.
    """

    expected = _example_dashboard()
    if os.environ.get("LOOPX_REGENERATE_BENCHMARK_EXAMPLE") == "1":
        EXAMPLE_PATH.write_text(
            json.dumps(expected, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    assert json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")) == expected


def test_shipped_dashboard_example_agrees_across_views() -> None:
    """Campaign, arm, case and run views of the shipped payload must not diverge."""

    from loopx.capabilities.benchmark_toolkit.runtime_observation import (
        BenchmarkRuntimeClassification,
    )

    example = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
    campaign = example["campaign"]
    runs = {run["run_id"]: run for run in example["runs"]}
    assert len(runs) == len(example["runs"])

    counts = campaign["runtime_classification_counts"]
    assert set(counts) <= {item.value for item in BenchmarkRuntimeClassification}
    assert sum(counts.values()) == campaign["runtime_observation_count"]
    contrasts = example["factorial_contrasts"]
    assert campaign["factorial_contrast_count"] == len(contrasts)
    assert campaign["factorial_contrast_countable_count"] == sum(
        bool(item["factorial_contrast_countable"]) for item in contrasts
    )
    assert campaign["in_flight_run_count"] == sum(
        run["status"] == "running" for run in runs.values()
    )

    selected_cells = 0
    for case in example["cases"]:
        for cell in case["arms"]:
            if cell["selected_run_id"] is None:
                assert not cell["score_countable"]
                assert cell["metrics"] == {} and cell["effort"] == {}
                assert cell["insight"] is None
                continue
            run = runs[cell["selected_run_id"]]
            selected_cells += 1
            assert (run["case_id"], run["arm_id"]) == (case["case_id"], cell["arm_id"])
            assert cell["score_countable"] is run["countability"]["score_countable"]
            assert cell["metrics"] == run["metrics"]
            assert cell["effort"] == run["effort"]
            assert cell["insight"] == run["redacted_insight"]
    assert campaign["selected_score_countable_cell_count"] == selected_cells
    assert campaign["intended_cell_denominator"] == len(example["cases"]) * len(
        example["arms"]
    )

    for arm in example["arms"]:
        arm_runs = [run for run in runs.values() if run["arm_id"] == arm["arm_id"]]
        assert arm["run_count"] == len(arm_runs)
        assert arm["terminal_run_count"] == sum(
            run["status"] == "completed" for run in arm_runs
        )
        selected = [
            runs[cell["selected_run_id"]]
            for case in example["cases"]
            for cell in case["arms"]
            if cell["arm_id"] == arm["arm_id"] and cell["selected_run_id"]
        ]
        assert arm["selected_score_countable_case_count"] == len(selected)
        for field, summary in arm["effort"].items():
            values = [
                run["effort"][field] for run in selected if field in run["effort"]
            ]
            assert summary["denominator"] == len(values)
            assert summary["mean"] == (sum(values) / len(values) if values else None)
        failure_classes: dict[str, int] = {}
        for run in selected:
            if run["redacted_insight"]:
                name = run["redacted_insight"]["failure_class"]
                failure_classes[name] = failure_classes.get(name, 0) + 1
        assert arm["failure_class_counts"] == failure_classes


@pytest.mark.parametrize("manifest_first", [True, False], ids=["manifest-first", "run-first"])
def test_upload_rejects_conflicting_study_arm_role(tmp_path, manifest_first):
    manifest = _envelope(_manifest(), record_kind="study_manifest", key="manifest")
    wrong = _row(arm_id="loopx_plain", arm_role="baseline", feature=9, reward=1)
    run = _envelope(wrong, record_kind="experiment_board_row", key="wrong-run")
    first, conflict = (manifest, run) if manifest_first else (run, manifest)
    store = tmp_path / "uploads.jsonl"
    simulate_benchmark_upload(store, first, execute=True)
    original = store.read_bytes()

    for execute in (False, True):
        with pytest.raises(ValueError, match="arm role does not match manifest"):
            simulate_benchmark_upload(store, conflict, execute=execute)
        assert store.read_bytes() == original

    envelope_path = tmp_path / "conflict.json"
    envelope_path.write_text(json.dumps(conflict), encoding="utf-8")
    result = run_source_cli(
        ["benchmark", "upload-local", "--envelope-json", str(envelope_path),
         "--store", str(store), "--format", "json"],
        check=False,
    )
    assert result.returncode == 2
    assert "arm role does not match manifest" in result.stderr
    assert store.read_bytes() == original


def test_dashboard_rejects_swapped_study_roles_and_reads_corrected_runs(tmp_path):
    manifest = _manifest()
    manifest["case_set"]["case_ids"] = ["case-1"]
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    store = tmp_path / "uploads.jsonl"

    # Board records can be captured before the optional study manifest.
    swapped = [
        _row(arm_id="goal_plain", arm_role="treatment", feature=1, reward=0,
             anchor="loopx_plain-case-1"),
        _row(arm_id="loopx_plain", arm_role="baseline", feature=9, reward=1),
    ]
    for row in swapped:
        envelope = _envelope(row, record_kind="experiment_board_row", key=row["run_id"])
        simulate_benchmark_upload(store, envelope, execute=True)
    original = store.read_bytes()
    result = run_source_cli(
        ["benchmark", "study-dashboard", "--manifest-json", str(manifest_path),
         "--store", str(store), "--format", "json"],
        check=False,
    )
    assert result.returncode == 2
    assert "arm role does not match manifest" in result.stderr
    assert store.read_bytes() == original

    corrected = [
        _row(arm_id="goal_plain", arm_role="baseline", feature=1, reward=0),
        _treatment_row(arm_id="loopx_plain", feature=9, reward=1, anchor="goal_plain-case-1"),
    ]
    for row, prior in zip(corrected, read_benchmark_local_upload_records(store), strict=True):
        correction = _envelope(
            row, record_kind="experiment_board_row", key=f'{row["run_id"]}-corrected',
            supersedes=prior["envelope"]["record_id"],
        )
        simulate_benchmark_upload(store, correction, execute=True)
    simulate_benchmark_upload(
        store, _envelope(manifest, record_kind="study_manifest", key="manifest"), execute=True,
    )

    packet = _read_study_dashboard(manifest_path, store)
    assert packet["status"] == "complete"
    assert packet["campaign"]["matched_pair_countable_count"] == 1
    assert list(packet["contrasts"]) == ["loopx_plain"]
    transitions = packet["contrasts"]["loopx_plain"]["binary_metric_transitions"]["reward"]
    assert transitions == {"0_to_1": 1, "1_to_0": 0, "same": 0}
    assert len(packet["runs"]) == 2
    assert all(row["effort"]["token_count"] == 40000 for row in packet["runs"])


def test_study_projection_reexport_identity_parity() -> None:
    from loopx.capabilities.benchmark_toolkit import (
        study_effort,
        study_projection,
        study_upload_validation,
    )

    upload_validation_symbols = (
        "BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION",
        "_CONFIDENCE_LEVELS",
        "_EXPECTEDNESS",
        "_as_map_list",
        "_bounded_text",
        "_require_bool_arg",
        "_require_str_arg",
        "_same_board_row",
        "normalize_benchmark_case_insight_projection",
        "_normalize_runtime_observation",
        "_validate_four_arm_manifest_alignment",
        "validate_study_arm_role",
        "validate_case_insight_attachment",
        "validate_upload_attachments",
    )
    for name in upload_validation_symbols:
        assert getattr(study_projection, name) is getattr(
            study_upload_validation, name
        ), f"study_projection.{name} must re-export study_upload_validation.{name}"

    assert study_projection._sorted_value_counts is study_effort._sorted_value_counts
    assert study_projection._metric_aggregate is study_effort._metric_aggregate
    assert study_projection._effort_aggregate is study_effort.aggregate_selected_effort
    assert (
        study_projection.aggregate_terminal_effort
        is study_effort.aggregate_terminal_effort
    )


def test_study_upload_validation_primitives_and_payload_normalizers() -> None:
    from loopx.capabilities.benchmark_toolkit import study_upload_validation as suv

    assert suv._as_map_list([{"a": 1}, "ignore", {"b": 2}]) == [{"a": 1}, {"b": 2}]
    assert suv._as_map_list("not-a-list") == []
    assert suv._bounded_text("  concise summary  ", field="summary") == "concise summary"
    for bad in ("", "   ", "x" * 11, "has\x00nul"):
        with pytest.raises(ValueError, match="bounded non-empty text"):
            suv._bounded_text(bad, field="summary", limit=10)

    assert suv._require_bool_arg(True, field="flag") is True
    with pytest.raises(TypeError, match="flag_must_be_boolean"):
        suv._require_bool_arg(1, field="flag")

    assert suv._require_str_arg("resolved", field="state") == "resolved"
    with pytest.raises(ValueError, match="invalid_state"):
        suv._require_str_arg(None, field="state")

    row_a = _row(arm_id="goal_plain", arm_role="baseline", feature=4, reward=0)
    row_b = {
        **_row(arm_id="goal_plain", arm_role="baseline", feature=8, reward=1),
        "run_id": "other-run",
    }
    assert suv._same_board_row(row_a, copy.deepcopy(row_a)) is True
    assert suv._same_board_row(row_a, row_b) is False

    valid_obs = build_benchmark_runtime_observation(
        admission_active=False,
        job_receipt_state="resolved",
        runner_owner_state="unknown",
        terminal_result_present=True,
        typed_fatal_runner_error=False,
    )
    assert suv._normalize_runtime_observation(valid_obs) == valid_obs
    with pytest.raises(ValueError, match="schema mismatch"):
        suv._normalize_runtime_observation({**valid_obs, "schema_version": "wrong"})
    with pytest.raises(ValueError, match="canonical public projection"):
        suv._normalize_runtime_observation({**valid_obs, "classification": "tampered"})

    valid_insight = {
        "schema_version": BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
        "benchmark_id": "bench-demo",
        "study_id": "study-demo",
        "case_id": "case-1",
        "run_id": "goal_plain-case-1",
        "outcome_status": "completed",
        "failure_class": "none",
        "causal_summary": "All declared checks passed.",
        "expectedness": "expected",
        "implication": "Baseline anchor is healthy.",
        "next_probe": "Compare treatment arm on same case.",
        "confidence": "high",
        "evidence_refs": ["summary-1"],
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
    }
    normalized = suv.normalize_benchmark_case_insight_projection(valid_insight)
    assert normalized["failure_class"] == "none"
    with pytest.raises(ValueError, match="outcome_status must be terminal"):
        suv.normalize_benchmark_case_insight_projection(
            {**valid_insight, "outcome_status": "running"}
        )
    with pytest.raises(ValueError, match="redaction attestation"):
        suv.normalize_benchmark_case_insight_projection(
            {**valid_insight, "producer_redaction_attested": False}
        )
    with pytest.raises(ValueError, match="expectedness or confidence"):
        suv.normalize_benchmark_case_insight_projection(
            {**valid_insight, "confidence": "certain"}
        )
    with pytest.raises(ValueError, match="at most 16 handles"):
        suv.normalize_benchmark_case_insight_projection(
            {**valid_insight, "evidence_refs": [f"ref-{i}" for i in range(17)]}
        )


def test_study_upload_validation_manifest_supersession_and_coverage() -> None:
    from loopx.capabilities.benchmark_toolkit import (
        study_projection,
        study_upload_validation as suv,
    )

    study = normalize_benchmark_study_manifest(_manifest())
    four_arm_study = normalize_benchmark_study_manifest(_manifest(four_arm=True))
    contract = compact_benchmark_four_arm_contract(
        build_benchmark_four_arm_contract(
            base_goal_text="Solve the case cleanly.",
            domain_hint="Verify edge conditions.",
            hint_id="swe",
            domain_hint_independent_of_loopx=True,
        )
    )
    suv._validate_four_arm_manifest_alignment(four_arm_study, contract)
    with pytest.raises(ValueError, match="schema mismatch"):
        suv._validate_four_arm_manifest_alignment(
            four_arm_study, {**contract, "schema_version": "other"}
        )
    with pytest.raises(TypeError, match="arms must be a list"):
        suv._validate_four_arm_manifest_alignment(
            four_arm_study, {**contract, "arms": "bad"}
        )
    with pytest.raises(ValueError, match="do not match the study manifest"):
        suv._validate_four_arm_manifest_alignment(study, contract)

    manifest_env = _envelope(study, record_kind="study_manifest", key="m1")
    suv.validate_study_uploaded_manifests([manifest_env], study)
    with pytest.raises(ValueError, match="multiple active manifests"):
        suv.validate_study_uploaded_manifests([manifest_env, manifest_env], study)
    other_study = normalize_benchmark_study_manifest(
        {**_manifest(), "protocol_id": "proto-v2"}
    )
    with pytest.raises(ValueError, match="does not match dashboard manifest"):
        suv.validate_study_uploaded_manifests([manifest_env], other_study)

    declared_cases = set(study["case_set"]["case_ids"])
    arms_by_id = {arm["arm_id"]: arm for arm in study["arms"]}
    metric_by_name = {m["metric_name"]: m for m in study["metrics"]}
    valid_row = _row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=1)
    suv.validate_study_board_rows_against_manifest(
        [valid_row],
        study=study,
        declared_cases=declared_cases,
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        primary_metric="requirements_passed",
    )
    with pytest.raises(suv.BenchmarkStudyArmRoleMismatch):
        suv.validate_study_board_rows_against_manifest(
            [{**valid_row, "arm_role": "treatment"}],
            study=study,
            declared_cases=declared_cases,
            arms_by_id=arms_by_id,
            metric_by_name=metric_by_name,
            primary_metric="requirements_passed",
        )
    with pytest.raises(ValueError, match="outside manifest coverage"):
        suv.validate_study_board_rows_against_manifest(
            [{**valid_row, "case_id": "case-999"}],
            study=study,
            declared_cases=declared_cases,
            arms_by_id=arms_by_id,
            metric_by_name=metric_by_name,
            primary_metric="requirements_passed",
        )
    with pytest.raises(ValueError, match="binary benchmark metric must be 0 or 1"):
        bad_metrics = copy.deepcopy(valid_row["metrics"])
        bad_metrics["reward"]["value"] = 2
        suv.validate_study_board_rows_against_manifest(
            [{**valid_row, "metrics": bad_metrics}],
            study=study,
            declared_cases=declared_cases,
            arms_by_id=arms_by_id,
            metric_by_name=metric_by_name,
            primary_metric="requirements_passed",
        )
    with pytest.raises(ValueError, match="comparison protocol does not match manifest"):
        suv.validate_study_board_rows_against_manifest(
            [{**valid_row, "comparison_protocol_id": "other-protocol"}],
            study=study,
            declared_cases=declared_cases,
            arms_by_id=arms_by_id,
            metric_by_name=metric_by_name,
            primary_metric="requirements_passed",
        )

    # Supersession validation via both study_upload_validation and study_projection wrapper.
    row_v1 = {
        **_row(arm_id="goal_plain", arm_role="baseline", feature=5, reward=0),
        "status": "running",
        "countability": {
            "integrity_qualified": False,
            "official_result_present": False,
            "score_countable": False,
        },
        "metrics": {},
    }
    row_v2 = _row(arm_id="goal_plain", arm_role="baseline", feature=9, reward=1)
    env_v1 = _envelope(row_v1, record_kind="experiment_board_row", key="run-v1")
    env_v2 = _envelope(
        row_v2,
        record_kind="experiment_board_row",
        key="run-v2",
        supersedes=env_v1["record_id"],
    )
    records = [{"provider_revision": 1, "envelope": env_v1}]
    study_projection._validate_supersession(env_v2, records)
    with pytest.raises(ValueError, match="does not exist"):
        bad_sup = _envelope(
            row_v2,
            record_kind="experiment_board_row",
            key="run-bad",
            supersedes="deadbeef1234",
        )
        suv.validate_upload_supersession(
            bad_sup, records, active_envelopes_fn=study_projection._active_envelopes
        )
    with pytest.raises(ValueError, match="explicit supersession"):
        no_sup = _envelope(row_v2, record_kind="experiment_board_row", key="run-nosup")
        suv.validate_upload_supersession(
            no_sup, records, active_envelopes_fn=study_projection._active_envelopes
        )

    # Insights coverage validation.
    row_complete = {**valid_row, "insight": {"status": "complete"}}
    row_env = _envelope(row_complete, record_kind="experiment_board_row", key="r-ok")
    insight_payload = {
        "schema_version": BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
        "benchmark_id": valid_row["benchmark_id"],
        "study_id": valid_row["study_id"],
        "case_id": valid_row["case_id"],
        "run_id": valid_row["run_id"],
        "outcome_status": "completed",
        "failure_class": "none",
        "causal_summary": "Complete run insight.",
        "expectedness": "expected",
        "implication": "Ready for comparison.",
        "next_probe": "None.",
        "confidence": "high",
        "evidence_refs": [],
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
    }
    insight_env = _envelope(
        insight_payload, record_kind="case_insight_projection", key="ins-1"
    )
    keyed = suv.validate_study_insights_against_manifest(
        [insight_env], active_envelopes=[row_env, insight_env], declared_cases=declared_cases
    )
    assert len(keyed) == 1
    with pytest.raises(ValueError, match="multiple active insights"):
        suv.validate_study_insights_against_manifest(
            [insight_env, insight_env],
            active_envelopes=[row_env, insight_env],
            declared_cases=declared_cases,
        )
    with pytest.raises(ValueError, match="outside manifest coverage"):
        suv.validate_study_insights_against_manifest(
            [insight_env],
            active_envelopes=[row_env, insight_env],
            declared_cases={"other-case"},
        )


def test_study_effort_aggregation_and_dashboard_builders() -> None:
    from loopx.capabilities.benchmark_toolkit import study_effort as se

    assert se._sorted_value_counts(["b", "a", "b"]) == {"a": 1, "b": 2}
    assert se._sorted_value_counts([]) == {}

    empty_metric = se._metric_aggregate([], "feature_pass")
    assert empty_metric == {
        "case_denominator": 0,
        "value_sum": 0,
        "value_mean": None,
        "value_median": None,
        "value_min": None,
        "value_max": None,
    }
    rate_rows = [
        {"metrics": {"feature_pass": {"value": 8, "total": 10}}},
        {"metrics": {"feature_pass": {"value": 5, "total": 20}}},
    ]
    rate_agg = se._metric_aggregate(rate_rows, "feature_pass")
    assert rate_agg["case_denominator"] == 2
    assert rate_agg["suite_micro_numerator"] == 13.0
    assert rate_agg["suite_micro_denominator"] == 30.0
    assert rate_agg["case_macro_rate"] == pytest.approx((0.8 + 0.25) / 2)

    r_base = _row(arm_id="goal_plain", arm_role="baseline", feature=4, reward=0)
    r_treat = _treatment_row(
        arm_id="loopx_plain", feature=8, reward=1, anchor=r_base["run_id"]
    )
    r_ambig_1 = {
        **_row(arm_id="goal_plain", arm_role="baseline", feature=2, reward=0),
        "case_id": "case-2",
        "run_id": "dup-1",
    }
    r_ambig_2 = {
        **_row(arm_id="goal_plain", arm_role="baseline", feature=3, reward=0),
        "case_id": "case-2",
        "run_id": "dup-2",
    }
    selected, ambiguous = se.select_score_countable_cells(
        [r_base, r_treat, r_ambig_1, r_ambig_2]
    )
    assert ambiguous == 1
    assert set(selected) == {("case-1", "goal_plain"), ("case-1", "loopx_plain")}

    study = normalize_benchmark_study_manifest(_manifest())
    arms_by_id = {arm["arm_id"]: arm for arm in study["arms"]}
    metric_by_name = {m["metric_name"]: m for m in study["metrics"]}
    arm_details = se.build_study_arm_details(
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        declared_cases=set(study["case_set"]["case_ids"]),
        board_run_rows=[r_base, r_treat],
        selected=selected,
        insights={},
    )
    assert [arm["arm_id"] for arm in arm_details] == ["goal_plain", "loopx_plain"]
    assert arm_details[1]["binary_outcomes"]["reward"]["success_rate"] == 1.0

    mixed_comparisons = [
        {
            "case_id": "case-1",
            "candidate_arm_id": "loopx_plain",
            "metric_deltas": {
                "feature_pass": {"delta": 4.0, "direction": "improved"},
                "reward": {"baseline_value": 0, "candidate_value": 1},
            },
        },
        {
            "case_id": "case-1",
            "candidate_arm_id": "loopx_plain",
            "metric_deltas": {
                "feature_pass": {
                    "delta": 2.0,
                    "delta_rate": 0.2,
                    "direction": "improved",
                },
                "reward": {
                    "baseline_value": 1,
                    "candidate_value": 0,
                    "comparison_unavailable_reason": "unit_mismatch",
                },
            },
        },
    ]
    matrix, complete_count = se.build_study_case_matrix(
        declared_case_ids=["case-1", "case-2"],
        arms_by_id=arms_by_id,
        selected=selected,
        insights={},
        countable_comparisons=mixed_comparisons,
        primary_metric="feature_pass",
    )
    assert complete_count == 1
    assert matrix[0]["complete_declared_design"] is True
    # Mixed delta and delta_rate scales have no shared magnitude ordering.
    assert matrix[0]["largest_eligible_primary_contrast"] is None

    summary = se.build_study_contrast_summary(
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        countable_comparisons=mixed_comparisons,
        primary_metric="feature_pass",
    )
    assert list(summary) == ["loopx_plain"]
    assert summary["loopx_plain"]["matched_pair_denominator"] == 2
    assert summary["loopx_plain"]["primary_metric_directions"] == {
        "improved": 2,
        "flat": 0,
        "regressed": 0,
    }
    assert summary["loopx_plain"]["binary_metric_transitions"]["reward"] == {
        "0_to_1": 1,
        "1_to_0": 0,
        "same": 0,
    }
