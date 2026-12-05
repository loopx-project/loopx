"""The Appendix E retrodiction is a committed check, not a report.

The RFC's own incident list recorded that a mutation corpus which is only
exercised locally is not a test. These tests hold the retrodiction harness to
the same standard: the ledger is well formed, and the count of lessons today's
guard rejects cannot fall below the frozen baseline.
"""

from __future__ import annotations

import json
import re
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "semantic_incident_retrodiction.py"
LEDGER_PATH = REPO_ROOT / "loopx" / "semantics" / "incident_v0.json"


def load_ledger() -> dict:
    return json.loads(LEDGER_PATH.read_text(encoding="utf-8"))


def test_ledger_is_well_formed() -> None:
    ledger = load_ledger()
    incidents = ledger["incidents"]
    controls = ledger["negative_controls"]

    assert len(incidents) >= 15, "every Appendix E lesson needs a probe"
    assert len({incident["id"] for incident in incidents}) == len(incidents), "incident ids repeat"
    assert len({control["id"] for control in controls}) == len(controls), "control ids repeat"
    for incident in incidents:
        assert incident["expectation"] in {"caught", "uncovered"}, incident["id"]
        assert incident["defect"].strip() and incident["expected_rule"].strip(), incident["id"]
    assert ledger["caught_baseline"]["total"] == len(incidents)
    assert ledger["caught_baseline"]["negative_control_false_positives"] == 0


def test_retrodiction_holds_its_frozen_baseline() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr

    caught = re.search(r"would_have_caught=(\d+)/(\d+)", result.stdout)
    controls = re.search(r"negative_control_false_positives=(\d+)/", result.stdout)
    assert caught and controls, result.stdout

    ledger = load_ledger()
    baseline = ledger["caught_baseline"]
    assert (int(caught.group(1)), int(caught.group(2))) == (baseline["would_have_caught"], baseline["total"]), (
        "the ledger baseline and the measurement disagree; a lesson that was caught must stay caught"
    )
    assert int(controls.group(1)) <= baseline["negative_control_false_positives"], result.stdout
    assert "appendix_e_lessons=15" in result.stdout, "the ledger no longer covers the RFC's lessons"


@pytest.mark.parametrize("broken_baseline", [False, True])
def test_e12_attributes_rejections_to_the_narrowed_scan(broken_baseline: bool) -> None:
    harness = runpy.run_path(str(SCRIPT))
    guard = object.__new__(harness["Guard"])
    guard.registry = {}
    sources = [SimpleNamespace(path="loopx/core.py"), SimpleNamespace(path="loopx/extensions/example.py")]

    def load_sources(_root):
        return sources

    def check_twins(_registry):
        if broken_baseline or len(guard.ns["load_sources"](REPO_ROOT)) < len(sources):
            raise ValueError("guard rejected input")

    guard.ns = {
        "REPO_ROOT": REPO_ROOT,
        "load_sources": load_sources,
        "check_literal_vocabularies": lambda registry, sources: None,
        "check_retirement_budgets": lambda registry, sources: None,
        "check_dual_runtime_twins": check_twins,
    }
    probe = harness["probe_scan_reach_disclosed"]
    if broken_baseline:
        with pytest.raises(harness["LedgerError"], match="dual_runtime_twins also rejected the unmodified scan"):
            probe(guard)
    else:
        caught, detail = probe(guard)
        assert caught
        assert "['dual_runtime_twins']" in detail
    assert guard.ns["load_sources"] is load_sources
