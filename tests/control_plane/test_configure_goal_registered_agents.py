"""configure-goal never clears a list setting from values that parse to nothing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.configure_goal import configure_goal
from loopx.control_plane.testing.canary_harness import write_fixture_registry


def _registry(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    state = project / "state.md"
    state.write_text("---\nstatus: active\n---\n# Example\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    write_fixture_registry(project=project, runtime_root=tmp_path / "runtime", registry_path=registry,
                           goal_id="selected", domain="engineering", adapter_kind="generic_project_goal_v0",
                           state_file=str(state), registered_agents=["agent-a", "agent-b"])
    return registry


def _roster(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("coordination", {}).get("registered_agents", [])


@pytest.mark.parametrize("values", [[""], [","], [" , "], ["", ","]])
@pytest.mark.parametrize("execute", [False, True])
def test_empty_or_delimiter_only_values_are_rejected(tmp_path: Path, values: list[str], execute: bool) -> None:
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="delimiter-only values"):
        configure_goal(registry_path=registry, goal_id="selected", registered_agents=values, execute=execute)
    assert registry.read_bytes() == before


def test_valid_ids_and_explicit_clear_keep_working(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    configure_goal(registry_path=registry, goal_id="selected", registered_agents=["agent-a,,agent-c"], execute=True)
    assert _roster(registry) == ["agent-a", "agent-c"]
    configure_goal(registry_path=registry, goal_id="selected", clear_registered_agents=True, execute=True)
    assert _roster(registry) == []


def _domains(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("spawn_policy", {}).get("allowed_domains", [])


@pytest.mark.parametrize("values", [[""], [","], [" , "]])
def test_empty_or_delimiter_only_allowed_domains_are_rejected(tmp_path: Path, values: list[str]) -> None:
    registry = _registry(tmp_path)
    configure_goal(registry_path=registry, goal_id="selected", allowed_domains=["docs"], execute=True)
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--allowed-domain contained only empty"):
        configure_goal(registry_path=registry, goal_id="selected", allowed_domains=values, execute=True)
    assert registry.read_bytes() == before and _domains(registry) == ["docs"]
    configure_goal(registry_path=registry, goal_id="selected", clear_allowed_domains=True, execute=True)
    assert _domains(registry) == []


def _write_scope(registry: Path) -> list[str]:
    return json.loads(registry.read_text())["goals"][0].get("coordination", {}).get("write_scope", [])


@pytest.mark.parametrize("values", [[""], [","], [" , "]])
@pytest.mark.parametrize("execute", [False, True])
def test_empty_or_delimiter_only_replacement_write_scopes_are_rejected(tmp_path: Path, values: list[str], execute: bool) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--write-scope contained only empty"):
        configure_goal(
            registry_path=registry, goal_id="selected",
            write_scope=values, replace_write_scope=True, execute=execute,
        )
    assert registry.read_bytes() == before
    assert _write_scope(registry) == ["src/"]


def test_explicit_clear_write_scope_keeps_working(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    configure_goal(registry_path=registry, goal_id="selected", clear_write_scope=True, execute=True)
    assert _write_scope(registry) == []


@pytest.mark.parametrize(
    ("kwarg", "expected_flag", "bad_values", "execute"),
    [
        ("clear_agent_profiles", "--clear-agent-profile", [","], True),
        ("clear_agent_work_modes", "--clear-agent-work-mode", [","], True),
        ("clear_todo_lifecycle_authority", "--clear-todo-lifecycle-authority", [","], True),
        ("clear_agent_profiles", "--clear-agent-profile", [""], True),
        ("clear_agent_profiles", "--clear-agent-profile", [" , "], True),
        ("clear_agent_profiles", "--clear-agent-profile", [","], False),
    ],
)
def test_delimiter_only_clear_agent_lists_are_rejected(
    tmp_path: Path, kwarg: str, expected_flag: str, bad_values: list[str], execute: bool
) -> None:
    registry = _registry(tmp_path)
    before = registry.read_bytes()
    with pytest.raises(
        ValueError, match=f"{expected_flag} contained only empty or delimiter-only values"
    ):
        configure_goal(
            registry_path=registry, goal_id="selected", execute=execute, **{kwarg: bad_values}
        )
    assert registry.read_bytes() == before


@pytest.mark.parametrize(
    ("bad_values", "execute"),
    [
        ([","], True),
        ([""], False),
        ([" , "], True),
    ],
)
def test_delimiter_only_append_write_scope_is_rejected(
    tmp_path: Path, bad_values: list[str], execute: bool
) -> None:
    registry = _registry(tmp_path)
    configure_goal(
        registry_path=registry, goal_id="selected",
        write_scope=["src/"], replace_write_scope=True, execute=True,
    )
    assert _write_scope(registry) == ["src/"]
    before = registry.read_bytes()
    with pytest.raises(ValueError, match="--write-scope contained only empty"):
        configure_goal(
            registry_path=registry, goal_id="selected",
            write_scope=bad_values, replace_write_scope=False, execute=execute,
        )
    assert registry.read_bytes() == before
    assert _write_scope(registry) == ["src/"]
