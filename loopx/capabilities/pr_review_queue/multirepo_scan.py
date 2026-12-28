"""Fail-closed multi-repository exact-target, queue, and readiness scanners for PR review."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import normalize_fresh_audit_exact_heads
from .github_source import (
    GitHubPullRequestHeadMismatchError,
    GitHubPullRequestNotFoundError,
)


class _IncompleteMultiRepoTargetScanError(RuntimeError):
    """Fail-closed error carrying partial multi-repo exact-target scan completeness."""

    def __init__(self, message: str, *, source_scan: dict[str, Any]) -> None:
        super().__init__(message)
        self.source_scan = source_scan


class _IncompleteMultiRepoReadinessError(RuntimeError):
    """Fail-closed error carrying failed repositories for multi-repo merge readiness."""

    def __init__(self, message: str, *, failed_repositories: Sequence[str]) -> None:
        super().__init__(message)
        self.failed_repositories = list(failed_repositories)


def resolve_multirepo_readiness_target(
    *,
    configured_repositories: Sequence[str],
    expected_exact_head: str,
    number: int,
    ci_options: Mapping[str, Any],
    fetch_github_pull_request: Callable[..., dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    """Resolve one exact PR target uniquely across configured repositories."""
    expected_head = expected_exact_head.split("@", 1)[1]
    matched_repo: str | None = None
    matched_pr: dict[str, Any] | None = None
    failed_repos: list[str] = []
    for candidate_repo in configured_repositories:
        try:
            candidate_pr = fetch_github_pull_request(
                repo=candidate_repo,
                number=number,
                load_base_profile=True,
                expected_head_oid=expected_head,
                **ci_options,
            )
        except GitHubPullRequestNotFoundError:
            continue
        except Exception:
            failed_repos.append(candidate_repo)
            continue
        actual_head = str(candidate_pr.get("headRefOid") or "").strip().lower()
        if not actual_head:
            failed_repos.append(candidate_repo)
            continue
        if actual_head == expected_head:
            if matched_repo is not None:
                raise ValueError(
                    f"merge readiness target {expected_exact_head} matched multiple configured repositories "
                    f"({matched_repo}, {candidate_repo}); pass --repo OWNER/REPO explicitly"
                )
            matched_repo = candidate_repo
            matched_pr = candidate_pr
    if failed_repos:
        failed_summary = ", ".join(failed_repos)
        matched_hint = (
            f" (matched in {matched_repo}, but uniqueness across all configured repositories is unverified)"
            if matched_repo is not None
            else ""
        )
        raise _IncompleteMultiRepoReadinessError(
            (
                f"merge readiness target {expected_exact_head} could not be resolved across all configured repositories "
                f"because repository read failed for {failed_summary}{matched_hint}; "
                "retry or pass --repo OWNER/REPO explicitly"
            ),
            failed_repositories=failed_repos,
        )
    if matched_repo is None or matched_pr is None:
        raise ValueError(
            f"merge readiness target {expected_exact_head} was not found in configured repositories"
        )
    return matched_repo, matched_pr


def scan_multirepo_pull_requests(
    *,
    active_repositories: Sequence[str],
    target_exact_heads: Sequence[str],
    limit: int,
    state_filter: str,
    since: str | None,
    scan_options: Mapping[str, Any],
    scan_github_pull_request_targets: Callable[..., dict[str, Any]],
    scan_github_pull_requests: Callable[..., dict[str, Any]],
) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    """Scan exact targets or lifecycle queues across multiple configured repositories."""
    if target_exact_heads:
        requested_targets = sorted(
            normalize_fresh_audit_exact_heads(target_exact_heads),
            key=lambda item: (int(item.split("@", 1)[0]), item),
        )
        combined_prs: list[dict[str, Any]] = []
        combined_states: list[dict[str, Any]] = []
        failed_read_repos: list[str] = []
        for target in requested_targets:
            matched_rows: list[dict[str, Any]] = []
            target_failed_repos: list[str] = []
            head_mismatches: list[GitHubPullRequestHeadMismatchError] = []
            for repo_slug in active_repositories:
                try:
                    repo_scan = scan_github_pull_request_targets(
                        repository=repo_slug,
                        exact_heads=[target],
                        **scan_options,
                    )
                except GitHubPullRequestNotFoundError:
                    continue
                except GitHubPullRequestHeadMismatchError as mismatch:
                    head_mismatches.append(mismatch)
                    continue
                except Exception:
                    target_failed_repos.append(repo_slug)
                    if repo_slug not in failed_read_repos:
                        failed_read_repos.append(repo_slug)
                    combined_states.append(
                        {
                            "state": "exact_targets",
                            "repository": repo_slug,
                            "target_exact_head": target,
                            "fetch_limit": 1,
                            "fetched_count": 0,
                            "included_after_window": 0,
                            "detail_read_failures": 1,
                            "source_saturated": False,
                            "source_read_valid": False,
                        }
                    )
                    continue
                repo_states = [
                    dict(state_row) | {"repository": repo_slug}
                    for state_row in (repo_scan.get("states") or [])
                    if isinstance(state_row, dict)
                ]
                repo_detail_failures = sum(
                    int(state_row.get("detail_read_failures") or 0)
                    for state_row in repo_states
                )
                repo_invalid = (
                    repo_scan.get("complete") is not True
                    or repo_detail_failures > 0
                    or any(
                        state_row.get("source_read_valid") is False
                        for state_row in repo_states
                    )
                )
                if repo_invalid:
                    target_failed_repos.append(repo_slug)
                    if repo_slug not in failed_read_repos:
                        failed_read_repos.append(repo_slug)
                    if repo_states:
                        combined_states.extend(repo_states)
                    else:
                        combined_states.append(
                            {
                                "state": "exact_targets",
                                "repository": repo_slug,
                                "target_exact_head": target,
                                "fetch_limit": 1,
                                "fetched_count": 0,
                                "included_after_window": 0,
                                "detail_read_failures": max(1, repo_detail_failures),
                                "source_saturated": False,
                                "source_read_valid": False,
                            }
                        )
                    continue
                combined_states.extend(repo_states)
                for row in repo_scan.get("pull_requests") or []:
                    if isinstance(row, dict):
                        row["repository"] = repo_slug
                        matched_rows.append(row)
            if len(matched_rows) > 1:
                matched_repos = ", ".join(
                    str(row.get("repository") or "") for row in matched_rows
                )
                raise ValueError(
                    f"target exact head {target} matched multiple configured repositories "
                    f"({matched_repos}); pass --repo OWNER/REPO explicitly"
                )
            if target_failed_repos:
                failed_summary = ", ".join(target_failed_repos)
                matched_hint = (
                    f" (matched in {matched_rows[0]['repository']}, but uniqueness across all configured repositories is unverified)"
                    if matched_rows
                    else ""
                )
                raise _IncompleteMultiRepoTargetScanError(
                    (
                        f"target exact head {target} could not be resolved across all configured repositories "
                        f"because repository read failed for {failed_summary}{matched_hint}; "
                        "retry or pass --repo OWNER/REPO explicitly"
                    ),
                    source_scan={
                        "schema_version": "pr_review_source_scan_v0",
                        "complete": False,
                        "mode": "exact_targets",
                        "repositories": list(active_repositories),
                        "failed_repositories": list(failed_read_repos),
                        "requested_exact_heads": requested_targets,
                        "observed_exact_heads": [],
                        "states": combined_states,
                    },
                )
            if not matched_rows:
                if len(active_repositories) == 1 and len(head_mismatches) == 1:
                    raise head_mismatches[0]
                raise ValueError(
                    f"target exact head {target} was not found in configured repositories"
                )
            combined_prs.extend(matched_rows)
        source_scan = {
            "schema_version": "pr_review_source_scan_v0",
            "complete": True,
            "mode": "exact_targets",
            "repositories": list(active_repositories),
            "requested_exact_heads": requested_targets,
            "observed_exact_heads": requested_targets,
            "pull_requests": combined_prs,
            "states": combined_states
            or [
                {
                    "state": "exact_targets",
                    "fetch_limit": len(requested_targets),
                    "fetched_count": len(combined_prs),
                    "included_after_window": len(combined_prs),
                    "detail_read_failures": 0,
                    "source_saturated": False,
                    "source_read_valid": True,
                }
            ],
        }
        return source_scan, "github_cli_exact_targets", combined_prs

    combined_prs = []
    combined_overlap_peers: list[dict[str, Any]] = []
    combined_states = []
    repo_complete = True
    for repo_slug in active_repositories:
        repo_scan = scan_github_pull_requests(
            repo=repo_slug,
            limit=max(1, limit) + 1,
            state_filter=state_filter,
            since=since,
            **scan_options,
        )
        if repo_scan.get("complete") is not True:
            repo_complete = False
        for row in repo_scan.get("pull_requests") or []:
            if isinstance(row, dict):
                row["repository"] = repo_slug
                combined_prs.append(row)
        for peer in repo_scan.get("overlap_peers") or []:
            if isinstance(peer, dict):
                combined_overlap_peers.append(dict(peer) | {"repository": repo_slug})
        for state_row in repo_scan.get("states") or []:
            if isinstance(state_row, dict):
                combined_states.append(dict(state_row) | {"repository": repo_slug})
    source_scan = {
        "schema_version": "pr_review_source_scan_v0",
        "complete": repo_complete,
        "repositories": list(active_repositories),
        "pull_requests": combined_prs,
        "overlap_peers": combined_overlap_peers,
        "states": combined_states,
    }
    return source_scan, "github_cli", combined_prs
