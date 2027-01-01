"""Approval is not proof that another reviewer's findings were resolved."""
from __future__ import annotations

import pytest
import json
from pathlib import Path

from loopx.capabilities.pr_review_queue.approval_closeout import plan_approval_closeout
from loopx.capabilities.pr_review_queue import build_agent_response_contract

HEAD, OLD = "a" * 40, "b" * 40


def review(identity, state, *, login="other", head=OLD):
    return {"id": identity, "state": state, "user": {"login": login},
            "commit_id": head, "submitted_at": f"2026-10-01T00:00:{identity:02d}Z",
            "html_url": f"https://github.com/owner/repo/pull/42#pullrequestreview-{identity}"}


def request(reviews):
    reviews = [*reviews, review(50, "APPROVED", login="maintainer", head=HEAD)]
    return {"expected_exact_head": f"42@{HEAD}", "repository": "owner/repo",
            "pull_request": {"number": 42, "headRefOid": HEAD, "state": "OPEN",
                             "reviewDecision": "CHANGES_REQUESTED"},
            "readback_head": HEAD, "reviews_complete": True, "reviews": reviews,
            "review_conclusions": [conclusion(row) for row in reviews]}


def conclusion(row):
    return {"valid": row["state"] == "APPROVED", "verdict": "APPROVE",
            "review_id": row["id"], "reviewer": row["user"].get("login"),
            "state": row["state"], "submitted_at": row["submitted_at"]}


def test_other_reviewer_blocker_survives_own_approval_and_comments():
    result = plan_approval_closeout(request([
        review(1, "CHANGES_REQUESTED"), review(2, "COMMENTED"),
        review(3, "APPROVED", login="maintainer", head=HEAD),
    ]))
    assert result["status"] == "verification_required"
    assert [row["review_id"] for row in result["blocking_reviews"]] == [1]
    assert result["blocking_reviews"][0]["on_approved_head"] is False
    assert result["dismissal_authorized"] is False
    assert result["github_write_performed"] is False


@pytest.mark.parametrize("superseding", ["APPROVED", "DISMISSED"])
def test_superseded_history_is_not_resurrected(superseding):
    data = request([
        review(1, "CHANGES_REQUESTED"), review(2, superseding),
    ])
    data["pull_request"]["reviewDecision"] = None
    result = plan_approval_closeout(data)
    assert result["status"] == "clear"
    assert result["blocking_reviews"] == []
    data["reviews"].reverse()
    assert result == plan_approval_closeout(data)


def test_aggregate_history_conflict_is_not_a_clear_closeout():
    result = plan_approval_closeout(request([review(1, "DISMISSED")]))
    assert result["status"] == "hold"
    assert "aggregate_review_decision_conflict" in result["hold_reasons"]


def test_brief_approval_by_another_reviewer_does_not_hide_qualified_approval():
    data = request([])
    brief = review(51, "APPROVED", login="reporter", head=HEAD)
    data["reviews"].append(brief)
    data["review_conclusions"].append(conclusion(brief) | {"valid": False})
    data["pull_request"]["reviewDecision"] = "APPROVED"
    result = plan_approval_closeout(data)
    assert result["status"] == "clear"
    assert result["approval_snapshot"]["review_id"] == 50


def test_only_latest_blocker_per_reviewer_needs_reconciliation():
    result = plan_approval_closeout(request([
        review(1, "CHANGES_REQUESTED"), review(2, "CHANGES_REQUESTED", head=HEAD),
        review(3, "PENDING"), review(4, "CHANGES_REQUESTED", login="third"),
    ]))
    assert [row["review_id"] for row in result["blocking_reviews"]] == [2, 4]
    # A newer/same-head review cannot silently be classified as resolved either.
    assert result["blocking_reviews"][0]["on_approved_head"] is True
    assert result["dismissal_authorized"] is False


@pytest.mark.parametrize("field,value,reason", [
    ("readback_head", OLD, "head_changed"),
    ("reviews_complete", False, "review_source_incomplete"),
    ("approval_valid", False, "exact_head_approval_missing"),
    ("approval_verdict", "REQUEST_CHANGES", "exact_head_approval_missing"),
])
def test_unverified_closeout_is_a_hold_not_clear(field, value, reason):
    data = request([review(1, "CHANGES_REQUESTED")])
    if field.startswith("approval_"):
        data["review_conclusions"][-1][field.removeprefix("approval_")] = value
    else:
        data[field] = value
    result = plan_approval_closeout(data)
    assert result["status"] == "hold"
    assert reason in result["hold_reasons"]
    assert result["dismissal_authorized"] is False


