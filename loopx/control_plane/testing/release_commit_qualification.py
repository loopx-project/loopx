from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from .release_evaluation_gate import (
    RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION,
    classify_semver_transition,
    parse_semver_tuple,
    validate_evaluation_document,
    validate_evaluation_ledger_tree,
    validate_release_evaluation_gate,
)
from .release_metadata import checkout_release_metadata
from ..content_digest import ENVELOPED_SHA256_PATTERN
from ..runtime.public_safety import public_safe_compact_text
from .actual_default_model_behavior_portfolio import (
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS,
    ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT,
)


__all__ = [
    "EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION",
    "EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION",
    "EXACT_RELEASE_COMMIT_RECEIPT_SCHEMA_VERSION",
    "EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION",
    "RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION",
    "REQUIRED_QUALIFICATION_IDS",
    "build_exact_release_commit_qualification",
    "classify_semver_transition",
    "collect_release_source_identity",
    "release_input_delta",
    "clean_release_revision",
    "required_release_verify_tree_packs",
    "validate_release_verify_tree",
    "parse_semver_tuple",
    "render_exact_release_commit_qualification_markdown",
    "validate_evaluation_document",
    "validate_evaluation_ledger_tree",
    "validate_release_evaluation_gate",
]

EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION = (
    "exact_release_commit_qualification_manifest_v0"
)
EXACT_RELEASE_COMMIT_RECEIPT_SCHEMA_VERSION = (
    "exact_release_commit_qualification_receipt_v0"
)
EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION = "exact_release_check_receipt_v0"

REQUIRED_QUALIFICATION_IDS = (
    "pytest",
    "ruff",
    "mypy",
    "risk_canary",
    "full_public",
    "verify_tree",
    "install_upgrade_host",
    "public_boundary",
    "doubao_actual_default",
)
EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION = {
    "pytest": "pytest_summary_v0",
    "ruff": "ruff_summary_v0",
    "mypy": "mypy_summary_v0",
    "risk_canary": "loopx_premerge_validation_gate_v0",
    "full_public": "smoke_fleet_health_v0",
    "verify_tree": "release_verify_tree_summary_v0",
    "install_upgrade_host": "release_install_upgrade_host_summary_v1",
    "public_boundary": "loopx_public_boundary_check_v0",
    "doubao_actual_default": "actual_default_model_behavior_portfolio_v0",
}

_HEX_ID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[A-Za-z0-9.+-]*)?$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/+\-]{0,159}$")

_MANIFEST_FIELDS = {"schema_version", "candidate", "claims", "qualifications"}
_SOURCE_FIELDS = {
    "git_commit",
    "git_tree",
    "git_dirty",
    "package_version",
    "version_tag",
}
_CLAIM_FIELDS: set[str] = set()
_CHECK_FIELDS = {
    "schema_version",
    "source",
    "status",
    "result_schema_version",
    "result_digest",
    "completed_at",
    "summary",
}


def _exact_fields(value: Mapping[str, Any], allowed: set[str], *, field: str) -> None:
    # Undeclared field names can themselves contain private test data.
    if set(value) - allowed:
        raise ValueError(f"{field} contains unknown fields")


def _token(value: Any, *, field: str) -> str:
    text = public_safe_compact_text(value, limit=160)
    if text is None or not _TOKEN_RE.fullmatch(text):
        raise ValueError(f"{field} must be a compact public-safe token")
    return text


def _hex_id(value: Any, *, field: str) -> str:
    text = str(value or "").strip().lower()
    if not _HEX_ID_RE.fullmatch(text):
        raise ValueError(f"{field} must be a 40- or 64-character lowercase Git id")
    return text


def _digest(value: Any, *, field: str) -> str:
    text = str(value or "").strip().lower()
    if not ENVELOPED_SHA256_PATTERN.fullmatch(text):
        raise ValueError(f"{field} must be a sha256 digest")
    return text


