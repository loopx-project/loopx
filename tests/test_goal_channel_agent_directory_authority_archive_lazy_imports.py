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


def test_goal_channel_import_and_registration_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.status",
        "loopx.quota",
        "loopx.history",
        "loopx.chat.actions",
        "loopx.extensions.lark",
        "loopx.extensions.lark.goal_channel",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.goals.botmux_runtime",
    ]
    loaded_on_import = _probe_import(
        "import loopx.cli_commands.goal_channel\n"
        "import loopx.cli_commands.goal_channel_operation\n"
        "import loopx.cli_commands.goal_channel_runtime",
        forbidden,
    )
    assert loaded_on_import == []

    loaded_on_register = _probe_import(
        "import argparse\n"
        "from loopx.cli_commands.goal_channel import register_goal_channel_commands\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "register_goal_channel_commands(sub, lambda p: p.add_argument('--format', default='text'))",
        forbidden,
    )
    assert loaded_on_register == []


def test_agent_directory_and_authority_archive_defer_heavy_runtime_modules() -> None:
    forbidden = [
        "loopx.status",
        "loopx.control_plane.effect_runtime",
        "loopx.control_plane.agents.directory",
        "loopx.control_plane.goals.activation_service",
        "loopx.control_plane.projects.registry_codec",
    ]
    loaded = _probe_import(
        "import argparse\n"
        "from loopx.cli_commands.agent_directory import register_agent_directory\n"
        "from loopx.cli_commands.authority_archive import register_authority_archive_command\n"
        "parser = argparse.ArgumentParser()\n"
        "sub = parser.add_subparsers(dest='command')\n"
        "register_agent_directory(sub, lambda p: p.add_argument('--format', default='text'))\n"
        "register_authority_archive_command(sub, lambda p: p.add_argument('--format', default='text'))",
        forbidden,
    )
    assert loaded == []


def test_lazy_exports_preserve_monkeypatch_and_attribute_access(monkeypatch) -> None:
    from loopx.cli_commands import (
        agent_directory,
        authority_archive,
        goal_channel,
        goal_channel_operation,
        goal_channel_runtime,
    )

    assert callable(agent_directory.collect_status)
    assert callable(authority_archive.effect_runtime_result)
    assert callable(goal_channel.setup_lark_goal_channel)
    assert callable(goal_channel_operation.effect_runtime_result)
    assert callable(goal_channel_runtime.setup_botmux_runtime)

    sentinel = object()
    monkeypatch.setattr(agent_directory, "collect_status", sentinel)
    assert agent_directory._lazy("collect_status") is sentinel
