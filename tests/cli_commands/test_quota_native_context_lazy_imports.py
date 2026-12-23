from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _probe_loaded_modules(module_name: str, forbidden: list[str]) -> list[str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONSAFEPATH": "1",
    }
    script = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module_name!r})\n"
        f"forbidden = {forbidden!r}\n"
        "loaded = [name for name in forbidden if name in sys.modules]\n"
        "print(json.dumps(loaded))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return list(json.loads(completed.stdout))


@pytest.mark.parametrize(
    ("module_name", "forbidden"),
    [
        (
            "loopx.cli_commands.quota",
            [
                "loopx.control_plane.turn_driver.codex_execution_preparation",
                "loopx.control_plane.quota.execution_preparation",
                "loopx.control_plane.work_items.recommendation_source_io",
                "loopx.control_plane.turn_driver.replan_successor_publication",
                "loopx.control_plane.todos.mutation_api",
            ],
        ),
        (
            "loopx.cli_commands.quota_capture",
            [
                "loopx.control_plane.turn_driver.codex_execution_preparation",
                "loopx.control_plane.quota.execution_preparation",
                "loopx.control_plane.work_items.recommendation_source_io",
            ],
        ),
        (
            "loopx.cli_commands.quota_native_context",
            [
                "loopx.control_plane.turn_driver.codex_execution_preparation",
                "loopx.control_plane.quota.execution_preparation",
                "loopx.control_plane.work_items.recommendation_source_io",
            ],
        ),
        (
            "loopx.control_plane.turn_driver.codex_execution_preparation",
            [
                "loopx.control_plane.quota.execution_preparation",
                "loopx.control_plane.work_items.recommendation_source_io",
            ],
        ),
        (
            "loopx.control_plane.quota.execution_preparation",
            [
                "loopx.control_plane.work_items.recommendation_source_io",
            ],
        ),
    ],
)
def test_quota_and_execution_preparation_imports_stay_lazy(
    module_name: str,
    forbidden: list[str],
) -> None:
    assert _probe_loaded_modules(module_name, forbidden) == []


def test_native_recovery_lease_unavailable_helper_matches_exact_exception_type() -> None:
    from loopx.cli_commands.quota_native_context import _is_native_recovery_lease_unavailable
    from loopx.control_plane.turn_driver.codex_execution_preparation import (
        NativeRecoveryLeaseUnavailable,
    )

    assert _is_native_recovery_lease_unavailable(NativeRecoveryLeaseUnavailable("expired")) is True
    assert _is_native_recovery_lease_unavailable(RuntimeError("generic")) is False


def test_original_claim_workspace_lazily_resolves_workspace_identity(tmp_path: Path) -> None:
    from loopx.control_plane.quota.execution_preparation import native_preparation_workspace
    from loopx.control_plane.turn_driver.codex_execution_preparation import _original_claim_workspace

    workspace = tmp_path.resolve()
    binding = native_preparation_workspace(workspace)
    assert _original_claim_workspace(binding) == workspace
    with pytest.raises(ValueError, match="changed"):
        _original_claim_workspace({**binding, "inode": int(binding["inode"]) + 1})
