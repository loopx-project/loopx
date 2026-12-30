"""GitHub read adapter for the typed post-approval reconciliation read model.

No dismissal executor lives here: candidate age is not finding-resolution proof.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast


from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result


def approval_closeout_contract() -> dict[str, Any]:
    return {
        "required_after": "published_exact_head_approve_readback",
        "readback_command": "loopx --format json pr-review --repo OWNER/REPO --check-approval-closeout NUMBER@HEAD_OID",
        "old_commit_proves_resolution": False,
        "grants_dismissal_or_merge_authority": False,
        "dismissal_requires": [
            "all_prior_findings_verified_resolved", "github_permission_and_owner_authority",
            "fresh_unchanged_head_approval_and_effective_target",
        ],
        "readback_requires": ["target_dismissed_approval_preserved_head_unchanged", "remaining_blockers_reported_truthfully"],
        "procedure": [
            "After publishing/readback of APPROVE (including the author-owned COMMENTED fallback), run readback_command. An existing exact-head APPROVE may use this compact closeout without a duplicate audit or review.",
            "For every effective blocking_reviews row, read its full review and inline comments. Independently map EVERY finding to current-head code and decisive validation. Old commit, resolved threads, another account's approval, or green CI alone never proves resolution; same-head findings may also need reconciliation.",
            "Resolve review-reconciliation authorization from the current user task/session and actual repository/branch dismissal permission. The read-only plan's dismissal_authorized=false and merge_authorized=false mean it grants no authority; they do not revoke or assess independently granted owner authority and are not a reason to stop an authorized reconciliation. Dismiss only findings verified resolved or independently disproven under that authority. Preserve unresolved or unverified reviews. A COMMENTED self-approval is not GitHub approval or authority over another reviewer.",
            "Immediately before each dismissal, re-read this plan and target review/comments; stop if the head, approval, target, or findings changed. Use GitHub's native review dismissal, never deletion: gh api --method PUT repos/OWNER/REPO/pulls/NUMBER/reviews/REVIEW_ID/dismissals -f message='PUBLIC_SAFE_FINDING_RESOLUTION_EVIDENCE' -f event=DISMISS. Retain discussion and include evidence in the required dismissal message.",
            "HTTP success is not a dismissal receipt: require the target readback to be DISMISSED. If the state is unchanged, report the failed postcondition instead of claiming success or blindly repeating the mutation. Verify the approval remains at the unchanged head, and rerun closeout. Report remaining blockers and raw reviewDecision (null is not APPROVED). On a hold, permission failure, or unresolved finding, preserve the earned APPROVE and report the separate closeout/merge hold; do not merge or erase dissent.",
        ],
    }


def plan_approval_closeout(request: dict[str, Any]) -> dict[str, Any]:
    try:
        result = effect_runtime_result("capabilities.pr_review.approval_closeout.plan", request)
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from error
    if not isinstance(result, dict) or result.get("schema_version") != "pull_request_review_approval_closeout_v0":
        raise TypeError("typed approval closeout result mismatch")
    result["execution_contract"] = approval_closeout_contract()
    return result


def select_review_history(request: dict[str, Any]) -> dict[str, Any]:
    """Transport bodies and provider provenance to the shared history owner."""
    try:
        result = effect_runtime_result("capabilities.pr_review.conclusion.select", request)
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from error
    index = result.get("index") if isinstance(result, dict) else None
    if type(index) is not int or not 0 <= index < len(request["reviews"]):
        raise TypeError("typed review conclusion index mismatch")
    return cast(dict[str, Any], result)


_ANTI_ENTROPY_CHECKLIST_IDS = frozenset({
    "cross_stack_duplicate_implementation",
    "single_authority_source",
    "delete_first",
    "temporary_directory_ttl",
})
_ANTI_ENTROPY_CHECKLIST_FIELDS = frozenset({"id", "label", "instruction"})


def _valid_anti_entropy_checklist(checklist: object) -> bool:
    if not isinstance(checklist, list) or len(checklist) != len(_ANTI_ENTROPY_CHECKLIST_IDS):
        return False
    seen_ids: set[str] = set()
    for row in checklist:
        if not isinstance(row, dict) or set(row) != _ANTI_ENTROPY_CHECKLIST_FIELDS:
            return False
        if any(
            not isinstance(row[key], str) or not row[key].strip()
            for key in _ANTI_ENTROPY_CHECKLIST_FIELDS
        ):
            return False
        if row["id"] not in _ANTI_ENTROPY_CHECKLIST_IDS or row["id"] in seen_ids:
            return False
        seen_ids.add(row["id"])
    return seen_ids == _ANTI_ENTROPY_CHECKLIST_IDS


def classify_risk_lane(request: dict[str, Any]) -> dict[str, Any]:
    """Classify fast-lane vs redline slow-lane PR review routing via TypeScript owner."""
    try:
        result = effect_runtime_result("capabilities.pr_review.risk_lane.classify", request)
    except EffectRuntimeRejected as error:
        raise ValueError(str(error)) from error
    if not isinstance(result, dict) or result.get("schema_version") != "pr_review_risk_lane_v0":
        raise TypeError("typed PR review risk lane result mismatch")
    lane = result.get("risk_lane")
    if lane not in {"fast_lane", "slow_lane"}:
        raise TypeError("typed PR review risk lane value mismatch")
    anti_entropy_review = request.get("anti_entropy_review") is True
    has_checklist = "anti_entropy_review_checklist" in result
    if lane == "slow_lane" and anti_entropy_review:
        if not _valid_anti_entropy_checklist(result.get("anti_entropy_review_checklist")):
            raise TypeError("typed PR review slow-lane anti-entropy checklist mismatch")
    elif has_checklist:
        raise TypeError("typed PR review anti-entropy checklist is opt-in slow-lane only")
    return cast(dict[str, Any], result)


def unavailable_anti_entropy_shadow(error: str) -> dict[str, Any]:
    """Explicit non-blocking unavailable shadow result for missing or unresolved evidence."""
    return {
        "schema_version": "sdlc_anti_entropy_shadow_verdict_v0",
        "mode": "observe",
        "shadow": True,
        "blocking": False,
        "status": "unavailable",
        "error": error[:200],
    }


def evaluate_anti_entropy_shadow(request: dict[str, Any]) -> dict[str, Any]:
    """Run observe-only SDLC anti-entropy shadow evaluation via TypeScript owner.

    Always returns blocking=False; runtime/transport errors degrade to an
    explicit unavailable shadow payload so callers are never blocked.
    """
    try:
        # Observe-only is an invariant of this wrapper, never a caller choice.
        payload = {**request, "mode": "observe"}
        result = effect_runtime_result(
            "capabilities.sdlc.anti_entropy.shadow_pilot.evaluate",
            payload,
        )
        if (
            not isinstance(result, dict)
            or result.get("schema_version") != "sdlc_anti_entropy_shadow_verdict_v0"
            or result.get("blocking") is not False
        ):
            raise TypeError("typed anti-entropy shadow verdict mismatch")
        return cast(dict[str, Any], result)
    except Exception as error:
        return unavailable_anti_entropy_shadow(str(error))


def _non_negative_int_or_none(value: Any) -> int | None:
    if type(value) is int and value >= 0:
        return value
    return None


def evaluate_pr_anti_entropy_shadow(
    *,
    files: Sequence[Mapping[str, Any]],
    raw_files: Any,
    declared_changed_files: int,
    pr_additions: Any,
    pr_deletions: Any,
    in_flight_overlaps: Sequence[Mapping[str, object]] = (),
    escalation_texts: Sequence[str] = (),
    overlap_observation_status: str = "observed",
) -> dict[str, Any]:
    """Evaluate shadow evidence from a normalized PR inventory without zero-filling.

    Missing file inventory, missing per-file additions/deletions, or totals that
    disagree with the known whole-PR totals are reported as unavailable. Explicit
    zero values stay measurable.
    """
    if not isinstance(raw_files, list) or (
        declared_changed_files > 0 and len(files) < declared_changed_files
    ):
        # A failed PR detail read leaves no file inventory; an empty-shadow CLEAN
        # verdict would falsely claim measurement of the changed files.
        return unavailable_anti_entropy_shadow("file_inventory_incomplete")
    shadow_files: list[dict[str, Any]] = []
    for entry in files:
        path = str(entry.get("path") or "").strip()
        if not path:
            return unavailable_anti_entropy_shadow("file_inventory_incomplete")
        additions = _non_negative_int_or_none(entry.get("additions"))
        deletions = _non_negative_int_or_none(entry.get("deletions"))
        if additions is None or deletions is None:
            return unavailable_anti_entropy_shadow("file_stats_incomplete")
        previous_path = entry.get("previous_path") or entry.get("previous_filename")
        shadow_files.append({
            "path": path,
            **({"previous_path": str(previous_path)} if previous_path else {}),
            "additions": additions,
            "deletions": deletions,
        })
    total_additions = _non_negative_int_or_none(pr_additions)
    total_deletions = _non_negative_int_or_none(pr_deletions)
    if total_additions is None or total_deletions is None:
        return unavailable_anti_entropy_shadow("pr_totals_incomplete")
    if (
        sum(entry["additions"] for entry in shadow_files) != total_additions
        or sum(entry["deletions"] for entry in shadow_files) != total_deletions
    ):
        return unavailable_anti_entropy_shadow(
            "file_stats_inconsistent_with_pr_totals"
        )
    return evaluate_anti_entropy_shadow({
        "files": shadow_files,
        "in_flight_overlaps": [dict(row) for row in in_flight_overlaps],
        "escalation_texts": list(escalation_texts),
        "overlap_observation_status": overlap_observation_status,
    })


def _normalize_git_diff_path(raw: str) -> str:
    normalized = raw.strip().replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized.lstrip("/")


def _iter_numstat_entries(stdout: str) -> list[tuple[str, str, str | None, str]]:
    """Parse `git diff --numstat -z -M` output, keeping rename path pairs apart.

    Rename records emit an empty path field followed by the previous and
    current paths as separate NUL-terminated tokens, so directory prefixes and
    dot-leading names survive without Git's brace shorthand.
    """
    tokens = stdout.split("\0")
    entries: list[tuple[str, str, str | None, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token:
            continue
        parts = token.split("\t", 2)
        if len(parts) != 3:
            continue
        raw_add, raw_del, raw_path = parts
        prev_raw: str | None = None
        if raw_path == "":
            if index + 1 >= len(tokens):
                break
            prev_raw, raw_path = tokens[index], tokens[index + 1]
            index += 2
            if not prev_raw or not raw_path:
                continue
        entries.append((raw_add, raw_del, prev_raw, raw_path))
    return entries


def evaluate_anti_entropy_shadow_for_git_diff(
    changed_files: list[str],
    *,
    base_ref: str,
    repo_root: Any,
) -> dict[str, Any] | None:
    """Observe-only shadow wrapper for local git diffs (used by canary premerge)."""
    if not changed_files:
        return None
    from pathlib import Path
    import subprocess

    root = Path(repo_root)
    norm = _normalize_git_diff_path
    deduped = list(dict.fromkeys(norm(p) for p in changed_files if norm(p)))
    allowed = set(deduped)
    per_file: dict[str, dict[str, Any]] = {}
    base = (base_ref or "origin/main").strip() or "origin/main"
    diff_target = f"{base}...HEAD"
    try:
        # No `.git` guard: git resolves the repository from any subdirectory too;
        # a root git cannot resolve is unresolved evidence, never a zero diff.
        completed = subprocess.run(
            ["git", "diff", "--numstat", "-z", "-M", diff_target, "--"],
            cwd=root,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        return unavailable_anti_entropy_shadow("base_unresolved:git_unavailable")
    if completed.returncode != 0:
        # A missing base is unresolved evidence, never an empty diff.
        return unavailable_anti_entropy_shadow(f"base_unresolved:{base}")
    for raw_add, raw_del, raw_prev, raw_path in _iter_numstat_entries(completed.stdout):
        norm_path = norm(raw_path)
        prev_path = norm(raw_prev) if raw_prev else None
        prev_path = prev_path or None
        if norm_path not in allowed:
            continue
        if not raw_add.isdigit() or not raw_del.isdigit():
            return unavailable_anti_entropy_shadow("diff_stats_incomplete")
        per_file[norm_path] = {
            "path": norm_path,
            **({"previous_path": prev_path} if prev_path else {}),
            "additions": int(raw_add),
            "deletions": int(raw_del),
        }
    missing = [path for path in deduped if path not in per_file]
    if missing:
        # Paths outside `base...HEAD` (staged, unstaged, untracked, or a rename's
        # old path) must not be zero-filled into a clean measurement.
        return unavailable_anti_entropy_shadow(
            f"diff_incomplete:{len(missing)}_paths_outside_base_range"
        )
    shadow_files = [per_file[path] for path in deduped]
    return evaluate_anti_entropy_shadow({"files": shadow_files})


def read_github_approval_closeout(*, repository: str, exact_head: str) -> dict[str, Any]:
    from .github_source import _fetch_complete_pr_files, fetch_complete_pr_reviews, run_gh_json
    from .review_body import reviewer_declaration_lines
    from ...pr_review import (
        BEHAVIORAL_POLICY_AREAS, CODE_AREAS, _files, _review_conclusion,
        resolve_current_github_login,
    )
    from .selection_execution import normalize_fresh_audit_exact_heads

    targets = normalize_fresh_audit_exact_heads([exact_head])
    exact_head = next(iter(targets))
    number = int(exact_head.split("@", 1)[0])
    login = resolve_current_github_login()
    if not login:
        raise ValueError("approval closeout requires authenticated reviewer identity")
    fields = "number,headRefOid,baseRefOid,state,reviewDecision,author,files,changedFiles,commits"
    args = ["pr", "view", str(number), "--repo", repository, "--json", fields]
    pr = run_gh_json(args)
    if not isinstance(pr, dict):
        raise ValueError("pull-request readback is incomplete")
    base_oid = pr.get("baseRefOid")
    if not isinstance(base_oid, str) or not base_oid.strip():
        raise ValueError("pull-request comparison base is unavailable")
    expected_files = pr.get("changedFiles")
    if not isinstance(expected_files, int) or expected_files < 0:
        raise ValueError("changed-file readback is incomplete")
    if not isinstance(pr.get("files"), list) or len(pr["files"]) != expected_files:
        pr["files"] = _fetch_complete_pr_files(repository=repository, number=str(number),
            expected_count=expected_files, cwd=None, run_gh_json=run_gh_json)
        if pr["files"] is None:
            raise ValueError("changed-file readback is incomplete")
    if any(not isinstance(row, dict) or not isinstance(row.get("path"), str)
           or not row["path"].strip() for row in pr["files"]):
        raise ValueError("changed-file readback is malformed")
    reviews = fetch_complete_pr_reviews(repository=repository, number=str(number),
                                        cwd=None, run_gh_json=run_gh_json)
    # Validate bodies here; the typed owner selects the effective opinion from
    # the complete history. Authentication permits the read, not reviewer scope.
    behavior_bearing = bool({row["area"] for row in _files(pr)} & (CODE_AREAS | BEHAVIORAL_POLICY_AREAS))
    conclusions = []
    for row in reviews:
        review = {"state": row.get("state"), "body": row.get("body"),
                  "author": row.get("user"), "submittedAt": row.get("submitted_at"),
                  "commit": {"oid": row.get("commit_id")}}
        reviewer = row.get("user", {}).get("login") if isinstance(row.get("user"), dict) else None
        conclusion = _review_conclusion(pr | {"reviews": [review]},
            reviewer_login=reviewer, behavior_bearing=behavior_bearing)
        decls = reviewer_declaration_lines(str(row.get("body") or ""))
        conclusions.append(
            conclusion
            | {"review_id": row.get("id")}
            | ({"reviewer_declaration": decls[0]} if decls else {})
        )
    head_oid = str(pr.get("headRefOid") or "").strip()
    commits = pr.get("commits")
    head_committed_at = next(
        (
            commit["committedDate"]
            for commit in (commits if isinstance(commits, list) else [])
            if isinstance(commit, dict)
            and str(commit.get("oid") or "").casefold() == head_oid.casefold()
            and isinstance(commit.get("committedDate"), str)
        ),
        None,
    )
    if (
        isinstance(commits, list)
        and commits
        and head_committed_at is None
        and head_oid
        and any(
            str(row.get("commit_id") or "").casefold() == head_oid.casefold()
            and str(row.get("state") or "").strip().upper() == "COMMENTED"
            for row in reviews
        )
    ):
        head_commit = run_gh_json(["api", f"repos/{repository}/git/commits/{head_oid}"])
        if isinstance(head_commit, dict) and str(head_commit.get("sha") or "").casefold() == head_oid.casefold():
            committer = head_commit.get("committer")
            committed_at = committer.get("date") if isinstance(committer, dict) else None
            if isinstance(committed_at, str) and committed_at.strip():
                head_committed_at = committed_at
    after = run_gh_json(args)
    if not isinstance(after, dict) or after.get("number") != number or after.get("state") != pr.get("state"):
        raise ValueError("pull-request identity or lifecycle changed during readback")
    if after.get("headRefOid") == pr.get("headRefOid") and (
        after.get("baseRefOid") != base_oid or after.get("changedFiles") != expected_files
    ):
        raise ValueError("pull-request comparison changed during readback; retry closeout")
    return plan_approval_closeout({"repository": repository, "expected_exact_head": exact_head,
        "pull_request": pr, "readback_head": after.get("headRefOid"), "reviews": reviews,
        "reviews_complete": True, "review_conclusions": conclusions,
        **({"head_committed_at": head_committed_at} if head_committed_at else {})})
