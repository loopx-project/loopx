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


def test_reliability_agent_context_and_promotion_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.history",
        "loopx.paths",
        "loopx.promotion_gate",
        "loopx.upgrade",
        "loopx.agent_registry",
        "loopx.orchestration",
        "loopx.control_plane.agent_context",
        "loopx.control_plane.effect_runtime",
        "loopx.capabilities.reliability_diagnostics",
    ]
    loaded = _probe_import(
        "import argparse\n"
        "from loopx.cli_commands.reliability_diagnostics import register_reliability_diagnostics_commands\n"
        "from loopx.cli_commands.support_control_promotion import register_promotion_control_commands\n"
        "from loopx.cli_commands.agent_context import register_agent_context\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "add_fmt = lambda p: p.add_argument('--format', default='text')\n"
        "register_reliability_diagnostics_commands(sub, add_fmt)\n"
        "register_promotion_control_commands(sub, add_fmt)\n"
        "register_agent_context(sub, add_fmt)",
        forbidden,
    )
    assert loaded == []


def test_lazy_exports_preserve_attribute_access_and_monkeypatch(monkeypatch) -> None:
    from loopx.cli_commands import (
        agent_context,
        reliability_diagnostics,
        support_control_promotion,
    )

    assert callable(agent_context.project_goal_agent_context)
    assert callable(reliability_diagnostics.build_diagnostic_projection)
    assert callable(support_control_promotion.build_promotion_gate)

    sentinel = object()
    monkeypatch.setattr(support_control_promotion, "build_promotion_gate", sentinel)
    assert support_control_promotion._lazy("build_promotion_gate") is sentinel
