#!/usr/bin/env python3
"""Offline public-safe smoke for benchmark.runtime.release_guardrail_eval."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from benchmark.runtime.release_guardrail_eval import RELEASE_GUARDRAIL_SCHEMA_VERSION
    from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text

    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)

    passing_bundle = {
        "schema_version": RELEASE_GUARDRAIL_SCHEMA_VERSION,
        "bundle_id": "smoke-v250-rc-pass",
        "baseline_version": "v2.4.5",
        "baseline_commit": "d5e3479fa6d6c68a538ff6b02253d6659c5184d7",
        "candidate_version": "v2.5.0-rc1",
        "candidate_commit": "27220259590bda7877493ac3475eaa4bd8998d58",
        "candidate_status": "frozen_rc",
        "studies": [
            {
                "study_id": "ext-bench-a-native-vs-loopx",
                "benchmark_name": "public-bench-a",
                "cohort_kind": "external_public_benchmark",
                "comparison_axis": "native_vs_loopx",
                "baseline_arm_label": "native-codex",
                "treatment_arm_label": "loopx-rc1",
                "model_id": "synthetic-model",
                "host_runtime": "codex-app-server",
                "evaluated_on_target_versions": True,
                "paired_deltas": [0.09, 0.11, 0.08, 0.10, 0.07, 0.12],
                "failed_or_cancelled_count": 0,
                "equal_budget": True,
                "task_native_acceptance_measured": True,
                "cold_warm_cache_measured": True,
                "actual_tokens_measured": True,
                "complete_cost_measured": True,
                "billing_usd": "unknown",
                "control_plane_tool_overhead_ratio": 0.011,
                "control_plane_context_overhead_ratio": 0.015,
                "control_plane_wall_overhead_ratio": 0.019,
                "default_path_regression_detected": False,
                "cost_telemetry": {
                    "input_tokens": 150000,
                    "output_tokens": 35000,
                    "cache_read_tokens": 95000,
                    "cache_write_tokens": 12000,
                    "cold_cache_tasks": 2,
                    "warm_cache_tasks": 4,
                    "model_and_tool_seconds": 2800.0,
                    "control_seconds": 45.0,
                    "verification_seconds": 110.0,
                    "recovery_seconds": 15.0,
                    "wall_seconds": 3000.0,
                    "human_intervention_count": 0,
                },
            },
            {
                "study_id": "ext-bench-b-v245-vs-rc1",
                "benchmark_name": "public-bench-b",
                "cohort_kind": "external_public_benchmark",
                "comparison_axis": "v245_vs_candidate",
                "baseline_arm_label": "loopx-v2.4.5",
                "treatment_arm_label": "loopx-rc1",
                "model_id": "synthetic-model",
                "host_runtime": "codex-app-server",
                "evaluated_on_target_versions": True,
                "paired_deltas": [0.06, 0.08, 0.07, 0.09, 0.05, 0.10],
                "failed_or_cancelled_count": 0,
                "equal_budget": True,
                "task_native_acceptance_measured": True,
                "cold_warm_cache_measured": True,
                "actual_tokens_measured": True,
                "complete_cost_measured": True,
                "billing_usd": "unknown",
                "control_plane_tool_overhead_ratio": 0.014,
                "control_plane_context_overhead_ratio": 0.021,
                "control_plane_wall_overhead_ratio": 0.022,
                "default_path_regression_detected": False,
            },
            {
                "study_id": "ext-bench-a-ctx-on-vs-off",
                "benchmark_name": "public-bench-a",
                "cohort_kind": "external_public_benchmark",
                "comparison_axis": "context_default_vs_off",
                "baseline_arm_label": "context-off",
                "treatment_arm_label": "context-default",
                "model_id": "synthetic-model",
                "host_runtime": "codex-app-server",
                "evaluated_on_target_versions": True,
                "paired_deltas": [0.04, 0.05, 0.06, 0.05, 0.04, 0.07],
                "failed_or_cancelled_count": 0,
                "equal_budget": True,
                "task_native_acceptance_measured": True,
                "cold_warm_cache_measured": True,
                "actual_tokens_measured": True,
                "complete_cost_measured": True,
                "billing_usd": "unknown",
                "control_plane_tool_overhead_ratio": 0.009,
                "control_plane_context_overhead_ratio": 0.012,
                "control_plane_wall_overhead_ratio": 0.016,
                "default_path_regression_detected": False,
            },
            {
                "study_id": "real-workset-single-vs-team",
                "benchmark_name": "public-long-horizon-workset",
                "cohort_kind": "real_long_horizon_workset",
                "comparison_axis": "single_agent_vs_small_team",
                "baseline_arm_label": "single-agent",
                "treatment_arm_label": "small-team",
                "model_id": "synthetic-model",
                "host_runtime": "codex-app-server",
                "evaluated_on_target_versions": True,
                "paired_deltas": [0.10, 0.12, 0.08, 0.11, 0.09, 0.13],
                "failed_or_cancelled_count": 0,
                "equal_budget": True,
                "task_native_acceptance_measured": True,
                "cold_warm_cache_measured": True,
                "actual_tokens_measured": True,
                "complete_cost_measured": True,
                "billing_usd": "unknown",
                "control_plane_tool_overhead_ratio": 0.018,
                "control_plane_context_overhead_ratio": 0.024,
                "control_plane_wall_overhead_ratio": 0.029,
                "default_path_regression_detected": False,
            },
        ],
    }

    with tempfile.TemporaryDirectory(prefix="loopx-release-guardrail-smoke-") as tmp:
        tmp_dir = Path(tmp)
        pass_path = tmp_dir / "pass.json"
        pass_path.write_text(json.dumps(passing_bundle), encoding="utf-8")
        proc_ok = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.release_guardrail_eval",
                "--input",
                str(pass_path),
                "--fail-on-blocked",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        if proc_ok.returncode != 0:
            sys.stderr.write(proc_ok.stderr)
            return 1
        assert classify_private_text(proc_ok.stdout, categories=TEXT_OWNER_CATEGORIES) is None
        parsed_ok = json.loads(proc_ok.stdout)
        assert parsed_ok["claim_authorizations"]["allowed_for_2_5_release_gate"] is True

        blocked_bundle = dict(passing_bundle, bundle_id="smoke-dev-main-blocked", candidate_status="dev_main_unreleased")
        block_path = tmp_dir / "block.json"
        block_path.write_text(json.dumps(blocked_bundle), encoding="utf-8")
        proc_blk = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.release_guardrail_eval",
                "--input",
                str(block_path),
                "--format",
                "markdown",
                "--fail-on-blocked",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert proc_blk.returncode == 2
        assert classify_private_text(proc_blk.stdout, categories=TEXT_OWNER_CATEGORIES) is None
        assert "BLOCKED" in proc_blk.stdout

    print("benchmark-release-guardrail-eval-smoke: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
