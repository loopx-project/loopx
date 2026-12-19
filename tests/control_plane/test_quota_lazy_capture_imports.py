"""Regression tests for lazy capture and native-context imports in quota CLI modules."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _run_python_import_probe(code: str) -> dict[str, object]:
    repo_root = Path(__file__).resolve().parents[2]
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(repo_root)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def test_importing_quota_does_not_eagerly_load_capture_or_recovery_modules() -> None:
    probe = _run_python_import_probe(
        """
import json, sys
import loopx.cli_commands.quota as quota_mod
heavy = [
    "loopx.cli_commands.quota_capture",
    "loopx.cli_commands.quota_native_context",
    "loopx.cli_commands.context_delivery_retention",
    "loopx.control_plane.turn_driver.codex_execution_preparation",
    "loopx.control_plane.quota.execution_preparation",
]
print(json.dumps({
    "loaded": [name for name in heavy if name in sys.modules],
    "in_dir": [
        name for name in ("handle_native_context_command", "prepare_quota_capture")
        if name in dir(quota_mod)
    ],
}))
"""
    )
    assert probe["loaded"] == []
    assert probe["in_dir"] == ["handle_native_context_command", "prepare_quota_capture"]


def test_importing_quota_capture_and_native_context_defers_retention_and_recovery() -> None:
    probe = _run_python_import_probe(
        """
import json, sys
import loopx.cli_commands.quota_capture as capture_mod
import loopx.cli_commands.quota_native_context as native_mod
deferred = [
    "loopx.cli_commands.context_delivery_retention",
    "loopx.control_plane.turn_driver.codex_execution_preparation",
    "loopx.control_plane.quota.execution_preparation",
]
before = [name for name in deferred if name in sys.modules]
handler = capture_mod.handle_native_context_command
pruner = capture_mod.maybe_prune_context_delivery_root
recovery_exc = native_mod.NativeRecoveryLeaseUnavailable
print(json.dumps({
    "before": before,
    "handler_callable": callable(handler),
    "pruner_callable": callable(pruner),
    "recovery_exc_is_exception": issubclass(recovery_exc, Exception),
}))
"""
    )
    assert probe["before"] == []
    assert probe["handler_callable"] is True
    assert probe["pruner_callable"] is True
    assert probe["recovery_exc_is_exception"] is True
