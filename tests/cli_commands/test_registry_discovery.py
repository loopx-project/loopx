"""Real CLI discovery selects after full inspection without hiding diagnostics."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.registry import inspect_registry


@pytest.fixture
def registry_path(tmp_path: Path) -> Path:
    goals = []
    for index in range(31):
        repo = tmp_path / f"project-{index:02d}"
        repo.mkdir()
        (repo / "STATE.md").write_text("# Synthetic Goal\n", encoding="utf-8")
        goals.append(
            {
                "id": f"{'target' if index in (3, 17, 28) else 'other'}-{index:02d}",
                "repo": str(repo),
                "state_file": "STATE.md",
                "domain": "software",
                "status": "active",
                "adapter": {"kind": "read_only_project_map_v0"},
            }
        )
    path = tmp_path / "registry.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": goals,
                "common_runtime_root": str(tmp_path / "runtime"),
            }
        ),
        encoding="utf-8",
    )
    return path


def read_registry(path, *arguments, markdown=False):
    before = {p: p.read_bytes() for p in path.parent.rglob("*") if p.is_file()}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(path),
            "--format",
            "markdown" if markdown else "json",
            "registry",
            *arguments,
        ],
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    assert {p: p.read_bytes() for p in path.parent.rglob("*") if p.is_file()} == before
    return result, result.stdout if markdown else json.loads(result.stdout)


def test_registry_projects_activation_separately_from_registration(registry_path):
    registry = json.loads(registry_path.read_text())
    goal = registry["goals"][0]
    goal["activation"] = {"state": "stopped", "reason": "private stop reason"}
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    result, payload = read_registry(registry_path)
    assert result.returncode == 0
    stopped, active = payload["goals"][:2]
    assert stopped["status"] == active["status"] == "active"
    assert stopped["activation_state"] == "stopped"
    assert active["activation_state"] == "active"
    assert "private stop reason" not in result.stdout

    goal["activation"]["state"] = "invalid"
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    result, payload = read_registry(registry_path)
    assert result.returncode == 1
    assert payload["goals"][0]["activation_state"] is None
    assert payload["goals"][1]["activation_state"] == "active"
    (problem,) = payload["problem_diagnostics"]
    assert problem["scope"] == "goal" and problem["goal_id"] == goal["id"]


def test_query_filters_before_paging_and_defaults_remain_complete(registry_path):
    result, full = read_registry(registry_path)
    assert result.returncode == 0, result.stderr
    assert full == inspect_registry(registry_path)
    assert len(full["goals"]) == 31 and "selection" not in full
    result, first = read_registry(registry_path, "--query", "TARGET", "--limit", "2")
    assert result.returncode == 0
    assert [g["id"] for g in first["goals"]] == ["target-03", "target-17"]
    assert first["goal_count"] == 31
    assert first["selection"] == {
        "goal_id": None,
        "query": "TARGET",
        "offset": 0,
        "limit": 2,
        "matched_goal_count": 3,
        "returned_goal_count": 2,
        "next_offset": 2,
    }
    _, second = read_registry(
        registry_path, "--query", "TARGET", "--limit", "2", "--offset", "2"
    )
    assert [g["id"] for g in second["goals"]] == ["target-28"]
    assert second["selection"]["next_offset"] is None
    _, beyond = read_registry(registry_path, "--query", "TARGET", "--offset", "50")
    assert beyond["goals"] == [] and beyond["selection"]["matched_goal_count"] == 3


def test_exact_goal_and_query_compose_without_prefix_match(registry_path):
    _, payload = read_registry(
        registry_path, "--goal-id", "target-17", "--query", "PROJECT-17"
    )
    assert [g["id"] for g in payload["goals"]] == ["target-17"]
    _, empty = read_registry(
        registry_path, "--goal-id", "target-17", "--query", "project-03"
    )
    assert empty["ok"] and empty["goals"] == []
    result, missing = read_registry(registry_path, "--goal-id", "target-1")
    assert result.returncode == 1 and missing["ok"] is False


def test_selection_keeps_unrelated_registry_problems_visible(registry_path):
    raw = json.loads(registry_path.read_text())
    raw["goals"][0].pop("state_file")
    registry_path.write_text(json.dumps(raw))
    _, full = read_registry(registry_path)
    result, selected = read_registry(registry_path, "--goal-id", "target-17")
    assert result.returncode == 1 and selected["ok"] is False
    assert [g["id"] for g in selected["goals"]] == ["target-17"]
    for field in ("problems", "problem_diagnostics", "status_counts", "goal_count"):
        assert selected[field] == full[field]
    result, markdown = read_registry(
        registry_path, "--goal-id", "target-17", markdown=True
    )
    assert result.returncode == 1
    assert "entire registry" in markdown and "missing state_file" in markdown


@pytest.mark.parametrize(
    "arguments",
    [
        ["--query", "  "],
        ["--goal-id", ""],
        ["--limit", "0"],
        ["--limit", "-1"],
        ["--offset", "-1"],
    ],
)
def test_invalid_selection_reports_failure(registry_path, arguments):
    result, payload = read_registry(registry_path, *arguments)
    assert result.returncode == 1 and payload["ok"] is False and payload["error"]


def test_unicode_and_literal_search_and_default_page_size(registry_path):
    raw = json.loads(registry_path.read_text())
    raw["goals"][17]["domain"] = "研究[候选]"
    registry_path.write_text(json.dumps(raw, ensure_ascii=False))
    _, payload = read_registry(registry_path, "--query", "研究[")
    assert [g["id"] for g in payload["goals"]] == ["target-17"]
    _, normalized = read_registry(registry_path, "--query", "ＴＡＲＧＥＴ")
    assert normalized["selection"]["matched_goal_count"] == 3
    _, default_page = read_registry(registry_path, "--offset", "0")
    assert len(default_page["goals"]) == 20
    assert default_page["selection"]["next_offset"] == 20


def test_unavailable_registry_keeps_original_error(tmp_path):
    result, payload = read_registry(tmp_path / "absent.json", "--query", "target")
    assert result.returncode == 1 and payload["error"] == "registry file does not exist"
    assert "selection" not in payload


def test_unknown_goal_keeps_global_diagnostics_in_both_formats(registry_path):
    raw = json.loads(registry_path.read_text())
    raw["goals"][0].pop("state_file")
    registry_path.write_text(json.dumps(raw))
    _, full = read_registry(registry_path)
    result, selected = read_registry(registry_path, "--goal-id", "unknown-goal")
    assert result.returncode == 1 and selected["ok"] is False
    assert selected["error"] == "Goal is not present in this registry: unknown-goal"
    assert selected["goals"] == []
    for field in ("problems", "problem_diagnostics", "status_counts", "goal_count"):
        assert selected[field] == full[field]
    result, markdown = read_registry(
        registry_path, "--goal-id", "unknown-goal", markdown=True
    )
    assert result.returncode == 1
    assert selected["error"] in markdown
    assert "- goals: `31`" in markdown
    assert "missing state_file" in markdown


def test_unreadable_registry_selection_keeps_short_original_error(tmp_path):
    path = tmp_path / "registry.json"
    _, original = read_registry(path)
    result, selected = read_registry(path, "--goal-id", "unknown-goal")
    assert result.returncode == 1 and selected == original
    result, markdown = read_registry(path, "--goal-id", "unknown-goal", markdown=True)
    assert result.returncode == 1
    assert original["error"] in markdown
    assert "Goal is not present" not in markdown
    assert "- goals:" not in markdown and "## Problems" not in markdown


def test_global_registry_selection_does_not_follow_source_and_keeps_duplicate_diagnostics(
    registry_path,
):
    raw = json.loads(registry_path.read_text())
    raw["registry_role"] = "global-local"
    source = registry_path.parent / "source.json"
    source.write_text("not a registry")
    raw["goals"][17]["source_registry"] = str(source)
    raw["goals"].append(dict(raw["goals"][17]))
    registry_path.write_text(json.dumps(raw))
    _, full = read_registry(registry_path)
    result, selected = read_registry(
        registry_path, "--goal-id", "target-17", "--limit", "1"
    )
    assert result.returncode == 1
    assert selected["problems"] == full["problems"]
    assert selected["selection"]["matched_goal_count"] == 2
    assert selected["selection"]["next_offset"] == 1
    assert len(selected["goals"]) == 1
    assert selected["goal_count"] == 32


def _run_agent_command(
    path: Path, runtime_root: Path, *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            *arguments,
        ],
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )


@pytest.mark.parametrize(
    "content",
    ["[]", '"registry"', "{not json", '{"goals": {"g": {}}}', '{"goals": {}}', '{"goals": null}'],
)
def test_undecodable_registry_is_reported_without_a_traceback(tmp_path, content):
    path = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    path.write_text(content, encoding="utf-8")
    result, payload = read_registry(path)
    assert result.returncode == 1 and payload["ok"] is False and payload["error"]
    assert "Traceback" not in result.stderr
    for arguments in (
        ("agent-directory", "--goal-id", "g"),
        ("agent-context", "--goal-id", "g", "--agent-id", "coord", "--phase", "before_plan"),
        ("agent-capabilities", "--goal-id", "g", "--agent-id", "coord"),
    ):
        outcome = _run_agent_command(path, runtime_root, *arguments)
        assert outcome.returncode == 1
        assert outcome.stdout == ""
        assert payload["error"] in outcome.stderr
        assert "Traceback" not in outcome.stderr


def test_malformed_goals_is_distinct_from_empty_registry_across_registry_and_agent_commands(
    tmp_path,
):
    malformed = tmp_path / "malformed-registry.json"
    empty = tmp_path / "empty-registry.json"
    runtime_root = tmp_path / "runtime"
    malformed.write_text('{"goals": {"fixture": {}}}', encoding="utf-8")
    empty.write_text('{"goals": []}', encoding="utf-8")

    malformed_reg, malformed_reg_payload = read_registry(malformed)
    empty_reg, empty_reg_payload = read_registry(empty)
    assert malformed_reg.returncode == 1
    assert malformed_reg_payload["ok"] is False
    assert malformed_reg_payload["error"] == "goals must be a list"
    assert empty_reg.returncode == 0
    assert empty_reg_payload["ok"] is True
    assert empty_reg_payload["goals"] == []

    malformed_dir = _run_agent_command(malformed, runtime_root, "agent-directory", "--goal-id", "fixture")
    empty_dir = _run_agent_command(empty, runtime_root, "agent-directory", "--goal-id", "fixture")
    assert malformed_dir.returncode == 1
    assert malformed_dir.stdout == ""
    assert malformed_dir.stderr.strip() == "goals must be a list"
    assert "goal_not_registered" not in malformed_dir.stderr
    assert empty_dir.returncode == 1 and empty_dir.stderr == ""
    empty_dir_payload = json.loads(empty_dir.stdout)
    assert empty_dir_payload["ok"] is False
    assert empty_dir_payload["error_code"] == "goal_not_registered"
    assert empty_dir_payload["goal_id"] == "fixture"

    malformed_ctx = _run_agent_command(
        malformed,
        runtime_root,
        "agent-context",
        "--goal-id",
        "fixture",
        "--agent-id",
        "coord",
        "--phase",
        "before_plan",
    )
    empty_ctx = _run_agent_command(
        empty,
        runtime_root,
        "agent-context",
        "--goal-id",
        "fixture",
        "--agent-id",
        "coord",
        "--phase",
        "before_plan",
    )
    assert malformed_ctx.returncode == 1
    assert malformed_ctx.stdout == ""
    assert malformed_ctx.stderr.strip() == "goals must be a list"
    assert "coordinator is not registered" not in malformed_ctx.stderr
    assert empty_ctx.returncode == 1 and empty_ctx.stderr == ""
    empty_ctx_payload = json.loads(empty_ctx.stdout)
    assert empty_ctx_payload == {
        "ok": False,
        "error": "coordinator is not registered for this Goal",
    }

    malformed_cap = _run_agent_command(
        malformed,
        runtime_root,
        "agent-capabilities",
        "--goal-id",
        "fixture",
        "--agent-id",
        "coord",
    )
    empty_cap = _run_agent_command(
        empty,
        runtime_root,
        "agent-capabilities",
        "--goal-id",
        "fixture",
        "--agent-id",
        "coord",
    )
    assert malformed_cap.returncode == 1
    assert malformed_cap.stdout == ""
    assert malformed_cap.stderr.strip() == "goals must be a list"
    assert empty_cap.returncode == 1 and empty_cap.stderr == ""
    empty_cap_payload = json.loads(empty_cap.stdout)
    assert empty_cap_payload["ok"] is False
    assert empty_cap_payload["error"] != "goals must be a list"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_unreadable_registry_is_reported_without_a_traceback(tmp_path):
    path = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    path.write_text('{"goals": []}', encoding="utf-8")
    path.chmod(0o000)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "loopx.entrypoint", "--registry", str(path), "--format", "json", "registry"],
            text=True, capture_output=True, timeout=60, env={**os.environ, "LOOPX_USAGE_PING": "0"},
        )
        directory = _run_agent_command(path, runtime_root, "agent-directory", "--goal-id", "g")
    finally:
        path.chmod(0o600)
    payload = json.loads(result.stdout)
    assert result.returncode == 1 and payload["ok"] is False and payload["error"]
    assert "Traceback" not in result.stderr
    assert directory.returncode == 1
    assert directory.stdout == ""
    assert payload["error"] in directory.stderr
    assert "Traceback" not in directory.stderr
