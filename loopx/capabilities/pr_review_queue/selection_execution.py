"""Typed boundary between PR inventory selection and review execution."""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from typing import Any

from .review_contract import build_review_plan, build_review_template
from .repository_profile import evaluate_prior_review_profile_status
from .readiness_observation import (
    observation_key,
    observation_matches_material_state,
    readiness_material_fingerprint,
    readiness_material_state,
    transient_unknown_merge_fields,
)


EXACT_HEAD_PATTERN = re.compile(
    r"^(?P<number>[1-9][0-9]*)@(?P<head>[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$"
)
_GIT_OID_PATTERN = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _independently_reviewed(item: Mapping[str, Any]) -> bool:
    evidence = item.get("independent_review")
    return isinstance(evidence, Mapping) and evidence.get("source_complete") is True \
        and evidence.get("head_oid") == item.get("head_oid")


def review_action_kind(
    item: Mapping[str, Any], *, cross_model_review_needed: bool = False
) -> str | None:
    state = str(item.get("state") or "").upper()
    if item.get("is_draft") is True or state == "CLOSED":
        return None
    if state == "OPEN" and cross_model_review_needed:
        return "rereview_pull_request_exact_head"
    if state == "MERGED" and cross_model_review_needed:
        return "audit_merged_pull_request_exact_head"
    conclusion = item.get("review_conclusion")
    conclusion = conclusion if isinstance(conclusion, Mapping) else {}
    if conclusion.get("valid") is True:
        # Merge readiness is owed by the typed verdict, not by GitHub's review
        # state: the platform blocks self-approval, so an author-owned approval
        # is recorded as COMMENTED and would otherwise sit in the concluded
        # lane forever, even after the head stops being mergeable.
        if state == "OPEN" and str(conclusion.get("verdict") or "").upper() == "APPROVE":
            return "qualify_pull_request_merge_readiness"
        return None
    if _independently_reviewed(item):
        return None
    if state == "MERGED":
        return "audit_merged_pull_request_exact_head"
    if state != "OPEN":
        return None
    if str(item.get("review_decision") or "").upper() == "CHANGES_REQUESTED":
        return "rereview_pull_request_exact_head"
    return "review_pull_request_exact_head"


def normalize_fresh_audit_exact_heads(values: Sequence[str]) -> set[str]:
    normalized: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        match = EXACT_HEAD_PATTERN.fullmatch(text)
        if match is None:
            raise ValueError(
                "fresh audit exact head must use NUMBER@HEAD_OID with a full "
                "40- or 64-character hexadecimal head"
            )
        normalized.add(f"{int(match.group('number'))}@{match.group('head').casefold()}")
    return normalized


def exact_head_key(item: Mapping[str, Any]) -> str | None:
    number = item.get("number")
    head_oid = str(item.get("head_oid") or "").strip().casefold()
    if not isinstance(number, int) or number < 1:
        return None
    if _GIT_OID_PATTERN.fullmatch(head_oid) is None:
        return None
    return f"{number}@{head_oid}"


def normalize_merge_comparison(
    comparison: object, *, head_oid: object,
) -> dict[str, str] | None:
    if not isinstance(comparison, Mapping) or comparison.get("head_oid") != head_oid:
        return None
    oids: dict[str, str] = {}
    for key in ("base_oid", "head_oid", "merge_oid"):
        oid = comparison.get(key)
        if not isinstance(oid, str) or _GIT_OID_PATTERN.fullmatch(oid) is None:
            return None
        oids[key] = oid
    return oids