@pytest.mark.parametrize("change", [
    {"state": "UNKNOWN"}, {"user": {}}, {"id": None},
    {"submitted_at": "not-a-date"}, {"commit_id": ""},
])
def test_malformed_history_fails_closed(change):
    row = review(1, "CHANGES_REQUESTED") | change
    with pytest.raises(ValueError):
        plan_approval_closeout(request([row]))


@pytest.mark.parametrize("superseding", ["CHANGES_REQUESTED", "DISMISSED"])
def test_effective_foreign_opinion_not_authentication_selects_approval(superseding):
    data = request([])
    foreign = review(1, "APPROVED", login="foreign", head=HEAD)
    data["reviews"] = [foreign]
    data["review_conclusions"] = [conclusion(foreign)]
    data["pull_request"]["reviewDecision"] = "REVIEW_REQUIRED"
    assert plan_approval_closeout(data)["approval_snapshot"]["reviewer"] == "foreign"
    later = review(2, superseding, login="FOREIGN", head=HEAD)
    data["reviews"].append(later)
    data["review_conclusions"].append(conclusion(later))
    result = plan_approval_closeout(data)
    assert result["status"] == "hold"
    assert result["approval_snapshot"]["review_id"] is None
    assert "exact_head_approval_missing" in result["hold_reasons"]


def test_ordinary_comment_does_not_retire_approval_or_override_another_blocker():
    data = request([review(1, "CHANGES_REQUESTED")])
    comment = review(51, "COMMENTED", login="maintainer", head=HEAD)
    data["reviews"].append(comment)
    data["review_conclusions"].append(conclusion(comment))
    result = plan_approval_closeout(data)
    assert result["status"] == "verification_required"
    assert result["approval_snapshot"]["review_id"] == 50
    assert [row["review_id"] for row in result["blocking_reviews"]] == [1]


def test_author_fallback_does_not_replace_formal_closeout_evidence():
    author = review(51, "COMMENTED", login="contributor", head=HEAD)
    data = request([author, review(1, "CHANGES_REQUESTED")])
    data["pull_request"]["author"] = {"login": "contributor"}
    data["review_conclusions"][0]["valid"] = True
    for _ in range(2):
        result = plan_approval_closeout(data)
        assert result["approval_snapshot"]["review_id"] == 50
        assert result["status"] == "verification_required"
        assert [row["review_id"] for row in result["blocking_reviews"]] == [1]
        data["reviews"].reverse()


def test_author_commented_fallback_can_be_read_by_another_operator():
    author = review(1, "COMMENTED", login="contributor", head=HEAD)
    data = request([])
    data["pull_request"].update(author={"login": "contributor"}, reviewDecision=None)
    data["reviews"] = [author]
    data["review_conclusions"] = [conclusion(author) | {"valid": True}]
    assert plan_approval_closeout(data)["approval_snapshot"]["state"] == "COMMENTED"
    rejection = review(2, "COMMENTED", login="contributor", head=HEAD)
    data["reviews"].append(rejection)
    data["review_conclusions"].append(conclusion(rejection) | {"valid": True, "verdict": "REQUEST_CHANGES"})
    assert plan_approval_closeout(data)["status"] == "hold"


@pytest.mark.parametrize("change", [{"review_id": 99}, {"reviewer": "forged"}, {"state": "COMMENTED"}])
def test_conclusion_cannot_rebind_history_identity(change):
    data = request([])
    data["review_conclusions"][-1].update(change)
    with pytest.raises(ValueError):
        plan_approval_closeout(data)


def test_capability_owns_closeout_and_preserves_authority_boundary():
    closeout = build_agent_response_contract()["review_execution_contract"]["approval_closeout"]
    assert "--check-approval-closeout NUMBER@HEAD_OID" in closeout["readback_command"]
    assert closeout["required_after"] == "published_exact_head_approve_readback"
    assert closeout["old_commit_proves_resolution"] is False
    assert closeout["grants_dismissal_or_merge_authority"] is False
    assert "all_prior_findings_verified_resolved" in closeout["dismissal_requires"]
    assert "github_permission_and_owner_authority" in closeout["dismissal_requires"]
    assert "target_dismissed_approval_preserved_head_unchanged" in closeout["readback_requires"]


