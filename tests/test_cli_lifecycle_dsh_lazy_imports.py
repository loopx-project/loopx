from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

CASES = [
    (
        "loopx.cli_commands.registry_admin_lifecycle",
        [
            "loopx.global_registry",
            "loopx.history",
            "loopx.control_plane.runtime.local_state_migration",
            "loopx.paths",
            "loopx.project_uninstall",
            "loopx.runtime",
            "loopx.state_migration",
        ],
        "handle_registry_lifecycle_command",
    ),
    (
        "loopx.cli_commands.turn_dsh_host",
        [
            "loopx.hosts.dsh.turn_host_adapter",
            "loopx.hosts.dsh.session_profile",
            "loopx.hosts.dsh_capabilities",
            "loopx.control_plane.goals.first_party_host_admission",
            "loopx.control_plane.turn_driver.codex_sessions",
            "loopx.control_plane.turn_driver.execution_profile",
            "loopx.control_plane.turn_driver.host_binding",
            "loopx.control_plane.turn_driver.host_failure",
            "loopx.control_plane.operator_credential",
            "loopx.control_plane.operator_provider",
        ],
        "build_dsh_host_runner",
    ),
]


def test_registry_lifecycle_and_dsh_host_defer_heavy_imports() -> None:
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
        assert data["loopx_mods"] <= 10, f"{module_name} loaded {data['loopx_mods']} loopx modules"


def test_registry_lifecycle_and_dsh_host_lazy_getattr_and_monkeypatch(monkeypatch, tmp_path: Path) -> None:
    from loopx import paths
    from loopx.cli_commands import registry_admin_lifecycle, turn_dsh_host

    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", tmp_path / ".loopx")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", tmp_path / ".codex" / "loopx")
    with monkeypatch.context() as lazy:
        lazy.delitem(vars(registry_admin_lifecycle), "DEFAULT_RUNTIME_ROOT", raising=False)
        assert registry_admin_lifecycle.DEFAULT_RUNTIME_ROOT == tmp_path / ".loopx"
    assert callable(turn_dsh_host.run_dsh_host)

    sentinel = object()
    monkeypatch.setattr(turn_dsh_host, "run_dsh_host", sentinel)
    assert turn_dsh_host._resolve("run_dsh_host") is sentinel
