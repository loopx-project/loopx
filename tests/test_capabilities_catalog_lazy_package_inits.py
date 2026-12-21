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


def test_capabilities_catalog_import_defers_runtime_and_subpackage_implementations() -> None:
    forbidden = [
        "loopx.extensions.runtime",
        "loopx.python_install_owner",
        "loopx.capabilities.repository_change_window.git_hook",
        "loopx.capabilities.repository_change_window.interaction_hook",
        "loopx.capabilities.repository_change_window.policy",
        "loopx.capabilities.repository_change_window.ledger",
        "loopx.capabilities.reliability_diagnostics.envelope",
        "loopx.capabilities.reliability_diagnostics.fixture",
        "loopx.capabilities.reliability_diagnostics.intake",
        "loopx.capabilities.reliability_diagnostics.ledger",
        "loopx.capabilities.reliability_diagnostics.projection",
        "loopx.capabilities.reliability_diagnostics.receipt",
        "loopx.capabilities.public_safe_outbound.scanner",
        "loopx.capabilities.integration_branch.core",
        "loopx.capabilities.connector_registry.core",
        "loopx.capabilities.progress_review.policy",
        "loopx.capabilities.project_skill_delivery.core",
        "loopx.extensions.manifest",
        "loopx.extensions.process_runtime",
    ]
    loaded = _probe_import("import loopx.capabilities.catalog", forbidden)
    assert loaded == []


def test_lazy_package_inits_preserve_all_exports_and_monkeypatch(monkeypatch) -> None:
    from loopx.capabilities import (
        catalog,
        connector_registry,
        integration_branch,
        progress_review,
        project_skill_delivery,
        public_safe_outbound,
        reliability_diagnostics,
        repository_change_window,
    )

    for mod in (
        repository_change_window,
        reliability_diagnostics,
        public_safe_outbound,
        integration_branch,
        connector_registry,
        progress_review,
        project_skill_delivery,
    ):
        for name in mod.__all__:
            assert getattr(mod, name) is not None

    assert callable(catalog.extension_catalog_entries)
    assert callable(catalog.monolithic_cli_available)
    sentinel = object()
    monkeypatch.setattr(catalog, "monolithic_cli_available", sentinel)
    assert catalog._lazy("monolithic_cli_available") is sentinel