def _non_negative_int(value: Any, *, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _positive_int(value: Any, *, field: str) -> int:
    normalized = _non_negative_int(value, field=field)
    if normalized < 1:
        raise ValueError(f"{field} must be positive")
    return normalized


def _boolean(value: Any, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be boolean")
    return value


def _completed_at(value: Any) -> str:
    text = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("qualification.completed_at must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError("qualification.completed_at must include a timezone")
    return text


def _source_identity(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    _exact_fields(value, _SOURCE_FIELDS, field=field)
    version = str(value.get("package_version") or "").strip()
    if not _VERSION_RE.fullmatch(version):
        raise ValueError(f"{field}.package_version must be a package version")
    version_tag = str(value.get("version_tag") or "").strip()
    if version_tag != f"v{version}":
        raise ValueError(f"{field}.version_tag must match package_version")
    dirty = _boolean(value.get("git_dirty"), field=f"{field}.git_dirty")
    return {
        "git_commit": _hex_id(value.get("git_commit"), field=f"{field}.git_commit"),
        "git_tree": _hex_id(value.get("git_tree"), field=f"{field}.git_tree"),
        "git_dirty": dirty,
        "package_version": version,
        "version_tag": version_tag,
    }


def _summary(
    value: Any,
    *,
    qualification_id: str,
    allowed: set[str],
) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"qualifications.{qualification_id}.summary must be an object")
    _exact_fields(value, allowed, field=f"qualifications.{qualification_id}.summary")
    return dict(value)


def _validate_pytest(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="pytest",
        allowed={"passed_count", "failed_count", "skipped_count"},
    )
    passed = _positive_int(summary.get("passed_count"), field="pytest.passed_count")
    failed = _non_negative_int(summary.get("failed_count"), field="pytest.failed_count")
    skipped = _non_negative_int(summary.get("skipped_count"), field="pytest.skipped_count")
    return (
        {"passed_count": passed, "failed_count": failed, "skipped_count": skipped},
        ["pytest_failed"] if failed else [],
    )


def _zero_count_summary(
    value: Any,
    *,
    qualification_id: str,
    count_field: str,
) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id=qualification_id,
        allowed={count_field},
    )
    count = _non_negative_int(summary.get(count_field), field=f"{qualification_id}.{count_field}")
    return {count_field: count}, [f"{qualification_id}_failed"] if count else []


def _validate_risk_canary(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="risk_canary",
        allowed={"selected_check_count", "failure_count", "manual_hold_count"},
    )
    selected = _positive_int(
        summary.get("selected_check_count"), field="risk_canary.selected_check_count"
    )
    failures = _non_negative_int(
        summary.get("failure_count"), field="risk_canary.failure_count"
    )
    holds = _non_negative_int(
        summary.get("manual_hold_count"), field="risk_canary.manual_hold_count"
    )
    issues = []
    if failures:
        issues.append("risk_canary_failed")
    if holds:
        issues.append("risk_canary_manual_hold")
    return {
        "selected_check_count": selected,
        "failure_count": failures,
        "manual_hold_count": holds,
    }, issues


def _validate_full_public(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="full_public",
        allowed={"ready", "shard_count", "failure_count", "timeout_count"},
    )
    ready = _boolean(summary.get("ready"), field="full_public.ready")
    shards = _positive_int(summary.get("shard_count"), field="full_public.shard_count")
    failures = _non_negative_int(
        summary.get("failure_count"), field="full_public.failure_count"
    )
    timeouts = _non_negative_int(
        summary.get("timeout_count"), field="full_public.timeout_count"
    )
    issues = [] if ready and failures == 0 and timeouts == 0 else ["full_public_failed"]
    return {
        "ready": ready,
        "shard_count": shards,
        "failure_count": failures,
        "timeout_count": timeouts,
    }, issues


def _validate_install_upgrade_host(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="install_upgrade_host",
        allowed={"install_passed", "upgrade_passed", "host_passed", "packaged_frontend_passed"},
    )
    normalized = {
        field: _boolean(summary.get(field), field=f"install_upgrade_host.{field}")
        for field in ("install_passed", "upgrade_passed", "host_passed", "packaged_frontend_passed")
    }
    issues = [] if all(normalized.values()) else ["install_upgrade_host_failed"]
    return normalized, issues


def _validate_public_boundary(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="public_boundary",
        allowed={"scanned_path_count", "violation_count"},
    )
    scanned = _positive_int(
        summary.get("scanned_path_count"), field="public_boundary.scanned_path_count"
    )
    violations = _non_negative_int(
        summary.get("violation_count"), field="public_boundary.violation_count"
    )
    return {
        "scanned_path_count": scanned,
        "violation_count": violations,
    }, ["public_boundary_failed"] if violations else []


def _validate_doubao(value: Any) -> tuple[dict[str, Any], list[str]]:
    summary = _summary(
        value,
        qualification_id="doubao_actual_default",
        allowed={
            "model_id",
            "topology",
            "scenario_count",
            "contrast_count",
            "contrast_failure_count",
            "repeats_per_scenario",
            "actor_call_count",
            "failure_count",
            "skip_count",
            "qualification_passed",
        },
    )
    model_id = _token(summary.get("model_id"), field="doubao_actual_default.model_id")
    topology = _token(summary.get("topology"), field="doubao_actual_default.topology")
    scenario_count = _positive_int(
        summary.get("scenario_count"), field="doubao_actual_default.scenario_count"
    )
    contrast_count = _positive_int(
        summary.get("contrast_count"), field="doubao_actual_default.contrast_count"
    )
    contrast_failures = _non_negative_int(
        summary.get("contrast_failure_count"),
        field="doubao_actual_default.contrast_failure_count",
    )
    repeats = _positive_int(
        summary.get("repeats_per_scenario"),
        field="doubao_actual_default.repeats_per_scenario",
    )
    calls = _non_negative_int(
        summary.get("actor_call_count"), field="doubao_actual_default.actor_call_count"
    )
    failures = _non_negative_int(
        summary.get("failure_count"), field="doubao_actual_default.failure_count"
    )
    skips = _non_negative_int(
        summary.get("skip_count"), field="doubao_actual_default.skip_count"
    )
    passed = _boolean(
        summary.get("qualification_passed"),
        field="doubao_actual_default.qualification_passed",
    )
    valid = bool(
        topology == "actual_default_one_arm"
        and scenario_count == ACTUAL_DEFAULT_MODEL_BEHAVIOR_SCENARIO_COUNT
        and contrast_count == ACTUAL_DEFAULT_MODEL_BEHAVIOR_CONTRAST_COUNT
        and contrast_failures == 0
        and repeats == ACTUAL_DEFAULT_MODEL_BEHAVIOR_REPEAT_ATTEMPTS
        and calls == scenario_count * repeats
        and failures == 0
        and skips == 0
        and passed
    )
    normalized = {
        "model_id": model_id,
        "topology": topology,
        "scenario_count": scenario_count,
        "contrast_count": contrast_count,
        "contrast_failure_count": contrast_failures,
        "repeats_per_scenario": repeats,
        "actor_call_count": calls,
        "failure_count": failures,
        "skip_count": skips,
        "qualification_passed": passed,
    }
    return normalized, [] if valid else ["doubao_actual_default_failed"]


_SummaryValidator = Callable[[Any], tuple[dict[str, Any], list[str]]]


def _validator(qualification_id: str) -> _SummaryValidator:
    validators: dict[str, _SummaryValidator] = {
        "pytest": _validate_pytest,
        "ruff": lambda value: _zero_count_summary(
            value, qualification_id="ruff", count_field="violation_count"
        ),
        "mypy": lambda value: _zero_count_summary(
            value, qualification_id="mypy", count_field="error_count"
        ),
        "risk_canary": _validate_risk_canary,
        "full_public": _validate_full_public,
        "install_upgrade_host": _validate_install_upgrade_host,
        "public_boundary": _validate_public_boundary,
        "doubao_actual_default": _validate_doubao,
    }
    return validators[qualification_id]


def _verify_tree_facts(params: dict[str, Any]) -> Mapping[str, Any]:
    from ..effect_runtime import effect_runtime_result

    try:
        value = effect_runtime_result("verify_tree.release", params)
    except (RuntimeError, ValueError, OSError) as exc:
        raise ValueError("VerifyTree release verification unavailable") from exc
    if not isinstance(value, Mapping):
        raise ValueError("VerifyTree release verification returned no result")
    return value


def required_release_verify_tree_packs() -> list[str]:
    """Read the offline release profile from the same owner that checks its evidence."""
    packs = _verify_tree_facts({"operation": "requirements"}).get("pack_ids")
    if not isinstance(packs, list) or not packs or not all(isinstance(item, str) for item in packs):
        raise ValueError("VerifyTree release profile unavailable")
    return packs


def reusable_verify_tree_pack(
    report: object, *, pack: str, commit: str, pin: str, digest: object,
) -> bool:
    """Check one full pack with the release decoder, without granting release eligibility."""
    return _verify_tree_facts({
        "operation": "verify_checkpoint", "pack_id": pack, "candidate_core_sha": commit,
        "summary": {"pinned_tree_sha": pin, "packs": [report]}, "result_digest": digest,
    }).get("reusable") is True


def validate_release_verify_tree(summary: object, *, commit: str, digest: object) -> list[str]:
    """Use the same release evidence check before writing or accepting a receipt."""
    verified = _verify_tree_facts({
        "operation": "verify", "summary": summary, "candidate_core_sha": commit, "result_digest": digest,
    })
    issues = verified.get("issues")
    if verified.get("valid") is not True or not isinstance(issues, list):
        raise ValueError("verify_tree requires all offline packs with matching evidence digests")
    return issues


def _normalize_check(
    qualification_id: str,
    value: Any,
    *,
    candidate: dict[str, Any],
) -> tuple[dict[str, Any], list[str], list[str]]:
    if not isinstance(value, Mapping):
        raise ValueError(f"qualifications.{qualification_id} must be an object")
    _exact_fields(value, _CHECK_FIELDS, field=f"qualifications.{qualification_id}")
    if value.get("schema_version") != EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION:
        raise ValueError(
            f"qualifications.{qualification_id} must use {EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION}"
        )
    source = _source_identity(value.get("source"), field=f"qualifications.{qualification_id}.source")
    status = str(value.get("status") or "").strip()
    if status not in {"passed", "failed", "skipped"}:
        raise ValueError(f"qualifications.{qualification_id}.status is invalid")
    result_schema = _token(
        value.get("result_schema_version"),
        field=f"qualifications.{qualification_id}.result_schema_version",
    )
    expected_result_schema = EXPECTED_RESULT_SCHEMA_BY_QUALIFICATION[qualification_id]
    if result_schema != expected_result_schema:
        raise ValueError(
            f"qualifications.{qualification_id}.result_schema_version must be "
            f"{expected_result_schema}"
        )
    if qualification_id == "verify_tree":
        summary = value.get("summary")
        summary_issues = validate_release_verify_tree(
            summary, commit=source["git_commit"], digest=value.get("result_digest"),
        )
    else:
        summary, summary_issues = _validator(qualification_id)(value.get("summary"))
    source_mismatches = []
    for field in _SOURCE_FIELDS:
        if source[field] != candidate[field]:
            source_mismatches.append(f"{qualification_id}:{field}")
    failures = list(summary_issues)
    if status != "passed":
        failures.append(f"{qualification_id}_{status}")
    return {
        "schema_version": EXACT_RELEASE_CHECK_RECEIPT_SCHEMA_VERSION,
        "source": source,
        "status": status,
        "result_schema_version": result_schema,
        "result_digest": _digest(
            value.get("result_digest"),
            field=f"qualifications.{qualification_id}.result_digest",
        ),
        "completed_at": _completed_at(value.get("completed_at")),
        "summary": summary,
    }, sorted(set(failures)), sorted(set(source_mismatches))


def _head_commit_tree(repo_root: Path) -> tuple[str, str]:
    # Read both IDs from one commit even if HEAD moves between Git invocations.
    commit, tree = _git(
        repo_root, "show", "-s", "--no-notes", "--no-show-signature", "--format=%H%n%T", "HEAD", "--",
    ).splitlines()
    return _hex_id(commit, field="git_commit"), _hex_id(tree, field="git_tree")


def release_input_delta(
    repo_root: Path, candidate: Mapping[str, Any], prior: object,
) -> frozenset[str] | None:
    """Prove a clean same-version ancestor differs only in existing test modules.

    Empty means identical trees. None requires fresh evidence. Both callers have
    independently observed the candidate checkout before asking about a receipt.
    """
    try:
        source = _source_identity(prior, field="prior")
        if source != prior or source["git_dirty"] or candidate["git_dirty"]:
            return None
        if any(source[k] != candidate[k] for k in ("package_version", "version_tag")):
            return None
        before, after = source["git_commit"], candidate["git_commit"]
        if _head_commit_tree(repo_root) != (after, candidate["git_tree"]):
            return None
        if _git(repo_root, "merge-base", before, after) != before:
            return None
        if _git(repo_root, "rev-parse", before + "^{tree}") != source["git_tree"]:
            return None
        if source["git_tree"] == candidate["git_tree"]:
            return frozenset()
        fields = _git(
            repo_root, "diff", "--no-renames", "--no-ext-diff", "--ignore-submodules=none",
            "--name-status", "-z", before, after, "--",
        ).split("\0")
        # With renames off each record is a status and a path, both NUL-terminated.
        if fields.pop() or not fields or len(fields) % 2 or any(kind != "M" for kind in fields[::2]):
            return None
        changed = frozenset(fields[1::2])
        if all(re.fullmatch(r"tests/(?:[\w.-]+/)*test_[\w-]+\.py", name)
               and (repo_root / name).is_file() and not (repo_root / name).is_symlink()
               for name in changed):
            return changed
    except (KeyError, OSError, ValueError):
        pass
    return None


def build_exact_release_commit_qualification(
    manifest: Mapping[str, Any],
    *,
    observed_source: Mapping[str, Any] | None = None,
    evaluations_dir: Path | None = None,
    prior_stable_version: str | None = None,
    evaluation_json: Path | None = None,
    repo_root: Path | None = None,
    verify_git_tags: bool = False,
    diagnostic_only: bool = False,
) -> dict[str, Any]:
    """Validate exact-source release evidence without executing checks or publishing."""

    if not isinstance(manifest, Mapping):
        raise ValueError("manifest must be an object")
    _exact_fields(manifest, _MANIFEST_FIELDS, field="manifest")
    if manifest.get("schema_version") != EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"manifest must use {EXACT_RELEASE_COMMIT_MANIFEST_SCHEMA_VERSION}"
        )
    candidate = _source_identity(manifest.get("candidate"), field="manifest.candidate")
    claims = manifest.get("claims")
    if not isinstance(claims, Mapping):
        raise ValueError("manifest.claims must be an object")
    _exact_fields(claims, _CLAIM_FIELDS, field="manifest.claims")
    raw_qualifications = manifest.get("qualifications")
    if not isinstance(raw_qualifications, Mapping):
        raise ValueError("manifest.qualifications must be an object")
    allowed_ids = set(REQUIRED_QUALIFICATION_IDS)
    if set(raw_qualifications) - allowed_ids:
        raise ValueError("manifest.qualifications contains unknown ids")

    required_ids = list(REQUIRED_QUALIFICATION_IDS)
    missing = sorted(set(required_ids) - set(raw_qualifications))
    normalized_checks: dict[str, Any] = {}
    failures: list[str] = []
    source_mismatches: list[str] = []
    reused: list[str] = []
    deltas: dict[tuple[object, ...], frozenset[str] | None] = {}
    for qualification_id in sorted(raw_qualifications):
        normalized, check_failures, check_mismatches = _normalize_check(
            qualification_id,
            raw_qualifications[qualification_id],
            candidate=candidate,
        )
        normalized_checks[qualification_id] = normalized
        failures.extend(check_failures)
        if (check_mismatches and not check_failures and repo_root is not None
                and observed_source == candidate and not candidate["git_dirty"]):
            prior = normalized["source"]
            key = tuple(prior[k] for k in _SOURCE_FIELDS)
            if key not in deltas:
                deltas[key] = release_input_delta(repo_root, candidate, prior)
            delta = deltas[key]
            # The shipped product and these independent suites have not changed.
            # Pytest, static checks and diff-selected canaries still need current evidence.
            if delta is not None and (not delta or qualification_id in {
                "full_public", "install_upgrade_host", "doubao_actual_default", "verify_tree",
            }):
                reused.append(qualification_id)
                continue
        source_mismatches.extend(check_mismatches)

    observed = None
    if observed_source is not None:
        observed = _source_identity(observed_source, field="observed_source")
        for field in _SOURCE_FIELDS:
            if observed[field] != candidate[field]:
                source_mismatches.append(f"observed_source:{field}")
    if candidate["git_dirty"]:
        source_mismatches.append("candidate:git_dirty")

    candidate_semver = parse_semver_tuple(candidate["package_version"])
    inferred_transition = classify_semver_transition(
        candidate["package_version"], prior_stable_version
    )
    requires_formal_evaluation = (
        candidate_semver >= (2, 5, 0) and candidate_semver[2] == 0
    ) or (
        prior_stable_version is not None
        and bool(prior_stable_version.strip())
        and inferred_transition in {"major", "minor"}
    )

    evaluation_gate: dict[str, Any] | None = None
    if evaluations_dir is not None:
        evaluation_gate = dict(
            validate_release_evaluation_gate(
                evaluations_dir=evaluations_dir,
                candidate_source=candidate,
                prior_stable_version=prior_stable_version,
                evaluation_json=evaluation_json,
                repo_root=repo_root,
                verify_git_tags=verify_git_tags,
            )
        )
    elif requires_formal_evaluation and not diagnostic_only:
        missing_eval_issues = ["missing_evaluations_dir_for_formal_release"]
        if prior_stable_version is None or not prior_stable_version.strip():
            missing_eval_issues.append("missing_prior_stable_version_for_formal_release")
        evaluation_gate = {
            "schema_version": RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION,
            "ready": False,
            "transition_kind": inferred_transition,
            "candidate_version": candidate["package_version"],
            "prior_stable_version": prior_stable_version,
            "inherited_from": None,
            "evaluation_path": None,
            "a_scale_score": None,
            "b_scale_score": None,
            "issues": sorted(set(missing_eval_issues)),
        }

    evaluation_ready = evaluation_gate is None or evaluation_gate.get("ready") is True
    ready = (
        not missing
        and not failures
        and not source_mismatches
        and evaluation_ready
        and not diagnostic_only
    )
    if source_mismatches:
        decision = "hold_source_mismatch"
    elif missing:
        decision = "hold_missing_qualification"
    elif failures:
        decision = "hold_failed_qualification"
    elif not evaluation_ready:
        decision = "hold_evaluation_gate_failed"
    elif diagnostic_only:
        decision = "diagnostic_only_not_for_release"
    else:
        decision = "ready_for_owner_release"
    receipt: dict[str, Any] = {
        "schema_version": EXACT_RELEASE_COMMIT_RECEIPT_SCHEMA_VERSION,
        "ready_for_release": ready,
        "decision": decision,
        "automatic_release_promotion_allowed": False,
        "candidate": candidate,
        "observed_source": observed,
        "claims": {},
        "required_qualification_ids": required_ids,
        "completed_qualification_ids": sorted(normalized_checks),
        "missing_qualification_ids": missing,
        "qualification_failures": sorted(set(failures)),
        "source_mismatches": sorted(set(source_mismatches)),
        "qualifications": normalized_checks,
        "read_boundary": {
            "manifest_only": True,
            "checks_executed": False,
            "model_api_invoked": False,
            "release_mutation_invoked": False,
            "raw_logs_retained": False,
            "raw_model_material_retained": False,
            "local_paths_recorded": False,
        },
    }
    if reused:
        receipt["reused_qualification_ids"] = reused
        receipt["read_boundary"]["manifest_only"] = False
    if diagnostic_only:
        receipt["diagnostic_only"] = True
    if evaluation_gate is not None:
        receipt["evaluation_gate"] = evaluation_gate
    return receipt


def _git(repo_root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=False,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        raise ValueError("release source identity is unavailable from Git")
    return completed.stdout if "-z" in args else completed.stdout.strip()


def _release_status(repo_root: Path) -> tuple[str, bool]:
    # Include untracked inputs regardless of the user's status display settings.
    status = _git(
        repo_root, "status", "--porcelain=v2", "--branch", "--no-ahead-behind",
        "--untracked-files=normal", "--ignore-submodules=none", "-z",
    )
    records = status.removesuffix("\0").split("\0")
    prefix = "# branch.oid "
    commit, = (line.removeprefix(prefix) for line in records if line.startswith(prefix))
    return _hex_id(commit, field="git_commit"), any(not line.startswith("# ") for line in records)


def clean_release_revision(repo_root: Path, *, tracked_path: str | None = None) -> str:
    """Require the exact checkout root, including any script selected for execution."""
    if Path(_git(repo_root, "rev-parse", "--show-toplevel")).resolve() != repo_root:
        raise ValueError("release verification requires a clean repository root")
    if tracked_path:
        _git(repo_root, "ls-files", "--error-unmatch", "--", tracked_path)
    commit, dirty = _release_status(repo_root)
    if dirty:
        raise ValueError("release verification requires a clean repository root")
    return commit


def _checkout_package_version(repo_root: Path) -> str:
    try:
        module_version = checkout_release_metadata(repo_root)["version"]
    except (OSError, SyntaxError, ValueError) as exc:
        raise ValueError("release package version is unavailable from the checkout") from exc
    if not isinstance(module_version, str) or not _VERSION_RE.fullmatch(module_version):
        raise ValueError("release package version is invalid in the checkout")
    return module_version


def collect_release_source_identity(repo_root: Path) -> dict[str, Any]:
    root = repo_root.expanduser().resolve()
    commit, tree = _head_commit_tree(root)
    package_version = _checkout_package_version(root)
    observed_commit, dirty = _release_status(root)
    if observed_commit != commit:
        raise ValueError("release checkout changed while reading the package version")
    return {
        "git_commit": commit,
        "git_tree": tree,
        "git_dirty": dirty,
        "package_version": package_version,
        "version_tag": f"v{package_version}",
    }


def render_exact_release_commit_qualification_markdown(payload: dict[str, Any]) -> str:
    raw_candidate = payload.get("candidate")
    candidate = raw_candidate if isinstance(raw_candidate, dict) else {}
    lines = [
        "# Exact Release Commit Qualification",
        "",
        f"- ready_for_release: `{payload.get('ready_for_release')}`",
        f"- decision: `{payload.get('decision')}`",
        f"- git_commit: `{candidate.get('git_commit')}`",
        f"- git_tree: `{candidate.get('git_tree')}`",
        f"- package: `{candidate.get('version_tag')}`",
        f"- automatic_release_promotion_allowed: `{payload.get('automatic_release_promotion_allowed')}`",
        "",
        "## Qualifications",
    ]
    for qualification_id in payload.get("required_qualification_ids") or []:
        qualifications = payload.get("qualifications")
        check = qualifications.get(qualification_id) if isinstance(qualifications, dict) else None
        if isinstance(check, dict):
            lines.append(
                f"- `{qualification_id}`: `{check.get('status')}` "
                f"({check.get('result_schema_version')})"
            )
        else:
            lines.append(f"- `{qualification_id}`: `missing`")
    for field, title in (
        ("reused_qualification_ids", "Reused Qualifications"),
        ("source_mismatches", "Source Mismatches"),
        ("missing_qualification_ids", "Missing Qualifications"),
        ("qualification_failures", "Qualification Failures"),
    ):
        values = payload.get(field) or []
        if values:
            lines.extend(["", f"## {title}"])
            lines.extend(f"- `{value}`" for value in values)
    eval_gate = payload.get("evaluation_gate")
    if isinstance(eval_gate, dict):
        lines.extend(
            [
                "",
                "## Release Evaluation Gate",
                f"- ready: `{eval_gate.get('ready')}`",
                f"- transition_kind: `{eval_gate.get('transition_kind')}`",
                f"- a_scale_score: `{eval_gate.get('a_scale_score')}`",
                f"- b_scale_score: `{eval_gate.get('b_scale_score')}`",
            ]
        )
        if eval_gate.get("inherited_from"):
            lines.append(f"- inherited_from: `{eval_gate.get('inherited_from')}`")
        for issue in eval_gate.get("issues") or []:
            lines.append(f"- issue: `{issue}`")
    lines.extend(
        [
            "",
            "This receipt is read-only. It qualifies evidence for owner release review; "
            "it does not run checks, call a model, move refs, tag, or publish.",
        ]
    )
    return "\n".join(lines).rstrip() + "\n"
