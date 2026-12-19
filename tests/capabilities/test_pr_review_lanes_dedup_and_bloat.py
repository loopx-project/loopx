"""Tests for PR review risk lanes, duplicate self-review guard, in-flight overlaps, and Steward freeze."""

from __future__ import annotations

import copy

from loopx.capabilities.pr_review_queue.approval_closeout import classify_risk_lane
from loopx.capabilities.pr_review_queue.model_coverage import published_review_model
from loopx.capabilities.pr_review_queue.result_check import check_review_result
from loopx.capabilities.pr_review_queue.selection_execution import review_action_kind
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.pr_review import build_pr_review_packet
from tests.capabilities.test_pr_review_result_check import _review


def test_classify_pr_review_risk_lane_fast_vs_slow_and_escalation() -> None:
    fast = classify_risk_lane(
        {
            "changed_files": 4,
            "additions": 180,
            "deletions": 40,
            "paths": ["apps/workbench/packages/web/src/components/Button.tsx"],
            "in_flight_overlaps": [],
            "escalation_texts": ["Clean fast-lane UI slice."],
        }
    )
    assert fast["risk_lane"] == "fast_lane"
    assert fast["fast_lane_eligible"] is True
    assert fast["escalation_target"] == "cross_seat_fast_lane"

    slow_redline = classify_risk_lane(
        {
            "changed_files": 3,
            "additions": 90,
            "deletions": 10,
            "paths": ["loopx/control_plane/quota/turn_envelope.ts"],
            "in_flight_overlaps": [],
            "escalation_texts": [],
        }
    )
    assert slow_redline["risk_lane"] == "slow_lane"
    assert "touches_redline_surface" in slow_redline["reasons"]

    slow_escalated = classify_risk_lane(
        {
            "changed_files": 2,
            "additions": 50,
            "deletions": 5,
            "paths": ["docs/guide.md"],
            "in_flight_overlaps": [],
            "escalation_texts": ["Needs cross-model audit.\nReview-Escalation: gpt"],
        }
    )
    assert slow_escalated["risk_lane"] == "slow_lane"
    assert slow_escalated["explicit_escalation"] == "gpt"
    assert slow_escalated["escalation_target"] == "gpt"


def test_in_flight_overlap_and_merged_cross_model_routing_and_duplicate_self_review_guard() -> None:
    assert published_review_model("Reviewer: agent (model=gemini, provider=google-antigravity)\n\nBody") == (
        "gemini",
        "self_reported",
    )
    assert (
        review_action_kind(
            {"state": "MERGED", "is_draft": False, "review_conclusion": {"valid": True, "verdict": "APPROVE"}},
            cross_model_review_needed=True,
        )
        == "audit_merged_pull_request_exact_head"
    )

    head_a = "a" * 40
    head_b = "b" * 40
    prs = [
        {
            "number": 11598,
            "title": "feat: add packages/loopx-lark",
            "state": "OPEN",
            "author": {"login": "loopx-agent"},
            "headRefOid": head_a,
            "changedFiles": 4,
            "additions": 200,
            "deletions": 10,
            "files": [{"path": "packages/loopx-lark/src/card_v2.ts", "additions": 200, "deletions": 10}],
            "reviews_complete": True,
            "reviews": [],
        },
        {
            "number": 11602,
            "title": "refactor: duplicate lark package",
            "state": "OPEN",
            "author": {"login": "loopx-agent"},
            "headRefOid": head_b,
            "changedFiles": 3,
            "additions": 1900,
            "deletions": 20,
            "files": [{"path": "packages/loopx-lark/src/cli_transport.ts", "additions": 1900, "deletions": 20}],
            "reviews_complete": True,
            "reviews": [],
        },
    ]
    packet = build_pr_review_packet(
        pull_requests=prs,
        repository="loopx-project/loopx",
        limit=10,
        source="fixture",
        reviewer_login="loopx-agent",
        wait_for_ci=False,
    )
    by_num = {row["number"]: row for row in packet["pull_requests"]}
    assert by_num[11598]["in_flight_overlaps"][0]["number"] == 11602
    assert by_num[11598]["risk_lane"]["risk_lane"] == "slow_lane"
    assert "in_flight_module_collision" in by_num[11598]["risk_lane"]["reasons"]
    assert by_num[11602]["risk_lane"]["architecture_bloat"] is True

    slow_only = build_pr_review_packet(
        pull_requests=prs,
        repository="loopx-project/loopx",
        limit=10,
        source="fixture",
        reviewer_login="loopx-agent",
        risk_lane_filter="fast_lane",
        wait_for_ci=False,
    )
    assert slow_only["pull_requests"] == []

    # Duplicate author-owned same-SHA COMMENTED: APPROVE must fail result_check, while cross-model GPT passes
    base_packet, result = _review()
    author_item = copy.deepcopy(base_packet["pull_requests"][0])
    author_item["author_owned"] = True
    author_item["author_exact_head_approved_families"] = ["gemini"]
    gemini_result = copy.deepcopy(result)
    gemini_result["reviewer"] = {
        "actor_kind": "model_agent",
        "declaration_source": "self_reported",
        "declared_model": "gemini-3.1-pro",
        "declared_provider": "Google",
    }
    lines = gemini_result["review_body"].splitlines()
    lines[0] = "Reviewer: model_agent · gemini-3.1-pro · Google"
    lines.insert(2, "### Approval conclusion (author-owned PR; GitHub blocks formal self-approval)\n")
    gemini_result["review_body"] = "\n".join(lines)

    dup_check = check_review_result({"pull_requests": [author_item]}, gemini_result)
    assert "duplicate_author_exact_head_self_review" in dup_check["errors"]

    gpt_result = copy.deepcopy(gemini_result)
    gpt_result["reviewer"] = {
        "actor_kind": "model_agent",
        "declaration_source": "self_reported",
        "declared_model": "gpt-6.3-astra",
        "declared_provider": "OpenAI",
    }
    gpt_result["review_body"] = gpt_result["review_body"].replace(
        "Reviewer: model_agent · gemini-3.1-pro · Google",
        "Reviewer: model_agent · gpt-6.3-astra · OpenAI",
        1,
    )
    cross_check = check_review_result({"pull_requests": [author_item]}, gpt_result)
    assert "duplicate_author_exact_head_self_review" not in cross_check["errors"]


