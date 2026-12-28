"""Material Lifecycle wheel ownership and installed standalone Core journeys."""
from __future__ import annotations

import json
import os
import subprocess

import pytest

from loopx.capabilities.material_lifecycle.catalog_entry import (
    MATERIAL_LIFECYCLE_INSTALL_HINT,
    MATERIAL_LIFECYCLE_MODULES,
)
from tests.test_core_distribution import _check_companion_resources, _environment, _run, core_python as core_python

DISTRIBUTION = "loopx-capability-material-lifecycle"
MATERIAL_LIFECYCLE_ENABLED = os.environ.get("LOOPX_MATERIAL_LIFECYCLE_TEST_ENABLED") == "1"


def test_missing_ts_resource_reports_not_ready(tmp_path, monkeypatch):
    from loopx.capabilities.material_lifecycle.catalog_entry import MATERIAL_LIFECYCLE_RESOURCES, inspect_material_lifecycle_distribution

    assert "loopx/control_plane/capabilities/material_wave_ranking.ts" in MATERIAL_LIFECYCLE_RESOURCES
    _check_companion_resources(
        tmp_path, monkeypatch, DISTRIBUTION, MATERIAL_LIFECYCLE_MODULES, MATERIAL_LIFECYCLE_RESOURCES,
        inspect_material_lifecycle_distribution,
    )


def test_installed_core_material_lifecycle_availability(core_python, tmp_path):
    detail = json.loads(
        _run(core_python, ["capability", "show", "material-lifecycle", "--format", "json"], tmp_path).stdout
    )["capability"]
    assert detail["provider_id"] == DISTRIBUTION
    # Passive discovery must never import moved execution modules.
    loaded_probe = subprocess.run(
        [str(core_python), "-I", "-c", (
            "import json, sys\n"
            "from loopx.capabilities.catalog import build_capability_catalog_packet\n"
            "from loopx.capabilities.material_lifecycle.catalog_entry import MATERIAL_LIFECYCLE_MODULES\n"
            "build_capability_catalog_packet()\n"
            "loaded = sorted(set(MATERIAL_LIFECYCLE_MODULES) & set(sys.modules))\n"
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
    if MATERIAL_LIFECYCLE_ENABLED:
        assert detail["provider_state"] == {"declared": True, "installed": True, "enabled": True, "ready": True}
        assert "material-lifecycle" in registered
        packet = json.loads(
            _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path).stdout
        )
        assert packet["schema_version"] == "material_lifecycle_architecture_v0"
        assert packet["capability"]["capability_id"] == "material_lifecycle"
        # Prove Node + effect_runtime_handlers.ts loads and executes the moved TS resource.
        wave_input = tmp_path / "wave-request.json"
        wave_input.write_text(
            json.dumps({
                "ordered_material_refs": ["material-orthogonal", "material-primary"],
                "top_window_size": 1,
                "max_orthogonal_in_top_window": 0,
                "required_load_bearing_refs": ["material-primary"],
                "annotations": [
                    {
                        "material_ref": "material-primary",
                        "horizon_wave": "imminent_gate",
                        "effort_band": "quick_slice",
                        "decision_gain_score": 90,
                        "evidence_role": "load_bearing_primary",
                        "blocks_active_deliverable": True,
                    },
                    {
                        "material_ref": "material-orthogonal",
                        "evidence_role": "orthogonal_signal",
                    },
                ],
            }),
            encoding="utf-8",
        )
        wave = json.loads(
            _run(
                core_python,
                ["material-lifecycle", "plan-wave-rerank", "--input", str(wave_input), "--format", "json"],
                tmp_path,
            ).stdout
        )
        assert wave["ok"] is True
        assert wave["schema_version"] == "material_wave_rerank_plan_v0"
        assert wave["apply_authorized"] is False
        assert wave["reordered_material_refs"] == ["material-primary", "material-orthogonal"]
    else:
        assert detail["provider_state"] == {"declared": True, "installed": False, "enabled": False, "ready": False}
        assert "material-lifecycle" not in registered
        assert MATERIAL_LIFECYCLE_INSTALL_HINT in detail["next_real_step"]
        refused = _run(core_python, ["material-lifecycle", "architecture", "--format", "json"], tmp_path, expected=2)
        assert DISTRIBUTION in refused.stderr


@pytest.mark.skipif(not MATERIAL_LIFECYCLE_ENABLED, reason="material-lifecycle wheel not installed")
def test_installed_material_lifecycle_doctor(core_python, tmp_path):
    doctor = json.loads(
        _run(core_python, ["doctor", "--installation-only", "--format", "json"], tmp_path).stdout
    )
    companion = next(item for item in doctor["companion_distributions"] if item["distribution"] == DISTRIBUTION)
    assert companion["installed"] is True and companion["ready"] is True
