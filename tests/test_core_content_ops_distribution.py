"""Content Operations & Value Connectors wheel ownership and installed Core journeys."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess

import pytest

from loopx.capabilities.content_ops.catalog_entry import (
    CONTENT_OPS_INSTALL_HINT,
    CONTENT_OPS_MODULES,
    CONTENT_OPS_RESOURCES,
)
from tests.test_core_distribution import _check_companion_resources, _environment, _run, core_python as core_python

DISTRIBUTION = "loopx-capability-content-ops"
CONTENT_OPS_ENABLED = os.environ.get("LOOPX_CONTENT_OPS_TEST_ENABLED") == "1"


def test_installed_core_content_ops_availability(core_python, tmp_path):
    content_detail = json.loads(
        _run(core_python, ["capability", "show", "content-ops", "--format", "json"], tmp_path).stdout
    )["capability"]
    vc_detail = json.loads(
        _run(core_python, ["capability", "show", "value-connectors", "--format", "json"], tmp_path).stdout
    )["capability"]
    assert content_detail["provider_id"] == DISTRIBUTION
    assert vc_detail["provider_id"] == DISTRIBUTION

    # Passive discovery must never import moved execution modules.
    loaded_probe = subprocess.run(
        [str(core_python), "-I", "-c", (
            "import json, sys\n"
            "from loopx.capabilities.catalog import build_capability_catalog_packet\n"
            "from loopx.capabilities.content_ops.catalog_entry import CONTENT_OPS_MODULES\n"
            "build_capability_catalog_packet()\n"
            "loaded = sorted(set(CONTENT_OPS_MODULES) & set(sys.modules))\n"
            "assert loaded == [], loaded\n"
            "print(json.dumps({'loaded': loaded}))\n"
        )],
        cwd=tmp_path,
        env=_environment(core_python),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert loaded_probe.returncode == 0, (loaded_probe.stdout, loaded_probe.stderr)
    assert json.loads(loaded_probe.stdout) == {"loaded": []}

    commands_out = _run(core_python, ["commands", "--registered"], tmp_path).stdout.splitlines()
    registered = {line.strip().lstrip("- `").split("`")[0].split()[0] for line in commands_out if line.strip()}
    if CONTENT_OPS_ENABLED:
        ready = {"declared": True, "installed": True, "enabled": True, "ready": True}
        assert content_detail["provider_state"] == ready
        assert vc_detail["provider_state"] == ready
        assert {"content-ops", "value-connectors"} <= registered
        templates = json.loads(
            _run(core_python, ["content-ops", "template-list", "--format", "json"], tmp_path).stdout
        )
        assert templates["ok"] is True and templates["template_count"] > 0
        # Exercise a TS-backed content_reference operation to verify bundled TS + JSON resolution.
        lib_path = tmp_path / "ref-lib.json"
        lib_path.write_text(
            json.dumps({
                "schema_version": "content_reference_library_v0",
                "entries": [],
            }),
            encoding="utf-8",
        )
        ref_out = json.loads(
            _run(
                core_python,
                ["content-ops", "reference", "search", "--library-json", str(lib_path), "--format", "json"],
                tmp_path,
            ).stdout
        )
        assert ref_out["ok"] is True
        has_material = os.environ.get("LOOPX_MATERIAL_LIFECYCLE_TEST_ENABLED") == "1"
        before = lib_path.read_bytes()
        inspection = json.loads(_run(
            core_python,
            ["content-ops", "reference", "inventory", "--library-json", str(lib_path),
             "--goal-id", "g", "--store-id", "s", "--observed-at", "2026-01-01T00:00:00Z",
             "--format", "json"],
            tmp_path, expected=0 if has_material else 1,
        ).stdout)
        assert lib_path.read_bytes() == before
        assert inspection["ok"] is has_material
        if has_material:
            assert inspection["inventory"]["item_count"] == 0
            assert inspection["inventory"]["source_mutation_authorized"] is False
        else:
            assert "loopx-capability-material-lifecycle" in inspection["error"]
        vc_out = json.loads(
            _run(core_python, ["value-connectors", "install-check", "--format", "json"], tmp_path).stdout
        )
        assert vc_out["ok"] is True
    else:
        unavailable = {"declared": True, "installed": False, "enabled": False, "ready": False}
        assert content_detail["provider_state"] == unavailable
        assert vc_detail["provider_state"] == unavailable
        assert "content-ops" not in registered
        assert "value-connectors" not in registered
        assert CONTENT_OPS_INSTALL_HINT in content_detail["next_real_step"]
        assert CONTENT_OPS_INSTALL_HINT in vc_detail["next_real_step"]
        refused_ops = _run(core_python, ["content-ops", "template-list", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused_ops.stderr
        refused_vc = _run(core_python, ["value-connectors", "install-check", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused_vc.stderr


@pytest.mark.skipif(not CONTENT_OPS_ENABLED, reason="content-ops wheel not installed")
def test_installed_content_ops_doctor_companion_ready(core_python, tmp_path):
    doctor = json.loads(
        _run(core_python, ["doctor", "--installation-only", "--format", "json"], tmp_path).stdout
    )
    companion = next(item for item in doctor["companion_distributions"] if item["distribution"] == DISTRIBUTION)
    assert companion["installed"] is True and companion["ready"] is True


def test_inventory_rejects_importable_material_without_distribution(tmp_path, monkeypatch):
    from loopx import python_install_owner
    from loopx.capabilities.content_ops.reference import inspect_reference_materials

    # Source modules remain importable, as after losing only the wheel metadata.
    assert importlib.util.find_spec("loopx.capabilities.material_lifecycle.inventory")
    monkeypatch.setattr(python_install_owner, "monolithic_cli_available", lambda: False)
    monkeypatch.setattr(python_install_owner, "_lookup_distribution", lambda name: (None, False))
    with pytest.raises(ValueError, match="loopx-capability-material-lifecycle"):
        inspect_reference_materials(
            library_path=tmp_path / "must-not-be-read.json", goal_id="g", store_id="s",
            observed_at="2026-01-01T00:00:00Z",
        )


def test_missing_ts_resource_reports_not_ready(tmp_path, monkeypatch):
    from loopx.capabilities.content_ops.catalog_entry import inspect_content_ops_distribution

    assert "loopx/control_plane/capabilities/content_reference.ts" in CONTENT_OPS_RESOURCES
    _check_companion_resources(
        tmp_path, monkeypatch, DISTRIBUTION, CONTENT_OPS_MODULES, CONTENT_OPS_RESOURCES,
        inspect_content_ops_distribution,
    )


def test_optional_issue_fix_content_ops_cli_returns_none_when_module_missing(monkeypatch):
    import importlib
    from loopx.capabilities.content_ops import cli as content_ops_cli

    def _missing_target(name):
        raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(importlib, "import_module", _missing_target)
    assert content_ops_cli._optional_issue_fix_content_ops_cli() is None

    def _missing_transitive(_name):
        raise ModuleNotFoundError("No module named 'missing_dep'", name="missing_dep")

    monkeypatch.setattr(importlib, "import_module", _missing_transitive)
    with pytest.raises(ModuleNotFoundError, match="missing_dep"):
        content_ops_cli._optional_issue_fix_content_ops_cli()
