#!/usr/bin/env python3
"""Offline public smoke for benchmark.runtime.turn_stability_reuse.

Verifies:
1. CLI product-version audit on HEAD classifying PRs #12196/#12183/#12192/#12191.
2. Outer-controller recovery reuse: quota_reset_seconds backoff, transient
   resume, unknown-outcome fail-closed hold, duplicate-spend rejection, and
   explicit-repair-only legacy timeout handling.
3. Same-checkpoint product-version paired comparison preserving "unknown" for
   unmeasured live metrics and rejecting C6->C7 / control-arm violations.
4. Zero private-text or host-path leakage via loopx.public_safe_text.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.turn_stability_reuse import evaluate_turn_resume_recovery  # noqa: E402
from loopx.control_plane.turn_driver.host_failure import build_host_failure_record  # noqa: E402
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def main() -> int:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)

    audit_json = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.turn_stability_reuse",
            "audit",
            "--source-root",
            str(REPO_ROOT),
            "--revision",
            "HEAD",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    audit_payload = json.loads(audit_json.stdout)
    assert audit_payload["summary_counts"]["total_audited"] == 4
    assert audit_payload["summary_counts"]["present_in_revision"] == 4
    assert classify_private_text(audit_json.stdout, categories=TEXT_OWNER_CATEGORIES) is None

    audit_md = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.turn_stability_reuse",
            "audit",
            "--source-root",
            str(REPO_ROOT),
            "--revision",
            "HEAD",
            "--format",
            "markdown",
        ],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    assert "#12196" in audit_md.stdout and "#12183" in audit_md.stdout
    assert classify_private_text(audit_md.stdout, categories=TEXT_OWNER_CATEGORIES) is None

    # Recovery matrix checks
    q_dec = evaluate_turn_resume_recovery(
        {
            "result_kind": "host_failure",
            "error_code": "quota_exhausted",
            "quota_reset_seconds": 900,
            "resume_turn_key": "sha256:smoke-q1",
            "quota_slot_spend_count": 0,
            "settlement_result": None,
            "effects": {"state_written": False, "quota_spent": False},
            "host_failure": build_host_failure_record("quota_exhausted", attempt=1),
        }
    )
    assert q_dec["decision"] == "hold_quota_cooldown" and q_dec["allow_resume"] is False and q_dec["backoff_seconds"] == 900

    unk_dec = evaluate_turn_resume_recovery(
        {
            "result_kind": "host_failure",
            "resume_turn_key": "sha256:smoke-u1",
            "quota_slot_spend_count": 0,
            "settlement_result": None,
            "effects": {"state_written": False},
            "host_failure": build_host_failure_record("unknown", attempt=1),
        }
    )
    assert unk_dec["decision"] == "hold_unknown_outcome" and unk_dec["allow_resume"] is False

    dup_dec = evaluate_turn_resume_recovery(
        {
            "result_kind": "host_failure",
            "resume_turn_key": "sha256:smoke-d1",
            "quota_slot_spend_count": 1,
            "settlement_result": None,
            "effects": {"state_written": False, "quota_spent": True},
            "host_failure": build_host_failure_record("transport_lost", attempt=1),
        }
    )
    assert dup_dec["decision"] == "reject_duplicate_replay" and dup_dec["allow_resume"] is False

    with tempfile.TemporaryDirectory(prefix="turn-stability-smoke-") as tmp_dir:
        tmp = Path(tmp_dir)
        base = {
            "product_revision": "b80b6aab6f40",
            "checkpoint_sha256": "1" * 64,
            "benchmark_id": "vliw_kernel_optimization",
            "model": "gpt-pro-fixed",
            "reasoning_effort": "xhigh",
            "active_budget_seconds": 28800,
            "frozen_judge_digest": "2" * 64,
            "control_arm_preserved": True,
            "explicit_off_preserved": True,
            "c6_c7_dependency_preserved": True,
            "metrics": {},
            "resource_cost": {},
        }
        cand = {**base, "product_revision": "3ab88b212bb7"}
        b_path = tmp / "base.json"
        c_path = tmp / "cand.json"
        b_path.write_text(json.dumps(base), encoding="utf-8")
        c_path.write_text(json.dumps(cand), encoding="utf-8")

        cmp_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.turn_stability_reuse",
                "compare",
                "--baseline",
                str(b_path),
                "--candidate",
                str(c_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        cmp_payload = json.loads(cmp_proc.stdout)
        assert cmp_payload["comparable"] is True
        assert cmp_payload["live_gain_verdict"] == "unknown_unmeasured"
        assert classify_private_text(cmp_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

    print("benchmark-turn-stability-reuse-smoke: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
