
"""Recover a fixed 1.x receipt through the current public adapter."""

from canonical_authority_fixture import assert_todo_read_unchanged
import json
from pathlib import Path

import pytest

from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime, read_fixture_todos
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.work_items.team_plan_adapter import apply_team_plan, settle_team_plan
from loopx.todos import add_goal_todo, list_goal_todos


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("entrypoint", [apply_team_plan, settle_team_plan], ids=["apply", "settle"])
def test_original_1x_team_receipt_survives_canonical_later_writes(tmp_path, monkeypatch, provider, entrypoint):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    history = json.loads((Path(__file__).parent / "fixtures/team_plan_1x.json").read_text())
    assert history["source_revision"] == "60d833b13c85135587b725013b247e827663ffb9"
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text(history["source"])
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": "goal-a", "repo": str(tmp_path), "state_file": "state.md",
        "coordination": {"registered_agents": ["alpha"], "agent_model": "peer_v1"}}]}))

    def replay(**overrides):
        return entrypoint(registry_path=registry, goal_id="goal-a",
            agent_id=None, proposal=history["plan"], expected_state_fingerprint=history["basis"], **overrides)

    original = state.read_bytes()
    original_registry = registry.read_bytes()
    recovered = replay()
    assert recovered["action"] == "reused"
    assert recovered["created_todo_ids"] == []
    assert recovered["lane_todo_ids"] == history["result"]["lane_todo_ids"]
    assert state.read_bytes() == original
    assert registry.read_bytes() == original_registry
    assert not (runtime / "authority").exists()
    rows = read_fixture_todos(state)
    initialize_canonical_authority(runtime, "goal-a",
        build_todo_runtime_shadow_projection(goal_id="goal-a", todos=rows, handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    original = state.read_bytes()
    assert replay()["action"] == "reused"
    assert state.read_bytes() == original
    add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent", text="Later accepted work", agent_id="alpha")
    before, display = list_goal_todos(registry_path=registry, goal_id="goal-a"), state.read_bytes()
    recovered = replay()
    assert recovered["action"] == "reused"
    assert recovered["lane_todo_ids"] == history["result"]["lane_todo_ids"]
    with pytest.raises(Exception, match="identity mismatch"):
        apply_team_plan(registry_path=registry, goal_id="goal-a", agent_id=None,
            proposal={**history["plan"], "objective": "Changed original intent"},
            expected_state_fingerprint=history["basis"])
    assert_todo_read_unchanged(list_goal_todos(registry_path=registry, goal_id="goal-a"), before)
    assert state.read_bytes() == display


def test_apply_team_plan_shares_single_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.work_items import team_plan_adapter

    history = json.loads((Path(__file__).parent / "fixtures/team_plan_1x.json").read_text())
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text(history["source"])
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": "goal-a", "repo": str(tmp_path), "state_file": "state.md",
        "coordination": {"registered_agents": ["alpha"], "agent_model": "peer_v1"}}]}))

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    orig_effect = team_plan_adapter.effect_runtime_result

    def spy_effect(method: str, params: dict[str, object]) -> dict[str, object]:
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_effect(method, params)

    monkeypatch.setattr(team_plan_adapter, "effect_runtime_result", spy_effect)
    recovered = apply_team_plan(
        registry_path=registry,
        goal_id="goal-a",
        agent_id=None,
        proposal=history["plan"],
        expected_state_fingerprint=history["basis"],
    )
    assert recovered["action"] == "reused"
    assert len(revisions) >= 2
    assert revisions[0] is not None and len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
