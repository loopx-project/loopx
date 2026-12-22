"""Tests for PR review risk lanes, duplicate self-review guard, in-flight overlaps, and Steward freeze."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.capabilities.pr_review_queue.approval_closeout import classify_risk_lane
from loopx.capabilities.pr_review_queue.model_coverage import published_review_model
from loopx.capabilities.pr_review_queue.result_check import check_review_result
from loopx.capabilities.pr_review_queue.selection_execution import review_action_kind
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.pr_review import build_pr_review_packet
from loopx.capabilities.pr_review_queue import approval_closeout as approval_closeout_module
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
    assert "anti_entropy_review_checklist" not in fast
    fast_opt_in = classify_risk_lane(
        {
            "changed_files": 4,
            "additions": 180,
            "deletions": 40,
            "paths": ["apps/workbench/packages/web/src/components/Button.tsx"],
            "in_flight_overlaps": [],
            "escalation_texts": ["Clean fast-lane UI slice."],
            "anti_entropy_review": True,
        }
    )
    assert fast_opt_in["risk_lane"] == "fast_lane"
    assert "anti_entropy_review_checklist" not in fast_opt_in

    slow_redline_request = {
        "changed_files": 3,
        "additions": 90,
        "deletions": 10,
        "paths": ["loopx/control_plane/quota/turn_envelope.ts"],
        "in_flight_overlaps": [],
        "escalation_texts": [],
    }
    slow_redline_default = classify_risk_lane(slow_redline_request)
    assert slow_redline_default["risk_lane"] == "slow_lane"
    assert "touches_redline_surface" in slow_redline_default["reasons"]
    assert "anti_entropy_review_checklist" not in slow_redline_default
    slow_redline_off = classify_risk_lane(slow_redline_request | {"anti_entropy_review": False})
    assert "anti_entropy_review_checklist" not in slow_redline_off
    slow_redline = classify_risk_lane(slow_redline_request | {"anti_entropy_review": True})
    assert slow_redline["risk_lane"] == "slow_lane"
    assert [row["id"] for row in slow_redline["anti_entropy_review_checklist"]] == [
        "cross_stack_duplicate_implementation",
        "single_authority_source",
        "delete_first",
        "temporary_directory_ttl",
    ]
    assert all(
        row["label"].strip() and row["instruction"].strip()
        for row in slow_redline["anti_entropy_review_checklist"]
    )

    slow_escalated_request = {
        "changed_files": 2,
        "additions": 50,
        "deletions": 5,
        "paths": ["docs/guide.md"],
        "in_flight_overlaps": [],
        "escalation_texts": ["Needs cross-model audit.\nReview-Escalation: gpt"],
    }
    slow_escalated = classify_risk_lane(slow_escalated_request)
    assert slow_escalated["risk_lane"] == "slow_lane"
    assert slow_escalated["explicit_escalation"] == "gpt"
    assert slow_escalated["escalation_target"] == "gpt"
    assert "anti_entropy_review_checklist" not in slow_escalated
    slow_escalated_opt_in = classify_risk_lane(slow_escalated_request | {"anti_entropy_review": True})
    assert len(slow_escalated_opt_in["anti_entropy_review_checklist"]) == 4


def test_classify_risk_lane_rejects_malformed_anti_entropy_checklist(monkeypatch) -> None:
    checklist = [
        {
            "id": item_id,
            "label": item_id.replace("_", " "),
            "instruction": f"Check {item_id}.",
        }
        for item_id in (
            "cross_stack_duplicate_implementation",
            "single_authority_source",
            "delete_first",
            "temporary_directory_ttl",
        )
    ]

    def stub_result(payload: dict[str, object]):
        def _result(*_args: object, **_kwargs: object) -> dict[str, object]:
            return copy.deepcopy(payload)
        return _result

    monkeypatch.setattr(
        approval_closeout_module,
        "effect_runtime_result",
        stub_result({
            "schema_version": "pr_review_risk_lane_v0",
            "risk_lane": "slow_lane",
            "anti_entropy_review_checklist": checklist,
        }),
    )
    valid = classify_risk_lane({"anti_entropy_review": True})
    assert valid["anti_entropy_review_checklist"] == checklist

    malformed = [
        ("duplicate ids", [checklist[0], checklist[0], checklist[2], checklist[3]]),
        ("unknown id", [checklist[0] | {"id": "unknown"}, *checklist[1:]]),
        ("extra field", [checklist[0] | {"extra": "x"}, *checklist[1:]]),
        ("missing field", [{"id": checklist[0]["id"], "label": "x"}, *checklist[1:]]),
        ("wrong count", checklist[:3]),
    ]
    for label, bad_checklist in malformed:
        monkeypatch.setattr(
            approval_closeout_module,
            "effect_runtime_result",
            stub_result({
                "schema_version": "pr_review_risk_lane_v0",
                "risk_lane": "slow_lane",
                "anti_entropy_review_checklist": bad_checklist,
            }),
        )
        with pytest.raises(TypeError, match="anti-entropy checklist mismatch"):
            classify_risk_lane({"anti_entropy_review": True})

    monkeypatch.setattr(
        approval_closeout_module,
        "effect_runtime_result",
        stub_result({
            "schema_version": "pr_review_risk_lane_v0",
            "risk_lane": "fast_lane",
            "anti_entropy_review_checklist": checklist,
        }),
    )
    with pytest.raises(TypeError, match="opt-in slow-lane only"):
        classify_risk_lane({"anti_entropy_review": True})

    monkeypatch.setattr(
        approval_closeout_module,
        "effect_runtime_result",
        stub_result({
            "schema_version": "pr_review_risk_lane_v0",
            "risk_lane": "slow_lane",
            "anti_entropy_review_checklist": checklist,
        }),
    )
    with pytest.raises(TypeError, match="opt-in slow-lane only"):
        classify_risk_lane({"anti_entropy_review": False})


def test_packet_anti_entropy_checklist_is_opt_in_slow_lane_only() -> None:
    def fixture(number: int, files: int, additions: int, paths: list[str]) -> dict[str, object]:
        return {
            "number": number,
            "title": f"fixture PR {number}",
            "state": "OPEN",
            "author": {"login": "loopx-agent"},
            "headRefOid": ("a" if number in {201, 203} else "b") * 40,
            "changedFiles": files,
            "additions": additions,
            "deletions": 1,
            "files": [{"path": path, "additions": additions, "deletions": 1} for path in paths],
            "reviews_complete": True,
            "reviews": [],
        }

    fixture_prs = [
        fixture(201, 2, 30, ["apps/workbench/packages/web/src/Fast.tsx"]),
        fixture(202, 11, 120, ["docs/guide.md"]),
        fixture(203, 3, 90, ["loopx/control_plane/quota/queue.ts"]),
    ]

    def build(*, enabled: bool) -> dict[str, object]:
        return build_pr_review_packet(
            pull_requests=fixture_prs,
            repository="loopx-project/loopx",
            limit=10,
            source="fixture",
            reviewer_login="loopx-agent",
            wait_for_ci=False,
            anti_entropy_review=enabled,
        )

    baseline = build(enabled=False)
    assert "anti_entropy_review" not in baseline["request"]
    baseline_by_num = {row["number"]: row for row in baseline["pull_requests"]}
    for number in (201, 202, 203):
        item = baseline_by_num[number]
        assert "anti_entropy_review_checklist" not in item["risk_lane"]
        assert not any(
            note.startswith("[Slow-Lane Anti-Entropy") for note in item["risk_notes"]
        )

    opted_in = build(enabled=True)
    assert opted_in["request"]["anti_entropy_review"] is True
    opted_by_num = {row["number"]: row for row in opted_in["pull_requests"]}
    fast_item = opted_by_num[201]
    assert fast_item["risk_lane"]["risk_lane"] == "fast_lane"
    assert "anti_entropy_review_checklist" not in fast_item["risk_lane"]
    assert fast_item["risk_notes"] == baseline_by_num[201]["risk_notes"]
    assert not any(
        note.startswith("[Slow-Lane Anti-Entropy") for note in fast_item["risk_notes"]
    )
    assert fast_item["risk_lane"] == baseline_by_num[201]["risk_lane"]

    slow_item = opted_by_num[202]
    assert slow_item["risk_lane"]["risk_lane"] == "slow_lane"
    checklist_ids = [
        row["id"] for row in slow_item["risk_lane"]["anti_entropy_review_checklist"]
    ]
    assert checklist_ids == [
        "cross_stack_duplicate_implementation",
        "single_authority_source",
        "delete_first",
        "temporary_directory_ttl",
    ]
    anti_entropy_header = [
        note for note in slow_item["risk_notes"]
        if note.startswith("[Slow-Lane Anti-Entropy Review]")
    ]
    assert len(anti_entropy_header) == 1
    assert "Anti-Entropy Verification section" in anti_entropy_header[0]
    assert "existing repository owners outside the diff" in anti_entropy_header[0]
    anti_entropy_notes = [
        note for note in slow_item["risk_notes"]
        if note.startswith("[Slow-Lane Anti-Entropy:")
    ]
    assert len(anti_entropy_notes) == 4
    assert all(
        "PASS" in row["instruction"] or "FINDING" in row["instruction"]
        for row in slow_item["risk_lane"]["anti_entropy_review_checklist"]
    )
    for item_id, note in zip(checklist_ids, anti_entropy_notes, strict=True):
        assert f"[Slow-Lane Anti-Entropy:{item_id}]" in note
    assert slow_item["risk_notes"][: len(baseline_by_num[202]["risk_notes"])] == (
        baseline_by_num[202]["risk_notes"]
    )

    redline_item = opted_by_num[203]
    assert redline_item["risk_lane"]["risk_lane"] == "slow_lane"
    assert len(redline_item["risk_lane"]["anti_entropy_review_checklist"]) == 4


def test_pr_review_cli_anti_entropy_review_flag_is_opt_in(capsys) -> None:
    fixture = (
        Path(__file__).resolve().parents[2]
        / "examples/fixtures/pr-review.public.json"
    )
    base_args = ["--format", "json", "pr-review", "--fixture", str(fixture)]
    assert cli_main(base_args) == 0
    baseline = json.loads(capsys.readouterr().out)
    assert "anti_entropy_review" not in baseline["request"]
    baseline_by_num = {row["number"]: row for row in baseline["pull_requests"]}
    assert baseline_by_num[771]["risk_lane"]["risk_lane"] == "slow_lane"
    assert baseline_by_num[773]["risk_lane"]["risk_lane"] == "fast_lane"
    for row in baseline_by_num.values():
        assert "anti_entropy_review_checklist" not in row["risk_lane"]
        assert not any(
            note.startswith("[Slow-Lane Anti-Entropy:") for note in row["risk_notes"]
        )

    assert cli_main([*base_args, "--anti-entropy-review"]) == 0
    opted_in = json.loads(capsys.readouterr().out)
    assert opted_in["request"]["anti_entropy_review"] is True
    opted_by_num = {row["number"]: row for row in opted_in["pull_requests"]}
    slow_item = opted_by_num[771]
    assert len(slow_item["risk_lane"]["anti_entropy_review_checklist"]) == 4
    assert sum(
        1 for note in slow_item["risk_notes"]
        if note.startswith("[Slow-Lane Anti-Entropy:")
    ) == 4
    fast_item = opted_by_num[773]
    assert "anti_entropy_review_checklist" not in fast_item["risk_lane"]
    assert fast_item["risk_lane"] == baseline_by_num[773]["risk_lane"]
    assert fast_item["risk_notes"] == baseline_by_num[773]["risk_notes"]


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
    assert "anti_entropy_review_checklist" not in by_num[11598]["risk_lane"]
    assert not any("[Slow-Lane Anti-Entropy:" in note for note in by_num[11598]["risk_notes"])
    assert by_num[11602]["risk_lane"]["architecture_bloat"] is True
    assert "anti_entropy_review_checklist" not in by_num[11602]["risk_lane"]

    opt_in_packet = build_pr_review_packet(
        pull_requests=prs,
        repository="loopx-project/loopx",
        limit=10,
        source="fixture",
        reviewer_login="loopx-agent",
        wait_for_ci=False,
        anti_entropy_review=True,
    )
    opt_in_by_num = {row["number"]: row for row in opt_in_packet["pull_requests"]}
    assert len(opt_in_by_num[11598]["risk_lane"]["anti_entropy_review_checklist"]) == 4
    assert sum(
        1 for note in opt_in_by_num[11598]["risk_notes"]
        if note.startswith("[Slow-Lane Anti-Entropy:")
    ) == 4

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
