"""Public CLI routing explanations need no execution or profile write authority."""
from __future__ import annotations

import json

import pytest

from loopx.cli import main
from loopx.control_plane.testing.canary_harness import write_fixture_registry


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "registry.json"
    write_fixture_registry(
        project=tmp_path, runtime_root=tmp_path / "runtime", registry_path=path,
        goal_id="demo", domain="engineering", adapter_kind="generic_project_goal_v0",
        registered_agents=["author", "peer"],
    )
    data = json.loads(path.read_bytes())
    data["goals"][0]["coordination"]["agent_profiles"] = {"author": {
        "agent_id": "author", "profile_role": "writer", "scope_summary": "draft handbooks",
        "preferred_action_kinds": ["check_*"], "avoid_action_kinds": ["check_release"],
        "default_task_classes": ["continuous_monitor"], "vision_requirement": "required",
    }}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def invoke(path, *args, fmt="json"):
    return main(["--registry", str(path), "--format", fmt, "agent-directory", "--goal-id", "demo", *args])


def test_explain_both_lanes_without_reading_work_or_publishing_a_profile(registry, capsys, monkeypatch):
    from loopx.cli_commands import agent_directory

    monkeypatch.setattr(agent_directory, "collect_status", lambda **_: pytest.fail("unneeded status read"))
    before = registry.read_bytes()
    args = ["--agent-id", "author", "--routing-for", "Build"]
    assert invoke(registry, *args) == 0
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["ok"] and result["action_kind"] == "build" and result["profile_considered"]
    assert result["ranking"] == {
        "advancement_task": {"rank": 1, "matched_field": None, "rank_without_action_preferences": 1},
        "continuous_monitor": {"rank": 0, "matched_field": "default_task_classes", "rank_without_action_preferences": 0},
    }
    assert result["within_claim_bucket_only"] and result["authority"]["writes"] is False
    assert result["authority"]["authenticates_caller"] is False
    assert not {"rows", "next_cli_actions", "lease", "profile"}.intersection(result)
    assert all(item not in raw for item in ("draft handbooks", "writer", "check_*", "check_release"))
    assert invoke(registry, *args, fmt="markdown") == 0
    text = capsys.readouterr().out
    assert "default_task_classes" in text and "handoff inspect" in text and "goal-acceptance" in text
    assert "draft handbooks" not in text
    assert registry.read_bytes() == before


@pytest.mark.parametrize(("agent", "action", "rank", "matched"), [
    ("author", "check_docs", 0, "preferred_action_kinds"),
    ("author", "check_release", 2, "avoid_action_kinds"),
    ("peer", "check_docs", 1, None),
])
def test_preference_is_scoped_and_avoid_wins(registry, capsys, agent, action, rank, matched):
    assert invoke(registry, "--agent-id", agent, "--routing-for", action) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["profile_considered"] is (agent == "author")
    for lane in ("advancement_task", "continuous_monitor"):
        class_rank = 0 if agent == "author" and lane == "continuous_monitor" else 1
        assert result["ranking"][lane] == {
            "rank": rank, "matched_field": matched, "rank_without_action_preferences": class_rank,
        }


@pytest.mark.parametrize("args", [
    ["--routing-for", "test"],
    ["--agent-id", "stranger", "--routing-for", "test"],
    ["--agent-id", "author", "--routing-for", "check_*"],
    ["--agent-id", "author", "--routing-for", "bad value"],
    ["--agent-id", "author", "--routing-for", "test", "--cursor", "peer"],
])
def test_invalid_routing_request_never_falls_back_to_listing_peers(registry, capsys, args):
    before = registry.read_bytes()
    assert invoke(registry, *args) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and "ranking" not in result and "rows" not in result
    assert registry.read_bytes() == before


def test_unusable_advisory_profile_keeps_quota_fallback_and_lone_member_owes_the_work(registry, capsys):
    data = json.loads(registry.read_bytes())
    coordination = data["goals"][0]["coordination"]
    coordination["registered_agents"] = ["author"]
    coordination["agent_profiles"]["author"]["preferred_action_kinds"] = ["invalid pattern"]
    registry.write_text(json.dumps(data), encoding="utf-8")
    assert invoke(registry, "--agent-id", "author", "--routing-for", "check_release") == 0
    result = json.loads(capsys.readouterr().out)
    assert not result["profile_considered"]
    assert result["ranking"]["continuous_monitor"]["rank"] == 1
    assert "Retain the work" in result["guidance"]["transfer"]
    assert "invalid pattern" not in str(result)