def materialize_review_execution(
    item: Mapping[str, Any],
    *,
    fresh_audit_exact_heads: set[str],
    rebase_comparison: Mapping[str, Any] | None = None,
    readiness_observations: Mapping[str, Mapping[str, Any]] | None = None,
    repository: str | None = None,
    review_threads: Mapping[str, Any] | None = None,
    cross_model_review_needed: bool = False,
    review_history_incomplete: bool = False,
    outside_lane: bool = False,
    private_verify_tree_mount: Mapping[str, Any] | None = None,
    prior_review_body: str | None = None,
) -> dict[str, Any]:
    action_kind = None if outside_lane or review_history_incomplete else review_action_kind(
        item, cross_model_review_needed=cross_model_review_needed
    )
    key = exact_head_key(item)
    item_repository = str(item.get("repository") or "").strip() or None
    effective_repository = item_repository or repository
    fresh_audit_requested = not review_history_incomplete and key in fresh_audit_exact_heads
    conclusion = item.get("review_conclusion")
    conclusion = conclusion if isinstance(conclusion, Mapping) else {}
    profile_status = (
        evaluate_prior_review_profile_status(
            item,
            repository=effective_repository,
            exact_head=key,
            prior_review_body=prior_review_body,
        )
        if not fresh_audit_requested
        and conclusion.get("valid") is True
        and action_kind in {None, "qualify_pull_request_merge_readiness"}
        else None
    )
    readiness_observation: dict[str, Any] | None = None
    if action_kind == "qualify_pull_request_merge_readiness" and key and effective_repository:
        observed = (readiness_observations or {}).get(observation_key(effective_repository, key))
        if observed:
            item_for_readiness = (
                dict(item) | {"review_profile_status": profile_status}
                if profile_status is not None
                else item
            )
            material_state = readiness_material_state(
                repository=effective_repository,
                item=item_for_readiness,
                review_threads=review_threads or {},
                wait_for_ci=item.get("wait_for_ci") is not False,
            )
            matched = observation_matches_material_state(observed, material_state)
            deferred_unknown_fields = (
                () if matched else transient_unknown_merge_fields(observed, material_state)
            )
            if matched:
                obs_state = "observed_unchanged"
            elif deferred_unknown_fields:
                obs_state = "transient_unknown_deferred"
            else:
                obs_state = "material_transition"
            prior_material = observed.get("material_state")
            prior_known_merge_state = (
                str(prior_material.get("merge_state") or "").strip().upper()
                if isinstance(prior_material, Mapping)
                else ""
            )
            readiness_observation = {
                "schema_version": "pull_request_merge_readiness_queue_match_v0",
                "observation_state": obs_state,
                "material_fingerprint": readiness_material_fingerprint(material_state),
                "previous_material_fingerprint": observed.get("material_fingerprint"),
                **(
                    {
                        "transient_unknown_fields": list(deferred_unknown_fields),
                        "merge_readiness_confirmed": False,
                        **(
                            {"prior_known_merge_state": prior_known_merge_state}
                            if prior_known_merge_state and prior_known_merge_state != "UNKNOWN"
                            else {}
                        ),
                    }
                    if deferred_unknown_fields
                    else {}
                ),
            }
            if matched or deferred_unknown_fields:
                action_kind = None
    if fresh_audit_requested:
        if outside_lane:
            raise ValueError(f"fresh audit exact head {key} is outside the assigned review lane")
        if action_kind not in {None, "qualify_pull_request_merge_readiness"}:
            raise ValueError(f"fresh audit exact head {key} is already actionable")
        peer_coverage = _independently_reviewed(item) and item.get("is_draft") is not True \
            and str(item.get("state") or "").upper() in {"OPEN", "MERGED"}
        if conclusion.get("valid") is not True and not peer_coverage:
            raise ValueError(f"fresh audit exact head {key} requires a valid prior conclusion or independent review")
        action_kind = "audit_pull_request_exact_head"

    result: dict[str, Any] = {
        "review_action_kind": action_kind,
        "fresh_audit_requested": fresh_audit_requested,
        "merge_readiness_observation": readiness_observation,
        **({"review_profile_status": profile_status} if profile_status is not None else {}),
    }
    if not action_kind:
        # Keep the explanation beside selection without granting another action.
        if outside_lane:
            instruction = f"Read back this commit. Review belongs to {item['risk_lane']['risk_lane']}"
        elif review_history_incomplete:
            instruction = "Exact-head review history is incomplete; retry this head"
        elif item.get("is_draft") is True:
            instruction = "Draft PR: read back submission state and any recorded conclusion."
        elif str(item.get("state") or "").upper() == "CLOSED":
            instruction = "This PR is closed: read back lifecycle state and any recorded conclusion."
        elif (
            isinstance(readiness_observation, Mapping)
            and readiness_observation.get("observation_state") == "transient_unknown_deferred"
        ):
            instruction = (
                "GitHub merge state/mergeability is transiently UNKNOWN while all other readiness "
                "inputs match the prior observation; deferred from queue re-qualification without "
                "confirming merge readiness—run --check-merge-readiness before any merge"
            )
        elif conclusion.get("valid") is True:
            instruction = "Read back the existing exact-head conclusion."
        elif _independently_reviewed(item):
            peer = item["independent_review"]
            instruction = (f"The current exact head has an independent contributor/maintainer review by "
                f"{peer['reviewer']} ({peer['state']}): {peer['url']}. Read it back and skip duplicate "
                "full review. This grants no approval or merge authority; preserve blockers and validation.")
        else:
            instruction = "Read back lifecycle state; no valid exact-head conclusion is established."
        return result | {
            "review_goal": instruction.rstrip(".") + "; no full evidence review is authorized.",
            "evidence_commands": [],
            "review_plan": None,
            "review_template": None,
        }

    number = item.get("number")
    actionable_item = dict(item) | result
    repo_flag = f" --repo {shlex.quote(item_repository)}" if item_repository else ""
    comparison = normalize_merge_comparison(item.get("merge_comparison"), head_oid=item.get("head_oid"))
    merge_evidence: list[str] = []
    merge_guidance = ""
    if comparison and type(number) is int and number > 0 and effective_repository and re.fullmatch(
        r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+", effective_repository,
    ):
        merge_oid = comparison["merge_oid"]
        base_oid = comparison["base_oid"]
        head_oid = comparison["head_oid"]
        merge_evidence.append(
            f"git fetch --no-tags --no-recurse-submodules https://github.com/{effective_repository}.git refs/pull/{number}/merge"
            f' && test "$(git --no-replace-objects rev-list --parents -n 1 FETCH_HEAD)" = "{merge_oid} {base_oid} {head_oid}"'
            f" && git --no-replace-objects diff --no-ext-diff --no-textconv {base_oid} {merge_oid} --"
        )
        merge_guidance = (
            " Use the PR patch for proposal review and the verified merge candidate for integration evidence. "
            "Refresh the exact target with the same review settings before publication and use the "
            "integration evidence only while the merge comparison matches."
        )
    plan = build_review_plan(actionable_item, private_verify_tree_mount=private_verify_tree_mount)
    patch_command = f"gh pr diff {number}{repo_flag} --patch"
    evidence_read = patch_command
    comparison_guidance = ""
    readback_fields = "headRefOid,updatedAt"
    if rebase_comparison and action_kind == "review_pull_request_exact_head" and not fresh_audit_requested:
        plan["rebase_boundary_check"] = dict(rebase_comparison) | {"full_diff_command": patch_command}
        review_id = rebase_comparison["prior_review_id"]
        repo_path = item_repository if item_repository else "{owner}/{repo}"
        evidence_read = f"gh api 'repos/{repo_path}/pulls/{number}/reviews/{review_id}'"
        readback_fields = "headRefOid,baseRefOid,reviewDecision,updatedAt"
        comparison_guidance = (
            " Read the previous approval and confirm its ID, approved state and commit. "
            "Verify the original and current target, intent, outstanding threads, "
            "commit-sensitive behavior and environment. Reuse only corroborated evidence; "
            "if it is missing or any boundary changed, execute rebase_boundary_check.full_diff_command "
            "and the ordinary full review. Publish a fresh independent verdict on this head."
        )
    return result | {
        "review_goal": (
            "Run a fresh exact-head audit despite the valid prior conclusion. "
            if fresh_audit_requested
            else "The current head needs review coverage from the invoking model family. "
            if cross_model_review_needed
            else ""
        ) + "Follow review_execution_contract.decision_procedure: establish the goal and "
        "specification first, then execute this exact-head review_plan and its evidence commands."
        + merge_guidance
        + comparison_guidance,
        "evidence_commands": [
            f"gh pr view {number}{repo_flag} --json title,body,files,commits,headRefOid,updatedAt" + (",statusCheckRollup" if item.get("wait_for_ci", True) else ""),
            f"gh pr diff {number}{repo_flag} --name-only",
            evidence_read,
            *merge_evidence,
            f"gh pr view {number}{repo_flag} --json {readback_fields}",
        ],
        "review_plan": plan,
        "review_template": build_review_template(actionable_item),
    }
