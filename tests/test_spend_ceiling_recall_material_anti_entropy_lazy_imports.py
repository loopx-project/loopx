from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]


def _probe_import(statement: str, forbidden: list[str]) -> list[str]:
    code = (
        "import json, sys\n"
        f"{statement}\n"
        f"forbidden = {forbidden!r}\n"
        "loaded = [name for name in forbidden if name in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_spend_ceiling_and_turn_inspection_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.history",
        "loopx.registry",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.quota.usage_summary",
        "loopx.control_plane.quota.usage_collector",
        "loopx.control_plane.runtime.runtime_projection_route",
        "loopx.cli_commands.turn_rendering",
    ]
    loaded = _probe_import(
        "import argparse\n"
        "from loopx.cli_commands.spend_ceiling import register_spend_ceiling_command\n"
        "import loopx.cli_commands.turn_inspection\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "register_spend_ceiling_command(sub, lambda p: p.add_argument('--format', default='text'))",
        forbidden,
    )
    assert loaded == []


def test_anti_entropy_recall_and_material_lifecycle_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.history",
        "loopx.materials",
        "loopx.capabilities.anti_entropy.oracles",
        "loopx.capabilities.anti_entropy.js_reference",
        "loopx.capabilities.agent_turn_recall.core",
        "loopx.capabilities.agent_turn_recall.runtime",
        "loopx.capabilities.reward_memory.experiment",
        "loopx.capabilities.material_lifecycle.ranking",
        "loopx.capabilities.material_lifecycle.architecture",
        "loopx.capabilities.material_lifecycle.project_skill",
    ]
    loaded = _probe_import(
        "import argparse\n"
        "from loopx.cli_commands.anti_entropy import register_anti_entropy_commands\n"
        "from loopx.capabilities.agent_turn_recall.cli import register_agent_turn_recall_commands\n"
        "from loopx.capabilities.material_lifecycle.cli import register_material_lifecycle_commands\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "add_fmt = lambda p: p.add_argument('--format', default='text')\n"
        "register_anti_entropy_commands(sub, add_fmt)\n"
        "register_agent_turn_recall_commands(sub, add_fmt)\n"
        "register_material_lifecycle_commands(sub, add_fmt)",
        forbidden,
    )
    assert loaded == []


def test_lazy_exports_preserve_monkeypatch_and_attribute_access(monkeypatch) -> None:
    from loopx.capabilities.agent_turn_recall import cli as recall_cli
    from loopx.capabilities.material_lifecycle import cli as material_cli
    from loopx.cli_commands import anti_entropy, spend_ceiling, turn_inspection

    assert callable(spend_ceiling.effect_runtime_result)
    assert callable(turn_inspection.resolve_goal_command_source)
    assert callable(anti_entropy.run_anti_entropy_verify)
    assert callable(recall_cli.run_agent_turn_recall)
    assert callable(material_cli.plan_material_wave_rerank)

    sentinel = object()
    monkeypatch.setattr(spend_ceiling, "effect_runtime_result", sentinel)
    assert spend_ceiling._lazy("effect_runtime_result") is sentinel
