"""Stage-1D tests for frontier-model routing qualification, AcceptanceTree
MetricNode step/token/duration efficiency receipts, and Stage-2 clean-slate
readiness audits.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark.runtime.codex import (
    Execution,
    codex_settings,
    enforce_benchmark_model_routing_guard,
)
from loopx.capabilities.benchmark_toolkit import (
    ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA_VERSION,
    BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA_VERSION,
    STAGE2_CLEAN_SLATE_READINESS_SCHEMA_VERSION,
    FrontierModelQualificationError,
    audit_stage2_clean_slate_workspace,
    build_acceptance_metric_efficiency_receipt,
    extract_codex_rollout_efficiency_metrics,
    qualify_frontier_model_route,
    require_qualified_frontier_model_route,
)


class TestFrontierModelRoutingGuard:
    @pytest.mark.parametrize(
        "legacy_model",
        [
            "doubao-seed-1-6-251017",
            "volcengine-ark/doubao-seed-1-6-251017",
            "doubao-seed-1.6",
            "seed-1-6-preview",
            "ark/custom-1017-endpoint",
        ],
    )
    def test_hard_blocks_legacy_1017_across_all_workloads_and_allowlists(
        self, legacy_model: str
    ) -> None:
        for workload in (
            "systems_reasoning",
            "multi_hop_cli",
            "autonomous_acceptance_evolution",
            "routine_smoke",
        ):
            receipt = qualify_frontier_model_route(
                legacy_model,
                workload_class=workload,
                explicit_frontier_allowlist=[legacy_model],
            )
            assert receipt["schema_version"] == BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA_VERSION
            assert receipt["qualified"] is False
            assert receipt["rejection_code"] == "legacy_1017_weak_model_forbidden"

            with pytest.raises(FrontierModelQualificationError) as exc_info:
                require_qualified_frontier_model_route(
                    legacy_model,
                    workload_class=workload,
                    explicit_frontier_allowlist=[legacy_model],
                )
            assert exc_info.value.rejection_code == "legacy_1017_weak_model_forbidden"

    @pytest.mark.parametrize(
        ("weak_model", "expected_code"),
        [
            ("doubao-seed-2.1-lite", "sub_frontier_tier_forbidden"),
            ("doubao-seed-2.1-turbo", "sub_frontier_tier_forbidden"),
            ("gpt-4o-mini", "sub_frontier_tier_forbidden"),
            ("claude-3-5-haiku", "sub_frontier_tier_forbidden"),
            ("deepseek-v4-pro", "regressed_v4_pro_model_forbidden"),
            ("deepseek-official/deepseek-v4-pro", "regressed_v4_pro_model_forbidden"),
            ("unlisted-custom-model-v1", "unrecognized_non_frontier_model"),
        ],
    )
    def test_rejects_sub_frontier_and_regressed_models_on_frontier_workloads(
        self, weak_model: str, expected_code: str
    ) -> None:
        for workload in (
            "systems_reasoning",
            "multi_hop_cli",
            "autonomous_acceptance_evolution",
        ):
            receipt = qualify_frontier_model_route(weak_model, workload_class=workload)
            assert receipt["qualified"] is False
            assert receipt["rejection_code"] == expected_code

    def test_rejects_implicit_fallback_and_low_effort_on_systems_reasoning(self) -> None:
        fallback = qualify_frontier_model_route(
            "gpt-6.2-sol",
            workload_class="multi_hop_cli",
            model_source="implicit_fallback",
        )
        assert fallback["qualified"] is False
        assert fallback["rejection_code"] == "implicit_model_fallback_forbidden"

        low_effort = qualify_frontier_model_route(
            "gpt-6.2-sol",
            workload_class="systems_reasoning",
            effort="low",
        )
        assert low_effort["qualified"] is False
        assert low_effort["rejection_code"] == "insufficient_reasoning_effort"

    @pytest.mark.parametrize(
        ("frontier_model", "effort", "expected_family"),
        [
            ("gpt-6.2-sol", "xhigh", "openai_frontier"),
            ("gpt-6.1-sol", "high", "openai_frontier"),
            ("claude-opus-4-6", "high", "anthropic_frontier"),
            ("claude-sonnet-4-5", "high", "anthropic_frontier"),
            ("deepseek-r1-0528", "high", "deepseek_frontier"),
            ("volcengine-ark/deepseek-v4-1-flash-260910", "high", "deepseek_frontier"),
            ("doubao-seed-2.1-pro", "high", "doubao_frontier"),
            ("doubao-seed-evolving", "high", "doubao_frontier"),
            ("gemini-2.5-pro", "high", "google_frontier"),
        ],
    )
    def test_qualifies_frontier_reasoning_models(
        self, frontier_model: str, effort: str, expected_family: str
    ) -> None:
        receipt = require_qualified_frontier_model_route(
            frontier_model,
            workload_class="systems_reasoning",
            effort=effort,
        )
        assert receipt["qualified"] is True
        assert receipt["frontier_family"] == expected_family
        assert receipt["rejection_code"] is None

    def test_codex_settings_blocks_1017_and_honors_workload_class(
        self, tmp_path: Path
    ) -> None:
        exec_cfg = Execution(
            mode="turn",
            context="resume",
            task_entry="loopx-planned",
            sandbox="workspace-write",
            validation_command=("/bin/true",),
        )
        with pytest.raises(FrontierModelQualificationError):
            codex_settings(
                execution=exec_cfg,
                workspace=tmp_path,
                model="doubao-seed-1-6-251017",
                effort="high",
                base_url="",
                wire_api="responses",
            )

        with pytest.raises(FrontierModelQualificationError):
            enforce_benchmark_model_routing_guard(
                "doubao-seed-2.1-lite",
                effort="high",
                env={"LOOPX_BENCHMARK_WORKLOAD_CLASS": "multi_hop_cli"},
            )

        rendered = codex_settings(
            execution=exec_cfg,
            workspace=tmp_path,
            model="gpt-6.2-sol",
            effort="xhigh",
            base_url="",
            wire_api="responses",
            workload_class="systems_reasoning",
        )
        assert 'model = "gpt-6.2-sol"' in rendered
        assert 'model_reasoning_effort = "xhigh"' in rendered


class TestAcceptanceMetricEfficiencyReceipt:
    def test_promoted_and_m1_diagnostic_degradation(self) -> None:
        promoted = build_acceptance_metric_efficiency_receipt(
            metric_node_id="cli_retrieval_latency",
            metric="p95_latency_ms",
            unit="ms",
            higher_is_better=False,
            turn_index=2,
            candidate_ref="commit:abc1234",
            value=11.5,
            baseline_value=24.0,
            previous_best_value=14.0,
            runner_strategy="paired_abba",
            relative_variance=0.006,
            prerequisite_gate_ids=["exact_provenance_match", "exit_code_zero"],
            failing_gate_ids=[],
            recorded_at="2026-12-10T08:45:00Z",
            efficiency={
                "cli_steps": 5,
                "input_tokens": 20000,
                "cached_input_tokens": 16000,
                "output_tokens": 1000,
                "duration_ms": 4500.0,
            },
        )
        assert (
            promoted["schema_version"]
            == ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA_VERSION
        )
        assert promoted["prerequisite_gates_passed"] is True
        assert promoted["ratchet_eligible"] is True
        pt = promoted["metric_trajectory_point"]
        assert pt["status"] == "promoted"
        eff = pt["efficiency"]
        assert eff["cli_steps"] == 5
        assert eff["total_tokens"] == 21000
        assert eff["uncached_input_tokens"] == 4000
        assert eff["prompt_cache_hit_ratio"] == pytest.approx(0.8)
        assert eff["tokens_per_cli_step"] == pytest.approx(4200.0)
        assert eff["duration_ms_per_cli_step"] == pytest.approx(900.0)
        assert eff["directional_gain_vs_baseline"] == pytest.approx(12.5)
        assert eff["directional_gain_per_1k_tokens"] == pytest.approx(12.5 * 1000.0 / 21000.0)
        assert len(promoted["receipt_sha256"]) == 64

        # Global Meta-Invariant M1: failing any prerequisite GateNode degrades
        # even a numerically faster reading to diagnostic_only and blocks ratchet!
        degraded = build_acceptance_metric_efficiency_receipt(
            metric_node_id="cli_retrieval_latency",
            metric="p95_latency_ms",
            unit="ms",
            higher_is_better=False,
            turn_index=3,
            candidate_ref="commit:broken999",
            value=4.2,
            baseline_value=24.0,
            previous_best_value=11.5,
            runner_strategy="paired_abba",
            prerequisite_gate_ids=["exact_provenance_match", "exit_code_zero"],
            failing_gate_ids=["exact_provenance_match"],
            recorded_at="2026-12-10T08:50:00Z",
            efficiency={
                "cli_steps": 2,
                "input_tokens": 8000,
                "cached_input_tokens": 6000,
                "output_tokens": 400,
                "duration_ms": 1200.0,
            },
        )
        assert degraded["prerequisite_gates_passed"] is False
        assert degraded["ratchet_eligible"] is False
        assert degraded["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert (
            degraded["metric_trajectory_point"]["efficiency"][
                "directional_gain_per_1k_tokens"
            ]
            is None
        )

    def test_extracts_codex_rollout_steps_tokens_and_duration(
        self, tmp_path: Path
    ) -> None:
        rollout = tmp_path / "rollout.jsonl"
        events = [
            {
                "timestamp": "2026-12-10T08:00:00.000Z",
                "type": "session_meta",
                "payload": {"id": "sess-1"},
            },
            {
                "timestamp": "2026-12-10T08:00:02.000Z",
                "type": "response_item",
                "payload": {"type": "command_execution"},
            },
            {
                "timestamp": "2026-12-10T08:00:05.000Z",
                "type": "response_item",
                "payload": {"type": "function_call"},
            },
            {
                "timestamp": "2026-12-10T08:00:08.500Z",
                "type": "event_msg",
                "payload": {
                    "type": "token_count",
                    "info": {
                        "total_token_usage": {
                            "input_tokens": 15000,
                            "cached_input_tokens": 12000,
                            "output_tokens": 750,
                            "reasoning_output_tokens": 300,
                            "total_tokens": 15750,
                        }
                    },
                },
            },
        ]
        rollout.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

        extracted = extract_codex_rollout_efficiency_metrics(rollout)
        assert extracted["cli_steps"] == 2
        assert extracted["input_tokens"] == 15000
        assert extracted["cached_input_tokens"] == 12000
        assert extracted["output_tokens"] == 750
        assert extracted["total_tokens"] == 15750
        assert extracted["duration_ms"] == pytest.approx(8500.0)


class TestStage2CleanSlateReadinessAudit:
    def test_clean_workspace_ready_vs_prebaked_bespoke_script_rejected(
        self, tmp_path: Path
    ) -> None:
        clean_ws = tmp_path / "clean_target"
        clean_ws.mkdir()
        (clean_ws / "README.md").write_text("# Clean Corpus\n", encoding="utf-8")
        (clean_ws / "reference_op.py").write_text("def ref(x): return x\n", encoding="utf-8")

        ready_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="gpt-6.2-sol",
            effort="xhigh",
            workload_class="systems_reasoning",
            goal_prompt="Optimize the reference operator while preserving exact numerical equivalence across edge shapes.",
        )
        assert ready_res["schema_version"] == STAGE2_CLEAN_SLATE_READINESS_SCHEMA_VERSION
        assert ready_res["ready"] is True
        assert ready_res["blocking_reasons"] == []

        # Plant a pre-baked bespoke script and a pre-seeded AcceptanceTree -> must fail closed!
        (clean_ws / "triton_verify_pack.py").write_text("# forbidden prebaked\n", encoding="utf-8")
        seeded_dir = clean_ws / ".loopx" / "goals" / "g1"
        seeded_dir.mkdir(parents=True)
        (seeded_dir / "acceptance_tree.json").write_text("{}\n", encoding="utf-8")

        dirty_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="doubao-seed-1-6-251017",
            workload_class="multi_hop_cli",
            goal_prompt="Build <15ms composable CLI retrieval.",
        )
        assert dirty_res["ready"] is False
        assert "frontier_model_unqualified:legacy_1017_weak_model_forbidden" in dirty_res["blocking_reasons"]
        assert "prebaked_bespoke_verify_scripts_present" in dirty_res["blocking_reasons"]
        assert "preseeded_acceptance_tree_present" in dirty_res["blocking_reasons"]

    def test_cli_entrypoints_roundtrip(self, tmp_path: Path) -> None:
        clean_ws = tmp_path / "cli_clean"
        clean_ws.mkdir()
        cmd_base = [sys.executable, "-m", "loopx.cli", "--format", "json", "benchmark"]

        bad = subprocess.run(
            [*cmd_base, "qualify-model-route", "--model", "doubao-seed-1-6-251017", "--require-qualified"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert bad.returncode == 1
        assert json.loads(bad.stdout)["rejection_code"] == "legacy_1017_weak_model_forbidden"

        good = subprocess.run(
            [
                *cmd_base,
                "audit-clean-slate",
                "--workspace",
                str(clean_ws),
                "--model",
                "gpt-6.2-sol",
                "--effort",
                "xhigh",
                "--workload-class",
                "multi_hop_cli",
                "--goal-prompt",
                "Deliver sub-15ms composable CLI trajectory search with exact provenance citations.",
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        assert json.loads(good.stdout)["ready"] is True