@pytest.mark.parametrize("authenticated_login", ["maintainer", "observer"])
def test_live_adapter_paginates_history_without_ci_or_mutations(monkeypatch, capsys, authenticated_login):
    from loopx.cli import main
    import loopx.pr_review as pr_module
    from loopx.capabilities.pr_review_queue import github_source

    body = (Path(__file__).parents[2] / "examples/fixtures/pr-review.body.md").read_text()
    body = body.replace("HEAD_OID", HEAD).replace("VERDICT", "APPROVE")
    own = review(3, "APPROVED", login="maintainer", head=HEAD) | {"body": body}
    calls = []

    def read(args, **_):
        calls.append(args)
        if args[0] == "api":
            assert "--paginate" in args and "--slurp" in args
            return [[review(1, "CHANGES_REQUESTED")], [own]]
        assert "statusCheckRollup" not in args[-1]
        return {"number": 42, "headRefOid": HEAD, "baseRefOid": OLD, "state": "OPEN",
                "author": {"login": "contributor"}, "reviewDecision": "CHANGES_REQUESTED",
                "files": [{"path": "loopx/runtime.py"}], "changedFiles": 1}

    monkeypatch.setattr(github_source, "run_gh_json", read)
    monkeypatch.setattr(pr_module, "resolve_current_github_login", lambda: authenticated_login)
    assert main(["--format", "json", "pr-review", "--repo", "owner/repo",
                 "--check-approval-closeout", f"42@{HEAD}"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "verification_required"
    assert result["blocking_reviews"][0]["review_id"] == 1
    assert len(calls) == 3
    assert all("--method" not in args for args in calls)
    assert "body" not in json.dumps(result)


@pytest.mark.parametrize("comparison_change", [
    {"baseRefOid": "c" * 40},
    {"changedFiles": 2},
    {"baseRefOid": None},
])
def test_live_adapter_rejects_comparison_drift_at_unchanged_head(
    monkeypatch, capsys, comparison_change,
):
    from loopx.cli import main
    import loopx.pr_review as pr_module
    from loopx.capabilities.pr_review_queue import github_source

    body = (Path(__file__).parents[2] / "examples/fixtures/pr-review.body.md").read_text()
    body = body.replace("HEAD_OID", HEAD).replace("VERDICT", "APPROVE")
    approval = review(3, "APPROVED", login="maintainer", head=HEAD) | {"body": body}
    snapshot = {
        "number": 42, "headRefOid": HEAD, "baseRefOid": OLD, "state": "OPEN",
        "author": {"login": "contributor"}, "reviewDecision": "APPROVED",
        "files": [{"path": "loopx/runtime.py"}], "changedFiles": 1,
    }
    readbacks = iter((snapshot, snapshot | comparison_change))

    def read(args, **_):
        if args[0] == "api":
            return [[approval]]
        fields = args[args.index("--json") + 1].split(",")
        current = next(readbacks)
        return {key: current[key] for key in fields if key in current}

    monkeypatch.setattr(github_source, "run_gh_json", read)
    monkeypatch.setattr(pr_module, "resolve_current_github_login", lambda: "maintainer")
    result = main(["--format", "json", "pr-review", "--repo", "owner/repo",
                   "--check-approval-closeout", f"42@{HEAD}"])
    payload = json.loads(capsys.readouterr().out)
    assert result == 1, payload
    assert "comparison changed during readback" in json.dumps(payload)


def test_cli_rejects_mixed_modes_before_github_read(monkeypatch, capsys):
    from loopx.cli import main
    from loopx.capabilities.pr_review_queue import github_source

    monkeypatch.setattr(github_source, "run_gh_json", lambda *_: pytest.fail("unexpected GitHub read"))
    assert main(["--format", "json", "pr-review", "--repo", "owner/repo",
                 "--check-approval-closeout", f"42@{HEAD}", "--autonomous-observation"]) == 1
    assert "cannot be combined" in capsys.readouterr().out


def _valid_bilingual_body(
    head: str,
    *,
    verdict: str = "APPROVE",
    reviewer_declaration: str | None = None,
    author_owned_fallback: bool = False,
) -> str:
    body = (Path(__file__).parents[2] / "examples/fixtures/pr-review.body.md").read_text(encoding="utf-8")
    body = body.replace("HEAD_OID", head).replace("VERDICT", verdict)
    prefix_lines: list[str] = []
    if reviewer_declaration:
        prefix_lines.append(f"Reviewer: {reviewer_declaration}")
    if author_owned_fallback:
        title = (
            "Approval conclusion (author-owned PR; GitHub blocks formal self-approval)"
            if verdict == "APPROVE"
            else "Request changes conclusion (author-owned PR; GitHub blocks formal self-review)"
        )
        prefix_lines.append(f"## {title}")
    return ("\n\n".join(prefix_lines) + "\n\n" + body) if prefix_lines else body


def _run_all_four_entrypoints(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pr_author: str,
    reviewer_login: str,
    review_decision: str,
    reviews: list[dict[str, object]],
) -> dict[str, object]:
    """Execute one identical complete PR review history across Steward, exact-head review, merge readiness, and closeout."""
    import loopx.pr_review as pr_module
    from loopx.capabilities.native_chat.github_pr_evidence import summarize_github_pr_signal
    from loopx.capabilities.pr_review_queue import github_source
    from loopx.capabilities.pr_review_queue.approval_closeout import read_github_approval_closeout
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.pr_review_merge_readiness import build_pr_merge_readiness_packet

    pr_payload = {
        "number": 42,
        "title": "Cross-entrypoint review parity",
        "url": "https://github.com/owner/repo/pull/42",
        "state": "OPEN",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "reviewDecision": review_decision,
        "headRefName": "codex/parity-test",
        "headRefOid": HEAD,
        "baseRefName": "main",
        "baseRefOid": OLD,
        "author": {"login": pr_author},
        "createdAt": "2026-12-08T05:00:00Z",
        "updatedAt": "2026-12-08T06:00:00Z",
        "body": "Cross-entrypoint review parity test.",
        "files": [{"path": "loopx/pr_review.py", "additions": 5, "deletions": 1}],
        "changedFiles": 1,
        "additions": 5,
        "deletions": 1,
        "commits": [{"oid": HEAD, "committedDate": "2026-12-08T05:00:00Z"}],
        "reviews": [
            {
                "id": row["id"],
                "url": row["html_url"],
                "state": row["state"],
                "submittedAt": row["submitted_at"],
                "body": row["body"],
                "authorAssociation": row["author_association"],
                "author": {"__typename": "User", "login": row["user"]["login"], "is_bot": False},
                "commit": {"oid": row["commit_id"]},
            }
            for row in reviews
        ],
        "reviews_complete": True,
    }

    # 1. Steward (Python signal summary + TS signal monitor).
    steward_signal = summarize_github_pr_signal(pr_payload)
    steward_rc_obs = effect_runtime_result(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "repositories": ["owner/repo"],
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_conflicting": False,
                    "effective_verdicts": ["REQUEST_CHANGES"],
                },
            },
            "previous_hash": None,
            "repository_snapshot": {
                "status": "ok",
                "truncated": False,
                "repositories": ["owner/repo"],
                "items": [{**steward_signal, "repository": "owner/repo"}],
            },
        },
    )
    steward_approve_obs = effect_runtime_result(
        "collaboration.steward.monitor.signal_observation",
        {
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "repositories": ["owner/repo"],
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_conflicting": False,
                    "effective_verdicts": ["APPROVE"],
                },
            },
            "previous_hash": None,
            "repository_snapshot": {
                "status": "ok",
                "truncated": False,
                "repositories": ["owner/repo"],
                "items": [{**steward_signal, "repository": "owner/repo"}],
            },
        },
    )

    # 2. Direct exact-head review conclusion (selectPrReviewConclusion).
    direct_conclusion = pr_module._review_conclusion(
        pr_payload,
        reviewer_login=reviewer_login,
        behavior_bearing=True,
    )

    # 3. Merge readiness (build_pr_merge_readiness_packet -> build_merge_readiness).
    readiness = build_pr_merge_readiness_packet(
        pull_request=pr_payload,
        repository="owner/repo",
        expected_exact_head=f"42@{HEAD}",
        reviewer_login=reviewer_login,
        review_threads={"complete": True, "total_count": 0, "unresolved_count": 0},
        source="fixture",
        wait_for_ci=False,
    )

    # 4. Approval closeout (read_github_approval_closeout -> planPrReviewApprovalCloseout).
    def fake_gh(args, **_kwargs):
        if args[0] == "api":
            return [reviews]
        return {
            "number": 42,
            "headRefOid": HEAD,
            "baseRefOid": OLD,
            "state": "OPEN",
            "reviewDecision": review_decision,
            "author": {"login": pr_author},
            "files": [{"path": "loopx/pr_review.py"}],
            "changedFiles": 1,
            "commits": [{"oid": HEAD, "committedDate": "2026-12-08T05:00:00Z"}],
        }

    monkeypatch.setattr(github_source, "run_gh_json", fake_gh)
    monkeypatch.setattr(pr_module, "resolve_current_github_login", lambda: reviewer_login)
    closeout = read_github_approval_closeout(repository="owner/repo", exact_head=f"42@{HEAD}")

    return {
        "steward_signal": steward_signal,
        "steward_rc_items": steward_rc_obs["scoped_repository_items"],
        "steward_approve_items": steward_approve_obs["scoped_repository_items"],
        "direct_conclusion": direct_conclusion,
        "readiness": readiness,
        "closeout": closeout,
    }


