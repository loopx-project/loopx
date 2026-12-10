"""End-to-end tests for multi-repo Steward signal_scope.repositories collection and hashing."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_monitor_scope import (
    read_steward_monitor_scope,
    write_steward_monitor_scope,
)
from loopx.capabilities.native_chat.steward_monitor_signals import (
    _read_repository_snapshot,
    collect_signal_monitor,
)
from loopx.capabilities.native_chat.steward_monitor_turns import steward_monitor_snapshot_path
from loopx.control_plane.effect_runtime import effect_runtime_result


def _approved_pr(number: int, head: str) -> dict[str, object]:
    return {
        "number": number,
        "title": f"PR #{number}",
        "headRefOid": head,
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "author": {"login": "loopx-agent"},
        "review_summary": {
            "effective_verdict": "APPROVE",
            "has_review_conflict": False,
            "exact_head_reviews": [
                {
                    "id": f"rev-{number}-{head}",
                    "state": "COMMENTED",
                    "verdict": "APPROVE",
                    "valid_verdict_review": True,
                    "reviewer_declaration": "model_agent · gpt-6.2-sol · OpenAI",
                    "author_login": "loopx-agent",
                    "author_is_pr_author": True,
                }
            ],
        },
    }


def _fake_controller(runtime_root: Path) -> Any:
    bindings = SimpleNamespace(_core=lambda method, payload: effect_runtime_result(method, payload))
    return SimpleNamespace(
        coordination_runtime_root=runtime_root,
        project_contexts=SimpleNamespace(conversation_bindings=bindings),
    )


def test_write_and_read_steward_monitor_scope_persists_sorted_repositories(tmp_path: Path) -> None:
    written = write_steward_monitor_scope(
        tmp_path,
        "steward-goal",
        "steward-gpt-mergeable-pr-monitor",
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "repositories": [
                "example-org/gamma-verify",
                "example-org/alpha-core",
                "example-org/beta-cloud",
                "example-org/alpha-core",
            ],
            "pr_filter": {"exclude_drafts": True, "effective_verdicts": ["APPROVE"]},
        },
    )
    assert written["repositories"] == [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
    ]
    loaded = read_steward_monitor_scope(tmp_path, "steward-goal", "steward-gpt-mergeable-pr-monitor")
    assert loaded == written


def test_collect_signal_monitor_aggregates_three_repos_without_pr_number_collision(tmp_path: Path) -> None:
    goal_id = "steward-goal"
    target_key = "steward-gpt-mergeable-pr-monitor"
    write_steward_monitor_scope(
        tmp_path,
        goal_id,
        target_key,
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "repositories": [
                "example-org/alpha-core",
                "example-org/gamma-verify",
                "example-org/beta-cloud",
            ],
            "pr_filter": {"exclude_drafts": True, "exclude_conflicting": False, "effective_verdicts": ["APPROVE"]},
        },
    )
    controller = _fake_controller(tmp_path)
    actor = {"goal_id": goal_id, "agent_id": "steward"}
    todo = {
        "todo_id": "todo_monitor_1",
        "target_key": target_key,
        "priority": "P0",
        "text": "[P0] multi-repo monitor",
        "task_repository": "git:github.com/example-org/alpha-core",
        "result_hash": None,
    }
    observed_repos: list[str] = []
    repo_items: dict[str, list[dict[str, object]]] = {
        "example-org/alpha-core": [_approved_pr(2, "pub-head-1")],
        "example-org/gamma-verify": [_approved_pr(2, "vt-head-1")],
        "example-org/beta-cloud": [_approved_pr(5, "cloud-head-1")],
    }

    def fake_observe(repo_slug: str, **_kwargs: object) -> dict[str, object]:
        observed_repos.append(repo_slug)
        return {"status": "ok", "truncated": False, "items": list(repo_items[repo_slug])}

    obs1, follow1 = collect_signal_monitor(
        controller,
        actor=actor,
        context={},
        todo=todo,
        session_scope_for_actor=lambda _a: [],
        read_todos=lambda _a: [],
        observe_github_prs=fake_observe,
    )
    assert observed_repos == [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
    ]
    assert obs1["material_change"] is True
    assert follow1  # follow-up emitted on material change
    assert obs1["approval_source_buckets"] == {
        "declared_gpt_openai": [
            "example-org/alpha-core#2",
            "example-org/beta-cloud#5",
            "example-org/gamma-verify#2",
        ]
    }

    persisted = json.loads(steward_monitor_snapshot_path(tmp_path, goal_id, "todo_monitor_1").read_text(encoding="utf-8"))
    assert persisted["repository_snapshot"]["repositories"] == [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
    ]
    assert [(i["repository"], i["number"]) for i in persisted["repository_snapshot"]["items"]] == [
        ("example-org/alpha-core", 2),
        ("example-org/beta-cloud", 5),
        ("example-org/gamma-verify", 2),
    ]

    # Unchanged second tick must be silent.
    todo_second = {**todo, "result_hash": obs1["result_hash"]}
    obs2, follow2 = collect_signal_monitor(
        controller,
        actor=actor,
        context={},
        todo=todo_second,
        session_scope_for_actor=lambda _a: [],
        read_todos=lambda _a: [],
        observe_github_prs=fake_observe,
    )
    assert obs2["material_change"] is False
    assert obs2["result_hash"] == obs1["result_hash"]
    assert follow2 == []

    # Secondary-repo-only change in example-org/beta-cloud triggers material_change=True.
    repo_items["example-org/beta-cloud"] = [_approved_pr(5, "cloud-head-2")]
    obs3, follow3 = collect_signal_monitor(
        controller,
        actor=actor,
        context={},
        todo=todo_second,
        session_scope_for_actor=lambda _a: [],
        read_todos=lambda _a: [],
        observe_github_prs=fake_observe,
    )
    assert obs3["material_change"] is True
    assert obs3["result_hash"] != obs1["result_hash"]
    assert follow3


def test_collect_signal_monitor_fails_closed_if_any_private_repo_unavailable(tmp_path: Path) -> None:
    goal_id = "steward-goal"
    target_key = "steward-gpt-mergeable-pr-monitor"
    write_steward_monitor_scope(
        tmp_path,
        goal_id,
        target_key,
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "repositories": ["example-org/alpha-core", "example-org/gamma-verify"],
            "pr_filter": {"exclude_drafts": True, "effective_verdicts": ["APPROVE"]},
        },
    )
    controller = _fake_controller(tmp_path)
    todo = {
        "todo_id": "todo_monitor_fail",
        "target_key": target_key,
        "priority": "P0",
        "text": "[P0] multi-repo fail closed",
        "task_repository": "git:github.com/example-org/alpha-core",
        "result_hash": "sha256:existing",
    }

    def partial_unavailable(repo_slug: str, **_kwargs: object) -> dict[str, object]:
        if repo_slug == "example-org/gamma-verify":
            return {"status": "unavailable", "truncated": False, "items": []}
        return {"status": "ok", "truncated": False, "items": [_approved_pr(2, "pub-1")]}

    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        collect_signal_monitor(
            controller,
            actor={"goal_id": goal_id, "agent_id": "steward"},
            context={},
            todo=todo,
            session_scope_for_actor=lambda _a: [],
            read_todos=lambda _a: [],
            observe_github_prs=partial_unavailable,
        )


def test_read_repository_snapshot_falls_back_to_single_task_repository_when_unconfigured() -> None:
    calls: list[tuple[str, bool]] = []

    def fake_observe(repo_slug: str, *, backfill_comments: bool = False) -> dict[str, object]:
        calls.append((repo_slug, backfill_comments))
        return {"status": "ok", "truncated": False, "items": [{"number": 42}]}

    snap = _read_repository_snapshot(
        {"task_repository": "git:github.com/example-org/alpha-core"},
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "pr_filter": {"min_stalled_hours": 24},
        },
        fake_observe,
    )
    assert calls == [("example-org/alpha-core", True)]
    assert snap == {"status": "ok", "truncated": False, "items": [{"number": 42}]}


def test_collect_signal_monitor_enforces_gpt_openai_approver_declarations_across_repos(tmp_path: Path) -> None:
    goal_id = "steward-goal"
    target_key = "steward-gpt-mergeable-pr-monitor"
    written = write_steward_monitor_scope(
        tmp_path,
        goal_id,
        target_key,
        {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False,
            "include_inbox": False,
            "repositories": [
                "example-org/alpha-core",
                "example-org/beta-cloud",
                "example-org/gamma-verify",
            ],
            "pr_filter": {
                "exclude_drafts": True,
                "exclude_conflicting": False,
                "effective_verdicts": ["APPROVE"],
                "required_approver_declarations": ["gpt", "openai"],
            },
        },
    )
    assert written["pr_filter"] == {
        "exclude_drafts": True,
        "exclude_conflicting": False,
        "effective_verdicts": ["APPROVE"],
        "required_approver_declarations": ["gpt", "openai"],
    }
    controller = _fake_controller(tmp_path)
    actor = {"goal_id": goal_id, "agent_id": "steward"}
    todo = {
        "todo_id": "todo_monitor_gpt_only",
        "target_key": target_key,
        "priority": "P0",
        "text": "[P0] multi-repo gpt-only monitor",
        "task_repository": "git:github.com/example-org/alpha-core",
        "result_hash": None,
    }

    gemini_formal = {
        "number": 11,
        "title": "PR #11 gemini formal",
        "headRefOid": "gem-11-a",
        "isDraft": False,
        "mergeable": "MERGEABLE",
        "author": {"login": "contributor-a"},
        "review_summary": {
            "effective_verdict": "APPROVE",
            "has_review_conflict": False,
            "exact_head_reviews": [
                {
                    "id": "rev-11",
                    "state": "APPROVED",
                    "verdict": "APPROVE",
                    "valid_verdict_review": True,
                    "reviewer_declaration": "model_agent · gemini-4-pro · Antigravity",
                    "author_login": "reviewer-gem",
                    "author_is_pr_author": False,
                    "author_association": "COLLABORATOR",
                }
            ],
        },
    }
    legacy_undeclared = {
        **_approved_pr(12, "leg-12-a"),
        "review_summary": {
            "effective_verdict": "APPROVE",
            "has_review_conflict": False,
            "exact_head_reviews": [
                {
                    "id": "rev-12",
                    "state": "COMMENTED",
                    "verdict": "APPROVE",
                    "valid_verdict_review": True,
                    "reviewer_declaration": "",
                    "author_login": "loopx-agent",
                    "author_is_pr_author": True,
                }
            ],
        },
    }

    repo_items: dict[str, list[dict[str, object]]] = {
        "example-org/alpha-core": [_approved_pr(2, "pub-gpt-1"), legacy_undeclared],
        "example-org/gamma-verify": [_approved_pr(3, "vt-gpt-1"), gemini_formal],
        "example-org/beta-cloud": [],
    }

    def fake_observe(repo_slug: str, **_kwargs: object) -> dict[str, object]:
        return {"status": "ok", "truncated": False, "items": list(repo_items[repo_slug])}

    obs1, follow1 = collect_signal_monitor(
        controller,
        actor=actor,
        context={},
        todo=todo,
        session_scope_for_actor=lambda _a: [],
        read_todos=lambda _a: [],
        observe_github_prs=fake_observe,
    )
    assert obs1["material_change"] is True
    assert follow1
    persisted = json.loads(
        steward_monitor_snapshot_path(tmp_path, goal_id, "todo_monitor_gpt_only").read_text(encoding="utf-8")
    )
    assert [(i["repository"], i["number"]) for i in persisted["repository_snapshot"]["items"]] == [
        ("example-org/alpha-core", 2),
        ("example-org/gamma-verify", 3),
    ]

    # Updating only Gemini-only and legacy-undeclared PRs must NOT trigger material_change.
    repo_items["example-org/alpha-core"] = [
        _approved_pr(2, "pub-gpt-1"),
        {**legacy_undeclared, "headRefOid": "leg-12-b"},
    ]
    repo_items["example-org/gamma-verify"] = [
        _approved_pr(3, "vt-gpt-1"),
        {**gemini_formal, "headRefOid": "gem-11-b"},
    ]
    obs2, follow2 = collect_signal_monitor(
        controller,
        actor=actor,
        context={},
        todo={**todo, "result_hash": obs1["result_hash"]},
        session_scope_for_actor=lambda _a: [],
        read_todos=lambda _a: [],
        observe_github_prs=fake_observe,
    )
    assert obs2["material_change"] is False
    assert obs2["result_hash"] == obs1["result_hash"]
    assert follow2 == []
