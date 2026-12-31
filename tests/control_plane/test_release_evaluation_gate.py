from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import __version__
from loopx.cli_commands.canary_release_qualification import (
    build_canary_release_qualification_payload,
    register_canary_release_qualification_command,
)
from loopx.control_plane.testing.actual_default_model_behavior_portfolio import (
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT,
)
from loopx.control_plane.testing.release_commit_qualification import (
    EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION,
    REQUIRED_QUALIFICATION_IDS,
    build_exact_release_commit_qualification,
)
from tests.control_plane.release_verify_tree_fixture import verify_tree_fields
from loopx.control_plane.testing.release_evaluation_gate import (
    HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION,
    classify_semver_transition,
    validate_evaluation_document,
    validate_evaluation_ledger_tree,
    validate_held_out_verify_tree_attestation,
    validate_release_evaluation_gate,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = REPO_ROOT / "docs" / "product" / "releases" / "evaluations"
DIGEST = "sha256:" + "4" * 64


def _load_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _copy_ledger_subset(tmp_path: Path) -> Path:
    dest = tmp_path / "evaluations"
    hist = dest / "history"
    rubrics = dest / "archive" / "rubrics"
    hist.mkdir(parents=True)
    rubrics.mkdir(parents=True)
    (dest / "horizon.json").write_text(
        (EVAL_DIR / "horizon.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (dest / "current.json").write_text(
        (EVAL_DIR / "current.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (rubrics / "rubric_v0.json").write_text(
        (EVAL_DIR / "archive" / "rubrics" / "rubric_v0.json").read_text(
            encoding="utf-8"
        ),
        encoding="utf-8",
    )
    for name in ("v2.3.0.json", "v2.4.0.json"):
        (hist / name).write_text(
            (EVAL_DIR / "history" / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    return dest


def _upgrade_battlelines_to_rubric_v1(payload: dict[str, object]) -> None:
    payload["rubric_version"] = "rubric_v1"
    for row in payload["battlelines"]:
        row.setdefault("dual_stack_or_ci_over_budget", False)
        row.setdefault("kv_cache_or_control_tax_regression", False)


def _valid_release_guardrails(horizon: dict[str, object]) -> dict[str, object]:
    guard = horizon["minor_release_guardrails"]
    return {
        "unresolved_p0_count": 0,
        "unresolved_core_p1_count": 0,
        "checks": {
            gid: {"met": True, "evidence_ref": f"proof:{gid}:verified"}
            for gid in guard["non_offsettable_guardrails"]
        },
    }


def _equip_v25_candidate_fields(
    payload: dict[str, object],
    horizon: dict[str, object],
    *,
    include_score_exception: bool = True,
) -> None:
    for row in payload["battlelines"]:
        dims = row["dimensions"]
        if float(dims["C"]) > 15.0 and row.get("paired_public_evidence") is True:
            ev: dict[str, object] = {
                "baseline_ref": "baseline:v2.4.5-matched",
                "treatment_ref": f"candidate:paired-{row['id']}",
                "metric": "complete_cost_and_outcome_delta",
                "delta_summary": "+3.2% verified paired gain",
                "artifact_ref": f"docs/product/releases/evaluations/paired-{row['id']}.md",
            }
            if row["id"] == "7.2":
                ev["quiescent_tau_b"] = True
                ev["stop_hook_isolated"] = True
                ev["benchmark_ids"] = ["lhtb-v1", "deepswe-v1"]
            row["paired_evidence"] = ev
    payload["release_guardrails"] = _valid_release_guardrails(horizon)
    if include_score_exception:
        payload["admission_exception"] = {
            "approved_by_owner": True,
            "reason": "Synthetic orthogonal fixture reusing v2.4.0 baseline scores.",
            "remediation_ref": "docs/product/release-readiness.md",
            "expires_at_version": "2.7.0",
        }


def _recompute_scales(
    payload: dict[str, object],
    horizon: dict[str, object],
    *,
    candidate_major: int,
) -> None:
    weights = {d["id"]: float(d["weight"]) for d in horizon["domains"]}
    meta: dict[str, tuple[str, int]] = {}
    domain_lines: dict[str, list[str]] = {}
    for d in horizon["domains"]:
        did = str(d["id"])
        domain_lines[did] = []
        for b in d["battlelines"]:
            bid = str(b["id"])
            meta[bid] = (did, int(b["target_generation_major"]))
            domain_lines[did].append(bid)

    scores: dict[str, float] = {}
    for line in payload["battlelines"]:
        dims = line["dimensions"]
        score = round(sum(float(dims[k]) for k in ("A", "B", "C", "D")), 1)
        line["score"] = score
        scores[str(line["id"])] = score

    a_domains: dict[str, float] = {}
    b_domains: dict[str, float] = {}
    b_count = 0
    for did, ids in domain_lines.items():
        a_domains[did] = round(sum(scores[i] for i in ids) / len(ids), 1)
        core_ids = [i for i in ids if meta[i][1] <= candidate_major]
        b_count += len(core_ids)
        b_domains[did] = round(sum(scores[i] for i in core_ids) / len(core_ids), 1)

    a_total = round(sum(a_domains[did] * weights[did] for did in weights), 1)
    b_total = round(sum(b_domains[did] * weights[did] for did in weights), 1)
    payload["a_scale"]["domain_scores"] = a_domains
    payload["a_scale"]["score"] = a_total
    payload["b_scale"] = {
        "generation_major": candidate_major,
        "battleline_count": b_count,
        "score": b_total,
        "delta_from_prior": None,
        "domain_scores": b_domains,
    }


def _valid_manifest_for_source(source: dict[str, object]) -> dict[str, object]:
    summaries: dict[str, dict[str, object]] = {
        "pytest": {"passed_count": 100, "failed_count": 0, "skipped_count": 0},
        "ruff": {"violation_count": 0},
        "mypy": {"error_count": 0},
        "risk_canary": {"selected_check_count": 5, "failure_count": 0, "manual_hold_count": 0},
        "full_public": {"ready": True, "shard_count": 2, "failure_count": 0, "timeout_count": 0},
        "install_upgrade_host": {
            "install_passed": True,
            "upgrade_passed": True,
            "host_passed": True,
            "packaged_frontend_passed": True,
        },
        "public_boundary": {"scanned_path_count": 4, "violation_count": 0},
        "doubao_actual_default": {
            "model_id": "doubao-seed-1.6",
            "topology": "actual_default_one_arm",
            "scenario_count": ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT,
            "contrast_count": ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT,
            "contrast_failure_count": 0,
            "repeats_per_scenario": ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS,
            "actor_call_count": (
                ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT
                * ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS
            ),
            "failure_count": 0,
            "skip_count": 0,
            "qualification_passed": True,
        },
    }
    checks = {
        qid: {
            "schema_version": "exact_release_check_receipt_v0",
            "status": "passed",
            "result_schema_version": EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION[qid],
            "completed_at": "2026-11-22T06:00:00+00:00",
            "source": dict(source),
            **(verify_tree_fields(str(source["git_commit"])) if qid == "verify_tree"
               else {"result_digest": DIGEST, "summary": summaries[qid]}),
        }
        for qid in REQUIRED_QUALIFICATION_IDS
    }
    return {
        "schema_version": "exact_release_commit_qualification_manifest_v0",
        "candidate": dict(source),
        "claims": {},
        "qualifications": checks,
    }


def test_repository_evaluation_ledger_closes_with_verified_git_tags() -> None:
    receipt = validate_evaluation_ledger_tree(
        EVAL_DIR,
        repo_root=REPO_ROOT,
        verify_git_tags=True,
    )
    assert receipt["ready"] is True
    assert receipt["active_rubric_version"] == "rubric_v1"
    assert receipt["history_count"] == 15
    assert receipt["issues_by_file"] == {}
    assert receipt["checkout_version"] == __version__

    v240 = _load_json(EVAL_DIR / "history" / "v2.4.0.json")
    gate = validate_release_evaluation_gate(
        evaluations_dir=EVAL_DIR,
        candidate_source=v240["source"],
        prior_stable_version="2.3.0",
        repo_root=REPO_ROOT,
        verify_git_tags=True,
    )
    assert gate["ready"] is True
    assert gate["transition_kind"] == "minor"
    assert gate["a_scale_score"] == 52.3
    assert gate["b_scale_score"] == 60.1
    assert v240["archived_assessments"]["rubric_v0"]["a_scale"]["score"] == 54.6
    assert v240["archived_assessments"]["rubric_v0"]["b_scale"]["score"] == 63.8

    horizon = _load_json(EVAL_DIR / "horizon.json")
    assert horizon["rubric_version"] == "rubric_v1"
    assert horizon["effective_from_series"] == "0.1.3"
    v013 = _load_json(EVAL_DIR / "history" / "v0.1.3.json")
    assert v013["rubric_version"] == "rubric_v1"
    assert v013["evaluation_mode"] == "retrospective_git_audit"
    assert v013["generation_status"] == "eol"
    assert v013["archived_assessments"]["rubric_v0"]["a_scale"]["score"] == 8.4
    assert (
        validate_evaluation_document(
            v013,
            horizon=horizon,
            expected_version="0.1.3",
            repo_root=REPO_ROOT,
            verify_git_tags=True,
            enforce_clean_gate=False,
        )
        == []
    )


def test_ledger_checks_each_tag_and_refreshes_between_audits(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    source = _init_candidate_repo(repo, "2.4.0")
    dest = _copy_ledger_subset(tmp_path)
    for version in ("2.3.0", "2.4.0"):
        path = dest / "history" / f"v{version}.json"
        doc = _load_json(path)
        assert isinstance(doc["source"], dict)
        doc["source"].update(git_commit=source["git_commit"], git_tree=source["git_tree"])
        path.write_text(json.dumps(doc), encoding="utf-8")

    def audit() -> object:
        return validate_evaluation_ledger_tree(dest, repo_root=repo, verify_git_tags=True)["issues_by_file"]

    # A missing earlier tag must not invalidate its annotated neighbor.
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "tag", "-a", "v2.4.0", "-m", "release"], check=True)
    assert audit() == {"v2.3.0.json": ["git_tag_commit_mismatch:v2.3.0", "git_tag_tree_mismatch:v2.3.0"]}
    subprocess.run([*git, "tag", "v2.3.0"], check=True)
    assert audit() == {}

    # Different commits can have identical trees. Verify each identity independently.
    subprocess.run([*git, "commit", "--allow-empty", "-m", "same tree"], check=True, capture_output=True)
    subprocess.run([*git, "tag", "-f", "v2.3.0"], check=True, capture_output=True)
    path = dest / "history" / "v2.4.0.json"
    doc = _load_json(path)
    assert isinstance(doc["source"], dict)
    doc["source"]["git_tree"] = "a" * 40
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert audit() == {
        "v2.3.0.json": ["git_tag_commit_mismatch:v2.3.0"],
        "v2.4.0.json": ["git_tag_tree_mismatch:v2.4.0"],
    }


def test_patch_transition_inherits_parent_evaluation_without_rescoring(tmp_path: Path) -> None:
    assert classify_semver_transition("2.4.1", "2.4.0") == "patch"
    assert classify_semver_transition("2.4.0", "2.4.0") == "same"

    dest = _copy_ledger_subset(tmp_path)
    (dest / "history" / "v0.1.3.json").write_text(
        (EVAL_DIR / "history" / "v0.1.3.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    hotfix_source = {
        "git_commit": "a" * 40,
        "git_tree": "b" * 40,
        "git_dirty": False,
        "package_version": "2.4.1",
        "version_tag": "v2.4.1",
    }
    patch_gate = validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source=hotfix_source,
        prior_stable_version="2.4.0",
        verify_git_tags=False,
    )
    assert patch_gate["ready"] is True
    assert patch_gate["transition_kind"] == "patch"
    assert patch_gate["inherited_from"] == "v2.4.0"
    assert patch_gate["a_scale_score"] == 52.3
    assert patch_gate["b_scale_score"] == 60.1

    history = dest / "history" / "v2.4.0.json"
    original = history.read_text(encoding="utf-8")
    history.write_text('{"schema_version":"invalid",' + original.lstrip()[1:], encoding="utf-8")
    with pytest.raises(ValueError, match="unreadable"):
        validate_release_evaluation_gate(
            evaluations_dir=dest, candidate_source=hotfix_source, prior_stable_version="2.4.0",
        )
    history.write_text(original, encoding="utf-8")

    legacy_patch = validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source={**hotfix_source, "package_version": "0.1.5", "version_tag": "v0.1.5"},
        prior_stable_version="0.1.3",
        verify_git_tags=False,
    )
    assert legacy_patch["ready"] is True
    assert legacy_patch["inherited_from"] == "v0.1.3"

    missing_parent = validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source={**hotfix_source, "package_version": "2.9.1", "version_tag": "v2.9.1"},
        prior_stable_version="2.9.0",
        verify_git_tags=False,
    )
    assert missing_parent["ready"] is False
    assert missing_parent["issues"] == ["missing_parent_evaluation:v2.9.0"]


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -float("inf"), 10**400])
def test_release_gate_rejects_nonfinite_scores(tmp_path: Path, invalid: float) -> None:
    dest = _copy_ledger_subset(tmp_path)
    path = dest / "history" / "v2.4.0.json"
    payload = _load_json(path)
    payload["a_scale"]["score"] = invalid
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match=r"a_scale\.score must be a finite number"):
        validate_release_evaluation_gate(
            evaluations_dir=dest,
            candidate_source=payload["source"],
            prior_stable_version="2.3.0",
        )


