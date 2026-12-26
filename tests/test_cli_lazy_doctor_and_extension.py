from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_importing_doctor_cli_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
from loopx.cli_commands.doctor import register_doctor_command
from loopx.hosts.agent_types import SUPPORTED_AGENT_TYPES

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
register_doctor_command(
    subparsers,
    lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
)
parsed = parser.parse_args(["doctor", "--agent-type", "zcode"])
forbidden = [
    "loopx.doctor",
    "loopx.host_loop_activation",
    "loopx.control_plane.runtime.byoc_zero_egress",
]
print(json.dumps({
    "agent_type": parsed.agent_type,
    "supported_count": len(SUPPORTED_AGENT_TYPES),
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["agent_type"] == "zcode"
    assert result["supported_count"] >= 20
    assert result["loaded_forbidden"] == []


def test_importing_extension_cli_defers_heavy_runtime_modules() -> None:
    result = _run_fresh(
        """
import argparse, json, sys
baseline = set(sys.modules)
from loopx.cli_commands.extension import register_extension_commands
from loopx.extensions.bundled import BUNDLED_EXTENSION_IDS

parser = argparse.ArgumentParser()
subparsers = parser.add_subparsers(dest="command")
register_extension_commands(
    subparsers,
    lambda sub: sub.add_argument("--format", choices=("markdown", "json"), default="markdown"),
)
parsed = parser.parse_args(["extension", "install", "--bundled", BUNDLED_EXTENSION_IDS[0]])
forbidden = [
    "loopx.extensions.runtime",
    "loopx.extensions.presentation",
    "loopx.extensions.scaffold",
    "loopx.paths",
    "importlib.resources",
]
print(json.dumps({
    "bundled": parsed.bundled,
    "bundled_count": len(BUNDLED_EXTENSION_IDS),
        "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules and mod not in baseline],
}))
"""
    )
    assert result["bundled"] == "loopx-lark"
    assert result["bundled_count"] >= 3
    assert result["loaded_forbidden"] == []


def test_host_loop_activation_reexports_supported_agent_types_identity() -> None:
    from loopx import host_loop_activation
    from loopx.hosts import agent_types as host_agent_types

    assert host_loop_activation.SUPPORTED_AGENT_TYPES is host_agent_types.SUPPORTED_AGENT_TYPES


def test_doctor_cli_collect_doctor_monkeypatch_compatibility(monkeypatch) -> None:
    from loopx.cli_commands import doctor as doctor_cli

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        doctor_cli,
        "collect_doctor",
        lambda **kwargs: captured.update(kwargs) or {"ok": True},
    )
    args = argparse.Namespace(
        deep=False,
        agent_type=None,
        installation_only=True,
        restart_runtime=False,
        runtime_root=None,
        format="json",
    )
    printed: list[tuple[object, object, object]] = []
    rc = doctor_cli.handle_doctor_command(args, lambda *vals: printed.append(vals))
    assert rc == 0
    assert captured["installation_only"] is True
    assert len(printed) == 1
