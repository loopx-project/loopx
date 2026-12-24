"""Capability package exports stay owner-bound and lazy during discovery."""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _assert_star_import_and_unknown_attribute(package) -> None:
    namespace: dict[str, object] = {}
    exec(f"from {package.__name__} import *", namespace)
    assert {name for name in namespace if not name.startswith("__")} == set(package.__all__)
    with pytest.raises(AttributeError, match="has no attribute"):
        getattr(package, "missing_export")


def test_capability_packages_defer_execution_modules_during_catalog_read(tmp_path: Path) -> None:
    packages = {
        "loopx.capabilities.integration_branch": "loopx.capabilities.integration_branch.core",
        "loopx.capabilities.project_skill_delivery": "loopx.capabilities.project_skill_delivery.core",
        "loopx.capabilities.public_safe_outbound": "loopx.capabilities.public_safe_outbound.scanner",
        "loopx.capabilities.connector_registry": "loopx.capabilities.connector_registry.core",
        "loopx.capabilities.reliability_diagnostics": "loopx.capabilities.reliability_diagnostics.ledger",
        "loopx.capabilities.periodic_report": "loopx.capabilities.periodic_report.bindings",
    }
    script = f"""
import importlib
import os
import sys
os.environ["LOOPX_USAGE_PING"] = "0"
sys.dont_write_bytecode = True
sys.path.insert(0, {str(REPO_ROOT)!r})
os.chdir({str(tmp_path)!r})
packages = {packages!r}
for package, owner in packages.items():
    importlib.import_module(package)
    assert owner not in sys.modules, (package, owner)
from loopx.entrypoint import main
assert main([
    "--registry", {str(tmp_path / "absent.json")!r},
    "--runtime-root", {str(tmp_path / "runtime")!r},
    "--format", "json", "capability", "list",
]) == 0
assert "loopx.cli" not in sys.modules
for owner in packages.values():
    assert owner not in sys.modules, owner
for deferred in (
    "loopx.capabilities.reliability_diagnostics.fixture",
    "loopx.capabilities.periodic_report.adapters",
    "loopx.capabilities.periodic_report.core",
    "loopx.capabilities.periodic_report.field_shapes",
):
    assert deferred not in sys.modules, deferred
"""
    no_node = tmp_path / "no-node"
    no_node.mkdir()
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("LOOPX_", "OAR_", "GIT_CONFIG_"))
        and key not in {"PYTHONPATH", "NODE_PATH", "CODEX_HOME"}
    }
    env.update({"PATH": str(no_node), "PYTHONDONTWRITEBYTECODE": "1"})
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["schema_version"] == "loopx_capability_catalog_v0"
    assert payload["capabilities"]


def test_single_owner_capability_exports_keep_identity_and_star_imports() -> None:
    cases = (
        ("loopx.capabilities.integration_branch", "loopx.capabilities.integration_branch.core", 3),
        ("loopx.capabilities.project_skill_delivery", "loopx.capabilities.project_skill_delivery.core", 14),
        ("loopx.capabilities.public_safe_outbound", "loopx.capabilities.public_safe_outbound.scanner", 8),
    )
    for package_name, owner_name, count in cases:
        package = importlib.import_module(package_name)
        owner = importlib.import_module(owner_name)
        assert len(package.__all__) == count
        assert len(set(package.__all__)) == count
        for name in package.__all__:
            assert getattr(package, name) is getattr(owner, name), (package_name, name)
            assert name in dir(package)
        _assert_star_import_and_unknown_attribute(package)


def test_connector_registry_and_reliability_exports_keep_owners() -> None:
    connector = importlib.import_module("loopx.capabilities.connector_registry")
    connector_core = importlib.import_module("loopx.capabilities.connector_registry.core")
    connector_catalog = importlib.import_module("loopx.capabilities.connector_registry.catalog_entry")
    assert len(connector.__all__) == 10
    for name in connector.__all__:
        owner = connector_catalog if name == "CONNECTOR_REGISTRY_CATALOG_ENTRY" else connector_core
        assert getattr(connector, name) is getattr(owner, name), name
        assert name in dir(connector)
    _assert_star_import_and_unknown_attribute(connector)

    diagnostics = importlib.import_module("loopx.capabilities.reliability_diagnostics")
    assert len(diagnostics.__all__) == 41
    assert len(set(diagnostics.__all__)) == 41
    for name in diagnostics.__all__:
        getattr(diagnostics, name)
        assert name in dir(diagnostics)
    for module_name, names in {
        "loopx.capabilities.reliability_diagnostics.envelope": ("CAPABILITY_ID", "ObserverEnvelope"),
        "loopx.capabilities.reliability_diagnostics.fixture": ("FIXTURE_GOAL_ID", "run_dsh_fixture"),
        "loopx.capabilities.reliability_diagnostics.intake": ("ObserverStats", "ShadowObserverIntake"),
        "loopx.capabilities.reliability_diagnostics.ledger": ("LEDGER_DIRNAME", "ledger_path"),
        "loopx.capabilities.reliability_diagnostics.projection": ("DiagnosticSignal", "build_diagnostic_projection"),
        "loopx.capabilities.reliability_diagnostics.receipt": ("ReceiptStatus", "read_ledger"),
    }.items():
        owner = importlib.import_module(module_name)
        for name in names:
            assert getattr(diagnostics, name) is getattr(owner, name), name
    _assert_star_import_and_unknown_attribute(diagnostics)


def test_periodic_report_schema_identifiers_keep_existing_owners() -> None:
    from loopx.capabilities.periodic_report import bindings, catalog_entry, contract, core

    assert bindings.DELIVERY_INTENT_SCHEMA == contract.DELIVERY_INTENT_SCHEMA
    assert core.TRIGGER_DECISION_SCHEMA == contract.TRIGGER_DECISION_SCHEMA
    protocols = {
        item["schema_version"]
        for item in catalog_entry.PERIODIC_REPORT_CATALOG_ENTRY["implemented_protocols"]
    }
    assert contract.DELIVERY_INTENT_SCHEMA in protocols
    assert contract.TRIGGER_DECISION_SCHEMA in protocols
