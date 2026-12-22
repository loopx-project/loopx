"""Contract tests for the deterministic Issue #11955 dual-backend micro-eval harness."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "examples/evaluations/long_horizon_scheduling_11955_microeval.py"


def _run_harness(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_11955_microeval_file_and_sqlite_baseline_invariants_pass() -> None:
    proc = _run_harness("--backends", "file,sqlite", "--format", "json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["schema_version"] == "long_horizon_scheduling_11955_microeval_v0"
    assert report["backends_verified"] == ["file", "sqlite"]
    assert report["token_cost_note"] == "deterministic_offline_zero_llm_tokens"

    summary = report["summary"]
    assert summary["failed_count"] == 0, report
    assert summary["total_count"] == 19
    assert summary["passed_count"] >= 11
    assert summary["total_mis_interruptions"] == 0
    assert summary["total_unchanged_poll_quota_spend"] == 0
    assert summary["replay_idempotency_passed"] is True
    assert summary["total_elapsed_ms"] > 0
    assert summary["max_overdue_burst_surfaced"] == 9
    assert summary["control_plane_payload_bytes"] > 0

    scorecard = report["scorecard"]
    assert scorecard["acceptance_progress"]["total_count"] == 19
    assert scorecard["token_accounting"]["llm_tokens"] == 0
    assert scorecard["token_accounting"]["live_agent_tokens"] is None
    assert scorecard["token_accounting"]["control_plane_payload_bytes"] > 0
    assert scorecard["overdue_visibility"]["max_overdue_burst_surfaced"] == 9
    assert scorecard["mis_interruptions"]["total_mis_interruptions"] == 0
    assert scorecard["replan_and_control_cost"]["unchanged_poll_quota_spend"] == 0
    assert scorecard["evidence_boundaries"]["zero_new_paid_spend"] is True
    assert "live_agent_tokens" in scorecard["evidence_boundaries"]["unknowns"]

    by_id = {row["scenario_id"]: row for row in report["scenarios"]}
    for provider in ("file", "sqlite"):
        for suffix in (
            "overdue_auxiliary_monitor_replay",
            "legacy_next_due_only_monitor_replay",
            "restricted_monitor_denial_p0_protection",
            "material_signal_and_managed_host",
            "nine_overdue_monitors_with_five_watches",
        ):
            row = by_id[f"{provider}_{suffix}"]
            assert row["status"] == "passed", row
            assert row["baseline_required"] is True
    sibling_row = by_id["ts_fourth_sibling_reconsideration_after_retention"]
    assert sibling_row["status"] == "passed", sibling_row
    assert sibling_row["baseline_required"] is True

    # Public-safe output invariant: never leak local absolute paths or file URLs.
    raw = proc.stdout
    for forbidden in ("/Users/", "file://", ".local/"):
        assert forbidden not in raw, f"unexpected private path token {forbidden!r} in output"


def test_11955_microeval_markdown_and_require_all_pass_gate(tmp_path: Path) -> None:
    out_json = tmp_path / "report.json"
    proc = _run_harness(
        "--backends",
        "sqlite",
        "--format",
        "markdown",
        "--output-json",
        str(out_json),
        "--require-all-pass",
    )
    assert "# Issue #11955 Deterministic Micro-Evaluation" in proc.stdout
    assert out_json.exists()
    saved = json.loads(out_json.read_text(encoding="utf-8"))
    summary = saved["summary"]
    if summary["baseline_gap_count"] > 0:
        assert proc.returncode == 1
    else:
        assert proc.returncode == 0
