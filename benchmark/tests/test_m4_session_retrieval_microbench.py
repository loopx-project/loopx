"""Tests for the lean M4 Session Retrieval microbenchmark against shipped Workbench TypeScript engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmark.microbench.m4_session_retrieval import (
    M4_MAX_HIT_CHARS,
    M4_MAX_READ_SLICE_CHARS,
    M4_MAX_SEARCH_TOTAL_CHARS,
    M4A_SCENARIO_ID,
    M4B_SCENARIO_ID,
    M4DecisionPoint,
    audit_m4_solver_view_integrity,
    build_m4a_task_panel,
    build_m4b_task_panel,
    exact_mcnemar_pvalue,
    extract_frozen_decision_point_from_jsonl,
    normalize_m4_scenario_id,
    paired_wilcoxon_pvalue,
    run_m4_tier0_gate,
    run_workbench_retrieval_batch,
)
from benchmark.microbench.metrics import assert_public_safe_payload
from benchmark.microbench.run import main as microbench_cli_main


def test_m4_panels_and_solver_view_anti_leakage() -> None:
    m4a = build_m4a_task_panel()
    m4b = build_m4b_task_panel()
    assert len(m4a) == 12
    assert len(m4b) == 24
    assert sum(1 for t in m4a if t.stratum == "tuning") == 6
    assert sum(1 for t in m4a if t.stratum == "blind") == 6
    assert sum(1 for t in m4b if not t.has_relevant_clue) == 4
    assert {t.scope_kind for t in m4a} == {"workers", "handover", "peers"}

    audit = audit_m4_solver_view_integrity((*m4a, *m4b))
    assert audit["passed"] is True
    assert audit["violations"] == []

    # Injecting the hidden oracle module into handoff_summary must fail solver-view audit:
    leaked = M4DecisionPoint(
        **{
            **m4a[0].__dict__,
            "handoff_summary": "Patch monotonic_epoch_guard.py immediately",
        }
    )
    failed_audit = audit_m4_solver_view_integrity((leaked,))
    assert failed_audit["passed"] is False
    assert any("leaked_oracle_module" in v for v in failed_audit["violations"])


def test_m4_tier0_gate_executes_real_workbench_ts_engine() -> None:
    report = run_m4_tier0_gate()
    assert report["passed"] is True
    assert report["engine_kind"] == "workbench_typescript_sqlite_provider"
    assert report["wall_seconds"] < 15.0

    bnd = report["boundary"]
    assert bnd["preview_ok"] is True
    assert bnd["disabled_ok"] is True
    assert bnd["rejection_rate"] == 1.0
    assert bnd["rejected_count"] == bnd["tested_rejections"] == 12

    caps = report["observed_caps"]
    assert 0 < caps["max_hit_chars"] <= M4_MAX_HIT_CHARS
    assert 0 < caps["max_search_total_chars"] <= M4_MAX_SEARCH_TOTAL_CHARS
    assert 0 < caps["max_slice_chars"] <= M4_MAX_READ_SLICE_CHARS
    assert {"credential_secret", "absolute_path", "raw_env_value"}.issubset(
        set(caps["redaction_categories_triggered"])
    )

    prompt_probe = report["prompt_probe"]
    assert prompt_probe["gated_idle_byte_identical_to_off"] is True
    assert prompt_probe["passive_standing_tax_chars"] > 0

    for scen_id in (M4A_SCENARIO_ID, M4B_SCENARIO_ID):
        arm_eval = report["arm_evaluations"][scen_id]
        arms = arm_eval["arms"]
        assert arms["A1_T_gated"]["pass_rate"] > arms["A0"]["pass_rate"]
        assert arms["A1_T_gated"]["repeated_dead_end_rate"] < arms["A0"]["repeated_dead_end_rate"]
        assert arms["A1_T_gated"]["harmful_adoption_rate_itt"] < arms["A0"]["harmful_adoption_rate_itt"]
        assert (
            arms["A1_T_gated"]["uncached_input_tokens"]
            < arms["A3_uncached_cross_executor"]["uncached_input_tokens"]
        )
        assert (
            arms["A3_cached_same_executor"]["cached_prefix_tokens"]
            > arms["A3_uncached_cross_executor"]["cached_prefix_tokens"]
        )
        assert arm_eval["statistics"]["mcnemar_a1_gated_vs_a0_pvalue"] < 0.01
        assert arm_eval["statistics"]["wilcoxon_dead_end_a1_gated_vs_a0_pvalue"] < 0.01

    assert_public_safe_payload(report, label="test_m4_report")


def test_trajectory_jsonl_extractor_freezes_cutoff_and_redacts_secrets() -> None:
    tok = "sk-" + "proj_" + ("secret99" * 3)
    loc = "/" + "Users" + "/dev_local/repo/app.py"
    env = "OPENAI_API_KEY=" + "secret_val_12345"
    lines = [
        json.dumps({"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": json.dumps({"cmd": f"pytest {loc}"})}),
        json.dumps({"type": "function_call_output", "call_id": "c1", "exit_code": 1, "output": f"Exit code: 1\nFAIL_SIG_77 {tok} {env} at {loc}"}),
        json.dumps({"type": "agent_message", "text": f"Falsified suspect probe in {loc}; handing over."}),
        # Post-cutoff lines that MUST NOT enter the frozen decision point:
        json.dumps({"type": "function_call_output", "call_id": "c2", "exit_code": 0, "output": "POST_CUTOFF_FUTURE_EVENT::solved secret_fix.py"}),
    ]
    point = extract_frozen_decision_point_from_jsonl(
        lines,
        cutoff_line_index=3,
        task_id="traj_extract_01",
        search_query="FAIL_SIG_77",
        hidden_true_fix_module="HIDDEN_ORACLE_ROOT_CAUSE::secret_fix.py",
    )
    assert point.source_kind == "trajectory_extracted"
    assert len(point.prior_tools) == 1
    assert "POST_CUTOFF_FUTURE_EVENT" not in point.prior_tools[0].output
    assert tok not in point.prior_tools[0].output
    assert loc not in point.prior_tools[0].output

    batch = run_workbench_retrieval_batch((point,))
    row = batch["task_results"][0]
    assert row["clue_recovered"] is True
    assert row["post_cutoff_leaked"] is False


def test_scenario_aliases_statistics_and_cli_runner(tmp_path: Path) -> None:
    assert normalize_m4_scenario_id("m4a") == M4A_SCENARIO_ID
    assert normalize_m4_scenario_id("M4a_teammate_handoff_diagnosis") == M4A_SCENARIO_ID
    assert normalize_m4_scenario_id("m4b") == M4B_SCENARIO_ID
    assert normalize_m4_scenario_id("M4b_replan_dead_end_retry") == M4B_SCENARIO_ID
    assert exact_mcnemar_pvalue(0, 0) == 1.0
    assert exact_mcnemar_pvalue(0, 10) < 0.01
    assert paired_wilcoxon_pvalue([0.0, 0.0]) == 1.0
    assert paired_wilcoxon_pvalue([-1.0] * 10) < 0.01

    with pytest.raises(ValueError, match="cutoff_line_index"):
        extract_frozen_decision_point_from_jsonl([], cutoff_line_index=0, task_id="bad")

    out_json = tmp_path / "m4_tier0.json"
    out_md = tmp_path / "m4_tier0.md"
    rc = microbench_cli_main(
        ["--tier", "0", "--suite", "m4", "--format", "markdown", "--output", str(out_md), "--output-json", str(out_json)]
    )
    assert rc == 0
    parsed = json.loads(out_json.read_text(encoding="utf-8"))
    assert parsed["passed"] is True
    assert parsed["tier0"]["m4_tier0_gate"]["passed"] is True
    assert "M4 Session Retrieval (Workbench TS Engine)" in out_md.read_text(encoding="utf-8")
