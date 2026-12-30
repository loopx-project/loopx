"""Fail-closed merge readiness for one already-reviewed exact PR head."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...control_plane.effect_runtime import effect_runtime_result
from .readiness_observation import (
    readiness_material_fingerprint,
    readiness_material_state,
)


SCHEMA_VERSION = "pull_request_merge_readiness_v0"


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def build_merge_readiness(
    *,
    repository: str,
    expected_exact_head: str,
    item: Mapping[str, Any],
    review_threads: Mapping[str, Any],
    source: str,
    self_merge_authorization: str = "unknown",
    wait_for_ci: bool = True,
) -> dict[str, Any]:
    """Report readiness; explicit admin bypass can cover policy holds, not evidence."""

    material_state = readiness_material_state(
        repository=repository,
        item=item,
        review_threads=review_threads,
        wait_for_ci=wait_for_ci,
    )
    decision = effect_runtime_result("capabilities.pr_review.readiness", {
        "material_state": material_state,
        "expected_exact_head": expected_exact_head,
        "author_owned": item.get("author_owned") is True,
        "self_merge_authorization": self_merge_authorization,
    })
    bypass_eligible = decision.pop("admin_bypass_overrides_this_gate")
    return {
        **decision,
        "ok": True,
        "schema_version": SCHEMA_VERSION,
        "repository": repository,
        "source": source,
        "expected_exact_head": expected_exact_head,
        "observed_exact_head": material_state["exact_head"],
        "url": item.get("url"),
        "state": item.get("state"),
        "merge_state": item.get("merge_state"),
        "mergeability": item.get("mergeability"),
        "review_decision": item.get("review_decision"),
        "review_conclusion": dict(_mapping(item.get("review_conclusion"))),
        "checks": dict(_mapping(item.get("checks"))),
        "review_threads": dict(review_threads),
        **{key: dict(_mapping(item[key])) for key in ("pr_body_visual_evidence", "review_profile_status")
           if _mapping(item.get(key))},
        "ci_policy": "required" if wait_for_ci else "not_consulted",
        "wait_for_ci": wait_for_ci,
        "material_state": material_state,
        "material_fingerprint": readiness_material_fingerprint(material_state),
        "authority": {
            "grants_merge_authority": False,
            "existing_authorization_checked": False,
            "admin_bypass_overrides_this_gate": bypass_eligible,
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
