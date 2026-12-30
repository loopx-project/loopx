"""GitHub readback adapter for exact-head pull-request merge readiness."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "superseded_cancelled_github_urls": (
        ".capabilities.pr_review_queue.check_attempts",
        "superseded_cancelled_github_urls",
    ),
    "GitHubPullRequestNotFoundError": (
        ".capabilities.pr_review_queue.github_source",
        "GitHubPullRequestNotFoundError",
    ),
    "is_github_pull_request_not_found_error": (
        ".capabilities.pr_review_queue.github_source",
        "is_github_pull_request_not_found_error",
    ),
    "_run_gh_json": (".capabilities.pr_review_queue.github_source", "run_gh_json"),
    "build_merge_readiness": (
        ".capabilities.pr_review_queue.merge_readiness",
        "build_merge_readiness",
    ),
    "_normalize_pr": (".pr_review", "_normalize_pr"),
    "_now_iso": (".pr_review", "_now_iso"),
    "_parse_timestamp": (".pr_review", "_parse_timestamp"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_GITHUB_CHECK_SUITE_QUERY = """
query($owner:String!,$name:String!,$number:Int!) {
  repository(owner:$owner,name:$name) {
    pullRequest(number:$number) {
      headRefOid
      commits(last:1) {
        nodes {
          commit {
            oid
            checkSuites(first:100) {
              pageInfo { hasNextPage }
              nodes {
                databaseId status conclusion app { slug }
                workflowRun { createdAt event workflow { databaseId } }
              }
            }
            statusCheckRollup {
              contexts(first:100) {
                pageInfo { hasNextPage }
                nodes {
                  __typename
                  ... on CheckRun {
                    name detailsUrl status conclusion checkSuite { databaseId }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
""".strip()


def _reconcile_cancelled_check_suites(
    pull_request: dict[str, Any], *, repo: str, number: int, cwd: Path | None
) -> None:
    checks = [
        item for item in _as_list(pull_request.get("statusCheckRollup"))
        if isinstance(item, Mapping)
    ]
    if not any(
        item.get("__typename") == "CheckRun"
        and item.get("conclusion") == "CANCELLED"
        and item.get("detailsUrl")
        for item in checks
    ):
        return
    owner, separator, name = repo.partition("/")
    head_oid = pull_request.get("headRefOid")
    if not separator or not owner or not name or not head_oid:
        return
    try:
        response = _resolve("_run_gh_json")(
            ["api", "graphql", "-f", f"query={_GITHUB_CHECK_SUITE_QUERY}",
             "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"number={number}"],
            cwd=cwd,
        )
    except Exception:
        return  # Keep the original cancellations when suite provenance is unavailable.
    if _as_dict(response).get("errors"):
        return
    # A fork branch's target exposes the fork's checks, not the PR workflow suites.
    for field in ("data", "repository", "pullRequest"):
        response = _as_dict(response).get(field)
    pull = _as_dict(response)
    nodes = _as_list(_as_dict(pull.get("commits")).get("nodes"))
    if pull.get("headRefOid") != head_oid or len(nodes) != 1:
        return
    commit = _as_dict(_as_dict(nodes[0]).get("commit"))
    if commit.get("oid") == head_oid:
        urls = _resolve("superseded_cancelled_github_urls")(checks, commit)
        if urls:
            pull_request["superseded_cancelled_check_urls"] = sorted(urls)


def fetch_github_pull_request(
    *,
    repo: str,
    number: int,
    cwd: Path | None = None,
    wait_for_ci: bool = True,
    load_base_profile: bool = False,
    expected_head_oid: str | None = None,
) -> dict[str, Any]:
    fields = (
        "number,title,url,state,isDraft,reviewDecision,mergeStateStatus,mergeable,"
        "headRefName,headRefOid,baseRefName,baseRefOid,author,createdAt,updatedAt,"
        "closedAt,mergedAt,mergeCommit,body,files,changedFiles,additions,"
        "deletions,commits,reviews"
    )
    if wait_for_ci:
        fields += ",statusCheckRollup"
    try:
        payload = _resolve("_run_gh_json")(
            ["pr", "view", str(number), "--json", fields, "--repo", repo],
            cwd=cwd,
        )
    except Exception as exc:
        if _resolve("is_github_pull_request_not_found_error")(exc):
            raise _resolve("GitHubPullRequestNotFoundError")(
                repository=repo,
                number=number,
            ) from exc
        raise
    if not isinstance(payload, dict) or payload.get("number") != number:
        raise RuntimeError("GitHub returned an invalid pull-request readback")
    if wait_for_ci:
        _reconcile_cancelled_check_suites(payload, repo=repo, number=number, cwd=cwd)
    if load_base_profile and (
        expected_head_oid is None
        or str(payload.get("headRefOid") or "").strip().lower()
        == expected_head_oid.strip().lower()
    ):
        from .capabilities.pr_review_queue.repository_profile import (
            attach_base_review_profiles_from_github,
        )

        attach_base_review_profiles_from_github(
            [payload],
            repository=repo,
            cwd=cwd,
            run_gh_json=_resolve("_run_gh_json"),
        )
    return payload


def fetch_github_review_thread_summary(
    *,
    repo: str,
    number: int,
    cwd: Path | None = None,
) -> dict[str, Any]:
    owner, separator, name = repo.partition("/")
    if not separator or not owner or not name:
        raise ValueError("repository must use owner/name form")
    query = """
query($owner:String!,$name:String!,$number:Int!,$cursor:String) {
  repository(owner:$owner,name:$name) {
    pullRequest(number:$number) {
      reviewThreads(first:100,after:$cursor) {
        nodes { isResolved }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
""".strip()
    cursor: str | None = None
    total_count = 0
    unresolved_count = 0
    try:
        for _ in range(10):
            args = [
                "api",
                "graphql",
                "-f",
                f"query={query}",
                "-F",
                f"owner={owner}",
                "-F",
                f"name={name}",
                "-F",
                f"number={number}",
            ]
            if cursor:
                args.extend(["-F", f"cursor={cursor}"])
            payload = _resolve("_run_gh_json")(args, cwd=cwd)
            threads = _as_dict(
                _as_dict(_as_dict(_as_dict(payload).get("data")).get("repository")).get(
                    "pullRequest"
                )
            ).get("reviewThreads")
            if not isinstance(threads, dict):
                raise RuntimeError("review-thread readback is incomplete")
            nodes = _as_list(threads.get("nodes"))
            if any(not isinstance(item, dict) for item in nodes):
                raise RuntimeError("review-thread readback is malformed")
            total_count += len(nodes)
            unresolved_count += sum(
                1 for item in nodes if item.get("isResolved") is not True
            )
            page_info = _as_dict(threads.get("pageInfo"))
            if page_info.get("hasNextPage") is not True:
                return {
                    "schema_version": "github_review_thread_summary_v0",
                    "complete": True,
                    "total_count": total_count,
                    "unresolved_count": unresolved_count,
                }
            cursor = str(page_info.get("endCursor") or "").strip() or None
            if cursor is None:
                raise RuntimeError("review-thread cursor is missing")
    except Exception:
        return {
            "schema_version": "github_review_thread_summary_v0",
            "complete": False,
            "total_count": total_count,
            "unresolved_count": unresolved_count,
            "failure_code": "github_review_thread_read_failed",
        }
    return {
        "schema_version": "github_review_thread_summary_v0",
        "complete": False,
        "total_count": total_count,
        "unresolved_count": unresolved_count,
        "failure_code": "github_review_thread_pagination_limit",
    }


def build_pr_merge_readiness_packet(
    *,
    pull_request: dict[str, Any],
    repository: str,
    expected_exact_head: str,
    reviewer_login: str | None,
    review_threads: Mapping[str, Any],
    source: str,
    self_merge_authorization: str = "unknown",
    wait_for_ci: bool = True,
) -> dict[str, Any]:
    generated_at_text = _resolve("_now_iso")()
    generated_at = _resolve("_parse_timestamp")(generated_at_text) or datetime.now(timezone.utc)
    item = _resolve("_normalize_pr")(
        pull_request,
        reviewer_login=reviewer_login,
        generated_at=generated_at,
        fresh_audit_exact_heads=set(),
        wait_for_ci=wait_for_ci,
        repository=repository,
    )
    payload = _resolve("build_merge_readiness")(
        repository=repository,
        expected_exact_head=expected_exact_head,
        item=item,
        review_threads=review_threads,
        self_merge_authorization=self_merge_authorization,
        source=source,
        wait_for_ci=wait_for_ci,
    )
    payload["generated_at"] = generated_at_text
    return payload