def test_steward_signal_monitor_flags_and_freezes_architecture_bloat_and_collisions() -> None:
    obs = effect_runtime_result(
        "collaboration.steward.monitor.signal_observation",
        {
            "previous_hash": None,
            "observed_at": "2026-12-19T08:00:00Z",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "repositories": ["loopx-project/loopx"],
                "pr_filter": {
                    "exclude_drafts": True,
                    "exclude_architecture_frozen": True,
                    "effective_verdicts": ["APPROVE"],
                },
            },
            "repository_snapshot": {
                "status": "available",
                "truncated": False,
                "items": [
                    {
                        "repository": "loopx-project/loopx",
                        "number": 11598,
                        "headRefOid": "a" * 40,
                        "isDraft": False,
                        "additions": 5696,
                        "deletions": 132,
                        "files": ["packages/loopx-lark/src/index.ts"],
                        "review_summary": {"effective_verdict": "APPROVE", "exact_head_reviews": []},
                    },
                    {
                        "repository": "loopx-project/loopx",
                        "number": 11602,
                        "headRefOid": "b" * 40,
                        "isDraft": False,
                        "additions": 900,
                        "deletions": 400,
                        "files": ["packages/loopx-lark/src/cli.ts"],
                        "review_summary": {"effective_verdict": "APPROVE", "exact_head_reviews": []},
                    },
                    {
                        "repository": "loopx-project/loopx",
                        "number": 11616,
                        "headRefOid": "c" * 40,
                        "isDraft": False,
                        "additions": 166,
                        "deletions": 63,
                        "files": ["loopx/chat_runtime.py"],
                        "review_summary": {"effective_verdict": "APPROVE", "exact_head_reviews": []},
                    },
                ],
            },
        },
    )
    alerts = obs.get("architecture_freeze_alerts") or []
    assert [row["number"] for row in alerts] == [11598, 11602]
    assert alerts[0]["freeze_tag"] == "[架构膨胀/撞车冻结]"
    assert "architecture_bloat_pure_additive" in alerts[0]["reasons"]
    assert "in_flight_module_collision" in alerts[0]["reasons"]
    assert alerts[0]["colliding_pr_numbers"] == [11602]
    # Routine optimistic mergeable list excludes frozen bloated/colliding PRs, keeping only clean fast-lane #11616
    assert [row["number"] for row in obs["scoped_repository_items"]] == [11616]
