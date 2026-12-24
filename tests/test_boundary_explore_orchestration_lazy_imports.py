from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_boundary_explore_and_orchestration_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import boundary_authority, explore_graph, orchestration

forbidden = [
    "loopx.control_plane.runtime.time",
    "loopx.control_plane.todos.contract",
    "loopx.public_safe_text",
    "loopx.control_plane.effect_runtime",
    "loopx.agent_registry",
]
print(json.dumps({
    "schema": boundary_authority.CHECKPOINTED_BOUNDARY_AUTHORITY_SCHEMA_VERSION,
    "explore_callable": callable(explore_graph.compact_explore_graph_policy),
    "orch_mode": orchestration.DEFAULT_ORCHESTRATION_MODE,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["schema"] == "checkpointed_boundary_authority_v0"
    assert result["explore_callable"] is True
    assert result["orch_mode"] == "default"
    assert result["loaded_forbidden"] == []


def test_boundary_explore_and_orchestration_lazy_wrappers_remain_compatible() -> None:
    from loopx import boundary_authority, orchestration, public_safe_text

    assert boundary_authority.TEXT_OWNER_CATEGORIES == public_safe_text.TEXT_OWNER_CATEGORIES
    assert orchestration.normalize_registered_agents(["peer-a"]) == ["peer-a"]


def test_boundary_authority_honors_explicit_text_owner_categories_binding() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import boundary_authority, public_safe_text

def build(source: str) -> str:
    try:
        entry = boundary_authority.build_checkpointed_boundary_authority_entry(
            write_scopes=["docs"],
            source=source,
            decision="approve",
            recorded_at="2026-12-23T00:00:00Z",
        )
        return f"ok:{entry['source']}"
    except ValueError:
        return "rejected"

default_password = build("password")
default_plain = build("docs release note")

boundary_authority.TEXT_OWNER_CATEGORIES = public_safe_text.ALL_CATEGORIES
tight_password = build("password")
tight_plain = build("docs release note")

del boundary_authority.TEXT_OWNER_CATEGORIES
restored_password = build("password")

print(json.dumps({
    "default_password": default_password,
    "default_plain": default_plain,
    "tight_password": tight_password,
    "tight_plain": tight_plain,
    "restored_password": restored_password,
}))
"""
    )
    assert result == {
        "default_password": "ok:password",
        "default_plain": "ok:docs release note",
        "tight_password": "rejected",
        "tight_plain": "ok:docs release note",
        "restored_password": "ok:password",
    }


def test_explore_graph_supports_patch_object_on_effect_runtime_exports() -> None:
    from unittest import mock

    from loopx import explore_graph

    sentinel = {"evidence_enabled": True, "planning_enabled": False}
    with mock.patch.object(
        explore_graph, "effect_runtime_result", return_value=sentinel
    ) as patched:
        planned = explore_graph.plan_explore_configuration({}, {"enabled": True})
        assert planned == sentinel
        patched.assert_called_once()

    class CustomRejected(RuntimeError):
        pass

    with (
        mock.patch.object(explore_graph, "EffectRuntimeRejected", CustomRejected),
        mock.patch.object(
            explore_graph,
            "effect_runtime_result",
            side_effect=CustomRejected("custom rejection"),
        ),
    ):
        try:
            explore_graph.plan_explore_configuration({}, {"enabled": True})
            raise AssertionError("expected ValueError")
        except ValueError as exc:
            assert "custom rejection" in str(exc)