@pytest.mark.parametrize("reverse_order", [False, True])
def test_cross_entrypoint_parity_non_author_commented_request_changes(
    monkeypatch: pytest.MonkeyPatch,
    reverse_order: bool,
) -> None:
    short_rc = f"Found blocking edge case on {HEAD[:12]}.\n\nEnglish verdict: REQUEST_CHANGES - fix required.\n"
    approve_row = review(10, "APPROVED", login="maintainer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(HEAD, verdict="APPROVE"),
        "submitted_at": "2026-12-08T05:10:00Z" if not reverse_order else "2026-12-08T05:20:00Z",
    }
    rc_row = review(11, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": short_rc,
        "submitted_at": "2026-12-08T05:20:00Z" if not reverse_order else "2026-12-08T05:10:00Z",
    }
    reviews = [rc_row, approve_row] if reverse_order else [approve_row, rc_row]

    out = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=reviews,
    )
    assert out["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert out["steward_signal"]["review_summary"]["has_review_conflict"] is True
    assert len(out["steward_rc_items"]) == 1
    assert len(out["steward_approve_items"]) == 0
    assert out["direct_conclusion"]["valid"] is False
    assert out["direct_conclusion"]["state"] == "COMMENTED"
    assert out["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out["direct_conclusion"]["reviewer"] == "peer-reviewer"
    assert out["readiness"]["ready"] is False
    assert "current_head_review_missing_or_invalid" in out["readiness"]["blocking_reasons"]
    assert out["readiness"]["authority"]["admin_bypass_overrides_this_gate"] is False
    assert out["closeout"]["status"] == "verification_required"
    assert [row["review_id"] for row in out["closeout"]["blocking_reviews"]] == [11]
    assert out["closeout"]["blocking_reviews"][0]["on_approved_head"] is True


@pytest.mark.parametrize("reverse_order", [False, True])
@pytest.mark.parametrize("same_declaration", [False, True])
def test_cross_entrypoint_parity_declared_shared_account_commented_request_changes(
    monkeypatch: pytest.MonkeyPatch,
    reverse_order: bool,
    same_declaration: bool,
) -> None:
    objection_declaration = "model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh"
    declared_rc = (
        f"Reviewer: {objection_declaration}\n\n"
        f"Blocking issue on {HEAD[:12]}.\n\n"
        "English verdict: REQUEST_CHANGES - missing closeout parity.\n"
    )
    approval_declaration = (
        objection_declaration if same_declaration else "model_agent · Gemini-3.1-Pro · Google · runtime_reported"
    )
    approve_row = review(20, "COMMENTED", login="shared-agent", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(
            HEAD,
            verdict="APPROVE",
            reviewer_declaration=approval_declaration,
            author_owned_fallback=True,
        ),
        "submitted_at": "2026-12-08T05:10:00Z" if not reverse_order else "2026-12-08T05:20:00Z",
    }
    rc_row = review(21, "COMMENTED", login="shared-agent", head=HEAD) | {
        "author_association": "MEMBER",
        "body": declared_rc,
        "submitted_at": "2026-12-08T05:20:00Z" if not reverse_order else "2026-12-08T05:10:00Z",
    }
    reviews = [rc_row, approve_row] if reverse_order else [approve_row, rc_row]

    out = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="shared-agent",
        reviewer_login="shared-agent",
        review_decision="REVIEW_REQUIRED",
        reviews=reviews,
    )
    assert out["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert out["steward_signal"]["review_summary"]["has_review_conflict"] is True
    assert len(out["steward_rc_items"]) == 1
    assert len(out["steward_approve_items"]) == 0
    assert out["direct_conclusion"]["valid"] is False
    assert out["direct_conclusion"]["state"] == "COMMENTED"
    assert out["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out["readiness"]["ready"] is False
    assert "current_head_review_missing_or_invalid" in out["readiness"]["blocking_reasons"]
    assert out["closeout"]["status"] == "verification_required"
    assert [row["review_id"] for row in out["closeout"]["blocking_reviews"]] == [21]
    assert out["closeout"]["blocking_reviews"][0]["on_approved_head"] is True


def test_cross_entrypoint_negative_cases_preserve_approve_gates_and_ignore_ordinary_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (a) Unformatted COMMENTED APPROVE still cannot approve across any entrypoint.
    unformatted_approve = review(30, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": f"Reviewer: model_agent · gpt-6.2-sol · OpenAI\n\nLooks fine on {HEAD[:12]}.\nEnglish verdict: APPROVE.\n",
        "submitted_at": "2026-12-08T05:10:00Z",
    }
    out_invalid_approve = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="REVIEW_REQUIRED",
        reviews=[unformatted_approve],
    )
    assert out_invalid_approve["steward_signal"]["review_summary"]["effective_verdict"] == "NONE"
    assert len(out_invalid_approve["steward_approve_items"]) == 0
    assert out_invalid_approve["direct_conclusion"]["valid"] is False
    assert out_invalid_approve["readiness"]["ready"] is False
    assert out_invalid_approve["closeout"]["status"] == "hold"
    assert "exact_head_approval_missing" in out_invalid_approve["closeout"]["hold_reasons"]

    # (b) Ordinary non-verdict follow-up comment does not override an existing APPROVED verdict.
    valid_approve = review(31, "APPROVED", login="maintainer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(HEAD, verdict="APPROVE"),
        "submitted_at": "2026-12-08T05:10:00Z",
    }
    follow_up_note = review(32, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": "Thanks for clarifying the edge case!",
        "submitted_at": "2026-12-08T05:20:00Z",
    }
    out_follow_up = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[valid_approve, follow_up_note],
    )
    assert out_follow_up["steward_signal"]["review_summary"]["effective_verdict"] == "APPROVE"
    assert out_follow_up["steward_signal"]["review_summary"]["has_review_conflict"] is False
    assert len(out_follow_up["steward_approve_items"]) == 1
    assert out_follow_up["direct_conclusion"]["valid"] is True
    assert out_follow_up["direct_conclusion"]["verdict"] == "APPROVE"
    assert out_follow_up["readiness"]["ready"] is True
    assert out_follow_up["closeout"]["status"] == "clear"
    assert out_follow_up["closeout"]["blocking_reviews"] == []

    # (b2) Ordinary non-verdict follow-up comment does not override an existing CHANGES_REQUESTED verdict.
    formal_rc = review(34, "CHANGES_REQUESTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": f"Please fix edge case on {HEAD[:12]}.\n",
        "submitted_at": "2026-12-08T05:10:00Z",
    }
    out_follow_up_rc = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="CHANGES_REQUESTED",
        reviews=[formal_rc, follow_up_note],
    )
    assert out_follow_up_rc["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert len(out_follow_up_rc["steward_rc_items"]) == 1
    assert out_follow_up_rc["direct_conclusion"]["state"] == "CHANGES_REQUESTED"
    assert out_follow_up_rc["readiness"]["ready"] is False
    assert out_follow_up_rc["closeout"]["status"] == "hold"
    assert [row["review_id"] for row in out_follow_up_rc["closeout"]["blocking_reviews"]] == [34]

    # (c) Author's own undeclared COMMENTED review quoting REQUEST_CHANGES without valid formatting is ignored.
    undeclared_author_rc = review(33, "COMMENTED", login="contributor", head=HEAD) | {
        "author_association": "OWNER",
        "body": f"Quoting earlier feedback on {HEAD[:12]}:\nEnglish verdict: REQUEST_CHANGES\n",
        "submitted_at": "2026-12-08T05:25:00Z",
    }
    out_undeclared_author = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[valid_approve, undeclared_author_rc],
    )
    assert out_undeclared_author["steward_signal"]["review_summary"]["effective_verdict"] == "APPROVE"
    assert out_undeclared_author["steward_signal"]["review_summary"]["has_review_conflict"] is False
    assert out_undeclared_author["direct_conclusion"]["valid"] is True
    assert out_undeclared_author["direct_conclusion"]["verdict"] == "APPROVE"
    assert out_undeclared_author["readiness"]["ready"] is True
    assert out_undeclared_author["closeout"]["status"] == "clear"
    assert out_undeclared_author["closeout"]["blocking_reviews"] == []


