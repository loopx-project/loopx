"""Fail-closed merge readiness for one already-reviewed exact PR head."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .readiness_observation import (
    readiness_material_fingerprint,
    readiness_material_state,
)


SCHEMA_VERSION = "pull_request_merge_readiness_v0"
_ADMIN_BYPASS_OVERRIDABLE_BLOCKERS = frozenset(
    {
        "github_review_decision_not_approved",
        "repository_merge_state_blocked",
        "status_checks_failed",
        "status_checks_incomplete",
        "status_checks_missing",
        "status_checks_pending",
    }
)


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str:
    return str(value or "").strip()


def build_merge_readiness(
    *,
    repository: str,
    expected_exact_head: str,
    item: Mapping[str, Any],
    review_threads: Mapping[str, Any],
    source: str,
    wait_for_ci: bool = True,
) -> dict[str, Any]:
    """Report readiness; explicit admin bypass can cover policy holds, not evidence."""

    number = item.get("number")
    head_oid = _text(item.get("head_oid"))
    observed_exact_head = f"{number}@{head_oid}" if number and head_oid else None
    conclusion = _mapping(item.get("review_conclusion"))
    checks = _mapping(item.get("checks"))
    check_counts = _mapping(checks.get("counts"))
    thread_complete = review_threads.get("complete") is True
    unresolved_threads = review_threads.get("unresolved_count")
    blockers: list[str] = []

    if _text(item.get("state")).upper() != "OPEN":
        blockers.append("pull_request_not_open")
    if item.get("is_draft") is True:
        blockers.append("draft_pull_request")
    if observed_exact_head != expected_exact_head:
        blockers.append("remote_head_mismatch")

    if conclusion.get("valid") is not True:
        blockers.append("current_head_review_missing_or_invalid")
    elif _text(conclusion.get("verdict")).upper() != "APPROVE":
        blockers.append("current_head_conclusion_not_approval")

    author_owned_fallback = bool(
        item.get("author_owned") is True
        and conclusion.get("valid") is True
        and _text(conclusion.get("state")).upper() == "COMMENTED"
        and _text(conclusion.get("verdict")).upper() == "APPROVE"
    )
    review_decision = _text(item.get("review_decision")).upper()
    if review_decision != "APPROVED" and not author_owned_fallback:
        blockers.append("github_review_decision_not_approved")

    if wait_for_ci:
        total_checks = checks.get("total")
        successful_checks = check_counts.get("success", 0)
        if type(total_checks) is not int or total_checks <= 0:
            blockers.append("status_checks_missing")
        else:
            if check_counts.get("failure", 0):
                blockers.append("status_checks_failed")
            if check_counts.get("pending", 0):
                blockers.append("status_checks_pending")
            if successful_checks != total_checks:
                blockers.append("status_checks_incomplete")

    if not thread_complete:
        blockers.append("review_threads_incomplete")
    elif type(unresolved_threads) is not int:
        blockers.append("review_threads_incomplete")
    elif unresolved_threads > 0:
        blockers.append("unresolved_review_threads")

    merge_state = _text(item.get("merge_state")).upper()
    mergeability = _text(item.get("mergeability")).upper()
    if mergeability == "CONFLICTING" or merge_state in {"DIRTY", "DRAFT"}:
        blockers.append("merge_state_requires_update")
    elif merge_state == "BEHIND" and mergeability != "MERGEABLE":
        blockers.append("merge_state_unverified")
    elif merge_state in {"", "UNKNOWN"}:
        blockers.append("merge_state_unverified")
    elif merge_state == "BLOCKED" and wait_for_ci and not author_owned_fallback:
        blockers.append("repository_merge_state_blocked")

    pr_body_visual_evidence = _mapping(item.get("pr_body_visual_evidence"))
    if (
        pr_body_visual_evidence.get("required") is True
        and _text(pr_body_visual_evidence.get("status")) == "missing"
    ):
        blockers.append("missing_ui_visual_evidence_in_pr_body")

    repository_profile = _mapping(item.get("repository_review_profile"))
    profile_status = _mapping(item.get("review_profile_status"))
    if repository_profile or profile_status:
        active_digest = _text(
            profile_status.get("active_profile_digest")
            or repository_profile.get("profile_digest")
        )
        if active_digest and conclusion.get("valid") is True:
            if profile_status.get("prior_review_matches_profile") is not True:
                binding_status = _text(
                    profile_status.get("observed_profile_binding_status")
                )
                observed_digest = _text(
                    profile_status.get("observed_profile_digest")
                )
                if (
                    binding_status == "bound"
                    and observed_digest
                    and observed_digest != active_digest
                ):
                    blockers.append("review_profile_digest_stale")
                else:
                    blockers.append("review_profile_digest_missing_or_invalid")

    blockers = list(dict.fromkeys(blockers))
    admin_bypass_overrides_this_gate = not any(
        blocker not in _ADMIN_BYPASS_OVERRIDABLE_BLOCKERS for blocker in blockers
    )
    material_state = readiness_material_state(
        repository=repository,
        item=item,
        review_threads=review_threads,
        wait_for_ci=wait_for_ci,
    )
    return {
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "ready": not blockers,
        "repository": repository,
        "source": source,
        "expected_exact_head": expected_exact_head,
        "observed_exact_head": observed_exact_head,
        "url": item.get("url"),
        "state": item.get("state"),
        "merge_state": item.get("merge_state"),
        "mergeability": item.get("mergeability"),
        "review_decision": item.get("review_decision"),
        "review_conclusion": dict(conclusion),
        "checks": dict(checks),
        "review_threads": dict(review_threads),
        **(
            {"pr_body_visual_evidence": dict(pr_body_visual_evidence)}
            if pr_body_visual_evidence
            else {}
        ),
        **(
            {"review_profile_status": dict(profile_status)}
            if profile_status
            else {}
        ),
        "author_owned_commented_approval": author_owned_fallback,
        "admin_bypass_required": bool(
            (merge_state == "BEHIND" and mergeability == "MERGEABLE")
            or ((author_owned_fallback or not wait_for_ci) and merge_state == "BLOCKED")
        ),
        "ci_policy": "required" if wait_for_ci else "not_consulted",
        "wait_for_ci": wait_for_ci,
        "blocking_reasons": blockers,
        "material_state": material_state,
        "material_fingerprint": readiness_material_fingerprint(material_state),
        "authority": {
            "grants_merge_authority": False,
            "existing_authorization_checked": False,
            "admin_bypass_overrides_this_gate": admin_bypass_overrides_this_gate,
            "admin_bypass_scope": "readiness_and_github_review_policy",
            "admin_bypass_requires": [
                "explicit_user_or_maintainer_merge_authorization",
                "valid_exact_head_review_and_required_validation",
                "complete_review_threads_without_unresolved_findings",
                "open_unchanged_mergeable_head",
            ],
            "required_timing": "immediately_before_merge",
            "head_change_action": "restart_review_and_rerun_gate",
        },
    }