def test_release_scores_must_close_at_reported_precision() -> None:
    horizon = _load_json(EVAL_DIR / "horizon.json")
    payload = _load_json(EVAL_DIR / "history" / "v2.4.0.json")
    prior = _load_json(EVAL_DIR / "history" / "v2.3.0.json")
    line = payload["battlelines"][0]
    line["score"] = 71.1  # The four dimensions sum to 71.0.
    line["domain_id"] = "D8"
    payload["a_scale"]["score"] = 52.2
    payload["a_scale"]["delta_from_prior"] = 3.2
    payload["b_scale"]["domain_scores"]["D1"] = 61.4
    issues = validate_evaluation_document(
        payload, horizon=horizon, expected_version="2.4.0", prior_evaluation=prior
    )
    assert "battleline_sum_mismatch:1.1" in issues
    assert "battleline_domain_mismatch:1.1" in issues
    assert "a_scale_weighted_total_mismatch:expected_52.3_got_52.2" in issues
    assert "delta_from_prior_mismatch:expected_3.3" in issues
    assert "domain_b_average_mismatch:D1" in issues


def _validate_release_candidate(dest, *, candidate_source, prior_stable_version):
    return validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source=candidate_source,
        prior_stable_version=prior_stable_version,
    )


def test_minor_transition_enforces_arithmetic_caps_and_git_identity(tmp_path: Path) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")

    candidate_source = {
        "git_commit": "c" * 40,
        "git_tree": "d" * 40,
        "git_dirty": False,
        "package_version": "2.5.0",
        "version_tag": "v2.5.0",
    }

    missing = _validate_release_candidate(
        dest, candidate_source=candidate_source, prior_stable_version="2.4.0"
    )
    assert missing["ready"] is False
    assert missing["issues"] == ["missing_release_evaluation:v2.5.0"]

    v250 = copy.deepcopy(v240)
    _upgrade_battlelines_to_rubric_v1(v250)
    v250["generation_status"] = "candidate"
    v250["semver"] = {"major": 2, "minor": 5, "patch": 0}
    v250["source"] = dict(candidate_source)
    v250["battlelines"][0]["dimensions"]["A"] = 22
    _equip_v25_candidate_fields(v250, horizon, include_score_exception=True)
    _recompute_scales(v250, horizon, candidate_major=2)
    assert v250["b_scale"]["battleline_count"] == 31
    v250["a_scale"]["delta_from_prior"] = round(
        float(v250["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )
    eval_path = dest / "history" / "v2.5.0.json"
    eval_path.write_text(json.dumps(v250, indent=2), encoding="utf-8")

    passed = _validate_release_candidate(
        dest, candidate_source=candidate_source, prior_stable_version="2.4.0"
    )
    assert passed["ready"] is True
    assert passed["evaluation_path"] == "v2.5.0.json"

    # Negative 1: retrospective mode rejected under clean gate
    bad_mode = copy.deepcopy(v250)
    bad_mode["evaluation_mode"] = "retrospective_git_audit"
    assert "release_gate_requires_qualified_mode" in validate_evaluation_document(
        bad_mode,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )

    # Negative 2: C-cap without paired public evidence + benchmark uplift claim inconsistency
    bad_cap_c = copy.deepcopy(v250)
    for row in bad_cap_c["battlelines"]:
        if row["id"] == "7.2":
            row["dimensions"]["C"] = 18
    _recompute_scales(bad_cap_c, horizon, candidate_major=2)
    bad_cap_c["a_scale"]["delta_from_prior"] = round(
        float(bad_cap_c["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )
    issues_c = validate_evaluation_document(
        bad_cap_c,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert "c_cap_exceeded_without_paired_evidence:7.2" in issues_c
    assert "benchmark_uplift_claim_inconsistent:7.2" in issues_c

    # Negative 3: D-cap when default_off
    bad_cap_d = copy.deepcopy(v250)
    for row in bad_cap_d["battlelines"]:
        if row["id"] == "2.3":
            row["dimensions"]["D"] = 15
    _recompute_scales(bad_cap_d, horizon, candidate_major=2)
    bad_cap_d["a_scale"]["delta_from_prior"] = round(
        float(bad_cap_d["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )
    issues_d = validate_evaluation_document(
        bad_cap_d,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert "d_cap_exceeded_when_default_off:2.3" in issues_d

    # Negative 4: arithmetic & delta mismatches
    bad_math = copy.deepcopy(v250)
    bad_math["a_scale"]["score"] = 99.9
    bad_math["a_scale"]["delta_from_prior"] = 99.0
    bad_math["battlelines"][0]["score"] = 1.0
    bad_math["b_scale"]["battleline_count"] = 30
    issues_math = validate_evaluation_document(
        bad_math,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert any(i.startswith("a_scale_weighted_total_mismatch:") for i in issues_math)
    assert any(i.startswith("delta_from_prior_mismatch:") for i in issues_math)
    assert "battleline_sum_mismatch:1.1" in issues_math
    assert "domain_a_average_mismatch:D1" in issues_math
    assert "b_scale_battleline_count_mismatch" in issues_math

    # Negative 5: real git tag mismatch detection
    repo = tmp_path / "git-repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True
    )
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True
    )
    subprocess.run(["git", "-C", str(repo), "tag", "v2.5.0"], check=True)
    tag_issues = validate_evaluation_document(
        v250,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
        repo_root=repo,
        verify_git_tags=True,
    )
    assert "git_tag_commit_mismatch:v2.5.0" in tag_issues
    assert "git_tag_tree_mismatch:v2.5.0" in tag_issues

    # Negative 6: clean gate rejects domain_aggregate scope and empty battlelines
    bad_scope = copy.deepcopy(v250)
    bad_scope["battleline_breakdown_scope"] = "domain_aggregate"
    bad_scope["battlelines"] = []
    bad_scope["b_scale"] = {"generation_major": 2, "score": None}
    eval_path.write_text(json.dumps(bad_scope, indent=2), encoding="utf-8")
    scope_gate = _validate_release_candidate(
        dest, candidate_source=candidate_source, prior_stable_version="2.4.0"
    )
    assert scope_gate["ready"] is False
    assert "clean_gate_requires_full_41_battlelines" in scope_gate["issues"]

    # Negative 7: patch prior_stable_version resolves parent a.b.0 for delta check & rejects missing prior
    bad_delta_v250 = copy.deepcopy(v250)
    bad_delta_v250["a_scale"]["delta_from_prior"] = 999.0
    eval_path.write_text(json.dumps(bad_delta_v250, indent=2), encoding="utf-8")
    patch_prior_gate = _validate_release_candidate(
        dest, candidate_source=candidate_source, prior_stable_version="2.4.1"
    )
    assert patch_prior_gate["ready"] is False
    assert any(
        issue.startswith("delta_from_prior_mismatch:")
        for issue in patch_prior_gate["issues"]
    )

    eval_path.write_text(json.dumps(v250, indent=2), encoding="utf-8")
    missing_minor_prior = _validate_release_candidate(
        dest,
        candidate_source=candidate_source,
        prior_stable_version="2.4.99",
    )
    assert missing_minor_prior["ready"] is True
    missing_series_prior = _validate_release_candidate(
        dest,
        candidate_source=candidate_source,
        prior_stable_version="2.2.0",
    )
    assert missing_series_prior["ready"] is False
    assert missing_series_prior["issues"] == ["missing_prior_stable_evaluation:v2.2.0"]


def test_rubric_v1_enforces_stale_rubric_dual_stack_ci_and_kv_regression_caps(
    tmp_path: Path,
) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")

    candidate_source = {
        "git_commit": "1" * 40,
        "git_tree": "2" * 40,
        "git_dirty": False,
        "package_version": "2.5.0",
        "version_tag": "v2.5.0",
    }

    # 1. Reusing rubric_v0 on historical v2.4.0 or candidate v2.5.0+ is rejected as stale_rubric_version
    stale_v240 = copy.deepcopy(v240)
    stale_v240["rubric_version"] = "rubric_v0"
    assert "stale_rubric_version:rubric_v0:expected_rubric_v1" in validate_evaluation_document(
        stale_v240,
        horizon=horizon,
        expected_version="2.4.0",
    )

    stale_v250 = copy.deepcopy(v240)
    stale_v250["rubric_version"] = "rubric_v0"
    stale_v250["generation_status"] = "candidate"
    stale_v250["semver"] = {"major": 2, "minor": 5, "patch": 0}
    stale_v250["source"] = dict(candidate_source)
    stale_v250["a_scale"]["delta_from_prior"] = 0.0
    stale_issues = validate_evaluation_document(
        stale_v250,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert "stale_rubric_version:rubric_v0:expected_rubric_v1" in stale_issues

    # 2. Missing rubric_v1 flags on battlelines fail closed
    missing_flags_v250 = copy.deepcopy(stale_v250)
    missing_flags_v250["rubric_version"] = "rubric_v1"
    for row in missing_flags_v250["battlelines"]:
        row.pop("dual_stack_or_ci_over_budget", None)
        row.pop("kv_cache_or_control_tax_regression", None)
    _recompute_scales(missing_flags_v250, horizon, candidate_major=2)
    missing_flags_v250["a_scale"]["delta_from_prior"] = round(
        float(missing_flags_v250["a_scale"]["score"]) - float(v240["a_scale"]["score"]),
        1,
    )
    flag_issues = validate_evaluation_document(
        missing_flags_v250,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert "missing_dual_stack_or_ci_over_budget_flag:1.1" in flag_issues
    assert "missing_kv_cache_or_control_tax_regression_flag:1.1" in flag_issues

    # 3. B <= 16 cap enforced when dual_stack_or_ci_over_budget == True (e.g. 8.2 at B=23)
    #    and C <= 12 cap enforced when kv_cache_or_control_tax_regression == True (e.g. 2.1 at C=15)
    unclamped_v250 = copy.deepcopy(stale_v250)
    _upgrade_battlelines_to_rubric_v1(unclamped_v250)
    for row in unclamped_v250["battlelines"]:
        if row["id"] == "8.2":
            row["dual_stack_or_ci_over_budget"] = True
            row["dimensions"]["B"] = 23  # > 16
        if row["id"] == "2.1":
            row["kv_cache_or_control_tax_regression"] = True
            row["dimensions"]["C"] = 15  # > 12
    _recompute_scales(unclamped_v250, horizon, candidate_major=2)
    unclamped_v250["a_scale"]["delta_from_prior"] = round(
        float(unclamped_v250["a_scale"]["score"]) - float(v240["a_scale"]["score"]),
        1,
    )
    cap_issues = validate_evaluation_document(
        unclamped_v250,
        horizon=horizon,
        expected_version="2.5.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
    )
    assert "b_cap_exceeded_when_dual_stack_or_ci_over_budget:8.2" in cap_issues
    assert "c_cap_exceeded_when_kv_cache_or_control_tax_regression:2.1" in cap_issues

    # 4. Clamping B=16 on 8.2 and C=12 on 2.1 satisfies rubric_v1 cleanly
    clamped_v250 = copy.deepcopy(unclamped_v250)
    for row in clamped_v250["battlelines"]:
        if row["id"] == "8.2":
            row["dimensions"]["B"] = 16
        if row["id"] == "2.1":
            row["dimensions"]["C"] = 12
    _equip_v25_candidate_fields(clamped_v250, horizon, include_score_exception=True)
    _recompute_scales(clamped_v250, horizon, candidate_major=2)
    clamped_v250["a_scale"]["delta_from_prior"] = round(
        float(clamped_v250["a_scale"]["score"]) - float(v240["a_scale"]["score"]),
        1,
    )
    assert (
        validate_evaluation_document(
            clamped_v250,
            horizon=horizon,
            expected_version="2.5.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
        )
        == []
    )

    # 5. Archive parity drift in archive/rubrics/rubric_v0.json is caught by ledger tree check
    rubric_v0_file = dest / "archive" / "rubrics" / "rubric_v0.json"
    drifted = _load_json(rubric_v0_file)
    drifted["domain_weights"]["D5"] = 0.11
    drifted["domain_weights"]["D6"] = 0.11
    rubric_v0_file.write_text(json.dumps(drifted, indent=2), encoding="utf-8")
    drift_receipt = validate_evaluation_ledger_tree(dest)
    assert drift_receipt["ready"] is False
    assert drift_receipt["issues_by_file"]["archive/rubrics/rubric_v0.json"] == [
        "archived_rubric_parity_mismatch:rubric_v0"
    ]


def test_major_promotion_gate_and_version_regression_rejection(tmp_path: Path) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")

    with pytest.raises(ValueError, match="regresses behind prior stable"):
        classify_semver_transition("2.3.0", "2.4.0")

    v300_src = {
        "git_commit": "e" * 40,
        "git_tree": "f" * 40,
        "git_dirty": False,
        "package_version": "3.0.0",
        "version_tag": "v3.0.0",
    }
    v300 = copy.deepcopy(v240)
    v300["rubric_version"] = "rubric_v1"
    v300["generation_status"] = "candidate"
    v300["semver"] = {"major": 3, "minor": 0, "patch": 0}
    v300["source"] = dict(v300_src)
    target_gen3 = next(g for g in horizon["generations"] if g["major"] == 3)
    v300["battlelines"] = copy.deepcopy(target_gen3["target_battlelines"])
    v300["qualification_evidence"]["claims_net_benchmark_uplift"] = True
    _equip_v25_candidate_fields(v300, horizon, include_score_exception=False)
    _recompute_scales(v300, horizon, candidate_major=3)
    v300["a_scale"]["delta_from_prior"] = round(
        float(v300["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )

    gate_ids = [g["id"] for g in horizon["generations"][2]["exit_gates"]]
    v300["major_promotion_gate"] = {
        "from_major": 2,
        "to_major": 3,
        "breaking_migration_contract": {
            "verified": True,
            "doc": "docs/product/release-readiness.md",
        },
        "exit_gates": [
            {"id": gid, "met": True, "evidence_ref": f"proof:{gid}"}
            for gid in gate_ids
        ],
    }
    v300_path = dest / "history" / "v3.0.0.json"
    v300_path.write_text(json.dumps(v300, indent=2), encoding="utf-8")

    ok = _validate_release_candidate(
        dest, candidate_source=v300_src, prior_stable_version="2.4.0"
    )
    assert ok["ready"] is True
    assert ok["transition_kind"] == "major"
    assert ok["a_scale_score"] == 76.1
    assert ok["b_scale_score"] == 79.6

    bad_major = copy.deepcopy(v300)
    bad_major["major_promotion_gate"]["breaking_migration_contract"]["verified"] = False
    bad_major["major_promotion_gate"]["exit_gates"][1]["met"] = False
    bad_major["major_promotion_gate"]["exit_gates"][0]["evidence_ref"] = ""
    v300_path.write_text(json.dumps(bad_major, indent=2), encoding="utf-8")
    failed = _validate_release_candidate(
        dest, candidate_source=v300_src, prior_stable_version="2.4.0"
    )
    assert failed["ready"] is False
    assert "breaking_migration_contract_unverified" in failed["issues"]
    assert f"major_promotion_gate_unmet:{gate_ids[1]}" in failed["issues"]
    assert f"major_promotion_gate_missing_evidence:{gate_ids[0]}" in failed["issues"]

    # Negative 8: major transition enforces exit gates even when prior_stable_version is None
    no_prior_major = copy.deepcopy(v300)
    no_prior_major.pop("major_promotion_gate")
    v300_path.write_text(json.dumps(no_prior_major, indent=2), encoding="utf-8")
    unprotected_major = _validate_release_candidate(
        dest, candidate_source=v300_src, prior_stable_version=None
    )
    assert unprotected_major["ready"] is False
    assert unprotected_major["transition_kind"] == "major"
    assert "missing_major_promotion_gate" in unprotected_major["issues"]


def test_horizon_validation_rejects_bad_weights_or_battleline_count(tmp_path: Path) -> None:
    horizon = _load_json(EVAL_DIR / "horizon.json")
    v240 = _load_json(EVAL_DIR / "history" / "v2.4.0.json")

    bad_weights = copy.deepcopy(horizon)
    bad_weights["domains"][0]["weight"] = 0.99
    with pytest.raises(ValueError, match="weights must sum to 1.0"):
        validate_evaluation_document(v240, horizon=bad_weights, expected_version="2.4.0")

    bad_count = copy.deepcopy(horizon)
    bad_count["domains"][0]["battlelines"].pop()
    with pytest.raises(ValueError, match="must define 41 battlelines"):
        validate_evaluation_document(v240, horizon=bad_count, expected_version="2.4.0")


def test_release_commit_qualification_and_cli_integration_with_evaluations_dir(
    tmp_path: Path,
) -> None:
    import argparse

    dest = _copy_ledger_subset(tmp_path)
    repo = tmp_path / "pkg-repo"
    source = _init_candidate_repo(repo, "2.4.1")
    manifest = _valid_manifest_for_source(source)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # Programmatic integration
    receipt = build_exact_release_commit_qualification(
        manifest,
        observed_source=source,
        evaluations_dir=dest,
        prior_stable_version="2.4.0",
        repo_root=repo,
    )
    assert receipt["ready_for_release"] is True
    assert receipt["decision"] == "ready_for_owner_release"
    assert receipt["evaluation_gate"]["inherited_from"] == "v2.4.0"

    # CLI argparse + handler integration
    root_parser = argparse.ArgumentParser(prog="loopx")
    canary_sub = root_parser.add_subparsers(dest="subcommand")
    register_canary_release_qualification_command(
        canary_sub, lambda p: p.add_argument("--format", default="json")
    )
    args = root_parser.parse_args(
        [
            "release-qualification",
            "--manifest-json",
            str(manifest_path),
            "--repo-root",
            str(repo),
            "--evaluations-dir",
            str(dest),
            "--prior-stable-version",
            "2.4.0",
        ]
    )
    cli_payload = build_canary_release_qualification_payload(args)
    assert cli_payload["ok"] is True
    assert cli_payload["ready_for_release"] is True
    assert cli_payload["evaluation_gate"]["a_scale_score"] == 52.3

    # Failing evaluation gate blocks release readiness (both missing archive file + missing parent)
    broken_dest = tmp_path / "broken-eval"
    broken_dest.mkdir()
    (broken_dest / "horizon.json").write_text(
        (dest / "horizon.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (broken_dest / "history").mkdir()
    missing_archive_and_parent = build_exact_release_commit_qualification(
        manifest,
        observed_source=source,
        evaluations_dir=broken_dest,
        prior_stable_version="2.4.0",
    )
    assert missing_archive_and_parent["ready_for_release"] is False
    assert missing_archive_and_parent["decision"] == "hold_evaluation_gate_failed"
    assert missing_archive_and_parent["evaluation_gate"]["issues"] == [
        "missing_archived_rubric_file:rubric_v0",
        "missing_parent_evaluation:v2.4.0",
    ]

    (broken_dest / "archive" / "rubrics").mkdir(parents=True)
    (broken_dest / "archive" / "rubrics" / "rubric_v0.json").write_text(
        (dest / "archive" / "rubrics" / "rubric_v0.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    fail_receipt = build_exact_release_commit_qualification(
        manifest,
        observed_source=source,
        evaluations_dir=broken_dest,
        prior_stable_version="2.4.0",
    )
    assert fail_receipt["ready_for_release"] is False
    assert fail_receipt["decision"] == "hold_evaluation_gate_failed"
    assert fail_receipt["evaluation_gate"]["ready"] is False
    assert fail_receipt["evaluation_gate"]["issues"] == ["missing_parent_evaluation:v2.4.0"]


def _recompute_scales_from_archived_rubric(
    payload: dict[str, object],
    horizon: dict[str, object],
    archived_snap: dict[str, object],
    *,
    candidate_major: int,
) -> None:
    weights = {k: float(v) for k, v in archived_snap["domain_weights"].items()}
    tiers = {
        k: int(v)
        for k, v in archived_snap["battleline_target_generation_major"].items()
    }
    domain_lines = {
        str(d["id"]): [str(b["id"]) for b in d["battlelines"]]
        for d in horizon["domains"]
    }
    scores: dict[str, float] = {}
    for line in payload["battlelines"]:
        dims = line["dimensions"]
        score = round(sum(float(dims[k]) for k in ("A", "B", "C", "D")), 1)
        line["score"] = score
        scores[str(line["id"])] = score
    a_domains: dict[str, float] = {}
    b_domains: dict[str, float] = {}
    b_count = 0
    for did, ids in domain_lines.items():
        a_domains[did] = round(sum(scores[i] for i in ids) / len(ids), 1)
        core_ids = [i for i in ids if tiers[i] <= candidate_major]
        b_count += len(core_ids)
        b_domains[did] = round(sum(scores[i] for i in core_ids) / len(core_ids), 1)
    payload["a_scale"]["domain_scores"] = a_domains
    payload["a_scale"]["score"] = round(
        sum(a_domains[did] * weights[did] for did in weights), 1
    )
    payload["b_scale"] = {
        "generation_major": candidate_major,
        "battleline_count": b_count,
        "score": round(sum(b_domains[did] * weights[did] for did in weights), 1),
        "delta_from_prior": None,
        "domain_scores": b_domains,
    }


def _init_candidate_repo(repo: Path, version: str) -> dict[str, object]:
    (repo / "loopx").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.invalid"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test"], check=True
    )
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "loopx"\nversion = "{version}"\n', encoding="utf-8"
    )
    (repo / "loopx" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    subprocess.run(
        ["git", "-C", str(repo), "add", "pyproject.toml", "loopx/__init__.py"],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", f"release {version}"],
        check=True,
        capture_output=True,
    )
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    tree = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], text=True
    ).strip()
    return {
        "git_commit": commit,
        "git_tree": tree,
        "git_dirty": False,
        "package_version": version,
        "version_tag": f"v{version}",
    }


def _run_release_qualification_cli(
    *,
    manifest_path: Path,
    repo: Path,
    evaluations_dir: Path,
    prior_stable_version: str,
) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "canary",
            "release-qualification",
            "--manifest-json",
            str(manifest_path),
            "--repo-root",
            str(repo),
            "--evaluations-dir",
            str(evaluations_dir),
            "--prior-stable-version",
            prior_stable_version,
        ],
        cwd=str(REPO_ROOT),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    return proc.returncode, json.loads(proc.stdout)


def test_release_qualification_cli_rejects_archived_rubric_parity_drift(
    tmp_path: Path,
) -> None:
    dest = _copy_ledger_subset(tmp_path)
    repo = tmp_path / "patch-repo"
    source = _init_candidate_repo(repo, "2.4.1")
    manifest = _valid_manifest_for_source(source)
    manifest_path = tmp_path / "manifest-241.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # 1. Clean 2.4.1 patch qualification passes with exit code 0
    rc_clean, payload_clean = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.0",
    )
    assert rc_clean == 0
    assert payload_clean["ready_for_release"] is True
    assert payload_clean["decision"] == "ready_for_owner_release"

    # 2. Drifting archive/rubrics/rubric_v0.json alone fails 2.4.1 CLI qualification
    archive_v0_path = dest / "archive" / "rubrics" / "rubric_v0.json"
    clean_archive_text = archive_v0_path.read_text(encoding="utf-8")
    drifted_archive = _load_json(archive_v0_path)
    drifted_archive["domain_weights"]["D5"] = 0.11
    drifted_archive["domain_weights"]["D6"] = 0.11
    archive_v0_path.write_text(json.dumps(drifted_archive, indent=2), encoding="utf-8")

    rc_drift, payload_drift = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.0",
    )
    assert rc_drift == 1
    assert payload_drift["ready_for_release"] is False
    assert payload_drift["decision"] == "hold_evaluation_gate_failed"
    assert "archived_rubric_parity_mismatch:rubric_v0" in (
        payload_drift["evaluation_gate"]["issues"]
    )

    # 3. Restore disk archive, make v2.4.0's archived_assessments.rubric_v0 over-cap (C=20 without paired evidence),
    #    and relax horizon.json's archived rubric_v0 C-cap to 25.0: both parity mismatch
    #    AND disk-enforced archived_rubric_v0 C-cap violation must block release qualification!
    archive_v0_path.write_text(clean_archive_text, encoding="utf-8")
    horizon_path = dest / "horizon.json"
    horizon = _load_json(horizon_path)
    v240_path = dest / "history" / "v2.4.0.json"
    overcap_v240 = _load_json(v240_path)
    arch_v0_entry = overcap_v240["archived_assessments"]["rubric_v0"]
    for row in arch_v0_entry["battlelines"]:
        if row["id"] == "1.4":  # paired_public_evidence is False
            row["dimensions"]["C"] = 20
    _recompute_scales_from_archived_rubric(
        arch_v0_entry,
        horizon,
        horizon["archived_rubrics"]["rubric_v0"],
        candidate_major=2,
    )
    v240_path.write_text(json.dumps(overcap_v240, indent=2), encoding="utf-8")

    horizon["archived_rubrics"]["rubric_v0"]["anti_bloat_caps"][
        "c_without_paired_public_evidence_max"
    ] = 25.0
    horizon_path.write_text(json.dumps(horizon, indent=2), encoding="utf-8")

    rc_relaxed, payload_relaxed = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.0",
    )
    assert rc_relaxed == 1
    assert payload_relaxed["ready_for_release"] is False
    assert payload_relaxed["decision"] == "hold_evaluation_gate_failed"
    gate_issues = payload_relaxed["evaluation_gate"]["issues"]
    assert "archived_rubric_parity_mismatch:rubric_v0" in gate_issues
    assert "archived_rubric_v0:c_cap_exceeded_without_paired_evidence:1.4" in gate_issues

    # 4. Unknown rubric key or corrupted archived_assessments score on domain_aggregate also fails closed
    v013 = _load_json(EVAL_DIR / "history" / "v0.1.3.json")
    bad_arch = copy.deepcopy(v013)
    bad_arch["archived_assessments"]["rubric_v99"] = {"a_scale": v013["a_scale"]}
    bad_arch["archived_assessments"]["rubric_v0"]["a_scale"]["score"] = 99.9
    arch_issues = validate_evaluation_document(
        bad_arch,
        horizon=_load_json(EVAL_DIR / "horizon.json"),
        expected_version="0.1.3",
        enforce_clean_gate=False,
    )
    assert "unknown_archived_assessment_rubric:rubric_v99" in arch_issues
    assert any(
        item.startswith("archived_rubric_v0:a_scale_weighted_total_mismatch:")
        for item in arch_issues
    )

    stripped_v240 = _load_json(EVAL_DIR / "history" / "v2.4.0.json")
    stripped_v240["archived_assessments"]["rubric_v0"].pop("battlelines")
    assert "archived_rubric_v0:missing_battlelines_for_full_scope" in (
        validate_evaluation_document(
            stripped_v240,
            horizon=_load_json(EVAL_DIR / "horizon.json"),
            expected_version="2.4.0",
        )
    )


def test_series_rejects_premature_future_rubric_adoption(tmp_path: Path) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon_path = dest / "horizon.json"
    horizon = _load_json(horizon_path)
    v230 = _load_json(dest / "history" / "v2.3.0.json")
    v240_path = dest / "history" / "v2.4.0.json"

    # Stage an upcoming rubric_v2 effective from 2.6.0 while archiving rubric_v1 for 0.1.3..2.5.x
    rubric_v1_snapshot = {
        "schema_version": "loopx_commander_rubric_snapshot_v0",
        "rubric_version": "rubric_v1",
        "effective_from_series": "0.1.3",
        "frozen_note": "Archived rubric_v1 snapshot for 0.1.3..2.5.x.",
        "domain_weights": {d["id"]: d["weight"] for d in horizon["domains"]},
        "anti_bloat_caps": copy.deepcopy(horizon["anti_bloat_caps"]),
        "battleline_ids": [
            b["id"] for d in horizon["domains"] for b in d["battlelines"]
        ],
        "superseded_by": "rubric_v2",
        "superseded_from_series": "2.6.0",
        "battleline_target_generation_major": {
            b["id"]: b["target_generation_major"]
            for d in horizon["domains"]
            for b in d["battlelines"]
        },
    }
    horizon["rubric_version"] = "rubric_v2"
    horizon["effective_from_series"] = "2.6.0"
    horizon["archived_rubrics"]["rubric_v1"] = rubric_v1_snapshot
    horizon_path.write_text(json.dumps(horizon, indent=2), encoding="utf-8")
    (dest / "archive" / "rubrics" / "rubric_v1.json").write_text(
        json.dumps(rubric_v1_snapshot, indent=2), encoding="utf-8"
    )

    premature_v240 = _load_json(v240_path)
    premature_v240["rubric_version"] = "rubric_v2"
    v240_path.write_text(json.dumps(premature_v240, indent=2), encoding="utf-8")

    expected_issue = (
        "premature_rubric_version:rubric_v2:effective_from_2.6.0:expected_rubric_v1"
    )

    # 1. Direct v2.4.0 evaluation document & minor release gate reject premature rubric_v2
    doc_issues = validate_evaluation_document(
        premature_v240,
        horizon=horizon,
        expected_version="2.4.0",
        prior_evaluation=v230,
        evaluations_dir=dest,
    )
    assert expected_issue in doc_issues

    minor_gate = validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source=premature_v240["source"],
        prior_stable_version="2.3.0",
    )
    assert minor_gate["ready"] is False
    assert expected_issue in minor_gate["issues"]

    # 2. Inherited v2.4.1 patch qualification CLI rejects premature rubric_v2 parent
    repo = tmp_path / "patch-241-premature"
    source = _init_candidate_repo(repo, "2.4.1")
    manifest = _valid_manifest_for_source(source)
    manifest_path = tmp_path / "manifest-241-premature.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    rc, cli_payload = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.0",
    )
    assert rc == 1
    assert cli_payload["ready_for_release"] is False
    assert cli_payload["decision"] == "hold_evaluation_gate_failed"
    assert expected_issue in cli_payload["evaluation_gate"]["issues"]

    # 3. Full ledger tree audit also flags v2.4.0.json
    tree_receipt = validate_evaluation_ledger_tree(dest)
    assert tree_receipt["ready"] is False
    assert expected_issue in tree_receipt["issues_by_file"]["v2.4.0.json"]


def test_migrated_series_require_archived_assessments_while_native_v1_stays_exempt(
    tmp_path: Path,
) -> None:
    # 1. Both CLI counterfactuals (deleted key and empty mapping) fail closed on 2.4.1 patch gate
    for mode in ("deleted", "empty"):
        case_dir = tmp_path / f"case-{mode}"
        dest = _copy_ledger_subset(case_dir / "evals")
        v240_path = dest / "history" / "v2.4.0.json"
        v240_payload = _load_json(v240_path)
        if mode == "deleted":
            v240_payload.pop("archived_assessments", None)
        else:
            v240_payload["archived_assessments"] = {}
        v240_path.write_text(json.dumps(v240_payload, indent=2), encoding="utf-8")

        repo = case_dir / "patch-repo"
        source = _init_candidate_repo(repo, "2.4.1")
        manifest = _valid_manifest_for_source(source)
        manifest_path = case_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        rc, cli_payload = _run_release_qualification_cli(
            manifest_path=manifest_path,
            repo=repo,
            evaluations_dir=dest,
            prior_stable_version="2.4.0",
        )
        assert rc == 1
        assert cli_payload["ready_for_release"] is False
        assert cli_payload["decision"] == "hold_evaluation_gate_failed"
        assert (
            "missing_required_archived_assessment:rubric_v0"
            in cli_payload["evaluation_gate"]["issues"]
        )

    # 2. Ledger tree rejects stripped current.json while native 2.5.0+ rubric_v1 remains exempt
    dest = _copy_ledger_subset(tmp_path / "ledger-and-native")
    current_path = dest / "current.json"
    current_payload = _load_json(current_path)
    current_payload["archived_assessments"] = {}
    current_path.write_text(json.dumps(current_payload, indent=2), encoding="utf-8")
    tree_receipt = validate_evaluation_ledger_tree(dest)
    assert tree_receipt["ready"] is False
    assert (
        "missing_required_archived_assessment:rubric_v0"
        in tree_receipt["issues_by_file"]["current.json"]
    )

    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")
    native_v250 = copy.deepcopy(v240)
    native_v250.pop("archived_assessments", None)
    native_v250["rubric_version"] = "rubric_v1"
    native_v250["generation_status"] = "candidate"
    native_v250["semver"] = {"major": 2, "minor": 5, "patch": 0}
    candidate_source = {
        "git_commit": "3" * 40,
        "git_tree": "4" * 40,
        "git_dirty": False,
        "package_version": "2.5.0",
        "version_tag": "v2.5.0",
    }
    native_v250["source"] = dict(candidate_source)
    _equip_v25_candidate_fields(native_v250, horizon, include_score_exception=True)
    native_v250["a_scale"]["delta_from_prior"] = 0.0
    assert (
        validate_evaluation_document(
            native_v250,
            horizon=horizon,
            expected_version="2.5.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )


def _valid_held_out_attestation(*, candidate_core_sha: str) -> dict[str, object]:
    return {
        "schema_version": HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION,
        "pack_id": "loopx-verify-trees-l2-l3",
        "tier": "L2+L3",
        "candidate_core_sha": candidate_core_sha,
        "pinned_tree_sha": "7" * 40,
        "manifest_sha256": "8" * 64,
        "passed_count": 42,
        "failed_count": 0,
        "skipped_count": 1,
        "exit_code": 0,
        "generated_at": "2026-12-07T04:00:00Z",
        "attestation_sha256": "9" * 64,
    }


def test_held_out_verify_tree_attestation_and_b_cap_enforcement(tmp_path: Path) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")

    candidate_commit = "a" * 40
    candidate_source = {
        "git_commit": candidate_commit,
        "git_tree": "b" * 40,
        "git_dirty": False,
        "package_version": "2.6.0",
        "version_tag": "v2.6.0",
    }

    # Build a future rubric_v2 requiring held-out VerifyTree attestation for B > 16
    rubric_v1_snapshot = {
        "schema_version": "loopx_commander_rubric_snapshot_v0",
        "rubric_version": "rubric_v1",
        "effective_from_series": "0.1.3",
        "frozen_note": "Archived rubric_v1 snapshot for 0.1.3..2.5.x.",
        "domain_weights": {d["id"]: d["weight"] for d in horizon["domains"]},
        "anti_bloat_caps": copy.deepcopy(horizon["anti_bloat_caps"]),
        "battleline_ids": [
            b["id"] for d in horizon["domains"] for b in d["battlelines"]
        ],
        "superseded_by": "rubric_v2",
        "superseded_from_series": "2.6.0",
        "battleline_target_generation_major": {
            b["id"]: b["target_generation_major"]
            for d in horizon["domains"]
            for b in d["battlelines"]
        },
    }
    horizon_v2 = copy.deepcopy(horizon)
    horizon_v2["rubric_version"] = "rubric_v2"
    horizon_v2["effective_from_series"] = "2.6.0"
    horizon_v2["require_held_out_verify_tree_attestation"] = True
    horizon_v2["anti_bloat_caps"]["b_without_held_out_verify_tree_attestation_max"] = 16.0
    horizon_v2["archived_rubrics"]["rubric_v1"] = rubric_v1_snapshot
    (dest / "horizon.json").write_text(json.dumps(horizon_v2, indent=2), encoding="utf-8")
    (dest / "archive" / "rubrics" / "rubric_v1.json").write_text(
        json.dumps(rubric_v1_snapshot, indent=2), encoding="utf-8"
    )

    candidate = copy.deepcopy(v240)
    candidate.pop("archived_assessments", None)
    candidate["rubric_version"] = "rubric_v2"
    candidate["generation_status"] = "candidate"
    candidate["semver"] = {"major": 2, "minor": 6, "patch": 0}
    candidate["source"] = dict(candidate_source)
    for row in candidate["battlelines"]:
        if row["id"] == "8.2":
            row["dual_stack_or_ci_over_budget"] = False
            row["dimensions"]["B"] = 21  # > 16
    _equip_v25_candidate_fields(candidate, horizon_v2, include_score_exception=True)
    _recompute_scales(candidate, horizon_v2, candidate_major=2)
    candidate["a_scale"]["delta_from_prior"] = round(
        float(candidate["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )

    # 1. Valid held_out_verify_tree_attestation_v0 passes cleanly (top-level or qualification_evidence)
    valid_att = _valid_held_out_attestation(candidate_core_sha=candidate_commit)
    ok_flag, ok_issues = validate_held_out_verify_tree_attestation(
        valid_att, expected_commit=candidate_commit
    )
    assert ok_flag is True
    assert ok_issues == []

    attested_top = copy.deepcopy(candidate)
    attested_top["held_out_verify_tree_attestation"] = valid_att
    assert (
        validate_evaluation_document(
            attested_top,
            horizon=horizon_v2,
            expected_version="2.6.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )

    attested_nested = copy.deepcopy(candidate)
    attested_nested["qualification_evidence"]["held_out_verify_tree_attestation"] = valid_att
    assert (
        validate_evaluation_document(
            attested_nested,
            horizon=horizon_v2,
            expected_version="2.6.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )

    # 2. Missing attestation enforces B <= 16 cap on required rubric (8.2=21, 3.2=20, 3.3=17)
    missing_issues = validate_evaluation_document(
        candidate,
        horizon=horizon_v2,
        expected_version="2.6.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
        evaluations_dir=dest,
    )
    assert "b_cap_exceeded_without_held_out_verify_tree_attestation:8.2" in missing_issues
    assert "b_cap_exceeded_without_held_out_verify_tree_attestation:3.2" in missing_issues
    assert "b_cap_exceeded_without_held_out_verify_tree_attestation:3.3" in missing_issues

    # Unmounted contributor degrading cleanly to L0/L1 public baseline (all B <= 16) passes
    degraded = copy.deepcopy(candidate)
    for row in degraded["battlelines"]:
        if float(row["dimensions"]["B"]) > 16:
            row["dimensions"]["B"] = 16
    _recompute_scales(degraded, horizon_v2, candidate_major=2)
    degraded["a_scale"]["delta_from_prior"] = round(
        float(degraded["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )
    assert (
        validate_evaluation_document(
            degraded,
            horizon=horizon_v2,
            expected_version="2.6.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )

    # 3. Commit-SHA-mismatched attestation is non-qualifying (enforces B <= 16 without hard schema error)
    mismatch_att = _valid_held_out_attestation(candidate_core_sha="f" * 40)
    mismatch_ok, mismatch_att_issues = validate_held_out_verify_tree_attestation(
        mismatch_att, expected_commit=candidate_commit
    )
    assert mismatch_ok is False
    assert mismatch_att_issues == ["held_out_verify_tree_attestation_commit_mismatch"]

    mismatch_doc = copy.deepcopy(candidate)
    mismatch_doc["held_out_verify_tree_attestation"] = mismatch_att
    mismatch_issues = validate_evaluation_document(
        mismatch_doc,
        horizon=horizon_v2,
        expected_version="2.6.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
        evaluations_dir=dest,
    )
    assert "held_out_verify_tree_attestation_commit_mismatch" not in mismatch_issues
    assert "b_cap_exceeded_without_held_out_verify_tree_attestation:8.2" in mismatch_issues

    degraded_mismatch = copy.deepcopy(degraded)
    degraded_mismatch["held_out_verify_tree_attestation"] = mismatch_att
    assert (
        validate_evaluation_document(
            degraded_mismatch,
            horizon=horizon_v2,
            expected_version="2.6.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )

    # 4. Well-formed failing attestation (exit_code != 0 or failed_count > 0):
    #    - Preserved honestly as diagnostic evidence when all B <= 16 (public baseline fallback passes)
    #    - Rejects with b_cap_exceeded_without_held_out_verify_tree_attestation when any B > 16
    failing_att = _valid_held_out_attestation(candidate_core_sha=candidate_commit)
    failing_att["exit_code"] = 1
    failing_att["failed_count"] = 2
    fail_ok, fail_att_issues = validate_held_out_verify_tree_attestation(
        failing_att, expected_commit=candidate_commit
    )
    assert fail_ok is False
    assert fail_att_issues == ["held_out_verify_tree_attestation_failed"]

    degraded_failing = copy.deepcopy(degraded)
    degraded_failing["held_out_verify_tree_attestation"] = failing_att
    assert (
        validate_evaluation_document(
            degraded_failing,
            horizon=horizon_v2,
            expected_version="2.6.0",
            candidate_source=candidate_source,
            prior_evaluation=v240,
            evaluations_dir=dest,
        )
        == []
    )
    degraded_failing_path = dest / "history" / "v2.6.0.json"
    degraded_failing_path.write_text(
        json.dumps(degraded_failing, indent=2), encoding="utf-8"
    )
    degraded_failing_gate = validate_release_evaluation_gate(
        evaluations_dir=dest,
        candidate_source=candidate_source,
        prior_stable_version="2.4.0",
    )
    assert degraded_failing_gate["ready"] is True
    assert degraded_failing_gate["issues"] == []

    failing_doc = copy.deepcopy(candidate)
    failing_doc["held_out_verify_tree_attestation"] = failing_att
    failing_issues = validate_evaluation_document(
        failing_doc,
        horizon=horizon_v2,
        expected_version="2.6.0",
        candidate_source=candidate_source,
        prior_evaluation=v240,
        evaluations_dir=dest,
    )
    assert "held_out_verify_tree_attestation_failed" not in failing_issues
    assert "b_cap_exceeded_without_held_out_verify_tree_attestation:8.2" in failing_issues

    # 5. Private path / suites/... snippet / unexpected private field fails closed
    #    on BOTH passing and failing attestations, even when all B <= 16
    synthetic_users_path = "/" + "Users/example/loopx-verify-trees"
    synthetic_home_path = "/" + "home/example/loopx-verify-trees"
    synthetic_tmp_path = "/" + "tmp/private-run"
    for label, bad_patch in (
        ("local_users_path", {"pack_id": synthetic_users_path}),
        ("local_home_path", {"pack_id": synthetic_home_path}),
        ("local_tmp_path", {"tier": synthetic_tmp_path}),
        ("suites_snippet", {"pack_id": "suites/private/secret_case.py"}),
        ("unexpected_field", {"private_suite_note": "secret detail"}),
        ("bad_schema", {"schema_version": "unknown_v0"}),
        ("bad_manifest_sha", {"manifest_sha256": "deadbeef"}),
        ("negative_count", {"skipped_count": -1}),
    ):
        for outcome_label, outcome_patch in (
            ("passing", {"exit_code": 0, "failed_count": 0}),
            ("failing", {"exit_code": 1, "failed_count": 2}),
        ):
            bad_att = _valid_held_out_attestation(candidate_core_sha=candidate_commit)
            bad_att.update(outcome_patch)
            bad_att.update(bad_patch)
            ok, att_issues = validate_held_out_verify_tree_attestation(
                bad_att, expected_commit=candidate_commit
            )
            assert ok is False, f"expected {label} ({outcome_label}) to fail"
            assert att_issues, f"expected issues for {label} ({outcome_label})"
            capped_doc = copy.deepcopy(degraded)
            capped_doc["held_out_verify_tree_attestation"] = bad_att
            doc_issues = validate_evaluation_document(
                capped_doc,
                horizon=horizon_v2,
                expected_version="2.6.0",
                candidate_source=candidate_source,
                prior_evaluation=v240,
                evaluations_dir=dest,
            )
            assert doc_issues, f"expected capped doc to fail closed for {label} ({outcome_label})"
            assert "held_out_verify_tree_attestation_failed" not in doc_issues
            if label in {
                "local_users_path",
                "local_home_path",
                "local_tmp_path",
                "suites_snippet",
            }:
                assert "held_out_verify_tree_attestation_private_content" in att_issues
                assert "held_out_verify_tree_attestation_private_content" in doc_issues
            if label == "unexpected_field":
                assert (
                    "held_out_verify_tree_attestation_unexpected_fields:private_suite_note"
                    in att_issues
                )
                assert (
                    "held_out_verify_tree_attestation_unexpected_fields:private_suite_note"
                    in doc_issues
                )

    # 6. Horizon roadmap covers cross-repo VerifyTree isolation & open_protocol_core criteria
    live_horizon = _load_json(EVAL_DIR / "horizon.json")
    by_id = {
        line["id"]: line
        for domain in live_horizon["domains"]
        for line in domain["battlelines"]
    }
    assert "loopx-project/loopx-verify-trees" in by_id["3.2"]["name"]
    assert "loopx-verify-trees" in by_id["3.4"]["name"]
    assert "externalPackBindings" in by_id["8.1"]["name"]
    assert "externalPackBindings" in by_id["8.1"]["open_protocol_core_criteria"]
    assert "externalPackBindings" in by_id["8.4"]["open_protocol_core_criteria"]
    assert "held_out_verify_tree_attestation_v0" in by_id["8.2"]["name"]
    assert "held_out_verify_tree_attestation_v0" in by_id["8.2"]["future_candidate_scoring_criteria"]
    horizon_md = (EVAL_DIR / "horizon.md").read_text(encoding="utf-8")
    for token in (
        "loopx-project/loopx-verify-trees",
        "externalPackBindings",
        "held_out_verify_tree_attestation_v0",
    ):
        assert token in horizon_md


@pytest.mark.parametrize("field", ("manifest_sha256", "attestation_sha256"))
def test_held_out_verify_tree_attestation_enforces_canonical_bare_sha256(
    field: str,
) -> None:
    candidate_commit = "a" * 40
    mixed_lower = "0123456789abcdef" * 4

    valid = _valid_held_out_attestation(candidate_core_sha=candidate_commit)
    valid[field] = mixed_lower
    qualified, issues = validate_held_out_verify_tree_attestation(
        valid, expected_commit=candidate_commit
    )
    assert qualified is True
    assert issues == []

    invalid_values: tuple[object, ...] = (
        mixed_lower.upper(),
        f"sha256:{mixed_lower}",
        f" {mixed_lower} ",
        f"{mixed_lower}\n",
        mixed_lower[:-1],
        f"{mixed_lower}0",
        "g" * 64,
        "",
        None,
        123456,
    )
    for invalid in invalid_values:
        bad = _valid_held_out_attestation(candidate_core_sha=candidate_commit)
        bad[field] = invalid
        ok, bad_issues = validate_held_out_verify_tree_attestation(
            bad, expected_commit=candidate_commit
        )
        assert ok is False, f"expected {field}={invalid!r} to be rejected"
        assert f"held_out_verify_tree_attestation_invalid_{field}" in bad_issues


def test_rolling_main_context_auto_validation_catches_math_caps_paired_and_refs(
    tmp_path: Path,
) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    current = _load_json(dest / "current.json")

    # 1. Clean audited current.json passes automatic rolling_main_context validation
    assert (
        validate_evaluation_document(
            current,
            horizon=horizon,
            expected_version="2.4.0",
            evaluations_dir=dest,
        )
        == []
    )

    # 2. Tampering rolling_main_context catches arithmetic drift, boolean-only C>15,
    #    placeholder paired_evidence, 7.2 non-claim violation, bad SHA, and local paths
    broken = copy.deepcopy(current)
    broken["rolling_main_context"]["base_main_commit"] = "not-a-sha"
    cal = broken["rolling_main_context"]["rubric_v1_calibration"]
    cal["a_scale"] = 99.9
    cal["delta_vs_v240"] = 47.6
    for row in cal["battlelines"]:
        if row["id"] == "1.1":
            row["paired_public_evidence"] = True
            row["dimensions"]["C"] = 18
            row["score"] = sum(row["dimensions"].values())
        if row["id"] == "1.2":
            row["paired_public_evidence"] = True
            row["dimensions"]["C"] = 17
            row["score"] = sum(row["dimensions"].values())
            row["paired_evidence"] = {
                "baseline_ref": "v2.4.5",
                "treatment_ref": "v2.4.5",
                "metric": "m",
                "delta_summary": "+1",
                "artifact_ref": "v2.4.5",
            }
        if row["id"] == "7.2":
            row["paired_public_evidence"] = True
            row["dimensions"]["C"] = 16
            row["score"] = sum(row["dimensions"].values())
        if row["id"] == "1.3":
            row["evidence_refs"] = ["/" + "Users/private/secret.log"]
    (dest / "current.json").write_text(json.dumps(broken, indent=2), encoding="utf-8")

    tree = validate_evaluation_ledger_tree(dest)
    assert tree["ready"] is False
    issues = tree["issues_by_file"]["current.json"]
    assert "rolling_main_context:invalid_base_main_commit" in issues
    assert any(i.startswith("rolling_main_context:a_scale_weighted_total_mismatch:") for i in issues)
    assert "rolling_main_context:missing_verifiable_paired_evidence:1.1" in issues
    assert "rolling_main_context:invalid_verifiable_paired_evidence:1.2" in issues
    assert "rolling_main_context:benchmark_uplift_claim_inconsistent:7.2" in issues
    assert "rolling_main_context:invalid_evidence_refs:1.3" in issues


def _build_passing_v250_candidate(
    horizon: dict[str, object],
    v240: dict[str, object],
    candidate_source: dict[str, object],
) -> dict[str, object]:
    """Construct a v2.5.0 candidate that genuinely clears 59/68, D1-D6>=65, D7>=60, and all 8 guardrails."""
    target_gen3 = next(g for g in horizon["generations"] if g["major"] == 3)
    v250 = copy.deepcopy(v240)
    v250.pop("archived_assessments", None)
    v250["rubric_version"] = "rubric_v1"
    v250["generation_status"] = "candidate"
    v250["semver"] = {"major": 2, "minor": 5, "patch": 0}
    v250["source"] = dict(candidate_source)
    v250["qualification_evidence"]["claims_net_benchmark_uplift"] = True
    v250["battlelines"] = copy.deepcopy(target_gen3["target_battlelines"])
    _equip_v25_candidate_fields(v250, horizon, include_score_exception=False)
    _recompute_scales(v250, horizon, candidate_major=2)
    v250["a_scale"]["delta_from_prior"] = round(
        float(v250["a_scale"]["score"]) - float(v240["a_scale"]["score"]), 1
    )
    return v250


def test_formal_policy_and_score_waiver_boundaries(tmp_path: Path) -> None:
    dest = _copy_ledger_subset(tmp_path)
    policy_path = dest / "horizon.json"
    horizon = _load_json(policy_path)
    v240 = _load_json(dest / "history" / "v2.4.0.json")
    repo = tmp_path / "candidate"
    source = _init_candidate_repo(repo, "2.5.0")
    manifest = _valid_manifest_for_source(source)
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    candidate_path = dest / "history" / "v2.5.0.json"

    def check(doc, expected_issue=None):
        candidate_path.write_text(json.dumps(doc), encoding="utf-8")
        rc, payload = _run_release_qualification_cli(
            manifest_path=manifest_path, repo=repo, evaluations_dir=dest,
            prior_stable_version="2.4.5",
        )
        assert rc == int(expected_issue is not None), payload
        assert payload["ready_for_release"] is (expected_issue is None)
        if expected_issue:
            assert expected_issue in payload["evaluation_gate"]["issues"]

    candidate = _build_passing_v250_candidate(horizon, v240, source)
    candidate["release_guardrails"]["unresolved_p0_count"] = 1
    missing = copy.deepcopy(horizon)
    missing.pop("minor_release_guardrails")
    policy_path.write_text(json.dumps(missing), encoding="utf-8")
    assert validate_evaluation_document(v240, horizon=missing, expected_version="2.4.0") == []
    check(candidate, "missing_minor_release_guardrails")
    candidate["release_guardrails"]["unresolved_p0_count"] = 0
    check(candidate, "missing_minor_release_guardrails")
    delayed = copy.deepcopy(horizon)
    delayed["minor_release_guardrails"]["effective_from_series"] = "2.6.0"
    policy_path.write_text(json.dumps(delayed), encoding="utf-8")
    check(candidate, "inactive_minor_release_guardrails")
    partial = copy.deepcopy(horizon)
    omitted = "zero_authority_bypass_and_cross_session_leak"
    partial["minor_release_guardrails"]["non_offsettable_guardrails"].remove(omitted)
    policy_path.write_text(json.dumps(partial), encoding="utf-8")
    check(candidate, f"incomplete_minor_release_guardrails:{omitted}")
    policy_path.write_text(json.dumps(horizon), encoding="utf-8")
    check(candidate)
    diagnostic = build_exact_release_commit_qualification(
        manifest, observed_source=source, evaluations_dir=dest, repo_root=repo,
        prior_stable_version="2.4.5", diagnostic_only=True,
    )
    assert diagnostic["evaluation_gate"]["ready"] is True
    assert diagnostic["ready_for_release"] is False
    assert diagnostic["decision"] == "diagnostic_only_not_for_release"

    low = copy.deepcopy(v240)
    low.pop("archived_assessments", None)
    low.update(generation_status="candidate", semver=candidate["semver"], source=source)
    low["a_scale"]["delta_from_prior"] = 0.0
    _equip_v25_candidate_fields(low, horizon)
    check(low)
    for expiry in ("2.4.5", "2.5.0", "invalid"):
        low["admission_exception"]["expires_at_version"] = expiry
        check(low, "invalid_admission_exception")
    low["admission_exception"]["expires_at_version"] = "2.10.0"
    check(low)
    low["release_guardrails"]["unresolved_p0_count"] = 1
    check(low, "unresolved_p0_blocker")


def test_v250_formal_release_mandatory_gate_cli_and_non_offsettable_guardrails(
    tmp_path: Path,
) -> None:
    dest = _copy_ledger_subset(tmp_path)
    horizon = _load_json(dest / "horizon.json")
    v240 = _load_json(dest / "history" / "v2.4.0.json")

    repo = tmp_path / "repo-v250"
    source = _init_candidate_repo(repo, "2.5.0")
    manifest = _valid_manifest_for_source(source)
    manifest_path = tmp_path / "manifest-250.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    # 1. Omitting --evaluations-dir on v2.5.0 Minor FAILS CLOSED (cannot silently pass!)
    omitted_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "canary",
            "release-qualification",
            "--manifest-json",
            str(manifest_path),
            "--repo-root",
            str(repo),
        ],
        cwd=str(REPO_ROOT),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert omitted_proc.returncode == 1
    omitted_payload = json.loads(omitted_proc.stdout)
    assert omitted_payload["ready_for_release"] is False
    assert omitted_payload["decision"] == "hold_evaluation_gate_failed"
    assert "missing_evaluations_dir_for_formal_release" in omitted_payload["evaluation_gate"]["issues"]
    assert "missing_prior_stable_version_for_formal_release" in omitted_payload["evaluation_gate"]["issues"]

    # 2. --diagnostic-only preserves non-release inspection without certifying release readiness
    diag_receipt = build_exact_release_commit_qualification(
        manifest,
        observed_source=source,
        diagnostic_only=True,
    )
    assert diag_receipt["diagnostic_only"] is True
    assert diag_receipt["ready_for_release"] is False
    assert diag_receipt["decision"] == "diagnostic_only_not_for_release"

    # 3. Supplying --evaluations-dir WITHOUT --prior-stable-version on v2.5.0 FAILS CLOSED
    v250 = _build_passing_v250_candidate(horizon, v240, source)
    v250_path = dest / "history" / "v2.5.0.json"
    v250_path.write_text(json.dumps(v250, indent=2), encoding="utf-8")
    no_prior = build_exact_release_commit_qualification(
        manifest,
        observed_source=source,
        evaluations_dir=dest,
        prior_stable_version=None,
        repo_root=repo,
    )
    assert no_prior["ready_for_release"] is False
    assert "missing_prior_stable_version_for_formal_release" in no_prior["evaluation_gate"]["issues"]

    # 4. Complete passing v2.5.0 candidate passes CLI end-to-end, AND v2.5.1 patch inherits v2.5.0
    rc_ok, payload_ok = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.5",
    )
    assert rc_ok == 0, payload_ok
    assert payload_ok["ready_for_release"] is True
    assert payload_ok["decision"] == "ready_for_owner_release"

    patch_repo = tmp_path / "repo-v251"
    patch_source = _init_candidate_repo(patch_repo, "2.5.1")
    patch_manifest = tmp_path / "manifest-251.json"
    patch_manifest.write_text(
        json.dumps(_valid_manifest_for_source(patch_source), indent=2), encoding="utf-8"
    )
    rc_patch, payload_patch = _run_release_qualification_cli(
        manifest_path=patch_manifest,
        repo=patch_repo,
        evaluations_dir=dest,
        prior_stable_version="2.5.0",
    )
    assert rc_patch == 0, payload_patch
    assert payload_patch["ready_for_release"] is True
    assert payload_patch["evaluation_gate"]["inherited_from"] == "v2.5.0"

    # 5. Forged git_tree / wrong version fails closed
    forged = copy.deepcopy(v250)
    forged["source"]["git_tree"] = "0" * 40
    v250_path.write_text(json.dumps(forged, indent=2), encoding="utf-8")
    rc_forged, payload_forged = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.5",
    )
    assert rc_forged == 1
    assert "candidate_source_mismatch:git_tree" in payload_forged["evaluation_gate"]["issues"]

    # 6. Score below 59/68 or D2<65 or D7<60 fails closed without owner-approved admission_exception
    low_score = copy.deepcopy(v240)
    low_score.pop("archived_assessments", None)
    low_score["generation_status"] = "candidate"
    low_score["semver"] = {"major": 2, "minor": 5, "patch": 0}
    low_score["source"] = dict(source)
    _equip_v25_candidate_fields(low_score, horizon, include_score_exception=False)
    low_score["a_scale"]["delta_from_prior"] = 0.0
    v250_path.write_text(json.dumps(low_score, indent=2), encoding="utf-8")
    rc_low, payload_low = _run_release_qualification_cli(
        manifest_path=manifest_path,
        repo=repo,
        evaluations_dir=dest,
        prior_stable_version="2.4.5",
    )
    assert rc_low == 1
    low_issues = payload_low["evaluation_gate"]["issues"]
    assert any(i.startswith("a_scale_below_admission_floor:") for i in low_issues)
    assert any(i.startswith("b_scale_below_admission_floor:") for i in low_issues)
    assert "domain_b_below_admission_floor:D2:min_65.0" in low_issues
    assert "domain_b_below_admission_floor:D7:min_60.0" in low_issues

    # 7. NON-OFFSETTABLE GUARDRAILS: High scores (76.1/80.8) + admission_exception STILL FAIL CLOSED
    #    on unresolved P0, unresolved core P1, unmet guardrail, or missing guardrail evidence!
    for label, mutator, expected_issue in (
        (
            "unresolved_p0",
            lambda doc: doc["release_guardrails"].__setitem__("unresolved_p0_count", 1),
            "unresolved_p0_blocker",
        ),
        (
            "unresolved_core_p1",
            lambda doc: doc["release_guardrails"].__setitem__("unresolved_core_p1_count", 1),
            "unresolved_core_p1_blocker",
        ),
        (
            "unmet_workbench_packaged",
            lambda doc: doc["release_guardrails"]["checks"]["independent_workbench_packaged_verification"].__setitem__("met", False),
            "release_guardrail_unmet:independent_workbench_packaged_verification",
        ),
        (
            "missing_upgrade_evidence",
            lambda doc: doc["release_guardrails"]["checks"]["upgrade_rollback_and_consecutive_upgrade_from_v245"].__setitem__("evidence_ref", ""),
            "release_guardrail_missing_evidence:upgrade_rollback_and_consecutive_upgrade_from_v245",
        ),
        (
            "boolean_only_paired_bypass",
            lambda doc: doc["battlelines"][0].pop("paired_evidence", None),
            "missing_verifiable_paired_evidence:1.1",
        ),
        (
            "benchmark_72_missing_tau_b",
            lambda doc: next(r for r in doc["battlelines"] if r["id"] == "7.2")["paired_evidence"].__setitem__("quiescent_tau_b", False),
            "invalid_verifiable_paired_evidence:7.2",
        ),
    ):
        bad_doc = copy.deepcopy(v250)
        bad_doc["admission_exception"] = {
            "approved_by_owner": True,
            "reason": "Score exception must never waive safety/journey guardrails.",
            "remediation_ref": "docs/product/release-readiness.md",
            "expires_at_version": "2.6.0",
        }
        mutator(bad_doc)
        v250_path.write_text(json.dumps(bad_doc, indent=2), encoding="utf-8")
        rc_bad, payload_bad = _run_release_qualification_cli(
            manifest_path=manifest_path,
            repo=repo,
            evaluations_dir=dest,
            prior_stable_version="2.4.5",
        )
        assert rc_bad == 1, f"expected {label} to fail closed"
        assert payload_bad["ready_for_release"] is False
        assert expected_issue in payload_bad["evaluation_gate"]["issues"], (
            label,
            payload_bad["evaluation_gate"]["issues"],
        )
