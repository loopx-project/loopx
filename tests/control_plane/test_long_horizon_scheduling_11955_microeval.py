"""Contract tests for the deterministic Issue #11955 dual-backend micro-eval harness."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "examples/evaluations/long_horizon_scheduling_11955_microeval.py"


def _load_microeval_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("long_horizon_scheduling_11955_microeval", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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
    assert summary["passed_count"] >= 16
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
    for landed_id in (
        "ts_fourth_sibling_reconsideration_after_retention",
        "ts_restricted_p0_monitor_preemption_skip",
        "sqlite_multi_agent_lane_history_isolation",
        "ts_periodic_review_bound_todo_evidence",
        "ts_stale_peer_watch_and_watch_only_head_preservation",
        "sqlite_monitor_successor_route_conflict_rejection",
    ):
        row = by_id[landed_id]
        assert row["status"] == "passed", row
        assert row["baseline_required"] is True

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


def test_11955_microeval_file_only_selection_excludes_sqlite_execution_and_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Subprocess CLI run with --backends file never emits SQLite rows and stays consistent.
    proc = _run_harness("--backends", "file", "--format", "json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["backends_verified"] == ["file"]
    assert report["summary"]["failed_count"] == 0, report
    assert report["summary"]["total_count"] == 12
    assert report["summary"]["passed_count"] >= 9
    assert all(row["backend"] != "sqlite" for row in report["scenarios"]), report["scenarios"]
    scenario_ids = {row["scenario_id"] for row in report["scenarios"]}
    assert "sqlite_multi_agent_lane_history_isolation" not in scenario_ids
    assert "sqlite_monitor_successor_route_conflict" not in scenario_ids
    assert "ts_thin_turn_due_and_legacy_monitor_visibility" in scenario_ids

    # 2. Direct in-process check verifies _init_goal is never called with provider="sqlite".
    module = _load_microeval_module()
    seen_providers: list[str] = []
    real_init_goal = module._init_goal

    def _recording_init_goal(root: Path, *, provider: str, **kwargs: Any) -> tuple[Path, Path, Path]:
        seen_providers.append(provider)
        result: tuple[Path, Path, Path] = real_init_goal(root, provider=provider, **kwargs)
        return result

    monkeypatch.setattr(module, "_init_goal", _recording_init_goal)
    in_proc = module.run_microeval(backends=("file",))
    assert seen_providers and set(seen_providers) == {"file"}, seen_providers
    assert in_proc["backends_verified"] == ["file"]
    assert in_proc["summary"]["total_count"] == 12
    assert in_proc["summary"]["failed_count"] == 0
    assert all(row["backend"] != "sqlite" for row in in_proc["scenarios"])
