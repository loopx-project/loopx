from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.control_plane.todos.provider_create",
        [
            "loopx.agent_registry",
            "loopx.control_plane.coordination.authority_source_capture",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.todos.provider_projection",
        ],
        "create_canonical_todo_if_promoted",
    ),
    (
        "loopx.control_plane.todos.provider_projection",
        [
            "loopx.file_lock",
            "loopx.history",
            "loopx.control_plane.goals.state_resolution",
            "loopx.control_plane.coordination.local_authority",
            "loopx.control_plane.effect_runtime",
        ],
        "project_current_canonical_todos",
    ),
    (
        "loopx.control_plane.goals.checkpoint_context_io",
        [
            "loopx.file_lock",
            "loopx.history",
            "loopx.paths",
            "loopx.registry",
            "loopx.runtime",
            "loopx.control_plane.effect_runtime",
            "loopx.control_plane.quota.settlement",
        ],
        "read_checkpoint_context",
    ),
]


def test_todos_and_checkpoint_io_modules_defer_heavy_imports() -> None:
    for module_name, forbidden, fn_name in CASES:
        probe = f"""
import importlib, json, sys
mod = importlib.import_module({module_name!r})
print(json.dumps({{
    "callable": callable(getattr(mod, {fn_name!r})),
    "leaked": [item for item in {forbidden!r} if item in sys.modules],
    "loopx_mods": len([item for item in sys.modules if item.startswith("loopx.")]),
}}))
"""
        proc = subprocess.run(
            [sys.executable, "-c", probe],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        assert data["callable"] is True
        assert data["leaked"] == [], f"{module_name} eagerly loaded {data['leaked']}"
        assert data["loopx_mods"] <= 15, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_todos_and_checkpoint_io_lazy_getattr_and_monkeypatch(monkeypatch) -> None:
    from loopx.control_plane.goals import checkpoint_context_io
    from loopx.control_plane.todos import provider_create, provider_projection

    assert callable(provider_create.effect_runtime_result)
    assert callable(provider_projection.load_registry)
    assert callable(checkpoint_context_io.effect_runtime_result)

    sentinel = object()
    monkeypatch.setattr(provider_create, "effect_runtime_result", sentinel)
    assert provider_create._resolve("effect_runtime_result") is sentinel


def test_checkpoint_local_source_facts_selects_newer_mixed_utc_offset_vision(tmp_path: Path) -> None:
    from loopx.control_plane.goals.checkpoint_context_io import _local_source_facts
    from loopx.control_plane.goals.vision_checkpoint import vision_writeback_history
    from loopx.control_plane.quota.settlement import SettlementIdentity

    goal_id = "mixed-offset-goal"
    agent_id = "agent-a"
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_file.write_text("---\nstatus: active\n---\n\n## Progress\n- baseline\n", encoding="utf-8")
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    older = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "generated_at": "2026-12-20T08:00:00+08:00",  # 00:00Z (lexically larger string, chronologically older)
        "classification": "validated_progress",
        "agent_vision": {
            "schema_version": "goal_vision_replan_contract_v0",
            "goal_id": goal_id,
            "agent_id": agent_id,
            "state": "active",
            "vision_patch": {"vision_summary": "older", "acceptance_summary": "older"},
        },
    }
    newer = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "generated_at": "2026-12-20T01:00:00Z",  # 01:00Z (chronologically newer)
        "classification": "validated_progress",
        "agent_vision": {
            "schema_version": "goal_vision_replan_contract_v0",
            "goal_id": goal_id,
            "agent_id": agent_id,
            "state": "active",
            "vision_patch": {"vision_summary": "newer", "acceptance_summary": "newer"},
        },
    }
    (runs_dir / "index.jsonl").write_text(
        json.dumps(older) + "\n" + json.dumps(newer) + "\n",
        encoding="utf-8",
    )
    identity = SettlementIdentity(
        goal_id=goal_id,
        agent_id=agent_id,
        todo_id="todo_111111111111111111111111",
        turn_instance_id="turn-mixed-offset",
    )
    facts = _local_source_facts(
        root=tmp_path / "runtime",
        registry_path=tmp_path / "registry.json",
        state_file=state_file,
        identity=identity,
        goal_ref=None,
    )
    _, refresh_baseline = vision_writeback_history(
        [older, newer], goal_id=goal_id, agent_id=agent_id, goal_ref=None,
    )
    assert refresh_baseline is not None
    assert facts["agent_vision"] == refresh_baseline
    assert facts["agent_vision"]["vision_patch"]["vision_summary"] == "newer"
