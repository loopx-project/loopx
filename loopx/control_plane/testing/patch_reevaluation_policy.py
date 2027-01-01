"""Cumulative material-change re-evaluation trigger for SemVer Patch releases.

Ordinary small hotfixes inherit the parent ``a.b.0`` evaluation at zero
re-evaluation tax. When a patch accumulates substantial user-facing scope
(for example, 15+ merged PRs or 3+ material user-visible fixes), this policy
requires either a candidate-matched ``rubric_v1`` re-evaluation or an explicit
structured inheritance rationale confirming no capability uplift is claimed.
PR counts and refactor counts never automatically raise scores.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PATCH_REEVALUATION_POLICY_SCHEMA = "patch_reevaluation_policy_v0"
PATCH_CUMULATIVE_MERGED_PR_THRESHOLD = 15
PATCH_CUMULATIVE_MATERIAL_FIX_THRESHOLD = 3


def _non_negative_int(value: object, *, field: str, issues: list[str]) -> int | None:
    if type(value) is not int or value < 0:
        issues.append(f"invalid_patch_change_summary:{field}")
        return None
    return value


def _has_fresh_candidate_evaluation(
    evaluation: Mapping[str, object],
    *,
    candidate_commit: str | None,
) -> bool:
    if not candidate_commit:
        return False
    # Case 1: The evaluation artifact itself directly targets candidate_commit.
    if (
        str(evaluation.get("git_commit") or "").strip() == candidate_commit
        and str(evaluation.get("rubric_version") or "").strip() == "rubric_v1"
    ):
        return True
    # Case 2: The ledger carries a verified rolling_main_context pinned to candidate_commit.
    rolling = evaluation.get("rolling_main_context")
    if isinstance(rolling, Mapping):
        rolling_commit = str(
            rolling.get("target_commit") or rolling.get("git_commit") or ""
        ).strip()
        if (
            rolling_commit == candidate_commit
            and str(rolling.get("rubric_version") or "").strip() == "rubric_v1"
            and isinstance(rolling.get("a_scale"), Mapping)
            and isinstance(rolling.get("b_scale"), Mapping)
            and isinstance(rolling["a_scale"].get("score"), (int, float))
            and isinstance(rolling["b_scale"].get("score"), (int, float))
        ):
            return True
    return False


def evaluate_patch_reevaluation_trigger(
    *,
    candidate_version: str,
    candidate_commit: str | None,
    patch_change_summary: Mapping[str, Any] | None,
    evaluation_document: Mapping[str, object],
) -> dict[str, object]:
    """Evaluate whether a Patch candidate triggers cumulative re-evaluation."""
    if patch_change_summary is None:
        return {
            "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
            "triggered": False,
            "mode": "default_parent_inheritance",
            "merged_pr_count": None,
            "material_fix_count": None,
            "issues": [],
        }

    issues: list[str] = []
    merged_pr_count = _non_negative_int(
        patch_change_summary.get("merged_pr_count"),
        field="merged_pr_count",
        issues=issues,
    )
    material_fix_count = _non_negative_int(
        patch_change_summary.get("material_fix_count"),
        field="material_fix_count",
        issues=issues,
    )
    if issues:
        return {
            "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
            "triggered": True,
            "mode": "invalid_summary",
            "merged_pr_count": merged_pr_count,
            "material_fix_count": material_fix_count,
            "issues": sorted(set(issues)),
        }

    assert merged_pr_count is not None and material_fix_count is not None
    triggered = (
        merged_pr_count >= PATCH_CUMULATIVE_MERGED_PR_THRESHOLD
        or material_fix_count >= PATCH_CUMULATIVE_MATERIAL_FIX_THRESHOLD
    )
    if not triggered:
        return {
            "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
            "triggered": False,
            "mode": "trivial_hotfix_parent_inheritance",
            "merged_pr_count": merged_pr_count,
            "material_fix_count": material_fix_count,
            "issues": [],
        }

    if _has_fresh_candidate_evaluation(
        evaluation_document,
        candidate_commit=candidate_commit,
    ):
        return {
            "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
            "triggered": True,
            "mode": "fresh_candidate_reevaluation",
            "merged_pr_count": merged_pr_count,
            "material_fix_count": material_fix_count,
            "issues": [],
        }

    rationale = patch_change_summary.get("patch_inheritance_rationale")
    if isinstance(rationale, Mapping):
        reason = str(rationale.get("reason") or "").strip()
        reviewed_range = str(rationale.get("reviewed_pr_range") or "").strip()
        no_uplift = rationale.get("no_capability_uplift_claimed")
        if len(reason) < 16:
            issues.append("patch_inheritance_rationale_missing_reason")
        if not reviewed_range:
            issues.append("patch_inheritance_rationale_missing_range")
        if no_uplift is not True:
            issues.append("patch_inheritance_rationale_must_confirm_no_uplift")
        return {
            "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
            "triggered": True,
            "mode": "explicit_parent_inheritance_rationale"
            if not issues
            else "invalid_inheritance_rationale",
            "merged_pr_count": merged_pr_count,
            "material_fix_count": material_fix_count,
            "issues": sorted(set(issues)),
        }

    issues.append(f"patch_cumulative_reevaluation_required:v{candidate_version}")
    return {
        "schema_version": PATCH_REEVALUATION_POLICY_SCHEMA,
        "triggered": True,
        "mode": "missing_reevaluation_or_rationale",
        "merged_pr_count": merged_pr_count,
        "material_fix_count": material_fix_count,
        "issues": issues,
    }


__all__ = [
    "PATCH_CUMULATIVE_MATERIAL_FIX_THRESHOLD",
    "PATCH_CUMULATIVE_MERGED_PR_THRESHOLD",
    "PATCH_REEVALUATION_POLICY_SCHEMA",
    "evaluate_patch_reevaluation_trigger",
]
