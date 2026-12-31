"""Tests for GitHub PR exact-head review signals and protected Steward PR merges."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

import pytest

from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.github_pr_evidence import (
    _GITHUB_PR_LIST_MAX_PAGES,
    _normalize_graphql_pr_node,
    inspect_github_pull_request,
    observe_github_repository_prs,
    parse_github_pr_target,
    summarize_github_pr_signal,
)
from loopx.capabilities.native_chat.steward_monitor import _observe_github_repository_prs
from test_chat_team_plan_action import _fixture
from test_native_steward_private import finish, steward  # noqa: F811,F401


def _valid_bilingual_body(
    *,
    head_oid: str,
    verdict: str,
    reviewer: str,
    author_owned: bool = False,
) -> str:
    header = (
        "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)"
        if author_owned and verdict == "APPROVE"
        else "Request changes conclusion (author-owned PR; GitHub blocks formal self-review)"
        if author_owned and verdict == "REQUEST_CHANGES"
        else "Exact-head review conclusion"
    )
    return (
        f"Reviewer: {reviewer}\n\n"
        f"{header}\n\n"
        "## 动机 / Motivation\n\n"
        "Verify that the repository control plane and pull request state remain synchronized across exact head commits and review conclusions.\n\n"
        "## 改动思路 / Approach\n\n"
        "Bind every preview and confirmation digest to the exact pull request head commit and reviewer conclusion so stale or unverified comments cannot authorize a protected merge.\n\n"
        "## 具体改动 / Changes\n\n"
        f"Exact head `{head_oid}` evaluated across Python and TypeScript control-plane modules, repository slug normalization helpers, exact-head review verification, and end-to-end confirmation round trips with negative drift checks.\n\n"
        "## 对主干的风险 / Risks\n\n"
        "Low risk to main branch stability because protected merges remain gated behind explicit owner confirmation, repository authorization scopes, head commit matching, and fail-closed stale detection on upstream changes.\n\n"
        "## 我的整体评价 / Verdict\n\n"
        f"All tested code paths satisfy the repository quality bar at exact head commit `{head_oid}` with clear negative boundary protection and no unverified side effects.\n\n"
        f"English Verdict: {verdict}\n"
    )


def _sample_pr(
    *,
    number: int = 42,
    head_oid: str = "a" * 40,
    author: str = "loopx-agent",
    review_decision: str = "REVIEW_REQUIRED",
    merge_state: str = "BLOCKED",
    mergeable: str = "MERGEABLE",
    state: str = "OPEN",
    merge_commit: dict[str, Any] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    checks: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "number": number,
        "title": f"PR #{number}",
        "url": f"https://github.com/org/repo/pull/{number}",
        "state": state,
        "headRefOid": head_oid,
        "headRefName": "codex/test-pr",
        "baseRefName": "main",
        "isDraft": False,
        "author": {"login": author},
        "reviewDecision": review_decision,
        "mergeStateStatus": merge_state,
        "mergeable": mergeable,
        "updatedAt": "2030-01-01T09:00:00Z",
        "mergedAt": "2030-01-01T09:10:00Z" if state == "MERGED" else None,
        "mergeCommit": merge_commit,
        "reviews": reviews or [],
        "statusCheckRollup": checks
        or [{"conclusion": "SUCCESS", "status": "COMPLETED", "name": "unit-tests"}],
    }


def test_parse_github_pr_target_shapes() -> None:
    assert parse_github_pr_target("https://github.com/org/repo/pull/42") == ("org/repo", 42)
    assert parse_github_pr_target("git:github.com/org/repo#42") == ("org/repo", 42)
    assert parse_github_pr_target("org/repo#42") == ("org/repo", 42)
    assert parse_github_pr_target("#42", default_repository="org/repo") == ("org/repo", 42)
    with pytest.raises(ValueError):
        parse_github_pr_target("#42")
    with pytest.raises(ValueError):
        parse_github_pr_target("merge PR 42 and also 43")


@pytest.mark.parametrize(("request_at", "approval_at", "provider_decision", "last_id", "expected"), [
    ("2030-01-01T08:00:00Z", "2030-01-01T01:00:00-08:00", "REVIEW_REQUIRED", "PRR_approve", "APPROVE"),
    ("2030-01-01T08:00:00Z", "2030-01-01T09:00:00Z", "REVIEW_REQUIRED", "PRR_approve", "APPROVE"),
    ("2030-01-01T08:00:00Z", "2030-01-01T15:00:00+08:00", "REVIEW_REQUIRED", "PRR_request", "REQUEST_CHANGES"),
    ("2030-01-01T08:00:00Z", "2030-01-01T16:00:00+08:00", "REVIEW_REQUIRED", "PRR_approve", "APPROVE"),
    ("unreadable", "2030-01-01T01:00:00-08:00", "REVIEW_REQUIRED", "PRR_request", "REQUEST_CHANGES"),
    ("2030-01-01T08:00:00Z", "2030-01-01T01:00:00-08:00", "CHANGES_REQUESTED", "PRR_approve", "REQUEST_CHANGES"),
], ids=["later-offset-approval", "utc-control", "later-request", "equal-utc-instants",
        "unreadable-actionable-time", "provider-request-still-blocks"])
def test_exact_head_review_summary_orders_known_instants_and_retains_legacy_evidence(
    request_at: str, approval_at: str, provider_decision: str, last_id: str, expected: str,
) -> None:
    head = "e" * 40
    reviewer = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    same_reviewer = {"author": {"login": "fixture-reviewer"}, "commit": {"oid": head}}
    reviews = [
        {**same_reviewer, "id": "PRR_approve", "state": "APPROVED", "submittedAt": approval_at,
         "body": _valid_bilingual_body(head_oid=head, verdict="APPROVE", reviewer=reviewer)},
        {**same_reviewer, "id": "PRR_comment", "state": "COMMENTED", "body": "An undated comment."},
        {**same_reviewer, "id": "PRR_request", "state": "CHANGES_REQUESTED", "submittedAt": request_at,
         "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=reviewer)},
    ]
    summary = summarize_github_pr_signal(_sample_pr(
        head_oid=head, author="fixture-author", reviews=reviews, review_decision=provider_decision,
    ))["review_summary"]
    exact_reviews = summary["exact_head_reviews"]

    assert (summary["effective_verdict"], exact_reviews[-1]["id"]) == (expected, last_id)
    assert exact_reviews[0]["id"] == "PRR_comment"
    assert {review["id"]: review["submitted_at"] for review in exact_reviews} == {
        "PRR_approve": approval_at, "PRR_request": request_at, "PRR_comment": None,
    }
    assert summary["has_review_conflict"] is (provider_decision == "CHANGES_REQUESTED")


def test_summarize_pr_distinguishes_gpt_gemini_fallback_stale_casual_and_conflict() -> None:
    head = "b" * 40
    old = "0" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    gemini_decl = "model_agent · Gemini 3.1 Pro · Google"

    # Author-owned exact-head GPT APPROVE fallback vs Gemini self-review on the same head
    row = _sample_pr(
        head_oid=head,
        reviews=[
            {
                "id": "PRR_stale",
                "author": {"login": "reviewer-gpt"},
                "state": "APPROVED",
                "commit": {"oid": old},
                "submittedAt": "2030-01-01T08:00:00Z",
                "body": _valid_bilingual_body(head_oid=old, verdict="APPROVE", reviewer=gpt_decl),
            },
            {
                "id": "PRR_casual",
                "author": {"login": "random-user"},
                "state": "COMMENTED",
                "commit": {"oid": head},
                "submittedAt": "2030-01-01T08:10:00Z",
                "body": "approve",
            },
            {
                "id": "PRR_gemini",
                "author": {"login": "loopx-agent"},
                "state": "COMMENTED",
                "commit": {"oid": head},
                "submittedAt": "2030-01-01T08:20:00Z",
                "body": _valid_bilingual_body(
                    head_oid=head, verdict="APPROVE", reviewer=gemini_decl, author_owned=True
                ),
            },
            {
                "id": "PRR_gpt",
                "author": {"login": "loopx-agent"},
                "state": "COMMENTED",
                "commit": {"oid": head},
                "submittedAt": "2030-01-01T08:30:00Z",
                "body": _valid_bilingual_body(
                    head_oid=head, verdict="APPROVE", reviewer=gpt_decl, author_owned=True
                ),
            },
        ],
        checks=[
            {"conclusion": "SUCCESS", "status": "COMPLETED", "name": "ci-pass"},
            {"conclusion": "FAILURE", "status": "COMPLETED", "name": "pages-build"},
        ],
    )
    summary = summarize_github_pr_signal(row)
    rs = summary["review_summary"]
    assert rs["stale_review_count"] == 1
    assert rs["has_review_conflict"] is False
    assert rs["effective_verdict"] == "APPROVE"
    assert summary["bypassed_gates"] == ["REVIEW_REQUIRED", "BLOCKED_MERGE_STATE", "FAILING_CHECKS"]
    assert summary["checks_summary"] == {"total": 2, "pass_count": 1, "fail_count": 1, "pending_count": 0}
    casual = next(item for item in rs["exact_head_reviews"] if item["id"] == "PRR_casual")
    assert casual["valid_verdict_review"] is False and casual["formal_github_verdict"] is None
    decls = [item["reviewer_declaration"] for item in rs["exact_head_reviews"] if item["valid_verdict_review"]]
    assert gemini_decl in decls and gpt_decl in decls

    # Author-owned REQUEST_CHANGES fallback under REVIEW_REQUIRED
    req_changes = summarize_github_pr_signal(
        _sample_pr(
            head_oid=head,
            reviews=[
                {
                    "id": "PRR_rc",
                    "author": {"login": "loopx-agent"},
                    "state": "COMMENTED",
                    "commit": {"oid": head},
                    "submittedAt": "2030-01-01T08:40:00Z",
                    "body": _valid_bilingual_body(
                        head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl, author_owned=True
                    ),
                }
            ],
        )
    )
    assert req_changes["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"

    # Conflicting exact-head reviews force conflict + REQUEST_CHANGES
    conflicted = summarize_github_pr_signal(
        _sample_pr(
            head_oid=head,
            reviews=[
                row["reviews"][3],
                {
                    "id": "PRR_block",
                    "author": {"login": "reviewer-two"},
                    "state": "CHANGES_REQUESTED",
                    "commit": {"oid": head},
                    "submittedAt": "2030-01-01T08:45:00Z",
                    "body": _valid_bilingual_body(
                        head_oid=head, verdict="REQUEST_CHANGES", reviewer=gemini_decl
                    ),
                },
            ],
        )
    )
    assert conflicted["review_summary"]["has_review_conflict"] is True
    assert conflicted["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"


def _graphql_page(
    nodes: list[dict[str, Any]], *, has_next_page: bool = False, end_cursor: str | None = None
) -> dict[str, Any]:
    return {
        "data": {
            "repository": {
                "pullRequests": {
                    "pageInfo": {"hasNextPage": has_next_page, "endCursor": end_cursor},
                    "nodes": nodes,
                }
            }
        }
    }


def _graphql_node(row: dict[str, Any], *, contexts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    copied = dict(row)
    default_contexts = copied.pop("statusCheckRollup", [])
    rollup_contexts = contexts if contexts is not None else default_contexts
    copied["reviews"] = {"nodes": copied.get("reviews") or [], "pageInfo": {"hasPreviousPage": False}}
    copied["latestReviews"] = {"nodes": [], "pageInfo": {"hasNextPage": False}}
    copied["commits"] = {
        "nodes": [
            {
                "commit": {
                    "statusCheckRollup": {
                        "contexts": {
                            "nodes": rollup_contexts,
                        }
                    }
                }
            }
        ]
    }
    return copied


def test_observe_github_repository_prs_enriches_signal_summary(monkeypatch) -> None:
    head_99 = "c" * 40
    head_101 = "1" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    pr_99 = _graphql_node(
        _sample_pr(
            number=99,
            head_oid=head_99,
            reviews=[
                {
                    "id": "PRR_99",
                    "author": {"login": "loopx-agent"},
                    "state": "COMMENTED",
                    "commit": {"oid": head_99},
                    "submittedAt": "2030-01-01T08:30:00Z",
                    "body": _valid_bilingual_body(
                        head_oid=head_99, verdict="REQUEST_CHANGES", reviewer=gpt_decl, author_owned=True
                    ),
                }
            ],
        )
    )
    pr_101 = _graphql_node(
        _sample_pr(number=101, head_oid=head_101),
        contexts=[
            {"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"__typename": "StatusContext", "context": "gate", "state": "FAILURE"},
        ],
    )
    seen_cursors: list[str | None] = []

    def fake_run(cmd, **_kwargs):
        assert cmd[:3] == ["gh", "api", "graphql"]
        cursor_args = [arg for arg in cmd if arg.startswith("cursor=")]
        cursor = cursor_args[0].split("=", 1)[1] if cursor_args else None
        seen_cursors.append(cursor)
        if cursor is None:
            body = _graphql_page([pr_101], has_next_page=True, end_cursor="cursor-page-2")
        else:
            assert cursor == "cursor-page-2"
            # Include duplicate PR 101 across page shift + new PR 99 to test deduplication & sorting.
            body = _graphql_page([pr_101, pr_99], has_next_page=False, end_cursor="cursor-end")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", fake_run)
    observed = _observe_github_repository_prs("org/repo")
    assert seen_cursors == [None, "cursor-page-2"]
    assert observed["status"] == "ok" and [item["number"] for item in observed["items"]] == [99, 101]
    assert observed["items"][0]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert observed["items"][1]["checks_summary"] == {
        "total": 2,
        "pass_count": 1,
        "fail_count": 1,
        "pending_count": 0,
    }


def test_observe_github_repository_prs_fails_closed_on_page_error(monkeypatch) -> None:
    calls = 0

    def fake_run(cmd, **_kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            body = _graphql_page([_graphql_node(_sample_pr(number=10))], has_next_page=True, end_cursor="p2")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="502 Bad Gateway")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", fake_run)
    observed = _observe_github_repository_prs("org/repo")
    assert observed == {"status": "unavailable", "repository": "org/repo"}
    assert calls == 5

    non_transient_calls = 0

    def forbidden_run(cmd, **_kwargs):
        nonlocal non_transient_calls
        non_transient_calls += 1
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="gh: HTTP 403\n")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", forbidden_run)
    assert _observe_github_repository_prs("org/repo") == {"status": "unavailable", "repository": "org/repo"}
    assert non_transient_calls == 1

    def graphql_errors_run(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"errors": [{"message": "timeout"}]}), stderr="")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", graphql_errors_run)
    assert _observe_github_repository_prs("org/repo") == {"status": "unavailable", "repository": "org/repo"}


@pytest.mark.parametrize("coverage", ["missing", "invalid", "missing_number", "cursor_cycle"])
def test_observe_github_repository_prs_rejects_incomplete_coverage(coverage) -> None:
    first = _graphql_page([_graphql_node(_sample_pr(number=10))], has_next_page=True, end_cursor="p2")
    last = _graphql_page([_graphql_node(_sample_pr(number=11))])
    connection = last["data"]["repository"]["pullRequests"]
    if coverage == "missing":
        connection.pop("pageInfo")
    elif coverage == "invalid":
        connection["pageInfo"]["hasNextPage"] = "false"
    elif coverage == "missing_number":
        connection["nodes"][0].pop("number")
    elif coverage == "cursor_cycle":
        connection["pageInfo"].update(hasNextPage=True, endCursor="p2")
    pages = iter([first, last])

    def run(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(next(pages)), stderr="")

    assert observe_github_repository_prs("org/repo", runner=run) == {
        "status": "unavailable", "repository": "org/repo",
    }


@pytest.mark.parametrize("diagnostic", [None, "invalid UTF-8 string", "unexpected end of JSON input"])
def test_pr_page_decoding_failure_retries_only_that_cursor_and_never_uses_partial_results(diagnostic) -> None:
    attempts = []

    def runner(cmd, **_kwargs):
        query = next(arg for arg in cmd if arg.startswith("query="))
        cursor = next((arg for arg in cmd if arg.startswith("cursor=")), None)
        size = int(re.search(r"first:\s*(\d+),", query).group(1))
        attempts.append((size, cursor))
        if cursor and size == 50:
            if diagnostic is None:
                raise UnicodeDecodeError("utf-8", bytes([255]), 0, 1, "invalid start byte")
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=diagnostic + "\n")
        page = _graphql_page([_graphql_node(_sample_pr(number=22 if cursor else 11))],
                             has_next_page=not cursor, end_cursor=None if cursor else "next")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(page), stderr="")

    observed = observe_github_repository_prs("org/repo", runner=runner)
    assert observed["status"] == "ok"
    assert [item["number"] for item in observed["items"]] == [11, 22]
    assert attempts == [(50, None), (50, "cursor=next"), (25, "cursor=next")]

    def broken(cmd, **_kwargs):
        if diagnostic is None:
            raise UnicodeDecodeError("utf-8", bytes([255]), 0, 1, "invalid start byte")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=diagnostic + "\n")

    assert observe_github_repository_prs("org/repo", runner=broken) == {
        "status": "unavailable", "repository": "org/repo",
    }


def test_observe_github_repository_prs_steps_down_page_size_on_transient_gateway_errors() -> None:
    attempts: list[tuple[int, str | None]] = []

    def step_down_run(cmd, **_kwargs):
        query_arg = next(arg for arg in cmd if arg.startswith("query="))
        cursor_args = [arg.split("=", 1)[1] for arg in cmd if arg.startswith("cursor=")]
        cursor = cursor_args[0] if cursor_args else None
        page_match = re.search(r"first:\s*(\d+),", query_arg)
        assert page_match is not None
        page_size = int(page_match.group(1))
        attempts.append((page_size, cursor))
        if page_size == 50:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="gh: HTTP 502\n")
        if page_size == 25:
            raise subprocess.TimeoutExpired(cmd, timeout=20)
        if cursor is None:
            body = _graphql_page(
                [_graphql_node(_sample_pr(number=201))],
                has_next_page=True,
                end_cursor="cursor-page-2",
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
        assert cursor == "cursor-page-2"
        body = _graphql_page(
            [_graphql_node(_sample_pr(number=202))],
            has_next_page=False,
            end_cursor=None,
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    observed = observe_github_repository_prs("org/repo", runner=step_down_run)
    assert observed["status"] == "ok"
    assert [item["number"] for item in observed["items"]] == [201, 202]
    assert attempts == [(50, None), (25, None), (15, None), (15, "cursor-page-2")]


def test_observe_github_repository_prs_paginates_beyond_top_100_and_marks_truncation(monkeypatch) -> None:
    pages: list[list[dict[str, Any]]] = [
        [_graphql_node(_sample_pr(number=page * 20 + idx + 1)) for idx in range(20)]
        for page in range(7)
    ]

    def paged_run(cmd, **_kwargs):
        cursor_args = [arg for arg in cmd if arg.startswith("cursor=")]
        page_idx = 0 if not cursor_args else int(cursor_args[0].split("cursor-p", 1)[1])
        has_next = page_idx < len(pages) - 1
        body = _graphql_page(pages[page_idx], has_next_page=has_next, end_cursor=f"cursor-p{page_idx + 1}")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", paged_run)
    assert _GITHUB_PR_LIST_MAX_PAGES >= 25
    full = _observe_github_repository_prs("org/repo")
    assert full["status"] == "ok" and "truncated" not in full
    assert [item["number"] for item in full["items"]] == list(range(1, 141))

    capped = observe_github_repository_prs("org/repo", runner=paged_run, max_pages=6)
    assert capped["status"] == "ok" and capped.get("truncated") is True
    assert [item["number"] for item in capped["items"]] == list(range(1, 121))

    for bad in (0, -1, True):
        with pytest.raises(ValueError, match="max_pages"):
            observe_github_repository_prs("org/repo", runner=paged_run, max_pages=bad)


def test_inspect_github_pull_request_attaches_rest_html_url() -> None:
    head = "d" * 40
    pr_row = _sample_pr(
        number=42,
        head_oid=head,
        reviews=[
            {
                "id": "PRR_node_42",
                "author": {"login": "gpt-reviewer"},
                "state": "APPROVED",
                "commit": {"oid": head},
                "submittedAt": "2030-01-01T08:30:00Z",
                "body": _valid_bilingual_body(
                    head_oid=head, verdict="APPROVE", reviewer="model_agent · gpt-6.2-sol · OpenAI"
                ),
            }
        ],
    )
    rest_reviews = [
        {
            "id": 998877,
            "node_id": "PRR_node_42",
            "html_url": "https://github.com/org/repo/pull/42#pullrequestreview-998877",
            "user": {"login": "gpt-reviewer"},
            "state": "APPROVED",
            "commit_id": head,
            "submitted_at": "2030-01-01T08:30:00Z",
        }
    ]

    def runner(cmd, **_kwargs):
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_row), stderr="")
        if cmd[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(rest_reviews), stderr="")
        raise AssertionError(cmd)

    inspected = inspect_github_pull_request("org/repo", 42, runner=runner)
    assert inspected is not None
    exact = inspected["review_summary"]["exact_head_reviews"][0]
    assert exact["url"] == "https://github.com/org/repo/pull/42#pullrequestreview-998877"


def _review_page_stdout(rows, link=None) -> str:
    fields = ["HTTP/2 200 OK", "Content-Type: application/json"]
    if link is not None:
        fields.append(f"Link: {link}")
    return "\r\n".join(fields) + "\r\n\r\n" + json.dumps(rows)


@pytest.mark.parametrize(("views", "rest", "expected"), [
    ([("view-a", "offset", None)], [(None, "utc", "101")], {"view-a": "101"}),
    ([("view-a", "offset", None)], [("view-a", "later", "101"), (None, "offset", "102")], {"view-a": "101"}),
    ([("view-a", "utc", None)], [(None, "utc", "101"), (None, "offset", "102")], {"view-a": None}),
    ([("view-a", "utc", None)], [(None, "utc", "101"), (None, "offset", None)], {"view-a": None}),
    ([("view-a", "utc", None), ("view-b", "offset", None)], [(None, "utc", "101")],
     {"view-a": None, "view-b": None}),
    ([("view-a", "utc", None)], [("rest-b", "utc", "101")], {"view-a": None}),
    ([("view-a", "invalid", None)], [(None, "invalid", "101")], {"view-a": None}),
    ([("view-a", "utc", "100"), ("view-b", "later", None)],
     [("view-a", "utc", "101"), (None, "later", "102")], {"view-a": "100", "view-b": "102"}),
    ([("view-a", "utc", None)], [("view-a", "utc", "101"), ("view-a", "offset", "102")], {"view-a": None}),
    ([("view-a", "utc", None), ("rest-0", "later", None)],
     [(None, "utc", "101")] + [(f"rest-{index}", "later", str(200 + index)) for index in range(99)],
     {"view-a": None, "rest-0": "200"}),
], ids=["equivalent-offset", "direct-id-precedence", "multiple-rest-matches", "unlinked-rest-candidate",
        "multiple-view-matches", "different-known-node", "unreadable-time", "preserve-source-link",
        "conflicting-direct-links", "full-page-holds-fallback"])
def test_inspect_github_pull_request_correlates_only_unique_review_links(views, rest, expected) -> None:
    head = "d" * 40
    timestamps = {
        "utc": "2030-01-01T08:30:00Z",
        "offset": "2030-01-01T16:30:00+08:00",
        "later": "2030-01-01T08:30:01Z",
        "invalid": "unreadable",
    }
    prefix = "https://github.com/org/repo/pull/42#pullrequestreview-"
    pr_row = _sample_pr(number=42, head_oid=head, reviews=[
        {"id": node, "author": {"login": "fixture-reviewer"}, "state": "COMMENTED",
         "commit": {"oid": head}, "submittedAt": timestamps[stamp], "url": prefix + link if link else None}
        for node, stamp, link in views
    ])
    rest_rows = [
        {"node_id": node, "user": {"login": "fixture-reviewer"}, "state": "COMMENTED",
         "commit_id": head, "submitted_at": timestamps[stamp], "html_url": prefix + link if link else None}
        for node, stamp, link in rest
    ]

    def runner(cmd, **_kwargs):
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(pr_row))
        if cmd[:2] == ["gh", "api"]:
            if "--include" not in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(rest_rows))
            if "page=2" in cmd[2].split("&"):
                raise subprocess.TimeoutExpired(cmd, _kwargs["timeout"])
            link = '<https://api.github.com/repositories/42/pulls/42/reviews?page=2>; rel="next"' if len(rest_rows) == 100 else None
            return subprocess.CompletedProcess(cmd, 0, stdout=_review_page_stdout(rest_rows, link))
        raise AssertionError(cmd)

    inspected = inspect_github_pull_request("org/repo", 42, runner=runner)
    assert inspected is not None
    reviews = inspected["review_summary"]["exact_head_reviews"]
    assert {review["id"]: review["url"] for review in reviews} == {
        node: prefix + link if link else None for node, link in expected.items()
    }
    assert {review["id"]: review["submitted_at"] for review in reviews} == {
        node: timestamps[stamp] for node, stamp, _ in views
    }


@pytest.mark.parametrize("ambiguous", [False, True])
def test_inspect_github_pull_request_reads_later_ids_before_correlating_fallback(ambiguous) -> None:
    head = "d" * 40
    stamp = "2030-01-01T08:30:00Z"
    prefix = "https://github.com/org/repo/pull/42#pullrequestreview-"
    row = _sample_pr(number=42, head_oid=head, reviews=[
        {"id": node, "author": {"login": lookup}, "state": "COMMENTED", "commit": {"oid": head},
         "submittedAt": stamp}
        for node, lookup in (("fallback", "fixture-author"), ("later-id", "fixture-maintainer"))
    ])
    candidate = {"html_url": prefix + "101", "user": {"login": "fixture-author"},
                 "state": "COMMENTED", "commit_id": head, "submitted_at": stamp}
    later_page = [{"node_id": "later-id", "html_url": prefix + "102"}]
    if ambiguous:
        later_page.append({**candidate, "html_url": prefix + "103"})
    paths = []

    def runner(cmd, **_kwargs):
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(row))
        assert cmd[:2] == ["gh", "api"]
        paths.append(cmd[2])
        if len(paths) == 2:
            return subprocess.CompletedProcess(cmd, 0, stdout=_review_page_stdout(
                later_page, '<https://api.github.com/repositories/42/pulls/42/reviews?page=1>; rel="prev"',
            ))
        if "--include" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps([candidate]))
        return subprocess.CompletedProcess(cmd, 0, stdout=_review_page_stdout(
            [candidate], '<https://api.github.com/repositories/42/pulls/42/reviews?page=2>; rel="next"',
        ))

    result = inspect_github_pull_request("org/repo", 42, runner=runner)
    assert result is not None
    assert {review["id"]: review["url"] for review in result["review_summary"]["exact_head_reviews"]} == {
        "fallback": None if ambiguous else prefix + "101", "later-id": prefix + "102",
    }
    assert paths == ["repos/org/repo/pulls/42/reviews?per_page=100&page=1",
                     "repos/org/repo/pulls/42/reviews?per_page=100&page=2"]


@pytest.mark.parametrize(("stop", "expected_reads"), [
    ("page-cap", 3), ("timeout", 2), ("wall-budget", 1), ("malformed-link", 1), ("body-only", 1),
])
def test_inspect_github_pull_request_keeps_direct_links_when_pages_are_incomplete(
    stop: str, expected_reads: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat import github_pr_evidence

    head = "d" * 40
    stamp = "2030-01-01T08:30:00Z"
    prefix = "https://github.com/org/repo/pull/42#pullrequestreview-"
    row = _sample_pr(number=42, head_oid=head, reviews=[
        {"id": node, "author": {"login": "fixture-reviewer"}, "state": "COMMENTED",
         "commit": {"oid": head}, "submittedAt": review_time}
        for node, review_time in (("direct", "2030-01-01T08:30:01Z"), ("fallback", stamp))
    ])
    first_page = [
        {"node_id": "direct", "html_url": prefix + "101"},
        {"html_url": prefix + "102", "user": {"login": "fixture-reviewer"}, "state": "COMMENTED",
         "commit_id": head, "submitted_at": stamp},
    ]
    clock, budgets = 0.0, []
    monkeypatch.setattr(github_pr_evidence, "monotonic", lambda: clock, raising=False)

    def runner(cmd, **kwargs):
        nonlocal clock
        if cmd[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(row))
        assert cmd[:2] == ["gh", "api"]
        budgets.append(kwargs["timeout"])
        if stop == "timeout" and len(budgets) == 2:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        clock += 10 if stop == "wall-budget" else 2
        candidates = first_page if len(budgets) == 1 else []
        if stop == "body-only" or "--include" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(candidates))
        link = "incomplete header" if stop == "malformed-link" else (
            f'<https://api.github.com/repositories/42/pulls/42/reviews?page={len(budgets) + 1}>; rel="next"'
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=_review_page_stdout(candidates, link))

    result = inspect_github_pull_request("org/repo", 42, runner=runner)
    assert result is not None
    assert {review["id"]: review["url"] for review in result["review_summary"]["exact_head_reviews"]} == {
        "direct": prefix + "101", "fallback": None,
    }
    assert budgets == [10.0, 8.0, 6.0][:expected_reads]


def _steward_with_repo(steward_comp, tmp_path):
    store, runtime, *_ = steward_comp
    _project, registry, _ = _fixture(tmp_path / "canonical", runtime_root=store.root.parent)
    data = json.loads(registry.read_text())
    data["goals"][0]["task_repository"] = "git:github.com/org/repo"
    runtime.registry_path.write_text(json.dumps(data))
    return steward_comp


def _redeliver_without_writes(transport, provider, event):
    # Provider writes alone hide repeated sends under the same idempotency key.
    calls = len(provider.calls)
    writes = list(provider.writes)
    transport.admit("steward-app", event)
    transport.reconcile()
    assert provider.writes == writes
    assert not _send_attempts(provider, calls)


def _send_attempts(provider, start):
    return [args for args in provider.calls[start:] if "--dry-run" not in args
            and ("+messages-send" in args or "+messages-reply" in args)]


@pytest.mark.parametrize(("decision", "admin_bypass", "policy_blocked"), [
    ("confirm", False, False),
    ("confirm", True, False),
    ("confirm", True, True),
    ("reject", False, True),
    ("stale", False, False),
    ("dismissed", True, True),
    ("dismissed", False, False),
    ("cancel", True, True),
])
def test_steward_protected_merge_confirm_and_private_chat_report(
    steward, tmp_path, monkeypatch, decision, admin_bypass, policy_blocked,  # noqa: F811
) -> None:
    from loopx.chat import _turn_prompt

    store, runtime, provider, transport, _, _, _ = _steward_with_repo(steward, tmp_path)
    head = "e" * 40
    merge_commit = "f" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    state_box = {"merged": False, "merge_calls": []}

    pr_open = _sample_pr(
        number=42,
        head_oid=head,
        review_decision="REVIEW_REQUIRED" if policy_blocked else "APPROVED",
        merge_state="BLOCKED" if policy_blocked else "CLEAN",
        reviews=[
            {
                "id": "PRR_gpt_42",
                "author": {"login": "loopx-agent" if policy_blocked else "reviewer"},
                "state": "COMMENTED" if policy_blocked else "APPROVED",
                "commit": {"oid": head},
                "submittedAt": "2030-01-01T08:30:00Z",
                "body": _valid_bilingual_body(
                    head_oid=head, verdict="APPROVE", reviewer=gpt_decl, author_owned=policy_blocked
                ),
            }
        ],
    )
    rest_reviews = [
        {
            "node_id": "PRR_gpt_42",
            "html_url": "https://github.com/org/repo/pull/42#pullrequestreview-4201",
        }
    ]
    pr_merged = _sample_pr(
        number=42,
        head_oid=head,
        state="MERGED",
        merge_commit={"oid": merge_commit},
        reviews=pr_open["reviews"],
    )

    def fake_gh(cmd, **_kwargs):
        if cmd[:3] == ["gh", "pr", "view"]:
            payload = pr_merged if state_box["merged"] else pr_open
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")
        if cmd[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(rest_reviews), stderr="")
        if cmd[:3] == ["gh", "pr", "merge"]:
            state_box["merge_calls"].append(list(cmd))
            state_box["merged"] = True
            return subprocess.CompletedProcess(cmd, 0, stdout="merged\n", stderr="")
        raise AssertionError(cmd)

    from types import SimpleNamespace
    monkeypatch.setattr("loopx.chat.actions.subprocess", SimpleNamespace(run=fake_gh, CalledProcessError=subprocess.CalledProcessError, TimeoutExpired=subprocess.TimeoutExpired))

    def response_from_prompt(_adapter, message, *_args, **_kwargs):
        prompt = _turn_prompt(message, runtime_profile="trusted_owner")
        example = re.search(r'\{"operation":"merge"[^}]+\}', prompt)
        assert example is not None
        proposal = json.loads(example.group())
        assert proposal["admin_bypass"] is True
        proposal["target"] = "https://github.com/org/repo/pull/42"
        if not admin_bypass:
            assert "same merge shape with admin_bypass=false for an ordinary merge" in prompt
            proposal["admin_bypass"] = False
        return {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "PR #42 已通过评审。",
            "proposals": [],
            "protected_action": proposal,
            "gate": None,
        }

    monkeypatch.setattr("loopx.chat.runtime.CodexAppServerAdapter.start_turn", response_from_prompt)
    mode_text = "管理员合并（admin bypass）" if admin_bypass else "常规合并"
    intent = "自合并" if admin_bypass else "解决冲突、评审并合并"
    event = provider.event("steward-app", "ask-merge", f"{intent} https://github.com/org/repo/pull/42")
    transport.admit("steward-app", event)
    original = transport.core.pending()[0]
    assert finish(runtime, original)["status"] == "completed"
    transport.reconcile()

    assert state_box["merge_calls"] == []
    if decision == "reject":
        assert not transport.core.actions.store.list()
        assert any("is not ready for a normal merge" in text for _, text in provider.writes)
        return

    # Redelivery of the same owner event must reuse its preview before confirmation.
    _redeliver_without_writes(transport, provider, event)
    preview, = transport.core.actions.store.list()
    assert state_box["merge_calls"] == []
    assert preview["action_kind"] == "pr.merge"
    assert preview["permission_classification"] == "protected"
    assert preview["status"] == "preview_ready"
    assert preview["normalized_parameters"]["admin_bypass"] is admin_bypass
    assert ("REVIEW_REQUIRED" in preview["normalized_parameters"]["bypassed_gates"]) is policy_blocked
    assert any(
        profile == "steward-app"
        and "待确认受保护合并：https://github.com/org/repo/pull/42" in text
        and f"/confirm {preview['proposal_id']}" in text
        and f"合并方式：{mode_text}" in text
        and "https://github.com/org/repo/pull/42#pullrequestreview-4201" in text
        for profile, text in provider.writes
    )

    if decision == "cancel":
        command = f"/cancel {preview['proposal_id']}"
        transport.admit("steward-app", provider.event("steward-app", "cancel-merge", command))
        transport.reconcile()
        _redeliver_without_writes(transport, provider, event)
        cancelled, = transport.core.actions.store.list()
        assert cancelled["proposal_id"] == preview["proposal_id"]
        assert cancelled["status"] == "cancelled"
        assert state_box["merge_calls"] == []
        return

    if decision == "stale":
        pr_open["mergeStateStatus"] = "BLOCKED"
    if decision == "dismissed":
        pr_open["reviews"].append({
            "id": "earlier-review", "author": {"login": "other"}, "state": "DISMISSED",
            "commit": {"oid": "a" * 40}, "submittedAt": "2030-01-01T08:00:00Z",
        })

    cmd = f"/confirm {preview['proposal_id']}"
    confirm = provider.event("steward-app", "confirm-merge", cmd)
    transport.admit("steward-app", confirm)
    transport.reconcile()
    settled = transport.core.actions.load(preview["proposal_id"])
    _redeliver_without_writes(transport, provider, confirm)
    assert transport.core.actions.load(preview["proposal_id"]) == settled
    if decision in {"stale", "dismissed"}:
        assert settled["status"] == "stale"
        assert state_box["merge_calls"] == []
        return
    assert len(state_box["merge_calls"]) == 1
    merge_cmd = state_box["merge_calls"][0]
    assert ("--admin" in merge_cmd) is admin_bypass
    assert "--match-head-commit" in merge_cmd and head in merge_cmd
    assert settled["status"] == "applied"
    assert settled["receipt"]["resource_ids"]["merge_commit_oid"] == merge_commit
    assert settled["receipt"]["admin_bypass_used"] is admin_bypass
    assert any(
        profile == "steward-app"
        and "已核实合入 PR：https://github.com/org/repo/pull/42" in text
        and merge_commit in text
        and "https://github.com/org/repo/pull/42#pullrequestreview-4201" in text
        and f"合并方式：{mode_text}" in text
        for profile, text in provider.writes
    )


def test_steward_protected_merge_head_drift_and_crash_recovery(steward, tmp_path, monkeypatch) -> None:  # noqa: F811
    store, runtime, provider, transport, _, _, _ = _steward_with_repo(steward, tmp_path)
    head_v1 = "1" * 40
    head_v2 = "2" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    current = {"head": head_v1, "state": "OPEN", "merge_commit": None, "merge_calls": 0}

    def fake_gh(cmd, **_kwargs):
        if cmd[:3] == ["gh", "pr", "view"]:
            pr_num = int(cmd[3])
            review_head = head_v1 if pr_num == 42 else head_v2
            row = _sample_pr(
                number=pr_num,
                head_oid=current["head"],
                state=current["state"],
                merge_commit={"oid": current["merge_commit"]} if current["merge_commit"] else None,
                reviews=[
                    {
                        "id": f"PRR_{pr_num}",
                        "author": {"login": "gpt-reviewer"},
                        "state": "APPROVED",
                        "commit": {"oid": review_head},
                        "submittedAt": "2030-01-01T08:30:00Z",
                        "body": _valid_bilingual_body(head_oid=review_head, verdict="APPROVE", reviewer=gpt_decl),
                    }
                ],
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(row), stderr="")
        if cmd[:2] == ["gh", "api"]:
            return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")
        if cmd[:3] == ["gh", "pr", "merge"]:
            current["merge_calls"] += 1
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(cmd)

    from types import SimpleNamespace
    monkeypatch.setattr("loopx.chat.actions.subprocess", SimpleNamespace(run=fake_gh, CalledProcessError=subprocess.CalledProcessError, TimeoutExpired=subprocess.TimeoutExpired))

    response = {
        "schema_version": "loopx_chat_agent_response_v0",
        "message": "预览合入 PR #42。",
        "proposals": [],
        "protected_action": {
            "operation": "merge", "target": "org/repo#42", "summary": "Merge #42", "admin_bypass": True,
        },
        "gate": None,
    }
    monkeypatch.setattr("loopx.chat.runtime.CodexAppServerAdapter.start_turn", lambda *_a, **_kw: response)
    transport.admit("steward-app", provider.event("steward-app", "drift-req", "合并 42"))
    assert finish(runtime, transport.core.pending()[0])["status"] == "completed"
    transport.reconcile()

    preview = transport.core.actions.store.list()[0]
    # Drift head commit before /confirm
    current["head"] = head_v2
    transport.admit("steward-app", provider.event("steward-app", "confirm-drift", f"/confirm {preview['proposal_id']}"))
    transport.reconcile()
    assert current["merge_calls"] == 0
    assert transport.core.actions.load(preview["proposal_id"])["status"] == "stale"
    assert any("受保护合并预览已失效" in text for _, text in provider.writes)

    # Crash recovery with merge_attempted checkpoint reconciles already-MERGED PR without second merge
    current["head"] = head_v1
    recovery_preview = transport.core.actions.preview(
        {
            "action_kind": "pr.merge",
            "summary": "Recover PR #42",
            "idempotency_key": "recover-pr-42",
            "context": preview["context"],
            "normalized_parameters": {"repository": "org/repo", "pr_number": 42, "admin_bypass": True},
        }
    )
    transport.core.actions.store.start_apply(recovery_preview["proposal_id"])
    transport.core.actions.store.save_checkpoint(
        recovery_preview["proposal_id"],
        step="merge_attempted",
        receipt={"repository": "org/repo", "pr_number": 42, "head_oid": head_v1, "admin_bypass": True},
    )
    current["state"] = "MERGED"
    current["merge_commit"] = "9" * 40
    transport.admit(
        "steward-app",
        provider.event("steward-app", "confirm-recover", f"/confirm {recovery_preview['proposal_id']}"),
    )
    transport.reconcile()
    assert current["merge_calls"] == 0
    recovered = transport.core.actions.load(recovery_preview["proposal_id"])
    assert recovered["status"] == "applied"
    assert recovered["receipt"]["outcome"] == "pr_merged_recovered"
    assert recovered["receipt"]["resource_ids"]["merge_commit_oid"] == "9" * 40


@pytest.mark.parametrize(("anchor_suffix", "replies", "expected"), [
    ("Z", [("author", "2030-01-01T08:00:00.000001Z")], (True, False)),
    ("Z", [("author", "2030-01-01T08:00:00.000001z")], (True, False)),
    ("Z", [("author", "2030-01-01T08:00:00.000001Z"), ("maintainer", "2030-01-01T08:00:00.000002z")], (False, False)),
    ("Z", [("author", "2030-01-01T16:00:00+08:00")], (False, False)),
    ("Z", [("author", "0001-01-01T00:00:00+01:00"), ("author", "2030-01-01T08:00:00.000001Z")], (True, False)),
    ("Z", [("author", "0001-01-01T00:00:00+01:00")], (False, True)),
    ("Z", [("author", "unreadable")], (False, True)),
    ("z", [("author", "2030-01-01T08:00:00.000001Z")], (True, False)),
], ids=[
    "uppercase-author", "lowercase-author", "lowercase-maintainer", "equal-offset-anchor",
    "underflow-with-valid-reply", "underflow-only", "unreadable-only", "raw-lowercase-anchor",
])
def test_review_timestamp_parity_preserves_reply_and_comment_coverage(
    anchor_suffix: str, replies: list[tuple[str, str]], expected: tuple[bool, bool],
) -> None:
    head = "e" * 40
    anchor = f"2030-01-01T08:00:00{anchor_suffix}"
    fixture = _sample_pr(
        head_oid=head, author="fixture-contributor", review_decision="CHANGES_REQUESTED",
        reviews=[{
            "id": "PRR_fixture", "author": {"login": "fixture-maintainer"}, "state": "CHANGES_REQUESTED",
            "commit": {"oid": head}, "submittedAt": anchor,
            "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES",
                                         reviewer="model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"),
        }],
    )
    comments = [
        {"createdAt": stamp, "author": {"login": "fixture-contributor" if role == "author" else "fixture-maintainer"},
         "authorAssociation": "CONTRIBUTOR" if role == "author" else "MEMBER"}
        for role, stamp in replies
    ]
    summary = summarize_github_pr_signal({**fixture, "comments": comments, "commentsHasPreviousPage": True})

    assert (summary["author_replied_after_request_changes"], summary["comments_coverage_incomplete"]) == expected
    assert summary["stalled_since"] == anchor
    assert summary["review_summary"]["latest_request_changes_review_id"] == "PRR_fixture"


def test_summarize_pr_stalled_since_and_author_reply_detection(monkeypatch) -> None:
    head = "e" * 40
    old = "0" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"

    # Mergify bot comment bumps updatedAt without resetting stalled_since or flagging author reply.
    bot_bumped = summarize_github_pr_signal(
        {
            **_sample_pr(
                number=301,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[
                    {
                        "id": "PRR_rc1",
                        "author": {"login": "maintainer"},
                        "state": "CHANGES_REQUESTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T08:00:00Z",
                        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                    }
                ],
            ),
            "updatedAt": "2030-01-02T00:00:00Z",
            "comments": [
                {"createdAt": "2030-01-01T09:00:00Z", "author": {"login": "mergify[bot]"}},
            ],
        }
    )
    assert bot_bumped["stalled_since"] == "2030-01-01T08:00:00Z"
    assert bot_bumped["author_replied_after_request_changes"] is False
    assert bot_bumped["review_summary"]["latest_request_changes_review_id"] == "PRR_rc1"

    # External author replies after REQUEST_CHANGES -> awaiting maintainer reply; maintainer reply resets it.
    author_replied = summarize_github_pr_signal(
        {
            **_sample_pr(
                number=302,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[
                    {
                        "id": "PRR_rc2",
                        "author": {"login": "maintainer"},
                        "state": "CHANGES_REQUESTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T08:00:00Z",
                        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                    }
                ],
            ),
            "comments": [
                {"createdAt": "2030-01-01T10:00:00Z", "author": {"login": "ext-contributor"}},
                {"createdAt": "2030-01-01T10:30:00Z", "author": {"login": "mergify[bot]"}},
            ],
        }
    )
    assert author_replied["author_replied_after_request_changes"] is True

    maintainer_replied = summarize_github_pr_signal(
        {
            **_sample_pr(
                number=302,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[
                    {
                        "id": "PRR_rc2",
                        "author": {"login": "maintainer"},
                        "state": "CHANGES_REQUESTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T08:00:00Z",
                        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                    },
                    {
                        "id": "PRR_reply",
                        "author": {"login": "maintainer"},
                        "state": "COMMENTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T11:00:00Z",
                        "body": "Please keep the existing state field unchanged.",
                    },
                ],
            ),
            "comments": [
                {"createdAt": "2030-01-01T10:00:00Z", "author": {"login": "ext-contributor"}},
            ],
        }
    )
    assert maintainer_replied["author_replied_after_request_changes"] is False

    # Visitor (authorAssociation=NONE), suffixless Bot (__typename=Bot), and unknown commenter never clear author reply;
    # another maintainer (authorAssociation=MEMBER) DOES clear it.
    visitor_and_bot_ignored = summarize_github_pr_signal(
        {
            **_sample_pr(
                number=305,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[
                    {
                        "id": "PRR_rc5",
                        "author": {"__typename": "User", "login": "orig-reviewer"},
                        "authorAssociation": "MEMBER",
                        "state": "CHANGES_REQUESTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T08:00:00Z",
                        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                    },
                    {
                        "id": "PRR_bystander",
                        "author": {"__typename": "User", "login": "random-reviewer"},
                        "authorAssociation": "CONTRIBUTOR",
                        "state": "COMMENTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T11:30:00Z",
                        "body": "Looks interesting!",
                    },
                ],
            ),
            "comments": [
                {"createdAt": "2030-01-01T10:00:00Z", "authorAssociation": "NONE", "author": {"__typename": "User", "login": "ext-contributor"}},
                {"createdAt": "2030-01-01T10:20:00Z", "authorAssociation": "NONE", "author": {"__typename": "User", "login": "random-visitor"}},
                {"createdAt": "2030-01-01T10:40:00Z", "authorAssociation": "NONE", "author": {"__typename": "Bot", "login": "custom-ci-helper"}},
                {"createdAt": "2030-01-01T11:00:00Z", "author": {"login": "missing-association-user"}},
            ],
        }
    )
    assert visitor_and_bot_ignored["author_replied_after_request_changes"] is True

    other_maintainer_replied = summarize_github_pr_signal(
        {
            **_sample_pr(
                number=305,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[
                    {
                        "id": "PRR_rc5",
                        "author": {"__typename": "User", "login": "orig-reviewer"},
                        "authorAssociation": "MEMBER",
                        "state": "CHANGES_REQUESTED",
                        "commit": {"oid": head},
                        "submittedAt": "2030-01-01T08:00:00Z",
                        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                    },
                ],
            ),
            "comments": [
                {"createdAt": "2030-01-01T10:00:00Z", "authorAssociation": "NONE", "author": {"__typename": "User", "login": "ext-contributor"}},
                {"createdAt": "2030-01-01T12:00:00Z", "authorAssociation": "MEMBER", "author": {"__typename": "User", "login": "second-maintainer"}},
            ],
        }
    )
    assert other_maintainer_replied["author_replied_after_request_changes"] is False

    # Stale-commit CHANGES_REQUESTED after new head commit push leaves stalled_since as None.
    stale_after_push = summarize_github_pr_signal(
        _sample_pr(
            number=303,
            head_oid=head,
            author="ext-contributor",
            review_decision="CHANGES_REQUESTED",
            reviews=[
                {
                    "id": "PRR_stale_rc",
                    "author": {"login": "maintainer"},
                    "state": "CHANGES_REQUESTED",
                    "commit": {"oid": old},
                    "submittedAt": "2030-01-01T08:00:00Z",
                    "body": _valid_bilingual_body(head_oid=old, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                }
            ],
        )
    )
    assert stale_after_push["stalled_since"] is None
    assert stale_after_push["review_summary"]["latest_request_changes_review_id"] is None
    assert stale_after_push["author_replied_after_request_changes"] is False

    # GraphQL page normalization retains comments and head commit pushedDate.
    gql_node = _graphql_node(
        _sample_pr(
            number=304,
            head_oid=head,
            author="ext-contributor",
            review_decision="CHANGES_REQUESTED",
            reviews=[
                {
                    "id": "PRR_rc4",
                    "author": {"login": "maintainer"},
                    "state": "CHANGES_REQUESTED",
                    "commit": {"oid": head},
                    "submittedAt": "2030-01-01T08:00:00Z",
                    "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
                }
            ],
        )
    )
    gql_node["comments"] = {
        "nodes": [
            {"createdAt": "2030-01-01T12:00:00Z", "authorAssociation": "NONE", "author": {"__typename": "User", "login": "ext-contributor"}},
            {"createdAt": "2030-01-01T12:15:00Z", "authorAssociation": "NONE", "author": {"__typename": "User", "login": "random-visitor"}},
            {"createdAt": "2030-01-01T12:30:00Z", "authorAssociation": "NONE", "author": {"__typename": "Bot", "login": "custom-ci-helper"}},
        ]
    }
    gql_node["commits"]["nodes"][0]["commit"]["oid"] = head
    gql_node["commits"]["nodes"][0]["commit"]["committedDate"] = "2030-01-01T07:00:00Z"
    gql_node["commits"]["nodes"][0]["commit"]["pushedDate"] = "2030-01-01T09:00:00Z"

    def fake_gql(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([gql_node])), stderr="")

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", fake_gql)
    observed = _observe_github_repository_prs("org/repo")
    assert observed["status"] == "ok"
    item = observed["items"][0]
    assert item["stalled_since"] == "2030-01-01T09:00:00Z"
    assert item["author_replied_after_request_changes"] is True
    assert item["comments_coverage_incomplete"] is False
    assert item["review_summary"]["comments_coverage_incomplete"] is False
    assert item["review_summary"]["latest_request_changes_review_id"] == "PRR_rc4"


def test_observe_github_prs_backfills_evicted_author_reply_and_preserves_incomplete_coverage(
    monkeypatch,
) -> None:
    head = "f" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    rc_review = {
        "id": "PRR_rc_401",
        "author": {"__typename": "User", "login": "maintainer"},
        "authorAssociation": "MEMBER",
        "state": "CHANGES_REQUESTED",
        "commit": {"oid": head},
        "submittedAt": "2030-01-01T08:00:00Z",
        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
    }

    def _visitor_comments(count: int, *, start_minute: int = 1, prefix_hour: str = "10") -> list[dict[str, Any]]:
        return [
            {
                "createdAt": f"2030-01-01T{prefix_hour}:{start_minute + idx:02d}:00Z",
                "authorAssociation": "NONE",
                "author": {"__typename": "User", "login": f"visitor-{idx}"},
            }
            for idx in range(count)
        ]

    author_comment = {
        "createdAt": "2030-01-01T09:00:00Z",
        "authorAssociation": "NONE",
        "author": {"__typename": "User", "login": "ext-contributor"},
    }
    maintainer_comment = {
        "createdAt": "2030-01-01T09:30:00Z",
        "authorAssociation": "MEMBER",
        "author": {"__typename": "User", "login": "maintainer"},
    }

    # Normalization defaults vs pageInfo propagation.
    plain_norm = _normalize_graphql_pr_node(_sample_pr(number=400, head_oid=head))
    assert plain_norm["commentsHasPreviousPage"] is False
    assert plain_norm["commentsStartCursor"] is None

    # Pre-anchor comment inside truncated window proves completeness without backfill.
    pre_anchor_summary = summarize_github_pr_signal(
        {
            **_sample_pr(number=400, head_oid=head, author="ext-contributor", reviews=[rc_review]),
            "commentsHasPreviousPage": True,
            "commentsStartCursor": "c0",
            "comments": [
                {"createdAt": "2030-01-01T07:30:00Z", "authorAssociation": "NONE", "author": {"login": "old-visitor"}},
                *_visitor_comments(19),
            ],
        }
    )
    assert pre_anchor_summary["comments_coverage_incomplete"] is False
    assert pre_anchor_summary["review_summary"]["comments_coverage_incomplete"] is False

    # No exact-head REQUEST_CHANGES means comments_coverage_incomplete is always False.
    no_rc_summary = summarize_github_pr_signal(
        {
            **_sample_pr(number=400, head_oid=head, author="ext-contributor", reviews=[]),
            "commentsHasPreviousPage": True,
            "comments": _visitor_comments(20),
        }
    )
    assert no_rc_summary["comments_coverage_incomplete"] is False

    def _base_node(*, updated_at: str, comments_conn: dict[str, Any]) -> dict[str, Any]:
        node = _graphql_node(
            _sample_pr(
                number=401,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[rc_review],
            )
        )
        node["updatedAt"] = updated_at
        node["comments"] = comments_conn
        return node

    external_scope = {
        "schema_version": "steward_signal_monitor_scope_v0",
        "include_portfolio": False,
        "include_inbox": False,
        "pr_filter": {
            "exclude_drafts": True,
            "effective_verdicts": ["REQUEST_CHANGES"],
            "author_mode": "exclude",
            "authors": ["maintainer"],
            "min_stalled_hours": 24,
        },
    }

    # 1. Snapshot 1 -> awaiting_maintainer_reply; Snapshot 2 evicts author reply into page 2 ->
    #    backfill recovers author_replied_after_request_changes=True and identical TS result_hash.
    snap1_node = _base_node(
        updated_at="2030-01-01T10:19:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": False, "startCursor": "c1"},
            "nodes": [author_comment, *_visitor_comments(19)],
        },
    )
    snap2_node = _base_node(
        updated_at="2030-01-01T10:20:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": True, "startCursor": "c20"},
            "nodes": _visitor_comments(20),
        },
    )

    def _observe_with(fake_runner, *, backfill_comments: bool = True) -> dict[str, Any]:
        with monkeypatch.context() as mp:
            if backfill_comments:
                mp.setattr(
                    "loopx.capabilities.native_chat.steward_monitor.subprocess.run",
                    fake_runner,
                )
                return _observe_github_repository_prs("org/repo", backfill_comments=True)
            mp.setattr(
                "loopx.capabilities.native_chat.steward_monitor.subprocess.run",
                fake_runner,
            )
            return _observe_github_repository_prs("org/repo")

    calls_snap1: list[list[str]] = []
    repo_snap1 = _observe_with(
        lambda cmd, **_kw: (
            calls_snap1.append(list(cmd))
            or subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap1_node])), stderr="")
        )
    )
    assert len(calls_snap1) == 1
    assert repo_snap1["items"][0]["author_replied_after_request_changes"] is True
    assert repo_snap1["items"][0]["comments_coverage_incomplete"] is False
    obs1 = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_snap1,
            "observed_at": "2030-01-01T11:00:00Z",
            "previous_hash": None,
        },
    )
    assert obs1["observation_incomplete"] is False
    assert obs1["scoped_repository_items"][0]["stalled_bucket"] == "awaiting_maintainer_reply"

    calls_snap2: list[list[str]] = []

    def run_snap2(cmd, **_kwargs):
        calls_snap2.append(list(cmd))
        if any(arg == "before=c20" for arg in cmd):
            assert "-F" in cmd and "number=401" in cmd
            body = {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "comments": {
                                "pageInfo": {"hasPreviousPage": False, "startCursor": "c1"},
                                "nodes": [author_comment],
                            }
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap2_node])), stderr="")

    repo_snap2 = _observe_with(run_snap2)
    assert len(calls_snap2) == 2
    assert repo_snap2["items"][0]["author_replied_after_request_changes"] is True
    assert repo_snap2["items"][0]["comments_coverage_incomplete"] is False
    assert repo_snap2["items"][0]["review_summary"]["comments_coverage_incomplete"] is False
    obs2 = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_snap2,
            "observed_at": "2030-01-01T11:05:00Z",
            "previous_hash": obs1["result_hash"],
        },
    )
    assert obs2["result_hash"] == obs1["result_hash"]
    assert obs2["material_change"] is False
    assert obs2["observation_incomplete"] is False

    # 2a. Maintainer (MEMBER) reply in visible page 1 (hasPreviousPage=True) requires 0 backfill calls.
    page1_maintainer_node = _base_node(
        updated_at="2030-01-01T10:25:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": True, "startCursor": "c20"},
            "nodes": [maintainer_comment, *_visitor_comments(19)],
        },
    )
    calls_maintainer_p1: list[list[str]] = []
    repo_maintainer_p1 = _observe_with(
        lambda cmd, **_kw: (
            calls_maintainer_p1.append(list(cmd))
            or subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([page1_maintainer_node])), stderr="")
        )
    )
    assert len(calls_maintainer_p1) == 1
    assert repo_maintainer_p1["items"][0]["author_replied_after_request_changes"] is False
    assert repo_maintainer_p1["items"][0]["comments_coverage_incomplete"] is False
    obs_maintainer_p1 = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_maintainer_p1,
            "observed_at": "2030-01-01T11:10:00Z",
            "previous_hash": obs1["result_hash"],
        },
    )
    assert obs_maintainer_p1["material_change"] is True
    assert obs_maintainer_p1["observation_incomplete"] is False
    assert obs_maintainer_p1["scoped_repository_items"] == []

    # 2b. Maintainer reply after author on backfill page 2 exits awaiting_maintainer_reply.
    calls_maintainer_p2: list[list[str]] = []

    def run_maintainer_p2(cmd, **_kwargs):
        calls_maintainer_p2.append(list(cmd))
        if any(arg == "before=c20" for arg in cmd):
            body = {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "comments": {
                                "pageInfo": {"hasPreviousPage": True, "startCursor": "c0"},
                                "nodes": [author_comment, maintainer_comment],
                            }
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap2_node])), stderr="")

    repo_maintainer_p2 = _observe_with(run_maintainer_p2)
    assert len(calls_maintainer_p2) == 2
    assert repo_maintainer_p2["items"][0]["author_replied_after_request_changes"] is False
    assert repo_maintainer_p2["items"][0]["comments_coverage_incomplete"] is False
    obs_maintainer_p2 = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_maintainer_p2,
            "observed_at": "2030-01-01T11:15:00Z",
            "previous_hash": obs1["result_hash"],
        },
    )
    assert obs_maintainer_p2["material_change"] is True
    assert obs_maintainer_p2["observation_incomplete"] is False
    assert obs_maintainer_p2["scoped_repository_items"] == []

    # 3. Backfill budget exhausted (3 pages of visitor comments, still hasPreviousPage=True) ->
    #    comments_coverage_incomplete=True and TS retains previous_hash with observation_incomplete=True.
    backfill_cursors: list[str] = []

    def run_exhausted(cmd, **_kwargs):
        before_args = [arg.split("=", 1)[1] for arg in cmd if arg.startswith("before=")]
        if before_args:
            cursor = before_args[0]
            backfill_cursors.append(cursor)
            next_map = {"c20": ("c70", "11"), "c70": ("c120", "12"), "c120": ("c170", "13")}
            next_cursor, hour = next_map[cursor]
            body = {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "comments": {
                                "pageInfo": {"hasPreviousPage": True, "startCursor": next_cursor},
                                "nodes": _visitor_comments(5, prefix_hour=hour),
                            }
                        }
                    }
                }
            }
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap2_node])), stderr="")

    repo_exhausted = _observe_with(run_exhausted)
    assert backfill_cursors == ["c20", "c70", "c120"]
    assert repo_exhausted["status"] == "ok"
    assert repo_exhausted["items"][0]["comments_coverage_incomplete"] is True
    assert repo_exhausted["items"][0]["review_summary"]["comments_coverage_incomplete"] is True
    obs_exhausted = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_exhausted,
            "observed_at": "2030-01-01T11:20:00Z",
            "previous_hash": obs1["result_hash"],
        },
    )
    assert obs_exhausted == {
        "result_hash": obs1["result_hash"],
        "material_change": False,
        "observation_incomplete": True,
        "own_monitor_bookkeeping_excluded": True,
    }

    # Backfill RPC error also fails closed with comments_coverage_incomplete=True.
    def run_backfill_error(cmd, **_kwargs):
        if any(arg.startswith("before=") for arg in cmd):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="rate limited")
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap2_node])), stderr="")

    repo_rpc_err = _observe_with(run_backfill_error)
    assert repo_rpc_err["status"] == "ok"
    assert repo_rpc_err["items"][0]["comments_coverage_incomplete"] is True
    obs_rpc_err = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": external_scope,
            "repository_snapshot": repo_rpc_err,
            "observed_at": "2030-01-01T11:25:00Z",
            "previous_hash": obs1["result_hash"],
        },
    )
    assert obs_rpc_err["observation_incomplete"] is True
    assert obs_rpc_err["result_hash"] == obs1["result_hash"]

    # Default backfill_comments=False invokes zero comment backfill RPCs even when hasPreviousPage=True.
    default_calls: list[list[str]] = []
    repo_default_no_backfill = _observe_with(
        lambda cmd, **_kw: (
            default_calls.append(list(cmd))
            or subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([snap2_node])), stderr="")
        ),
        backfill_comments=False,
    )
    assert len(default_calls) == 1
    assert not any(arg.startswith("before=") for cmd in default_calls for arg in cmd)
    assert repo_default_no_backfill["items"][0]["comments_coverage_incomplete"] is True


def test_steward_monitor_gates_backfill_and_preserves_non_age_hashes(
    steward, tmp_path, monkeypatch,  # noqa: F811
) -> None:
    from test_native_steward_managed_mode import original, storage
    from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    _store, runtime, _provider, transport, binding, _capture, _ = steward
    sid, managed = original(steward)
    storage(runtime, "sqlite")
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(
        binding["binding_id"],
        session_id=sid,
        expected_plan_id=plan["plan_id"],
        execute=True,
    )["actor"]
    context = {"authorization_scope_id": "scope_test", "goals": [{"id": actor["goal_id"], "status": "active"}]}
    monitor = StewardMonitor(runtime)
    monkeypatch.setattr(
        monitor.bindings,
        "steward_scope",
        lambda _session: [actor["goal_id"]],
    )
    monkeypatch.setattr(
        monitor.bindings,
        "_core",
        lambda op, params: (
            {"result_hash": "sha256:portfolio-fixed"}
            if op == "collaboration.steward.monitor.observation"
            else ChatConversationBindings._core(op, params)
        ),
    )

    head = "c" * 40
    gpt_decl = "model_agent · gpt-6.2-sol · OpenAI (runtime_reported, max)"
    rc_review = {
        "id": "PRR_rc_501",
        "author": {"__typename": "User", "login": "maintainer"},
        "authorAssociation": "MEMBER",
        "state": "CHANGES_REQUESTED",
        "commit": {"oid": head},
        "submittedAt": "2030-01-01T08:00:00Z",
        "body": _valid_bilingual_body(head_oid=head, verdict="REQUEST_CHANGES", reviewer=gpt_decl),
    }
    author_comment = {
        "createdAt": "2030-01-01T09:00:00Z",
        "authorAssociation": "NONE",
        "author": {"__typename": "User", "login": "ext-contributor"},
    }

    def _visitors(count: int) -> list[dict[str, Any]]:
        return [
            {
                "createdAt": f"2030-01-01T10:{1 + idx:02d}:00Z",
                "authorAssociation": "NONE",
                "author": {"__typename": "User", "login": f"visitor-{idx}"},
            }
            for idx in range(count)
        ]

    def _pr_node(*, updated_at: str, comments_conn: dict[str, Any]) -> dict[str, Any]:
        node = _graphql_node(
            _sample_pr(
                number=501,
                head_oid=head,
                author="ext-contributor",
                review_decision="CHANGES_REQUESTED",
                reviews=[rc_review],
            )
        )
        node["updatedAt"] = updated_at
        node["comments"] = comments_conn
        return node

    complete_node = _pr_node(
        updated_at="2030-01-01T10:19:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": False, "startCursor": "c1"},
            "nodes": [author_comment, *_visitors(19)],
        },
    )
    truncated_node = _pr_node(
        updated_at="2030-01-01T10:19:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": True, "startCursor": "c20"},
            "nodes": _visitors(20),
        },
    )
    updated_at_changed_node = _pr_node(
        updated_at="2030-01-01T10:30:00Z",
        comments_conn={
            "pageInfo": {"hasPreviousPage": True, "startCursor": "c20"},
            "nodes": _visitors(20),
        },
    )

    def _create_monitor(target_key: str, signal_scope: dict[str, Any] | None) -> dict[str, Any]:
        actions = transport.core.actions
        params_dict: dict[str, Any] = {
            "goal_id": actor["goal_id"],
            "agent_id": actor["agent_id"],
            "target": f"Monitor {target_key}",
            "target_key": target_key,
            "task_repository": "org/repo",
            "cadence": "every_2_hours",
            "timezone": "Asia/Shanghai",
            "stop_condition": "watch_only",
        }
        if signal_scope is not None:
            params_dict["signal_scope"] = signal_scope
        preview = actions.preview({
            "action_kind": "monitor.create",
            "summary": f"Create {target_key}",
            "normalized_parameters": params_dict,
            "context": {"kind": "goal", "goal_id": actor["goal_id"]},
            "idempotency_key": f"create-{target_key}",
        })
        assert preview["status"] == "preview_ready"
        todo_id = actions.apply(preview["proposal_id"])["proposal"]["receipt"]["resource_ids"]["todo_id"]
        return next(row for row in monitor.todos(actor) if row["todo_id"] == todo_id)

    def _collect_with_gh(todo_row: dict[str, Any], gh_runner) -> tuple[dict[str, Any], list[str], list[list[str]]]:
        seen_cmds: list[list[str]] = []
        real_subprocess_run = subprocess.run

        def wrapped(cmd, **kwargs):
            if cmd and cmd[0] == "gh":
                seen_cmds.append(list(cmd))
                return gh_runner(cmd, **kwargs)
            return real_subprocess_run(cmd, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr("loopx.capabilities.native_chat.steward_monitor.subprocess.run", wrapped)
            obs, succ = monitor._collect_signal_monitor(actor, context, todo_row)
        return obs, succ, seen_cmds

    # 1. Pre-#9207 persisted hash parity + unscoped (signal_scope=None) monitor:
    #    0 backfill calls, no false wakeup on truncated window, real updatedAt change wakes up.
    unscoped_todo = _create_monitor("steward-unscoped-no-backfill", None)
    pre9207_item = {
        "number": 501,
        "title": "PR #501",
        "url": "https://github.com/org/repo/pull/501",
        "headRefOid": head,
        "headRefName": "codex/test-pr",
        "baseRefName": "main",
        "isDraft": False,
        "author": {"login": "ext-contributor"},
        "reviewDecision": "CHANGES_REQUESTED",
        "mergeStateStatus": "BLOCKED",
        "mergeable": "MERGEABLE",
        "updatedAt": "2030-01-01T10:19:00Z",
        "checks_summary": {"total": 1, "pass_count": 1, "fail_count": 0, "pending_count": 0},
        "review_summary": {
            "effective_verdict": "REQUEST_CHANGES",
            "has_review_conflict": False,
            "stale_review_count": 0,
            "exact_head_reviews": [
                {
                    "id": "PRR_rc_501",
                    "url": None,
                    "author_login": "maintainer",
                    "author_is_pr_author": False,
                    "state": "CHANGES_REQUESTED",
                    "verdict": "REQUEST_CHANGES",
                    "formal_github_verdict": "REQUEST_CHANGES",
                    "author_owned_fallback": False,
                    "bilingual_valid": True,
                    "valid_verdict_review": True,
                    "reviewer_declaration": gpt_decl,
                    "submitted_at": "2030-01-01T08:00:00Z",
                }
            ],
        },
        "bypassed_gates": ["BLOCKED_MERGE_STATE"],
    }
    pre9207_unscoped_obs = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "portfolio_observation": {"result_hash": "sha256:portfolio-fixed"},
            "inbox_items": [],
            "repository_snapshot": {"status": "ok", "repository": "org/repo", "items": [pre9207_item]},
            "previous_hash": None,
        },
    )
    unscoped_todo_with_pre9207 = {**unscoped_todo, "result_hash": pre9207_unscoped_obs["result_hash"]}

    obs_unscoped_complete, succ_u1, cmds_u1 = _collect_with_gh(
        unscoped_todo_with_pre9207,
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([complete_node])), stderr=""),
    )
    assert len(cmds_u1) == 1
    assert obs_unscoped_complete["result_hash"] == pre9207_unscoped_obs["result_hash"]
    assert obs_unscoped_complete["material_change"] is False
    assert obs_unscoped_complete["observation_incomplete"] is False
    assert succ_u1 == []

    # Truncated suffix (even if backfill RPC would fail!) executes 0 backfill RPCs and keeps hash unchanged.
    def _fail_if_backfill(node_to_return):
        def _runner(cmd, **_kw):
            if any(arg.startswith("before=") for arg in cmd):
                raise AssertionError("backfill RPC must not run without min_stalled_hours > 0")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([node_to_return])), stderr="")
        return _runner

    obs_unscoped_truncated, succ_u2, cmds_u2 = _collect_with_gh(
        unscoped_todo_with_pre9207,
        _fail_if_backfill(truncated_node),
    )
    assert len(cmds_u2) == 1
    assert obs_unscoped_truncated["result_hash"] == pre9207_unscoped_obs["result_hash"]
    assert obs_unscoped_truncated["material_change"] is False
    assert obs_unscoped_truncated["observation_incomplete"] is False
    assert succ_u2 == []

    # Real updatedAt change wakes up unscoped monitor with --next-agent-todo.
    obs_unscoped_updated, succ_u3, _ = _collect_with_gh(
        unscoped_todo_with_pre9207,
        _fail_if_backfill(updated_at_changed_node),
    )
    assert obs_unscoped_updated["material_change"] is True
    assert obs_unscoped_updated["observation_incomplete"] is False
    assert "--next-agent-todo" in succ_u3

    # 2. Scoped monitor WITHOUT min_stalled_hours: 0 backfill calls, pre-#9207 parity, no false wakeup,
    #    and real updatedAt change wakes up.
    no_age_scope = {
        "schema_version": "steward_signal_monitor_scope_v0",
        "include_portfolio": False,
        "include_inbox": False,
        "pr_filter": {
            "exclude_drafts": True,
            "effective_verdicts": ["REQUEST_CHANGES"],
            "author_mode": "exclude",
            "authors": ["maintainer"],
        },
    }
    no_age_todo = _create_monitor("steward-no-age-no-backfill", no_age_scope)
    pre9207_no_age_obs = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": no_age_scope,
            "repository_snapshot": {"status": "ok", "repository": "org/repo", "items": [pre9207_item]},
            "observed_at": "2030-01-01T11:00:00Z",
            "previous_hash": None,
        },
    )
    no_age_todo_with_pre = {**no_age_todo, "result_hash": pre9207_no_age_obs["result_hash"]}

    obs_na1, succ_na1, cmds_na1 = _collect_with_gh(no_age_todo_with_pre, _fail_if_backfill(truncated_node))
    assert len(cmds_na1) == 1
    assert obs_na1["result_hash"] == pre9207_no_age_obs["result_hash"]
    assert obs_na1["material_change"] is False
    assert obs_na1["observation_incomplete"] is False
    assert succ_na1 == []

    obs_na_rec, succ_na_rec, cmds_na_rec = _collect_with_gh(no_age_todo_with_pre, _fail_if_backfill(complete_node))
    assert len(cmds_na_rec) == 1
    assert obs_na_rec["result_hash"] == pre9207_no_age_obs["result_hash"]
    assert obs_na_rec["material_change"] is False
    assert succ_na_rec == []

    obs_na2, succ_na2, _ = _collect_with_gh(no_age_todo_with_pre, _fail_if_backfill(updated_at_changed_node))
    assert obs_na2["material_change"] is True
    assert obs_na2["observation_incomplete"] is False
    assert "--next-agent-todo" in succ_na2

    # 3. Scoped monitor WITH min_stalled_hours > 0 DOES invoke backfill RPC and preserves state on failure.
    age_scope = {
        **no_age_scope,
        "pr_filter": {**no_age_scope["pr_filter"], "min_stalled_hours": 24},
    }
    age_todo = _create_monitor("steward-age-backfill", age_scope)

    def _age_backfill_runner(cmd, **_kw):
        if any(arg == "before=c20" for arg in cmd):
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps(
                    {
                        "data": {
                            "repository": {
                                "pullRequest": {
                                    "comments": {
                                        "pageInfo": {"hasPreviousPage": False, "startCursor": "c1"},
                                        "nodes": [author_comment],
                                    }
                                }
                            }
                        }
                    }
                ),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([truncated_node])), stderr="")

    obs_age, succ_age, cmds_age = _collect_with_gh(age_todo, _age_backfill_runner)
    assert len(cmds_age) == 2
    assert any("before=c20" in cmd for cmd in cmds_age)
    assert obs_age["material_change"] is True
    assert obs_age["observation_incomplete"] is False
    assert obs_age["scoped_repository_items"][0]["stalled_bucket"] == "awaiting_maintainer_reply"
    assert "--next-agent-todo" in succ_age

    mixed_scope = {
        **no_age_scope,
        "pr_filter": {
            "author_mode": "exclude", "authors": ["maintainer"], "exclude_drafts": True,
            "min_stalled_hours_by_verdict": {"REQUEST_CHANGES": 24, "NONE": 48},
        },
    }
    mixed = _create_monitor("steward-mixed-age-backfill", mixed_scope)
    obs_mixed, succ_mixed, cmds_mixed = _collect_with_gh(mixed, _age_backfill_runner)
    assert len(cmds_mixed) == 2 and any("before=c20" in cmd for cmd in cmds_mixed)
    assert obs_mixed["scoped_repository_items"] == obs_age["scoped_repository_items"]
    assert "--next-agent-todo" in succ_mixed

    # And backfill failure on age-filtered monitor fails closed (RuntimeError -> no hash overwrite).
    age_todo_with_hash = {**age_todo, "result_hash": obs_age["result_hash"]}
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        _collect_with_gh(
            age_todo_with_hash,
            lambda cmd, **_kw: (
                subprocess.CompletedProcess(cmd, 1, stdout="", stderr="502")
                if any(arg.startswith("before=") for arg in cmd)
                else subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([truncated_node])), stderr="")
            ),
        )


def test_observe_github_repository_prs_query_expansion_and_contexts_truncation() -> None:
    from loopx.capabilities.native_chat.github_pr_evidence import (
        _GITHUB_OPEN_PRS_GRAPHQL_QUERY,
        _GITHUB_PR_LIST_MAX_PAGES,
        _GITHUB_PR_LIST_PAGE_SIZE,
    )

    assert _GITHUB_PR_LIST_PAGE_SIZE == 50
    assert _GITHUB_PR_LIST_MAX_PAGES == 25
    assert "first: 50" in _GITHUB_OPEN_PRS_GRAPHQL_QUERY
    assert "contexts(first: 100)" in _GITHUB_OPEN_PRS_GRAPHQL_QUERY
    assert "latestReviews(first: 20)" in _GITHUB_OPEN_PRS_GRAPHQL_QUERY
    assert "reviews(last: 20)" in _GITHUB_OPEN_PRS_GRAPHQL_QUERY

    contexts = [
        {"__typename": "CheckRun", "name": f"check-{i}", "status": "COMPLETED", "conclusion": "SUCCESS"}
        for i in range(49)
    ] + [{"__typename": "CheckRun", "name": "failing-50", "status": "COMPLETED", "conclusion": "FAILURE"}]
    node = _graphql_node(_sample_pr(number=10053))
    node["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"] = {
        "pageInfo": {"hasNextPage": True},
        "nodes": contexts,
    }
    observed = observe_github_repository_prs(
        "org/repo",
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([node])), stderr=""),
    )
    assert observed["status"] == "ok"
    checks = observed["items"][0]["checks_summary"]
    assert checks == {"total": 50, "pass_count": 49, "fail_count": 1, "pending_count": 0, "truncated": True}


def test_unknown_review_connections_hold_the_previous_observation_across_pages() -> None:
    first, second = (_graphql_node(_sample_pr(number=n)) for n in (42, 55))
    scope = {
        "schema_version": "steward_signal_monitor_scope_v0",
        "include_portfolio": False,
        "include_inbox": False,
        "pr_filter": {"min_stalled_hours_by_verdict": {"REQUEST_CHANGES": 2, "NONE": 24}},
    }

    def observe(last=None, previous=None):
        def runner(cmd, **_kwargs):
            if "cursor=second" in cmd:
                page = _graphql_page([last])
            else:
                page = _graphql_page([first], has_next_page=last is not None, end_cursor="second")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(page), stderr="")

        snapshot = observe_github_repository_prs("org/repo", runner=runner, backfill_comments=True)
        assert snapshot["status"] == "ok"
        assert len(snapshot["items"]) == (1 if last is None else 2)
        return ChatConversationBindings._core(
            "collaboration.steward.monitor.signal_observation",
            {
                "signal_scope": scope,
                "repository_snapshot": snapshot,
                "observed_at": "2030-01-02T09:00:00Z",
                "previous_hash": previous,
            },
        )

    initial = observe()
    assert [item["number"] for item in initial["scoped_repository_items"]] == [42]
    previous = initial["result_hash"]
    for gap in (
        {"reviews": None, "latestReviews": None},
        {"reviews": None},
        {"latestReviews": None},
        {"reviews": {"nodes": []}},
        {"reviews": {"nodes": [None], "pageInfo": {"hasPreviousPage": False}}},
        {"latestReviews": {"nodes": [], "pageInfo": {"hasNextPage": 0}}},
        {"latestReviews": {"nodes": None, "pageInfo": {"hasNextPage": False}}},
    ):
        held = observe({**second, **gap}, previous)
        assert held["observation_incomplete"] is True, gap
        assert held["material_change"] is False
        assert held["result_hash"] == previous

    complete = observe(second, previous)
    assert complete["observation_incomplete"] is False
    assert complete["material_change"] is True
    assert [item["number"] for item in complete["scoped_repository_items"]] == [42, 55]


def test_observe_github_repository_prs_merges_latest_reviews_and_backfills_evicted_reviews() -> None:
    head = "head9916"
    comment_reviews = [
        {
            "id": f"PRR_c{i}",
            "state": "COMMENTED",
            "submittedAt": f"2026-12-05T10:{i:02d}:00Z",
            "body": "inline discussion",
            "author": {"__typename": "User", "login": "commenter"},
            "commit": {"oid": head},
        }
        for i in range(1, 21)
    ]
    evicted_formal_approve = {
        "id": "PRR_approved_older",
        "state": "APPROVED",
        "submittedAt": "2026-12-05T09:50:00Z",
        "body": "Reviewer: model_agent · GPT-5.4 · OpenAI\nLGTM without SHA",
        "author": {"__typename": "User", "login": "reviewer-gpt"},
        "commit": {"oid": head},
    }
    prior_commit_review = {
        "id": "PRR_prior_commit",
        "state": "COMMENTED",
        "submittedAt": "2026-12-05T08:00:00Z",
        "body": "older commit note",
        "author": {"__typename": "User", "login": "commenter"},
        "commit": {"oid": "olderhead000"},
    }

    node = _graphql_node(_sample_pr(number=9916, head_oid=head, review_decision="APPROVED"))
    node["latestReviews"] = {
        "pageInfo": {"hasNextPage": False},
        "nodes": [evicted_formal_approve],
    }
    node["reviews"] = {
        "pageInfo": {"hasPreviousPage": True, "startCursor": "rev-cur-20"},
        "nodes": comment_reviews,
    }

    backfill_calls: list[list[str]] = []

    def backfill_runner(cmd, **_kw):
        if any(arg == "before=rev-cur-20" for arg in cmd):
            backfill_calls.append(list(cmd))
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviews": {
                                    "pageInfo": {"hasPreviousPage": False, "startCursor": "rev-cur-1"},
                                    "nodes": [prior_commit_review, evicted_formal_approve],
                                }
                            }
                        }
                    }
                }),
                stderr="",
            )
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([node])), stderr="")

    observed = observe_github_repository_prs("org/repo", runner=backfill_runner)
    assert observed["status"] == "ok"
    assert len(backfill_calls) == 1
    item = observed["items"][0]
    assert item["reviews_coverage_incomplete"] is False
    assert item["review_summary"]["effective_verdict"] == "APPROVE"
    assert item["review_summary"]["approval_sources"] == ["declared_gpt_openai"]
    assert any(r["id"] == "PRR_approved_older" for r in item["review_summary"]["exact_head_reviews"])

    # Backfill failure keeps reviews_coverage_incomplete=True so TS fails closed.
    failed_observed = observe_github_repository_prs(
        "org/repo",
        runner=lambda cmd, **_kw: (
            subprocess.CompletedProcess(cmd, 1, stdout="", stderr="502")
            if any(arg.startswith("before=") for arg in cmd)
            else subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([node])), stderr="")
        ),
    )
    assert failed_observed["items"][0]["reviews_coverage_incomplete"] is True
    assert failed_observed["items"][0]["review_summary"]["reviews_coverage_incomplete"] is True

    # A malformed older page cannot discharge the initial evidence gap.
    def incomplete_backfill(cmd, **kwargs):
        completed = backfill_runner(cmd, **kwargs)
        if "before=rev-cur-20" in cmd:
            payload = json.loads(completed.stdout)
            del payload["data"]["repository"]["pullRequest"]["reviews"]["pageInfo"]["hasPreviousPage"]
            completed.stdout = json.dumps(payload)
        return completed

    missing_page = observe_github_repository_prs("org/repo", runner=incomplete_backfill)
    assert missing_page["items"][0]["reviews_coverage_incomplete"] is True

    # Overflowing latestReviews (>20 distinct formal reviewers) also marks coverage incomplete.
    overflow_node = json.loads(json.dumps(node))
    overflow_node["reviews"]["pageInfo"] = {"hasPreviousPage": False, "startCursor": None}
    overflow_node["latestReviews"]["pageInfo"] = {"hasNextPage": True}
    overflow_observed = observe_github_repository_prs(
        "org/repo",
        runner=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(_graphql_page([overflow_node])), stderr=""),
    )
    assert overflow_observed["items"][0]["reviews_coverage_incomplete"] is True


def test_summarize_pr_approval_sources_and_signal_monitor_bucket_projection() -> None:
    head_a, head_b, head_c, head_d = "a" * 40, "b" * 40, "c" * 40, "d" * 40
    pr_gpt = summarize_github_pr_signal({
        **_sample_pr(number=9916, head_oid=head_a, author="alice", review_decision="APPROVED"),
        "reviews": [{
            "id": "PRR_1",
            "state": "APPROVED",
            "submittedAt": "2026-12-05T10:00:00Z",
            "body": "Reviewer: model_agent · GPT-5.4 · OpenAI\nApproved without SHA",
            "author": {"login": "reviewer-gpt"},
            "commit": {"oid": head_a},
        }],
    })
    pr_gemini = summarize_github_pr_signal({
        **_sample_pr(number=10123, head_oid=head_b, author="alice"),
        "reviews": [{
            "id": "PRR_2",
            "state": "COMMENTED",
            "submittedAt": "2026-12-05T10:00:00Z",
            "body": _valid_bilingual_body(
                head_oid=head_b,
                verdict="APPROVE",
                author_owned=True,
                reviewer="model_agent · Gemini · Google · self_reported",
            ),
            "author": {"login": "alice"},
            "commit": {"oid": head_b},
        }],
    })
    legacy_body = _valid_bilingual_body(
        head_oid=head_c,
        verdict="APPROVE",
        author_owned=True,
        reviewer="placeholder",
    ).split("\n\n", 1)[1]
    pr_legacy = summarize_github_pr_signal({
        **_sample_pr(number=9771, head_oid=head_c, author="alice"),
        "reviews": [{
            "id": "PRR_3",
            "state": "COMMENTED",
            "submittedAt": "2026-12-05T10:00:00Z",
            "body": legacy_body,
            "author": {"login": "alice"},
            "commit": {"oid": head_c},
        }],
    })
    pr_formal = summarize_github_pr_signal({
        **_sample_pr(number=9865, head_oid=head_d, author="alice", review_decision="APPROVED"),
        "reviews": [{
            "id": "PRR_4",
            "state": "APPROVED",
            "submittedAt": "2026-12-05T10:00:00Z",
            "body": "LGTM",
            "author": {"login": "maintainer"},
            "commit": {"oid": head_d},
        }],
    })

    assert pr_gpt["review_summary"]["approval_sources"] == ["declared_gpt_openai"]
    assert pr_gemini["review_summary"]["approval_sources"] == ["declared_gemini_antigravity"]
    assert pr_legacy["review_summary"]["approval_sources"] == ["legacy_bilingual_no_declaration"]
    assert pr_formal["review_summary"]["approval_sources"] == ["formal_github_approved_no_declaration"]

    observed = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_conflicting": False,
                    "effective_verdicts": ["APPROVE"],
                },
            },
            "repository_snapshot": {
                "status": "ok",
                "repository": "org/repo",
                "items": [pr_gpt, pr_gemini, pr_legacy, pr_formal],
            },
            "observed_at": "2026-12-05T11:00:00Z",
        },
    )
    assert observed["observation_incomplete"] is False
    assert [item["number"] for item in observed["scoped_repository_items"]] == [9916, 10123, 9771, 9865]
    assert observed["approval_source_buckets"] == {
        "declared_gemini_antigravity": [10123],
        "declared_gpt_openai": [9916],
        "formal_github_approved_no_declaration": [9865],
        "legacy_bilingual_no_declaration": [9771],
    }


def test_independent_review_contract_positive_and_negative_cases() -> None:
    head = "e" * 40
    old_head = "f" * 40

    # 1. External contributor formal APPROVED without bilingual template or model declaration.
    pr_contrib_formal = summarize_github_pr_signal({
        **_sample_pr(number=10247, head_oid=head, author="loopx-agent", review_decision="APPROVED"),
        "reviews": [{
            "id": "PRR_ext_1",
            "state": "APPROVED",
            "submittedAt": "2026-12-07T09:00:00Z",
            "body": "Looks good to me!",
            "authorAssociation": "CONTRIBUTOR",
            "author": {"__typename": "User", "login": "external-contrib"},
            "commit": {"oid": head},
        }],
    })
    assert pr_contrib_formal["review_summary"]["effective_verdict"] == "APPROVE"
    assert pr_contrib_formal["review_summary"]["approval_sources"] == ["independent_review"]
    assert pr_contrib_formal["review_summary"]["exact_head_reviews"][0]["independent_review"] is True
    assert pr_contrib_formal["review_summary"]["exact_head_reviews"][0]["author_association"] == "CONTRIBUTOR"

    # 2. Maintainer/collaborator non-author COMMENTED with valid structured bilingual APPROVE.
    non_author_body = _valid_bilingual_body(
        head_oid=head,
        verdict="APPROVE",
        author_owned=False,
        reviewer="placeholder",
    ).split("\n\n", 1)[1]
    pr_commented_approve = summarize_github_pr_signal({
        **_sample_pr(number=10259, head_oid=head, author="loopx-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [{
            "id": "PRR_ext_2",
            "state": "COMMENTED",
            "submittedAt": "2026-12-07T09:05:00Z",
            "body": non_author_body,
            "authorAssociation": "COLLABORATOR",
            "author": {"__typename": "User", "login": "collab-reviewer"},
            "commit": {"oid": head},
        }],
    })
    assert pr_commented_approve["review_summary"]["effective_verdict"] == "APPROVE"
    assert pr_commented_approve["review_summary"]["approval_sources"] == ["independent_review"]
    assert pr_commented_approve["review_summary"]["exact_head_reviews"][0]["valid_verdict_review"] is True
    assert pr_commented_approve["review_summary"]["exact_head_reviews"][0]["independent_review"] is True

    # 3. Negative: unassociated NONE / FIRST_TIME_CONTRIBUTOR cannot qualify (formal or commented).
    pr_unassociated = summarize_github_pr_signal({
        **_sample_pr(number=10290, head_oid=head, author="loopx-agent", review_decision="APPROVED"),
        "reviews": [
            {
                "id": "PRR_none_1",
                "state": "APPROVED",
                "submittedAt": "2026-12-07T09:10:00Z",
                "body": "LGTM",
                "authorAssociation": "NONE",
                "author": {"__typename": "User", "login": "drive-by-user"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_ftc_2",
                "state": "COMMENTED",
                "submittedAt": "2026-12-07T09:11:00Z",
                "body": non_author_body,
                "authorAssociation": "FIRST_TIME_CONTRIBUTOR",
                "author": {"__typename": "User", "login": "first-timer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_unassociated["review_summary"]["effective_verdict"] == "NONE"
    assert pr_unassociated["review_summary"]["approval_sources"] == []

    # 4. Negative: Bot actor (__typename=Bot or [bot]) cannot qualify as independent_review.
    pr_bot = summarize_github_pr_signal({
        **_sample_pr(number=10291, head_oid=head, author="loopx-agent", review_decision="APPROVED"),
        "reviews": [{
            "id": "PRR_bot_1",
            "state": "APPROVED",
            "submittedAt": "2026-12-07T09:12:00Z",
            "body": "LGTM",
            "authorAssociation": "MEMBER",
            "author": {"__typename": "Bot", "login": "auto-approver"},
            "commit": {"oid": head},
        }],
    })
    assert pr_bot["review_summary"]["effective_verdict"] == "NONE"
    assert pr_bot["review_summary"]["approval_sources"] == []

    # 5. Negative: Stale-head contributor approval does not qualify on current head.
    pr_stale = summarize_github_pr_signal({
        **_sample_pr(number=10292, head_oid=head, author="loopx-agent", review_decision="APPROVED"),
        "reviews": [{
            "id": "PRR_stale_1",
            "state": "APPROVED",
            "submittedAt": "2026-12-07T08:00:00Z",
            "body": "LGTM",
            "authorAssociation": "OWNER",
            "author": {"__typename": "User", "login": "repo-owner"},
            "commit": {"oid": old_head},
        }],
    })
    assert pr_stale["review_summary"]["effective_verdict"] == "NONE"
    assert pr_stale["review_summary"]["stale_review_count"] == 1

    # 6. Negative: Same-head unwithdrawn dissent still strictly blocks an independent_review approval.
    pr_conflict = summarize_github_pr_signal({
        **_sample_pr(number=10293, head_oid=head, author="loopx-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_ok_1",
                "state": "APPROVED",
                "submittedAt": "2026-12-07T09:00:00Z",
                "body": "LGTM",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "external-contrib"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_rc_2",
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-12-07T09:05:00Z",
                "body": "Please fix edge case",
                "authorAssociation": "MEMBER",
                "author": {"__typename": "User", "login": "core-maintainer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_conflict["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert pr_conflict["review_summary"]["has_review_conflict"] is True
    assert pr_conflict["review_summary"]["approval_sources"] == []

    # 7. End-to-end TS steward_managed_mode bucket projection keeps both independent_review PRs
    # (including CONFLICTING) and excludes negative cases.
    observed = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_conflicting": False,
                    "effective_verdicts": ["APPROVE"],
                },
            },
            "repository_snapshot": {
                "status": "ok",
                "repository": "org/repo",
                "items": [
                    pr_contrib_formal,
                    {**pr_commented_approve, "mergeable": "CONFLICTING"},
                    pr_unassociated,
                    pr_bot,
                    pr_stale,
                    pr_conflict,
                ],
            },
            "observed_at": "2026-12-07T11:30:00Z",
        },
    )
    assert observed["observation_incomplete"] is False
    assert [item["number"] for item in observed["scoped_repository_items"]] == [10247, 10259]
    assert observed["approval_source_buckets"] == {
        "independent_review": [10247, 10259],
    }

    # 8. Negative (canonical review lifetime): a single eligible contributor's later structured
    # COMMENTED APPROVE (with or without a model declaration) MUST NOT displace that same
    # reviewer's still-active formal CHANGES_REQUESTED on the exact head, even when GitHub's
    # reviewDecision rollup does not surface CHANGES_REQUESTED.
    pr_same_actor_comment_after_rc = summarize_github_pr_signal({
        **_sample_pr(number=10294, head_oid=head, author="loopx-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_same_rc_1",
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-12-07T09:00:00Z",
                "body": "Please fix edge case",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_same_comment_approve_2",
                "state": "COMMENTED",
                "submittedAt": "2026-12-07T09:05:00Z",
                "body": non_author_body,
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_same_actor_comment_after_rc["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert pr_same_actor_comment_after_rc["review_summary"]["approval_sources"] == []
    assert pr_same_actor_comment_after_rc["review_summary"]["latest_request_changes_review_id"] == "PRR_same_rc_1"

    declared_non_author_body = _valid_bilingual_body(
        head_oid=head,
        verdict="APPROVE",
        author_owned=False,
        reviewer="model_agent · GPT-5.4 · OpenAI",
    )
    pr_same_actor_declared_comment_after_rc = summarize_github_pr_signal({
        **_sample_pr(number=10295, head_oid=head, author="loopx-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_same_rc_decl_1",
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-12-07T09:00:00Z",
                "body": "Please fix edge case",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_same_comment_decl_2",
                "state": "COMMENTED",
                "submittedAt": "2026-12-07T09:06:00Z",
                "body": declared_non_author_body,
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_same_actor_declared_comment_after_rc["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert pr_same_actor_declared_comment_after_rc["review_summary"]["approval_sources"] == []

    # 9. Positive controls: formal APPROVED or DISMISSED followed by structured COMMENTED APPROVE
    # DOES retire the same reviewer's prior formal CHANGES_REQUESTED.
    pr_formal_approve_retires_rc = summarize_github_pr_signal({
        **_sample_pr(number=10296, head_oid=head, author="loopx-agent", review_decision="APPROVED"),
        "reviews": [
            {
                "id": "PRR_retire_rc_1",
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-12-07T09:00:00Z",
                "body": "Please fix edge case",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_retire_ok_2",
                "state": "APPROVED",
                "submittedAt": "2026-12-07T09:10:00Z",
                "body": "LGTM now",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_formal_approve_retires_rc["review_summary"]["effective_verdict"] == "APPROVE"
    assert pr_formal_approve_retires_rc["review_summary"]["approval_sources"] == ["independent_review"]

    pr_dismissed_then_comment_approve = summarize_github_pr_signal({
        **_sample_pr(number=10297, head_oid=head, author="loopx-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_dismiss_rc_1",
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-12-07T09:00:00Z",
                "body": "Please fix edge case",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_dismiss_2",
                "state": "DISMISSED",
                "submittedAt": "2026-12-07T09:05:00Z",
                "body": "Dismissed",
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_dismiss_ok_3",
                "state": "COMMENTED",
                "submittedAt": "2026-12-07T09:10:00Z",
                "body": non_author_body,
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "ext-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_dismissed_then_comment_approve["review_summary"]["effective_verdict"] == "APPROVE"
    assert pr_dismissed_then_comment_approve["review_summary"]["approval_sources"] == ["independent_review"]

    observed_lifetime = ChatConversationBindings._core(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_conflicting": False,
                    "effective_verdicts": ["APPROVE"],
                },
            },
            "repository_snapshot": {
                "status": "ok",
                "repository": "org/repo",
                "items": [
                    pr_same_actor_comment_after_rc,
                    pr_same_actor_declared_comment_after_rc,
                    pr_formal_approve_retires_rc,
                    pr_dismissed_then_comment_approve,
                ],
            },
            "observed_at": "2026-12-07T11:30:00Z",
        },
    )
    assert [item["number"] for item in observed_lifetime["scoped_repository_items"]] == [10296, 10297]
    assert observed_lifetime["approval_source_buckets"] == {
        "independent_review": [10296, 10297],
    }


def test_commented_request_changes_fails_closed_without_weakening_approve() -> None:
    head = "a" * 40
    short_rc_body = (
        f"Blocking issue found on head {head[:12]}.\n\n"
        "English Verdict: REQUEST_CHANGES - missing edge-case guard.\n"
    )
    declared_peer_rc_body = (
        "Reviewer: model_agent · gemini-4-pro · Antigravity\n\n"
        f"Blocking issue found on head {head[:12]}.\n\n"
        "English Verdict: REQUEST_CHANGES - missing edge-case guard.\n"
    )
    short_approve_body = (
        "Reviewer: model_agent · gpt-6.2-sol · OpenAI\n\n"
        f"Looks good on head {head[:12]}.\n\n"
        "English Verdict: APPROVE - concise comment without headings.\n"
    )

    # (a) Non-author COMMENTED review with English Verdict: REQUEST_CHANGES and valid_verdict_review=False
    # fails closed as REQUEST_CHANGES and creates a conflict against a concurrent approval.
    pr_non_author_rc = summarize_github_pr_signal({
        **_sample_pr(number=10401, head_oid=head, author="pr-author", review_decision="APPROVED"),
        "reviews": [
            {
                "id": "PRR_10401_ok",
                "state": "APPROVED",
                "submittedAt": "2026-12-08T05:00:00Z",
                "body": "LGTM",
                "authorAssociation": "COLLABORATOR",
                "author": {"__typename": "User", "login": "collab-approver"},
                "commit": {"oid": head},
            },
            {
                "id": "PRR_10401_rc",
                "state": "COMMENTED",
                "submittedAt": "2026-12-08T05:05:00Z",
                "body": short_rc_body,
                "authorAssociation": "CONTRIBUTOR",
                "author": {"__typename": "User", "login": "peer-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_non_author_rc["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert pr_non_author_rc["review_summary"]["has_review_conflict"] is True
    assert pr_non_author_rc["review_summary"]["latest_request_changes_review_id"] == "PRR_10401_rc"
    assert pr_non_author_rc["review_summary"]["stalled_since"] == "2026-12-08T05:05:00Z"
    assert pr_non_author_rc["review_summary"]["approval_sources"] == []
    rc_rec = next(r for r in pr_non_author_rc["review_summary"]["exact_head_reviews"] if r["id"] == "PRR_10401_rc")
    assert rc_rec["valid_verdict_review"] is False
    assert rc_rec["verdict"] == "REQUEST_CHANGES"

    # (b) Shared-account peer with reviewer_declaration + COMMENTED REQUEST_CHANGES (valid_verdict_review=False)
    # fails closed as REQUEST_CHANGES.
    pr_declared_peer_rc = summarize_github_pr_signal({
        **_sample_pr(number=10402, head_oid=head, author="shared-agent", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_10402_rc",
                "state": "COMMENTED",
                "submittedAt": "2026-12-08T05:10:00Z",
                "body": declared_peer_rc_body,
                "authorAssociation": "OWNER",
                "author": {"__typename": "User", "login": "shared-agent"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_declared_peer_rc["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert pr_declared_peer_rc["review_summary"]["latest_request_changes_review_id"] == "PRR_10402_rc"
    assert pr_declared_peer_rc["review_summary"]["exact_head_reviews"][0]["valid_verdict_review"] is False
    assert pr_declared_peer_rc["review_summary"]["exact_head_reviews"][0]["reviewer_declaration"] is not None

    # (c) Non-author COMMENTED APPROVE with valid_verdict_review=False is STILL rejected (never weakens approval).
    pr_short_approve = summarize_github_pr_signal({
        **_sample_pr(number=10403, head_oid=head, author="pr-author", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_10403_ok",
                "state": "COMMENTED",
                "submittedAt": "2026-12-08T05:15:00Z",
                "body": short_approve_body,
                "authorAssociation": "COLLABORATOR",
                "author": {"__typename": "User", "login": "peer-reviewer"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_short_approve["review_summary"]["effective_verdict"] == "NONE"
    assert pr_short_approve["review_summary"]["approval_sources"] == []
    assert pr_short_approve["review_summary"]["exact_head_reviews"][0]["valid_verdict_review"] is False

    # (d) PR author's own undeclared COMMENTED review without valid_verdict_review does NOT trigger REQUEST_CHANGES.
    pr_undeclared_author = summarize_github_pr_signal({
        **_sample_pr(number=10404, head_oid=head, author="pr-author", review_decision="REVIEW_REQUIRED"),
        "reviews": [
            {
                "id": "PRR_10404_note",
                "state": "COMMENTED",
                "submittedAt": "2026-12-08T05:20:00Z",
                "body": short_rc_body,
                "authorAssociation": "OWNER",
                "author": {"__typename": "User", "login": "pr-author"},
                "commit": {"oid": head},
            },
        ],
    })
    assert pr_undeclared_author["review_summary"]["effective_verdict"] == "NONE"
    assert pr_undeclared_author["review_summary"]["latest_request_changes_review_id"] is None


@pytest.mark.parametrize(
    "first_err,second_err",
    [
        (
            'Post "https://api.github.com/graphql": EOF\n',
            'Post "https://api.github.com/graphql": read tcp: connection reset by peer\n',
        ),
        (
            'Post "https://api.github.com/graphql": unexpected EOF\n',
            'Post "https://api.github.com/graphql": net/http: TLS handshake timeout\n',
        ),
        (
            'Post "https://api.github.com/graphql": dial tcp: i/o timeout\n',
            'Post "https://api.github.com/graphql": EOF\n',
        ),
    ],
)
def test_observe_github_repository_prs_retries_transient_transport_errors_and_fails_closed_on_permanent_errors(
    first_err: str,
    second_err: str,
) -> None:
    attempts: list[int] = []

    def transient_runner(cmd, **_kwargs):
        query_arg = next(arg for arg in cmd if arg.startswith("query="))
        page_match = re.search(r"first:\s*(\d+),", query_arg)
        assert page_match is not None
        page_size = int(page_match.group(1))
        attempts.append(page_size)
        if page_size == 50:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=first_err)
        if page_size == 25:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=second_err)
        body = _graphql_page([_graphql_node(_sample_pr(number=301))], has_next_page=False, end_cursor=None)
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(body), stderr="")

    observed = observe_github_repository_prs("example/repo-a", runner=transient_runner)
    assert observed["status"] == "ok"
    assert [item["number"] for item in observed["items"]] == [301]
    assert attempts == [50, 25, 15]

    # Exhausted transient EOF retries still fail closed as unavailable.
    exhausted_attempts: list[int] = []

    def always_eof_runner(cmd, **_kwargs):
        query_arg = next(arg for arg in cmd if arg.startswith("query="))
        page_match = re.search(r"first:\s*(\d+),", query_arg)
        assert page_match is not None
        exhausted_attempts.append(int(page_match.group(1)))
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=first_err)

    assert observe_github_repository_prs("example/repo-b", runner=always_eof_runner) == {
        "status": "unavailable",
        "repository": "example/repo-b",
    }
    assert exhausted_attempts == [50, 25, 15, 10]

    # Permanent HTTP 401/403/404 errors MUST fail closed immediately on the first attempt without retry.
    for permanent_err in ("gh: HTTP 401\n", "gh: HTTP 403\n", "gh: HTTP 404: Not Found\n"):
        perm_calls = 0

        def perm_runner(cmd, _err=permanent_err, **_kwargs):
            nonlocal perm_calls
            perm_calls += 1
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr=_err)

        assert observe_github_repository_prs("example/repo-a", runner=perm_runner) == {
            "status": "unavailable",
            "repository": "example/repo-a",
        }
        assert perm_calls == 1


@pytest.mark.parametrize(("scenario", "expected", "deliveries"), [
    (
        "ready",
        "待确认受保护合并：https://github.com/org/repo/pull/42",
        ("fresh", "legacy", "qualified", "alias"),
    ),
    ("ambiguous", "无法仅凭 PR #42 确定仓库", ("fresh",)),
    ("conflict", "PR #42 has merge conflicts", ("fresh", "legacy", "unmatched", "started")),
    ("unreviewed", "lacks a verified exact-head APPROVE review", ("fresh",)),
    ("unavailable", "当前宿主的确认入口不可用", ("fresh",)),
])
def test_steward_delivers_host_merge_preview_outcome(
    steward, tmp_path, monkeypatch, scenario, expected, deliveries,  # noqa: F811
):
    from loopx.extensions.lark.conversation_identity import identity_ref

    _, runtime, provider, transport, binding, _, _ = _steward_with_repo(steward, tmp_path)
    actions = transport.core.actions
    if scenario == "unavailable":
        transport.core.actions = None

    inspections = []

    def inspect_pr(repository, number, *, runner):
        inspections.append((repository, number))
        assert (repository.casefold(), number) == ("org/repo", 42)
        assert scenario not in {"ambiguous", "unavailable"}
        return {
            "state": "OPEN", "headRefOid": "a" * 40, "baseRefName": "main",
            "mergeable": "CONFLICTING" if scenario == "conflict" else "MERGEABLE",
            "review_summary": {
                "effective_verdict": "APPROVE" if scenario == "ready" else None,
                "exact_head_reviews": [{"id": "review-42", "formal_github_verdict": "APPROVE"}],
            },
        }

    monkeypatch.setattr("loopx.capabilities.native_chat.steward_pr_merge.inspect_github_pull_request", inspect_pr)
    premature = "我已生成合并预览，请发送 /confirm guessed-id。"

    # Share the owner and registry, but exercise a distinct native turn and
    # delivery journal for every fault. A prior preview must remain untouched.
    for delivery in deliveries:
        if scenario == "ambiguous" or delivery in {"qualified", "alias"}:
            registry = json.loads(runtime.registry_path.read_text())
            registry["goals"][0]["github_repository"] = (
                "git:github.com/Org/Repo" if delivery == "alias" else "git:github.com/org/another"
            )
            runtime.registry_path.write_text(json.dumps(registry))
        response = {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": premature,
            "proposals": [],
            "protected_action": {
                "operation": "merge",
                "target": "42",
                "admin_bypass": True,
                "summary": "合并 PR 42",
            },
            "gate": None,
        }
        if delivery == "qualified":
            response["protected_action"]["target"] = "org/repo#42"
        monkeypatch.setattr(
            "loopx.chat.runtime.CodexAppServerAdapter.start_turn",
            lambda *_a, _response=response, **_kw: _response,
        )
        start = len(provider.writes)
        before = actions.store.list()
        inspections.clear()
        event = provider.event("steward-app", f"merge-{delivery}", "42 自合并")
        transport.admit("steward-app", event)
        request_ref = identity_ref(binding["provider_ref"], event["message_id"])
        row = transport.core.read_request(request_ref)
        assert finish(runtime, row)["status"] == "completed"
        native_path = transport.core.root / f"{request_ref}.json"
        delivery_path = transport.root / f"{request_ref}.json"
        if delivery in {"legacy", "started", "unmatched"}:
            host_reply = transport.core.todo_confirmation_reply(request_ref, response)
            original_previews = actions.store.list()
            legacy_reply = f"{premature}\n\n{host_reply}"
            if delivery == "unmatched":
                legacy_reply = "旧缓存来源无法确认：" + legacy_reply
            native = json.loads(native_path.read_text())
            original_created_at = native["todo_confirmation_created_at"]
            native.pop("todo_confirmation_reply_host_only", None)
            native["todo_confirmation_reply"] = legacy_reply
            native_path.write_text(json.dumps(native))
            if delivery == "started":
                saved = json.loads(delivery_path.read_text())
                saved["deliveries"]["terminal"] = {"started": True, "text": legacy_reply}
                delivery_path.write_text(json.dumps(saved))

        calls = len(provider.calls)
        transport.reconcile()
        previews = actions.store.list()
        if delivery in {"legacy", "started", "unmatched"}:
            recovered = json.loads(native_path.read_text())
            assert recovered["todo_confirmation_created_at"] == original_created_at
            assert previews == original_previews
        replies = [text for profile, text in provider.writes[start:] if profile == "steward-app"]
        assert all(premature not in text for text in replies)
        if delivery == "started":
            assert json.loads(delivery_path.read_text())["deliveries"]["terminal"] == {
                "started": True, "text": legacy_reply, "blocker": "provider_delivery_receipt_unknown",
            }
            assert recovered["todo_confirmation_reply"] == legacy_reply
            assert not _send_attempts(provider, calls)
            assert not replies and not previews
        else:
            outcome = "无法核对旧合并预览的宿主结果" if delivery == "unmatched" else expected
            terminal, = [text for text in replies if outcome in text]
            if scenario == "ready":
                preview, = [item for item in previews if item not in before]
                assert all(item in previews for item in before)
                assert preview["status"] == "preview_ready"
                assert f"/confirm {preview['proposal_id']}" in terminal
            else:
                assert not previews
                assert "/confirm" not in terminal
        _redeliver_without_writes(transport, provider, event)
        assert actions.store.list() == previews
        assert inspections == ([] if scenario in {"ambiguous", "unavailable"} else [("org/repo", 42)])
