#!/usr/bin/env python3
"""Deterministic offline smoke for benchmark.runtime.continuation_fairness_eval.

Runs paired baseline vs. treatment trajectories (both improved and regressed)
through the CLI in JSON and Markdown formats, verifying proactive-closeout
savings, Jain slot fairness, fail-on-regression exit code 2, and public safety.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.continuation_fairness_eval import (  # noqa: E402
    CONTINUATION_FAIRNESS_SCHEMA_VERSION,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="loopx-cont-fairness-smoke-") as tmp_dir:
        tmp = Path(tmp_dir).resolve()
        baseline_path = tmp / "baseline.json"
        treatment_path = tmp / "treatment.json"
        regressed_path = tmp / "regressed.json"

        common = dict(model_id="gpt-5.4", budget_tier="8h_active", acceptance_met=True)
        vliw = dict(
            **common, case_id="long_horizon_vliw", total_turns=24, first_acceptance_turn=14,
            closed_proactively=False, closeout_turn=None, active_compute_ms=29_000_000,
            excluded_non_active_ms=1_500_000, wasted_active_ms_after_acceptance=8_500_000,
            agent_turn_counts={"peer_a": 24, "peer_b": 0}, priority_inversion_count=2,
            control_plane_overhead_ratio=0.021,
        )
        frontier = dict(
            **common, case_id="long_horizon_frontier", total_turns=18, first_acceptance_turn=12,
            closed_proactively=True, closeout_turn=16, active_compute_ms=28_800_000,
            excluded_non_active_ms=900_000, wasted_active_ms_after_acceptance=3_600_000,
            agent_turn_counts={"peer_a": 14, "peer_b": 4}, priority_inversion_count=1,
            control_plane_overhead_ratio=0.018,
        )
        faster = dict(
            vliw, total_turns=15, closed_proactively=True, closeout_turn=15, active_compute_ms=21_500_000,
            excluded_non_active_ms=1_200_000, wasted_active_ms_after_acceptance=900_000,
            agent_turn_counts={"peer_a": 8, "peer_b": 7}, priority_inversion_count=0,
            control_plane_overhead_ratio=0.023,
        )
        fairer = dict(
            frontier, total_turns=13, closeout_turn=13, active_compute_ms=25_600_000,
            excluded_non_active_ms=800_000, wasted_active_ms_after_acceptance=600_000,
            agent_turn_counts={"peer_a": 7, "peer_b": 6}, priority_inversion_count=0,
            control_plane_overhead_ratio=0.019,
        )
        premature = dict(
            faster, acceptance_met=False, first_acceptance_turn=None, closeout_turn=9,
            total_turns=9, wasted_active_ms_after_acceptance=0,
        )
        for path, arm, cases in (
            (baseline_path, "baseline", [vliw, frontier]),
            (treatment_path, "treatment", [faster, fairer]),
            (regressed_path, "treatment", [premature, fairer]),
        ):
            path.write_text(json.dumps({"arm_id": arm, "cases": cases}), encoding="utf-8")

        env = dict(os.environ)
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_py}" if existing_py else str(REPO_ROOT)

        def run(path: Path, fmt: str) -> subprocess.CompletedProcess[str]:
            result = subprocess.run(
                [sys.executable, "-m", "benchmark.runtime.continuation_fairness_eval",
                 "--baseline", str(baseline_path), "--treatment", str(path),
                 "--format", fmt, "--fail-on-regression"],
                capture_output=True, text=True, env=env, check=False,
            )
            assert str(tmp) not in result.stdout
            assert classify_private_text(result.stdout, categories=TEXT_OWNER_CATEGORIES) is None
            return result

        json_proc = run(treatment_path, "json")
        assert json_proc.returncode == 0, json_proc.stderr
        parsed = json.loads(json_proc.stdout)
        assert parsed["schema_version"] == CONTINUATION_FAIRNESS_SCHEMA_VERSION
        assert parsed["verdict"] == "improved"
        assert parsed["regression_flags"] == []
        assert parsed["deltas"]["net_saved_wasted_active_ms"] == 10_600_000
        assert parsed["deltas"]["delta_mean_jain_fairness_index"] > 0

        md_proc = run(regressed_path, "markdown")
        assert md_proc.returncode == 2
        assert "premature_closeout_regressed" in md_proc.stdout
        assert "mixed" in md_proc.stdout

        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": parsed["schema_version"],
                    "verdict": parsed["verdict"],
                    "net_saved_wasted_active_ms": parsed["deltas"]["net_saved_wasted_active_ms"],
                    "delta_jain_fairness_index": parsed["deltas"]["delta_mean_jain_fairness_index"],
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
