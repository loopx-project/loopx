"""Interface-budget fixtures must never select an operator's default route."""

from pathlib import Path
import runpy

import pytest

from loopx import paths


def test_budget_smoke_isolates_and_restores_ambient_routes(
    monkeypatch, capsys, tmp_path
):
    smoke = (
        Path(__file__).resolve().parents[2]
        / "examples/control_plane/hot-path-interface-budget-smoke.py"
    )
    current, legacy = tmp_path / "current", tmp_path / "legacy"
    for root in (current, legacy):
        root.mkdir()
        (root / paths.GLOBAL_REGISTRY_FILENAME).write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", current)
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", legacy)
    with pytest.raises(ValueError, match="Both default LoopX registries exist"):
        paths.select_default_runtime_root()

    assert runpy.run_path(str(smoke))["main"]() == 0
    assert "hot-path-interface-budget-smoke ok" in capsys.readouterr().out
    assert paths.DEFAULT_RUNTIME_ROOT == current
    assert paths.LEGACY_RUNTIME_ROOT == legacy
    for root in (current, legacy):
        assert (root / paths.GLOBAL_REGISTRY_FILENAME).read_text(
            encoding="utf-8"
        ) == "{}\n"
    with pytest.raises(ValueError, match="Both default LoopX registries exist"):
        paths.select_default_runtime_root()


def test_reward_memory_goal_policy_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime, reward_memory

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"policy": {}, "binding_agent_id": "antigravity", "binding_revision": 1}

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    policy = reward_memory.reward_memory_goal_policy(
        {"control_plane": {"reward_memory": {"agent_bindings": {}}}},
        agent_id="antigravity",
    )
    assert policy["binding_agent_id"] == "antigravity"
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
