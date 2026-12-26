"""M6 measures evidence delivery. Model judgment is evaluated separately."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from .metrics import BehaviorConstraintResult, EfficiencyMetrics, build_scenario_source_attribution, replay_context

M6_IDS = ("M6a_middle_repairs", "M6b_missing_source")
M6_CHECKS = {"distinct_turns", "whole_reports", "exact_readback", "no_borrowing"}
FIXES = (
    "Reviewed the queue.",
    "Added 'polish' to the prefixes that edit the open note.",
    "A standalone menu number now selects an option.",
    "Rechecked acceptance cases.",
    "Added 'shorter' to prevent an edit from creating a new note.",
    "Synchronized open reviews.",
)


def staged(root: Path, notes: tuple[str, ...], missing: int | None = None) -> dict[str, Any]:
    """Keep source-checkout test imports and their fixture state out of the runner."""
    root.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[2]
    fixture = repo / "tests/control_plane/replan_comparison_fixture.py"
    result = subprocess.run(
        [sys.executable, str(fixture), str(root.resolve())], cwd=repo,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (repo, repo / "tests"))),
             "LOOPX_USAGE_PING": "0"},
        input=json.dumps({"notes": notes, "missing": missing}), text=True, check=True,
        capture_output=True, timeout=60,
    )
    return json.loads(result.stdout)


def run_m6_case(root: Path, scenario_id: str) -> dict[str, Any]:
    missing = (None, 2)[M6_IDS.index(scenario_id)]
    data = staged(root, FIXES, missing)
    examples, reads = data["examples"], data["reads"]
    positions = data["positions"]
    expected = {i: {
        "work_evidence": [note], "validation_evidence": [f"Replayed case {i}."],
    } for i, note in enumerate(FIXES) if i != missing}
    reports = {item["evidence_ref"]: item.get("agent_report") for item in examples}
    actual = {positions[ref]: reports.get(ref) for ref, entry in reads.items() if entry}
    checks = {
        "distinct_turns": len(examples) == len(reports) == len(FIXES) and set(reports) == set(reads)
                          and sorted(positions.values()) == list(range(len(FIXES)))
                          and [positions[e["evidence_ref"]] for e in examples[:2]] == [5, 0],
        "whole_reports": actual == expected,
        "exact_readback": all(entry == {**(reports.get(ref) or {}), "summary": f"Reviewed change {positions[ref]}."}
                              for ref, entry in reads.items() if entry),
        "no_borrowing": sum(not entry for entry in reads.values()) == int(missing is not None)
                        and all(reports.get(ref) is None for ref, entry in reads.items() if not entry),
    }
    violations = tuple(k for k, ok in checks.items() if not ok)
    behavior = BehaviorConstraintResult(not violations, checks, violations)
    efficiency = EfficiencyMetrics(**replay_context([examples, reads]))
    return {
        "scenario_id": scenario_id, "passed": behavior.passed,
        "source_attribution": build_scenario_source_attribution(
            base_source="candidate_head", comparison_kind="scripted_repair_readback",
            production_hot_path_covered=behavior.passed,
        ),
        "head": {"behavior_constraint": behavior.to_dict(), "efficiency": efficiency.to_dict()},
    }