def test_cross_entrypoint_reattributed_pre_head_short_objection_vs_current_short_and_formal_blocker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reattributed pre-head short COMMENTED objections retain historical attribution across all 4 entrypoints,
    while genuine post-head short objections and existing formal CHANGES_REQUESTED blockers remain active."""
    valid_approve = review(40, "APPROVED", login="maintainer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(HEAD, verdict="APPROVE"),
        "submitted_at": "2026-12-08T05:30:00Z",
    }

    # (1) Reattributed pre-head short COMMENTED objection (submitted at 04:30 before HEAD commit at 05:00,
    # body does not bind HEAD, GitHub reassigned commit_id to HEAD) -> must NOT block HEAD anywhere.
    reattributed_old_short = review(41, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": f"Found issue on {OLD[:12]}.\n\nEnglish verdict: REQUEST_CHANGES - fix old bug.\n",
        "submitted_at": "2026-12-08T04:30:00Z",
    }
    out_reattributed = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[reattributed_old_short, valid_approve],
    )
    assert out_reattributed["steward_signal"]["review_summary"]["effective_verdict"] == "APPROVE"
    assert out_reattributed["steward_signal"]["review_summary"]["has_review_conflict"] is False
    assert len(out_reattributed["steward_rc_items"]) == 0
    assert len(out_reattributed["steward_approve_items"]) == 1
    assert out_reattributed["direct_conclusion"]["valid"] is True
    assert out_reattributed["direct_conclusion"]["verdict"] == "APPROVE"
    assert out_reattributed["direct_conclusion"]["reviewer"] == "maintainer"
    assert out_reattributed["readiness"]["ready"] is True
    assert out_reattributed["closeout"]["status"] == "clear"
    assert out_reattributed["closeout"]["blocking_reviews"] == []

    # (1b) Same reattributed pre-head case on a shared author-owned PR with a declared reviewer.
    shared_approve = review(42, "COMMENTED", login="shared-agent", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(
            HEAD,
            verdict="APPROVE",
            reviewer_declaration="model_agent · Gemini-3.1-Pro · Google · runtime_reported",
            author_owned_fallback=True,
        ),
        "submitted_at": "2026-12-08T05:30:00Z",
    }
    shared_reattributed_rc = review(43, "COMMENTED", login="shared-agent", head=HEAD) | {
        "author_association": "MEMBER",
        "body": (
            "Reviewer: model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh\n\n"
            f"Old issue on {OLD[:12]}.\n\n"
            "English verdict: REQUEST_CHANGES - fix old head.\n"
        ),
        "submitted_at": "2026-12-08T04:30:00Z",
    }
    out_shared_reattributed = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="shared-agent",
        reviewer_login="shared-agent",
        review_decision="REVIEW_REQUIRED",
        reviews=[shared_reattributed_rc, shared_approve],
    )
    assert out_shared_reattributed["steward_signal"]["review_summary"]["effective_verdict"] == "APPROVE"
    assert len(out_shared_reattributed["steward_rc_items"]) == 0
    assert len(out_shared_reattributed["steward_approve_items"]) == 1
    assert out_shared_reattributed["direct_conclusion"]["valid"] is True
    assert out_shared_reattributed["direct_conclusion"]["verdict"] == "APPROVE"
    assert out_shared_reattributed["readiness"]["ready"] is True
    assert out_shared_reattributed["closeout"]["status"] == "clear"
    assert out_shared_reattributed["closeout"]["blocking_reviews"] == []

    # (2) Genuine post-head short COMMENTED objection (submitted at 05:15 >= HEAD 05:00) MUST block HEAD.
    current_short = review(44, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": "Found blocking issue on current head.\n\nEnglish verdict: REQUEST_CHANGES - fix required.\n",
        "submitted_at": "2026-12-08T05:15:00Z",
    }
    out_current = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[current_short, valid_approve],
    )
    assert out_current["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert len(out_current["steward_rc_items"]) == 1
    assert len(out_current["steward_approve_items"]) == 0
    assert out_current["direct_conclusion"]["valid"] is False
    assert out_current["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out_current["direct_conclusion"]["reviewer"] == "peer-reviewer"
    assert out_current["readiness"]["ready"] is False
    assert out_current["closeout"]["status"] == "verification_required"
    assert [(row["review_id"], row["on_approved_head"]) for row in out_current["closeout"]["blocking_reviews"]] == [
        (44, True),
    ]

    # (3a) Pre-head timestamp (5s clock skew) with short comment explicitly bound to full HEAD SHA blocks all 4 entrypoints.
    explicit_head_short = review(45, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": f"Blocking issue at {HEAD}.\n\nEnglish verdict: REQUEST_CHANGES - fix required.\n",
        "submitted_at": "2026-12-08T04:59:55Z",
    }
    out_explicit = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[explicit_head_short, valid_approve],
    )
    assert out_explicit["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert len(out_explicit["steward_rc_items"]) == 1
    assert len(out_explicit["steward_approve_items"]) == 0
    assert out_explicit["direct_conclusion"]["valid"] is False
    assert out_explicit["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out_explicit["direct_conclusion"]["head_binding"] == {
        "exact_head_mentioned": True,
        "source": "review_body_visible_text",
    }
    assert out_explicit["readiness"]["ready"] is False
    assert out_explicit["closeout"]["status"] == "verification_required"
    assert [(row["review_id"], row["on_approved_head"]) for row in out_explicit["closeout"]["blocking_reviews"]] == [
        (45, True),
    ]

    # (3b) Pre-head timestamp (5s clock skew) with full compliant bilingual body explicitly bound to HEAD
    # (only formal_review_state_required, zero review_body:* failures) MUST ALSO block all 4 entrypoints.
    explicit_head_bilingual = review(46, "COMMENTED", login="peer-reviewer", head=HEAD) | {
        "author_association": "MEMBER",
        "body": _valid_bilingual_body(HEAD, verdict="REQUEST_CHANGES"),
        "submitted_at": "2026-12-08T04:59:55Z",
    }
    out_explicit_bilingual = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="APPROVED",
        reviews=[explicit_head_bilingual, valid_approve],
    )
    assert out_explicit_bilingual["steward_signal"]["review_summary"]["effective_verdict"] == "REQUEST_CHANGES"
    assert len(out_explicit_bilingual["steward_rc_items"]) == 1
    assert len(out_explicit_bilingual["steward_approve_items"]) == 0
    assert out_explicit_bilingual["direct_conclusion"]["valid"] is False
    assert out_explicit_bilingual["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out_explicit_bilingual["direct_conclusion"]["invalid_reasons"] == ["formal_review_state_required"]
    assert out_explicit_bilingual["direct_conclusion"]["head_binding"] == {
        "exact_head_mentioned": True,
        "source": "review_body_visible_text",
    }
    assert out_explicit_bilingual["readiness"]["ready"] is False
    assert out_explicit_bilingual["closeout"]["status"] == "verification_required"
    assert [
        (row["review_id"], row["on_approved_head"])
        for row in out_explicit_bilingual["closeout"]["blocking_reviews"]
    ] == [(46, True)]

    # (3c) Pre-head timestamp (5s clock skew) with unbound stale bilingual body (references OLD, or hides HEAD
    # in an HTML comment) MUST be filtered consistently across all 4 entrypoints.
    for review_id, stale_body in (
        (47, _valid_bilingual_body(OLD, verdict="REQUEST_CHANGES")),
        (48, f"<!-- {HEAD} -->\n" + _valid_bilingual_body(OLD, verdict="REQUEST_CHANGES")),
    ):
        unbound_stale = review(review_id, "COMMENTED", login="peer-reviewer", head=HEAD) | {
            "author_association": "MEMBER",
            "body": stale_body,
            "submitted_at": "2026-12-08T04:59:55Z",
        }
        out_unbound = _run_all_four_entrypoints(
            monkeypatch,
            pr_author="contributor",
            reviewer_login="maintainer",
            review_decision="APPROVED",
            reviews=[unbound_stale, valid_approve],
        )
        assert out_unbound["steward_signal"]["review_summary"]["effective_verdict"] == "APPROVE"
        assert len(out_unbound["steward_rc_items"]) == 0
        assert len(out_unbound["steward_approve_items"]) == 1
        assert out_unbound["direct_conclusion"]["valid"] is True
        assert out_unbound["direct_conclusion"]["verdict"] == "APPROVE"
        assert out_unbound["readiness"]["ready"] is True
        assert out_unbound["closeout"]["status"] == "clear"
        assert out_unbound["closeout"]["blocking_reviews"] == []

    # (4) Existing formal CHANGES_REQUESTED on OLD head is NOT overwritten by a reattributed pre-head
    # short COMMENTED review OR by a genuine current-head short COMMENTED review from the same reviewer.
    formal_old_rc = review(39, "CHANGES_REQUESTED", login="peer-reviewer", head=OLD) | {
        "author_association": "MEMBER",
        "body": f"Blocking defect on {OLD[:12]}.\n",
        "submitted_at": "2026-12-08T04:00:00Z",
    }
    out_formal_plus_reattributed = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="CHANGES_REQUESTED",
        reviews=[formal_old_rc, reattributed_old_short, valid_approve],
    )
    assert out_formal_plus_reattributed["direct_conclusion"]["valid"] is True
    assert out_formal_plus_reattributed["direct_conclusion"]["verdict"] == "APPROVE"
    assert out_formal_plus_reattributed["closeout"]["status"] == "verification_required"
    assert [
        (row["review_id"], row["on_approved_head"])
        for row in out_formal_plus_reattributed["closeout"]["blocking_reviews"]
    ] == [(39, False)]

    out_formal_plus_current = _run_all_four_entrypoints(
        monkeypatch,
        pr_author="contributor",
        reviewer_login="maintainer",
        review_decision="CHANGES_REQUESTED",
        reviews=[formal_old_rc, current_short, valid_approve],
    )
    assert out_formal_plus_current["direct_conclusion"]["verdict"] == "REQUEST_CHANGES"
    assert out_formal_plus_current["readiness"]["ready"] is False
    assert out_formal_plus_current["closeout"]["status"] == "verification_required"
    assert [
        (row["review_id"], row["on_approved_head"])
        for row in out_formal_plus_current["closeout"]["blocking_reviews"]
    ] == [(39, False), (44, True)]
