"""Unit tests for CapabilityHookRequestScope fast JSON cloning and isolation."""
from __future__ import annotations

from pathlib import Path

from loopx.control_plane.hook_runtime.request_scope import CapabilityHookRequestScope


def test_request_scope_fast_json_clone_preserves_isolation_custom_objects_and_cycles(
    tmp_path: Path,
) -> None:
    reg_path = tmp_path / "registry.json"
    reg_path.write_text("{}", encoding="utf-8")

    custom_tag: dict[str, object] = {"nested": [1, 2], "path": tmp_path / "a"}
    cyclic_meta: dict[str, object] = {"label": "loop"}
    cyclic_meta["self"] = cyclic_meta

    calls = 0

    def _loader(_path: Path) -> dict[str, object]:
        nonlocal calls
        calls += 1
        return {
            "goals": [
                {
                    "id": "g-1",
                    "tags": ["a", "b"],
                    "nested": {"count": 1, "custom": custom_tag},
                }
            ]
        }

    scope = CapabilityHookRequestScope()
    first = scope.load_registry(reg_path, loader=_loader)
    assert calls == 1
    first_goals = first["goals"]
    assert isinstance(first_goals, list) and isinstance(first_goals[0], dict)
    first_tags = first_goals[0]["tags"]
    first_nested = first_goals[0]["nested"]
    assert isinstance(first_tags, list) and isinstance(first_nested, dict)
    first_tags.append("mutated-first")
    first_nested["count"] = 999

    second = scope.load_registry(reg_path, loader=_loader)
    assert calls == 1
    second_goals = second["goals"]
    assert isinstance(second_goals, list) and isinstance(second_goals[0], dict)
    second_tags = second_goals[0]["tags"]
    second_nested = second_goals[0]["nested"]
    assert isinstance(second_tags, list) and isinstance(second_nested, dict)
    assert second_tags == ["a", "b"]
    assert second_nested["count"] == 1
    second_custom = second_nested["custom"]
    assert isinstance(second_custom, dict) and second_custom["path"] == tmp_path / "a"
    second_tags.append("mutated-second")

    goal_a = scope.load_goal(reg_path, "g-1", loader=_loader)
    assert goal_a is not None
    goal_a_tags = goal_a["tags"]
    assert isinstance(goal_a_tags, list) and goal_a_tags == ["a", "b"]
    goal_a_tags.append("mutated-goal")

    goal_b = scope.load_goal(reg_path, "g-1", loader=_loader)
    assert goal_b is not None
    assert goal_b["tags"] == ["a", "b"]

    # Cyclic structures fall back cleanly to copy.deepcopy without crashing.
    cyclic_path = tmp_path / "cyclic.json"
    cyclic_path.write_text("{}", encoding="utf-8")
    cyclic_scope = CapabilityHookRequestScope()
    out_first = cyclic_scope.load_registry(
        cyclic_path,
        loader=lambda _p: {"goals": [{"id": "g-cyc", "meta": cyclic_meta}]},
    )
    out_second = cyclic_scope.load_registry(
        cyclic_path,
        loader=lambda _p: {"goals": []},
    )
    assert isinstance(out_first["goals"], list) and isinstance(out_second["goals"], list)
    second_goal = out_second["goals"][0]
    assert isinstance(second_goal, dict)
    meta_copy = second_goal["meta"]
    assert isinstance(meta_copy, dict)
    assert meta_copy["label"] == "loop"
    assert meta_copy["self"] is meta_copy
    assert meta_copy is not cyclic_meta
