from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]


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


def test_importing_turn_action_selection_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx.cli_commands.turn_action_selection import AgentChoice, NativeTaskSelector

selector = NativeTaskSelector(observe=lambda *_args: "ok")
choice = AgentChoice(start_id="s1")
forbidden = [
    "loopx.cli_commands.turn_decision",
    "loopx.cli_commands.turn_cadence",
    "loopx.control_plane.turn_driver.codex_cli",
    "loopx.control_plane.turn_driver.lane_fence",
    "loopx.control_plane.goals.first_party_host_admission",
    "loopx.control_plane.quota.effective_action",
    "loopx.control_plane.work_items.action_selection_contract",
    "loopx.command_invocation",
    "loopx.turn_identity",
    "loopx.history",
]
print(json.dumps({
    "allows": selector.allows({"selected_todo": {"todo_id": "t1"}}),
    "start_id": choice.start_id,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["allows"] is True
    assert result["start_id"] == "s1"
    assert result["loaded_forbidden"] == []


def test_turn_action_selection_lazy_reexport_and_unknown_attr() -> None:
    from loopx.cli_commands import turn_action_selection, turn_decision

    assert turn_action_selection.TurnChoiceRequired is turn_decision.TurnChoiceRequired
    try:
        getattr(turn_action_selection, "__nonexistent_lazy_selection_symbol__")
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown attribute must raise AttributeError")
