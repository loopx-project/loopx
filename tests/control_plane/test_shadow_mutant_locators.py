"""Every Stage 2C mutation must still target the current production source."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "stage2c_mutant_locator_contract", ROOT / "examples/shared-goal-authority-e2e/mutants.py",
)
assert SPEC is not None and SPEC.loader is not None
HARNESS = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = HARNESS
SPEC.loader.exec_module(HARNESS)


@pytest.mark.parametrize("case", HARNESS.CASES, ids=lambda case: case.name)
def test_mutation_targets_current_production_source(case) -> None:
    # Exercise each real edit rather than maintaining a second locator list.
    # The full harness separately requires a green oracle and assertion kill.
    for relative_path, edit in case.edits:
        original = (ROOT / relative_path).read_text(encoding="utf-8")
        mutated = edit(original)
        assert mutated != original, f"{case.name}: mutation did not change {relative_path}"


def test_project_ssh_host_catalog_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.status import ssh_host_catalog

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"ok": True, "schema_version": "ssh_host_catalog_v0", "hosts": []}

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = ssh_host_catalog.project_ssh_host_catalog(["devbox"])
    assert result["ok"] is True
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
