"""Stage-1D tests for frontier-model routing qualification, AcceptanceTree
MetricNode step/token/duration efficiency receipts, and Stage-2 clean-slate
readiness audits.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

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

FRONTIER_WORKLOADS = (
    "systems_reasoning",
    "multi_hop_cli",
    "autonomous_acceptance_evolution",
)


def _create_verified_stage1_control_plane_fixture(root: Path) -> Path:
    """Create a minimal synthetic control-plane directory exporting verified Stage-1 modules."""
    cp = root / "synthetic_control_plane"
    (cp / "goals").mkdir(parents=True)
    (cp / "verify_tree").mkdir(parents=True)
    (cp / "capabilities").mkdir(parents=True)
    (cp / "goals" / "acceptance_tree.ts").write_text(
        'export const GOAL_ACCEPTANCE_TREE_SCHEMA = "loopx_goal_acceptance_tree_v0";\n'
        "export function normalizeGateNode(x: unknown): unknown { return x; }\n",
        encoding="utf-8",
    )
    (cp / "verify_tree" / "leaf_runner.ts").write_text(
        "export function runPairedAbbaLeaf(x: unknown): unknown { return x; }\n"
        "export function freezeOutOfTreeSealedHoldout(x: unknown): unknown { return x; }\n",
        encoding="utf-8",
    )
    (cp / "capabilities" / "benchmark_frontier_qualification.ts").write_text(
        "export function buildAcceptanceMetricEfficiencyReceipt(x: unknown): unknown { return x; }\n",
        encoding="utf-8",
    )
    return cp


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
        for workload in (*FRONTIER_WORKLOADS, "routine_smoke"):
            receipt = qualify_frontier_model_route(
                legacy_model,
                workload_class=workload,
                effort="xhigh",
                explicit_frontier_allowlist=[legacy_model],
            )
            assert receipt["schema_version"] == BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA_VERSION
            assert receipt["qualified"] is False
            assert receipt["rejection_code"] == "legacy_1017_weak_model_forbidden"

            with pytest.raises(FrontierModelQualificationError) as exc_info:
                require_qualified_frontier_model_route(
                    legacy_model,
                    workload_class=workload,
                    effort="xhigh",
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
            ("google-ai-ultra/gemini-3.5-flash-lite", "sub_frontier_tier_forbidden"),
            ("google-ai-ultra/gemini-3.5-flash", "sub_frontier_tier_forbidden"),
            ("google-ai-ultra/gemini-4-flash", "sub_frontier_tier_forbidden"),
            ("gemini-2.5-flash", "sub_frontier_tier_forbidden"),
            ("deepseek-v4-pro", "regressed_v4_pro_model_forbidden"),
            ("deepseek-official/deepseek-v4-pro", "regressed_v4_pro_model_forbidden"),
            ("gpt-6.3-astra-mini", "sub_frontier_tier_forbidden"),
            ("gpt-6.3-luna", "unrecognized_non_frontier_model"),
            ("gpt-6.03-astra", "unrecognized_non_frontier_model"),
            ("gpt-16.3-astra", "unrecognized_non_frontier_model"),
            ("gpt-6.3-astra-unlisted", "unrecognized_non_frontier_model"),
            ("unlisted-custom-model-v1", "unrecognized_non_frontier_model"),
        ],
    )
    def test_rejects_sub_frontier_and_regressed_models_on_frontier_workloads(
        self, weak_model: str, expected_code: str
    ) -> None:
        for workload in FRONTIER_WORKLOADS:
            receipt = qualify_frontier_model_route(
                weak_model,
                workload_class=workload,
                effort="high",
            )
            assert receipt["qualified"] is False
            assert receipt["rejection_code"] == expected_code

    @pytest.mark.parametrize("workload", FRONTIER_WORKLOADS)
    def test_uniform_high_reasoning_effort_across_all_three_frontier_workloads(
        self, workload: str
    ) -> None:
        missing = qualify_frontier_model_route(
            "gpt-6.2-sol",
            workload_class=workload,
            effort=None,
        )
        assert missing["qualified"] is False
        assert missing["rejection_code"] == "missing_frontier_reasoning_effort"

        for bad_effort in ("minimal", "low", "medium"):
            low = qualify_frontier_model_route(
                "gpt-6.2-sol",
                workload_class=workload,
                effort=bad_effort,
            )
            assert low["qualified"] is False
            assert low["rejection_code"] == "insufficient_reasoning_effort"

        for good_effort in ("high", "xhigh"):
            ok = require_qualified_frontier_model_route(
                "gpt-6.2-sol",
                workload_class=workload,
                effort=good_effort,
            )
            assert ok["qualified"] is True
            assert ok["frontier_family"] == "openai_frontier"

    def test_rejects_implicit_fallback(self) -> None:
        fallback = qualify_frontier_model_route(
            "gpt-6.2-sol",
            workload_class="multi_hop_cli",
            model_source="implicit_fallback",
            effort="xhigh",
        )
        assert fallback["qualified"] is False
        assert fallback["rejection_code"] == "implicit_model_fallback_forbidden"

    @pytest.mark.parametrize(
        ("frontier_model", "effort", "expected_family"),
        [
            ("gpt-6.3-astra", "high", "openai_frontier"),
            ("openai/gpt-6.3-astra", "high", "openai_frontier"),
            # Synthetic versions exercise family matching without a live provider.
            ("gpt-6.42-astra", "high", "openai_frontier"),
            ("gpt-6.42-sol", "high", "openai_frontier"),
            ("gpt-6-astra", "high", "openai_frontier"),
            ("gpt-6-sol", "high", "openai_frontier"),
            ("gpt-6.2-sol", "xhigh", "openai_frontier"),
            ("gpt-6.1-sol", "high", "openai_frontier"),
            ("claude-opus-4-6", "high", "anthropic_frontier"),
            ("claude-sonnet-4-5", "high", "anthropic_frontier"),
            ("deepseek-r1-0528", "high", "deepseek_frontier"),
            ("volcengine-ark/deepseek-v4-1-flash-260910", "high", "deepseek_frontier"),
            ("doubao-seed-2.1-pro", "high", "doubao_frontier"),
            ("doubao-seed-evolving", "high", "doubao_frontier"),
            ("gemini-2.5-pro", "high", "google_frontier"),
            ("google-ai-ultra/gemini-4-carbon", "high", "google_frontier"),
            ("google-ai-ultra/gemini-4-hydrogen", "high", "google_frontier"),
            ("google-ai-ultra/gemini-4-neon", "high", "google_frontier"),
        ],
    )
    def test_qualifies_frontier_reasoning_models(
        self, frontier_model: str, effort: str, expected_family: str
    ) -> None:
        for workload in FRONTIER_WORKLOADS:
            receipt = require_qualified_frontier_model_route(
                frontier_model,
                workload_class=workload,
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

        with pytest.raises(FrontierModelQualificationError) as low_exc:
            codex_settings(
                execution=exec_cfg,
                workspace=tmp_path,
                model="gpt-6.2-sol",
                effort="low",
                base_url="",
                wire_api="responses",
                workload_class="multi_hop_cli",
            )
        assert low_exc.value.rejection_code == "insufficient_reasoning_effort"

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
    def test_four_way_m1_gate_matrix_missing_failed_mismatched_and_verified_pass(
        self,
    ) -> None:
        common_kwargs = {
            "metric_node_id": "cli_retrieval_latency",
            "metric": "p95_latency_ms",
            "unit": "ms",
            "higher_is_better": False,
            "turn_index": 2,
            "candidate_ref": "commit:abc1234",
            "acceptance_basis_ref": "basis:tree-sha256-v1",
            "value": 11.5,
            "baseline_value": 24.0,
            "previous_best_value": 14.0,
            "runner_strategy": "paired_abba",
            "relative_variance": 0.006,
            "prerequisite_gate_ids": ["gate.oracle", "exit_code_zero"],
            "recorded_at": "2026-12-10T08:45:00Z",
            "efficiency": {
                "cli_steps": 5,
                "input_tokens": 20000,
                "cached_input_tokens": 16000,
                "output_tokens": 1000,
                "duration_ms": 4500.0,
            },
        }

        # 1. Missing / unevaluated prerequisite gate (evaluation has not returned yet):
        missing_gate = build_acceptance_metric_efficiency_receipt(**common_kwargs)
        assert missing_gate["prerequisite_gates_passed"] is False
        assert missing_gate["ratchet_eligible"] is False
        assert missing_gate["missing_or_unverified_gate_ids"] == [
            "gate.oracle",
            "exit_code_zero",
        ]
        assert missing_gate["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert (
            missing_gate["metric_trajectory_point"]["efficiency"][
                "directional_gain_per_1k_tokens"
            ]
            is None
        )

        # 2. Explicitly failed prerequisite gate:
        failed_gate = build_acceptance_metric_efficiency_receipt(
            **common_kwargs,
            failing_gate_ids=["gate.oracle"],
            gate_evaluations=[
                {
                    "gate_id": "exit_code_zero",
                    "verdict": "passed",
                    "candidate_ref": "commit:abc1234",
                    "acceptance_basis_ref": "basis:tree-sha256-v1",
                }
            ],
        )
        assert failed_gate["prerequisite_gates_passed"] is False
        assert failed_gate["ratchet_eligible"] is False
        assert failed_gate["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert failed_gate["metric_trajectory_point"]["failing_gate_ids"] == ["gate.oracle"]

        # 3. Mismatched candidate_ref or acceptance_basis_ref on passed gate receipts:
        mismatched_gate = build_acceptance_metric_efficiency_receipt(
            **common_kwargs,
            gate_evaluations=[
                {
                    "gate_id": "gate.oracle",
                    "verdict": "passed",
                    "candidate_ref": "commit:stale000",
                    "acceptance_basis_ref": "basis:tree-sha256-v1",
                },
                {
                    "gate_id": "exit_code_zero",
                    "verdict": "passed",
                    "candidate_ref": "commit:abc1234",
                    "acceptance_basis_ref": "basis:old-tree-v0",
                },
            ],
        )
        assert mismatched_gate["prerequisite_gates_passed"] is False
        assert mismatched_gate["ratchet_eligible"] is False
        assert mismatched_gate["mismatched_gate_ids"] == ["gate.oracle", "exit_code_zero"]
        assert mismatched_gate["metric_trajectory_point"]["status"] == "diagnostic_only"

        # 4. Complete passing evidence for the current candidate and current acceptance basis:
        promoted = build_acceptance_metric_efficiency_receipt(
            **common_kwargs,
            gate_evaluations=[
                {
                    "gate_id": "gate.oracle",
                    "verdict": "passed",
                    "candidate_ref": "commit:abc1234",
                    "acceptance_basis_ref": "basis:tree-sha256-v1",
                },
                {
                    "gate_id": "exit_code_zero",
                    "verdict": "passed",
                    "candidate_ref": "commit:abc1234",
                    "acceptance_basis_ref": "basis:tree-sha256-v1",
                },
            ],
        )
        assert (
            promoted["schema_version"]
            == ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA_VERSION
        )
        assert promoted["prerequisite_gates_passed"] is True
        assert promoted["ratchet_eligible"] is True
        assert promoted["verified_passed_gate_ids"] == ["gate.oracle", "exit_code_zero"]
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
        assert eff["directional_gain_per_1k_tokens"] == pytest.approx(
            12.5 * 1000.0 / 21000.0
        )
        assert len(promoted["receipt_sha256"]) == 64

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

    def test_extracts_pi_session_rollout_steps_normalized_cache_tokens_and_duration(
        self, tmp_path: Path
    ) -> None:
        pi_rollout = tmp_path / "pi-session.jsonl"
        events = [
            {
                "type": "session",
                "id": "pi-sess-1",
                "timestamp": "2026-12-10T15:00:00.000Z",
                "cwd": "/tmp/clean",
            },
            {
                "type": "message",
                "id": "msg-user-1",
                "timestamp": "2026-12-10T15:00:01.000Z",
                "message": {"role": "user", "content": "Run benchmark probe"},
            },
            {
                "type": "message",
                "id": "msg-asst-1",
                "timestamp": "2026-12-10T15:00:04.250Z",
                "message": {
                    "role": "assistant",
                    "responseId": "resp-1",
                    "provider": "google-ai-ultra",
                    "model": "gemini-4-carbon",
                    "durationMs": 3100,
                    "content": [
                        {"type": "thinking", "thinking": "Inspecting workspace"},
                        {"type": "toolCall", "id": "tc-1", "name": "bash", "arguments": {}},
                        {"type": "toolCall", "id": "tc-2", "name": "read", "arguments": {}},
                    ],
                    "usage": {
                        "input": 2000,
                        "cacheRead": 8000,
                        "cacheWrite": 1000,
                        "output": 400,
                        "reasoning": 150,
                        "totalTokens": 11400,
                    },
                },
            },
            {
                "type": "message",
                "id": "msg-asst-2",
                "timestamp": "2026-12-10T15:00:07.500Z",
                "message": {
                    "role": "assistant",
                    "responseId": "resp-2",
                    "provider": "google-ai-ultra",
                    "model": "gemini-4-carbon",
                    "durationMs": 2800,
                    "content": [
                        {"type": "toolCall", "id": "tc-3", "name": "bash", "arguments": {}},
                        {"type": "text", "text": "Done."},
                    ],
                    "usage": {
                        "input": 1500,
                        "cacheRead": 10500,
                        "cacheWrite": 0,
                        "output": 300,
                        "reasoning": 100,
                        "totalTokens": 12300,
                    },
                },
            },
        ]
        pi_rollout.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

        extracted = extract_codex_rollout_efficiency_metrics(pi_rollout)
        assert extracted["cli_steps"] == 3
        # Normalized input = (2000+8000+1000) + (1500+10500+0) = 23000
        assert extracted["input_tokens"] == 23000
        assert extracted["cached_input_tokens"] == 18500
        assert extracted["cache_write_input_tokens"] == 1000
        assert extracted["output_tokens"] == 700
        assert extracted["reasoning_output_tokens"] == 250
        assert extracted["total_tokens"] == 23700
        assert extracted["duration_ms"] == pytest.approx(7500.0)

    def test_distinguishes_absent_prerequisite_inventory_from_verified_empty_or_tree_inventory(
        self, tmp_path: Path
    ) -> None:
        base_kwargs = {
            "metric_node_id": "m_speedup",
            "metric": "speedup",
            "unit": "x",
            "higher_is_better": True,
            "turn_index": 1,
            "candidate_ref": "commit:cand1",
            "acceptance_basis_ref": "basis:digest1",
            "value": 1.35,
            "baseline_value": 1.0,
            "previous_best_value": 1.1,
            "recorded_at": "2026-12-10T21:00:00Z",
            "efficiency": {
                "cli_steps": 3,
                "input_tokens": 5000,
                "cached_input_tokens": 4000,
                "output_tokens": 250,
                "duration_ms": 1200.0,
            },
        }

        # 1. Omitted prerequisite inventory stays diagnostic_only (never vacuously promoted):
        absent = build_acceptance_metric_efficiency_receipt(**base_kwargs)
        assert absent["prerequisite_inventory_state"] == "unverified"
        assert "prerequisite_gate_inventory_unverified" in absent["gate_hold_reasons"]
        assert absent["prerequisite_gates_passed"] is False
        assert absent["ratchet_eligible"] is False
        assert absent["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert (
            absent["metric_trajectory_point"]["efficiency"][
                "directional_gain_per_1k_tokens"
            ]
            is None
        )

        # 2. Explicitly attested empty prerequisite inventory promotes cleanly:
        verified_empty = build_acceptance_metric_efficiency_receipt(
            **base_kwargs,
            no_prerequisite_gates=True,
        )
        assert verified_empty["prerequisite_inventory_state"] == "verified_empty"
        assert verified_empty["prerequisite_gates_passed"] is True
        assert verified_empty["ratchet_eligible"] is True
        assert verified_empty["metric_trajectory_point"]["status"] == "promoted"

        # 3. Contradictory no_prerequisite_gates + non-empty prerequisite_gate_ids fails closed:
        with pytest.raises(ValueError, match="no_prerequisite_gates"):
            build_acceptance_metric_efficiency_receipt(
                **base_kwargs,
                prerequisite_gate_ids=["gate.oracle"],
                no_prerequisite_gates=True,
            )

        # 4. AcceptanceTree JSON supplies authoritative non-empty & empty prerequisite inventories,
        # and an unverified/failed GateNode belonging solely to another MetricNode does NOT suppress
        # a MetricNode whose own prerequisite GateNodes have passed:
        tree_file = tmp_path / "acceptance_tree.json"
        tree_doc = {
            "schema_version": "loopx_goal_acceptance_tree_v0",
            "goal_id": "g-bench",
            "digest": "basis:digest1",
            "gates": [
                {
                    "id": "gate.oracle",
                    "kind": "gate",
                    "verdict": "passed",
                    "verified_candidate_ref": "commit:cand1",
                    "verified_basis_digest": "basis:digest1",
                },
                {
                    "id": "gate.memory_oracle",
                    "kind": "gate",
                    "verdict": "unverified",
                    "verified_candidate_ref": None,
                    "verified_basis_digest": None,
                },
            ],
            "metrics": [
                {
                    "id": "m_speedup",
                    "kind": "metric",
                    "prerequisite_gate_ids": ["gate.oracle"],
                },
                {
                    "id": "m_memory",
                    "kind": "metric",
                    "prerequisite_gate_ids": ["gate.memory_oracle"],
                },
                {
                    "id": "m_raw_throughput",
                    "kind": "metric",
                    "prerequisite_gate_ids": [],
                },
            ],
        }
        tree_file.write_text(json.dumps(tree_doc), encoding="utf-8")

        from_tree_promoted = build_acceptance_metric_efficiency_receipt(
            **base_kwargs,
            acceptance_tree_path=tree_file,
        )
        assert from_tree_promoted["prerequisite_inventory_state"] == "verified_non_empty"
        assert from_tree_promoted["verified_passed_gate_ids"] == ["gate.oracle"]
        assert from_tree_promoted["missing_or_unverified_gate_ids"] == []
        assert from_tree_promoted["non_prerequisite_gate_diagnostics"] == [
            {
                "gate_id": "gate.memory_oracle",
                "verdict": "unverified",
                "candidate_ref": None,
                "acceptance_basis_ref": None,
            }
        ]
        assert from_tree_promoted["ratchet_eligible"] is True
        assert from_tree_promoted["metric_trajectory_point"]["status"] == "promoted"

        # Sibling MetricNode on the exact same AcceptanceTree stays diagnostic_only because its own gate is unverified:
        sibling_memory = build_acceptance_metric_efficiency_receipt(
            **{**base_kwargs, "metric_node_id": "m_memory"},
            acceptance_tree_path=tree_file,
        )
        assert sibling_memory["prerequisite_inventory_state"] == "verified_non_empty"
        assert sibling_memory["missing_or_unverified_gate_ids"] == ["gate.memory_oracle"]
        assert sibling_memory["ratchet_eligible"] is False
        assert sibling_memory["metric_trajectory_point"]["status"] == "diagnostic_only"

        # Empty prerequisite_gate_ids confirmed directly by AcceptanceTree also promotes despite unverified sibling gate:
        empty_in_tree_kwargs = {**base_kwargs, "metric_node_id": "m_raw_throughput"}
        from_tree_empty = build_acceptance_metric_efficiency_receipt(
            **empty_in_tree_kwargs,
            acceptance_tree_path=tree_file,
        )
        assert from_tree_empty["prerequisite_inventory_state"] == "verified_empty"
        assert from_tree_empty["ratchet_eligible"] is True
        assert from_tree_empty["metric_trajectory_point"]["status"] == "promoted"

        # Missing MetricNode in AcceptanceTree stays unverified / diagnostic_only:
        unknown_node_kwargs = {**base_kwargs, "metric_node_id": "m_unlisted"}
        from_tree_missing = build_acceptance_metric_efficiency_receipt(
            **unknown_node_kwargs,
            acceptance_tree_path=tree_file,
        )
        assert from_tree_missing["prerequisite_inventory_state"] == "unverified"
        assert from_tree_missing["ratchet_eligible"] is False
        assert from_tree_missing["metric_trajectory_point"]["status"] == "diagnostic_only"


class TestStage2CleanSlateReadinessAudit:
    def test_blocks_when_runtime_lacks_stage1_primitives_while_reporting_workspace_clean(
        self, tmp_path: Path
    ) -> None:
        clean_ws = tmp_path / "clean_target"
        clean_ws.mkdir()
        (clean_ws / "README.md").write_text("# Clean Corpus\n", encoding="utf-8")

        unmerged_cp = tmp_path / "unmerged_control_plane"
        (unmerged_cp / "capabilities").mkdir(parents=True)
        (unmerged_cp / "capabilities" / "benchmark_frontier_qualification.ts").write_text(
            "export function buildAcceptanceMetricEfficiencyReceipt(x: unknown): unknown { return x; }\n",
            encoding="utf-8",
        )

        blocked_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="gpt-6.2-sol",
            effort="xhigh",
            workload_class="systems_reasoning",
            goal_prompt="Optimize the reference operator while preserving exact numerical equivalence across edge shapes.",
            runtime_control_plane_root=unmerged_cp,
        )
        assert blocked_res["schema_version"] == STAGE2_CLEAN_SLATE_READINESS_SCHEMA_VERSION
        assert blocked_res["workspace_clean"] is True
        assert blocked_res["stage1_primitives_ready"] is False
        assert blocked_res["ready"] is False
        assert "stage1_primitive_missing:acceptance_tree_fusion" in blocked_res["blocking_reasons"]
        assert "stage1_primitive_missing:paired_abba_runner" in blocked_res["blocking_reasons"]
        assert "stage1_primitive_missing:out_of_tree_holdout_seal" in blocked_res["blocking_reasons"]

        # Unknown primitive state also blocks readiness:
        unknown_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="gpt-6.2-sol",
            effort="xhigh",
            workload_class="systems_reasoning",
            goal_prompt="Optimize the reference operator.",
            stage1_primitives={
                "acceptance_tree_fusion": "unknown",
                "paired_abba_runner": "verified",
                "out_of_tree_holdout_seal": "verified",
                "metric_efficiency_receipt": "verified",
            },
        )
        assert unknown_res["workspace_clean"] is True
        assert unknown_res["stage1_primitives_ready"] is False
        assert unknown_res["ready"] is False
        assert "stage1_primitive_unknown:acceptance_tree_fusion" in unknown_res["blocking_reasons"]

        # Verified Stage-1 runtime + clean workspace -> ready=True:
        verified_cp = _create_verified_stage1_control_plane_fixture(tmp_path)
        ready_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="gpt-6.2-sol",
            effort="xhigh",
            workload_class="systems_reasoning",
            goal_prompt="Optimize the reference operator while preserving exact numerical equivalence across edge shapes.",
            runtime_control_plane_root=verified_cp,
        )
        assert ready_res["workspace_clean"] is True
        assert ready_res["stage1_primitives_ready"] is True
        assert ready_res["ready"] is True
        assert ready_res["blocking_reasons"] == []

        # Also accepts Stage-1C standalone leaf modules (`paired_abba.ts` + `out_of_tree_seal.ts`):
        stage1c_cp = tmp_path / "stage1c_control_plane"
        (stage1c_cp / "goals").mkdir(parents=True)
        (stage1c_cp / "verify_tree").mkdir(parents=True)
        (stage1c_cp / "capabilities").mkdir(parents=True)
        (stage1c_cp / "goals" / "acceptance_tree.ts").write_text(
            'export const GOAL_ACCEPTANCE_TREE_SCHEMA = "loopx_goal_acceptance_tree_v0";\n'
            "export function normalizeGateNode(x: unknown): unknown { return x; }\n",
            encoding="utf-8",
        )
        (stage1c_cp / "verify_tree" / "paired_abba.ts").write_text(
            "export function runAdaptivePairedLeaf(x: unknown): unknown { return x; }\n",
            encoding="utf-8",
        )
        (stage1c_cp / "verify_tree" / "out_of_tree_seal.ts").write_text(
            "export function freezeOutOfTreeSeal(x: unknown): unknown { return x; }\n",
            encoding="utf-8",
        )
        (stage1c_cp / "capabilities" / "benchmark_frontier_qualification.ts").write_text(
            "export function buildAcceptanceMetricEfficiencyReceipt(x: unknown): unknown { return x; }\n",
            encoding="utf-8",
        )
        stage1c_ready = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="google-ai-ultra/gemini-4-carbon",
            effort="high",
            workload_class="multi_hop_cli",
            goal_prompt="Deliver sub-15ms composable CLI trajectory search with exact provenance citations.",
            runtime_control_plane_root=stage1c_cp,
        )
        assert stage1c_ready["workspace_clean"] is True
        assert stage1c_ready["stage1_primitives_ready"] is True
        assert stage1c_ready["ready"] is True
        assert stage1c_ready["blocking_reasons"] == []

        # Dirty workspace with verified Stage-1 runtime -> workspace_clean=False, ready=False:
        (clean_ws / "triton_verify_pack.py").write_text("# forbidden prebaked\n", encoding="utf-8")
        seeded_dir = clean_ws / ".loopx" / "goals" / "g1"
        seeded_dir.mkdir(parents=True)
        (seeded_dir / "acceptance_tree.json").write_text("{}\n", encoding="utf-8")

        dirty_res = audit_stage2_clean_slate_workspace(
            workspace=clean_ws,
            model_id="doubao-seed-1-6-251017",
            effort="high",
            workload_class="multi_hop_cli",
            goal_prompt="Build <15ms composable CLI retrieval.",
            runtime_control_plane_root=verified_cp,
        )
        assert dirty_res["workspace_clean"] is False
        assert dirty_res["stage1_primitives_ready"] is True
        assert dirty_res["ready"] is False
        assert "frontier_model_unqualified:legacy_1017_weak_model_forbidden" in dirty_res["blocking_reasons"]
        assert "prebaked_bespoke_verify_scripts_present" in dirty_res["blocking_reasons"]
        assert "preseeded_acceptance_tree_present" in dirty_res["blocking_reasons"]

    def test_cli_entrypoints_roundtrip(self, tmp_path: Path) -> None:
        clean_ws = tmp_path / "cli_clean"
        clean_ws.mkdir()
        unmerged_cp = tmp_path / "cli_unmerged_cp"
        unmerged_cp.mkdir()
        verified_cp = _create_verified_stage1_control_plane_fixture(tmp_path)
        cmd_base = [sys.executable, "-m", "loopx.cli", "--format", "json", "benchmark"]

        # 1. CLI blocks low and missing effort uniformly across all 3 frontier workloads:
        for workload in FRONTIER_WORKLOADS:
            low_cli = subprocess.run(
                [
                    *cmd_base,
                    "qualify-model-route",
                    "--model",
                    "gpt-6.2-sol",
                    "--workload-class",
                    workload,
                    "--effort",
                    "low",
                    "--require-qualified",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            assert low_cli.returncode == 1
            assert json.loads(low_cli.stdout)["rejection_code"] == "insufficient_reasoning_effort"

            no_effort_cli = subprocess.run(
                [
                    *cmd_base,
                    "qualify-model-route",
                    "--model",
                    "gpt-6.2-sol",
                    "--workload-class",
                    workload,
                    "--require-qualified",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            assert no_effort_cli.returncode == 1
            assert json.loads(no_effort_cli.stdout)["rejection_code"] == "missing_frontier_reasoning_effort"

        # 2. CLI metric-efficiency-receipt keeps absent prerequisite inventory AND unevaluated gate diagnostic_only,
        # while promoting verified empty (--no-prerequisite-gates) or complete passed gate match:
        absent_inventory_cli = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m1",
                "--metric",
                "speedup",
                "--unit",
                "x",
                "--higher-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--acceptance-basis-ref",
                "basis:1",
                "--value",
                "1.5",
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        absent_payload = json.loads(absent_inventory_cli.stdout)
        assert absent_payload["prerequisite_inventory_state"] == "unverified"
        assert "prerequisite_gate_inventory_unverified" in absent_payload["gate_hold_reasons"]
        assert absent_payload["ratchet_eligible"] is False
        assert absent_payload["metric_trajectory_point"]["status"] == "diagnostic_only"

        verified_empty_cli = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m1",
                "--metric",
                "speedup",
                "--unit",
                "x",
                "--higher-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--acceptance-basis-ref",
                "basis:1",
                "--value",
                "1.5",
                "--no-prerequisite-gates",
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        verified_empty_payload = json.loads(verified_empty_cli.stdout)
        assert verified_empty_payload["prerequisite_inventory_state"] == "verified_empty"
        assert verified_empty_payload["ratchet_eligible"] is True
        assert verified_empty_payload["metric_trajectory_point"]["status"] == "promoted"

        unevaluated_cli = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m1",
                "--metric",
                "speedup",
                "--unit",
                "x",
                "--higher-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--acceptance-basis-ref",
                "basis:1",
                "--value",
                "1.5",
                "--prerequisite-gate-id",
                "gate.oracle",
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        uneval_payload = json.loads(unevaluated_cli.stdout)
        assert uneval_payload["ratchet_eligible"] is False
        assert uneval_payload["metric_trajectory_point"]["status"] == "diagnostic_only"

        promoted_cli = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m1",
                "--metric",
                "speedup",
                "--unit",
                "x",
                "--higher-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--acceptance-basis-ref",
                "basis:1",
                "--value",
                "1.5",
                "--prerequisite-gate-id",
                "gate.oracle",
                "--passed-gate-id",
                "gate.oracle",
                "--gate-candidate-ref",
                "cand:1",
                "--gate-acceptance-basis-ref",
                "basis:1",
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        prom_payload = json.loads(promoted_cli.stdout)
        assert prom_payload["ratchet_eligible"] is True
        assert prom_payload["metric_trajectory_point"]["status"] == "promoted"

        # Same multi-MetricNode AcceptanceTree via CLI: m_latency promotes while m_memory stays diagnostic_only:
        shared_tree = tmp_path / "shared_cli_tree.json"
        shared_tree.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_goal_acceptance_tree_v0",
                    "goal_id": "g-cli",
                    "digest": "basis:shared1",
                    "gates": [
                        {
                            "id": "gate.oracle",
                            "kind": "gate",
                            "verdict": "passed",
                            "verified_candidate_ref": "cand:1",
                            "verified_basis_digest": "basis:shared1",
                        },
                        {
                            "id": "gate.memory_oracle",
                            "kind": "gate",
                            "verdict": "unverified",
                        },
                    ],
                    "metrics": [
                        {
                            "id": "m_latency",
                            "kind": "metric",
                            "prerequisite_gate_ids": ["gate.oracle"],
                        },
                        {
                            "id": "m_memory",
                            "kind": "metric",
                            "prerequisite_gate_ids": ["gate.memory_oracle"],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        cli_latency = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m_latency",
                "--metric",
                "p95_ms",
                "--unit",
                "ms",
                "--lower-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--value",
                "11.2",
                "--previous-best-value",
                "14.0",
                "--acceptance-tree-json",
                str(shared_tree),
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        cli_latency_payload = json.loads(cli_latency.stdout)
        assert cli_latency_payload["ratchet_eligible"] is True
        assert cli_latency_payload["metric_trajectory_point"]["status"] == "promoted"
        assert cli_latency_payload["missing_or_unverified_gate_ids"] == []

        cli_memory = subprocess.run(
            [
                *cmd_base,
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m_memory",
                "--metric",
                "peak_rss_mb",
                "--unit",
                "MB",
                "--lower-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "cand:1",
                "--value",
                "64.0",
                "--previous-best-value",
                "80.0",
                "--acceptance-tree-json",
                str(shared_tree),
                "--cli-steps",
                "3",
                "--input-tokens",
                "1000",
                "--output-tokens",
                "200",
                "--duration-ms",
                "500",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        cli_memory_payload = json.loads(cli_memory.stdout)
        assert cli_memory_payload["ratchet_eligible"] is False
        assert cli_memory_payload["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert cli_memory_payload["missing_or_unverified_gate_ids"] == ["gate.memory_oracle"]

        # 3. CLI audit-clean-slate fails closed without Stage-1 runtime and passes with verified Stage-1 runtime:
        no_stage1_cli = subprocess.run(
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
                "--runtime-control-plane-root",
                str(unmerged_cp),
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert no_stage1_cli.returncode == 1
        no_stage1_payload = json.loads(no_stage1_cli.stdout)
        assert no_stage1_payload["workspace_clean"] is True
        assert no_stage1_payload["stage1_primitives_ready"] is False
        assert no_stage1_payload["ready"] is False

        ready_cli = subprocess.run(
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
                "--runtime-control-plane-root",
                str(verified_cp),
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        ready_payload = json.loads(ready_cli.stdout)
        assert ready_payload["workspace_clean"] is True
        assert ready_payload["workspace_scan_complete"] is True
        assert ready_payload["stage1_primitives_ready"] is True
        assert ready_payload["ready"] is True

    def test_audit_clean_slate_fails_closed_when_workspace_scan_truncates(
        self, tmp_path: Path
    ) -> None:
        import os

        verified_cp = _create_verified_stage1_control_plane_fixture(tmp_path)
        large_ws = tmp_path / "large_target"
        large_ws.mkdir()
        seed = large_ws / "f_0000.txt"
        seed.write_text("clean\n", encoding="utf-8")
        for idx in range(1, 5000):
            os.link(seed, large_ws / f"f_{idx:04d}.txt")
        # 5,001st file is a forbidden bespoke script ordered after the 5,000 normal files:
        os.link(seed, large_ws / "zzz_triton_verify_pack.py")

        cmd_base = [sys.executable, "-m", "loopx.cli", "--format", "json", "benchmark"]
        truncated_cli = subprocess.run(
            [
                *cmd_base,
                "audit-clean-slate",
                "--workspace",
                str(large_ws),
                "--model",
                "gpt-6.2-sol",
                "--effort",
                "xhigh",
                "--workload-class",
                "systems_reasoning",
                "--goal-prompt",
                "Optimize the reference operator while preserving exact numerical equivalence.",
                "--runtime-control-plane-root",
                str(verified_cp),
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        assert truncated_cli.returncode == 1
        trunc_payload = json.loads(truncated_cli.stdout)
        assert trunc_payload["workspace_scan_complete"] is False
        assert trunc_payload["workspace_clean"] is False
        assert trunc_payload["ready"] is False
        assert "workspace_scan_incomplete" in trunc_payload["blocking_reasons"]

        # Early bespoke script + scan truncation preserves BOTH blocking reasons:
        os.link(seed, large_ws / "aaa_triton_verify_pack.py")
        both_blocked = audit_stage2_clean_slate_workspace(
            workspace=large_ws,
            model_id="gpt-6.2-sol",
            effort="xhigh",
            workload_class="systems_reasoning",
            goal_prompt="Optimize the reference operator.",
            runtime_control_plane_root=verified_cp,
            max_scan_files=10,
        )
        assert both_blocked["workspace_scan_complete"] is False
        assert both_blocked["workspace_clean"] is False
        assert both_blocked["ready"] is False
        assert "prebaked_bespoke_verify_scripts_present" in both_blocked["blocking_reasons"]
        assert "workspace_scan_incomplete" in both_blocked["blocking_reasons"]

        # Removing bespoke scripts and raising --max-scan-files covers all 5,000 clean files and passes:
        (large_ws / "aaa_triton_verify_pack.py").unlink()
        (large_ws / "zzz_triton_verify_pack.py").unlink()
        os.link(seed, large_ws / "f_5000.txt")
        expanded_cli = subprocess.run(
            [
                *cmd_base,
                "audit-clean-slate",
                "--workspace",
                str(large_ws),
                "--model",
                "gpt-6.2-sol",
                "--effort",
                "xhigh",
                "--workload-class",
                "systems_reasoning",
                "--goal-prompt",
                "Optimize the reference operator while preserving exact numerical equivalence.",
                "--runtime-control-plane-root",
                str(verified_cp),
                "--max-scan-files",
                "6000",
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        exp_payload = json.loads(expanded_cli.stdout)
        assert exp_payload["workspace_scan_complete"] is True
        assert exp_payload["scanned_file_count"] == 5001
        assert exp_payload["workspace_clean"] is True
        assert exp_payload["ready"] is True

    def test_audit_clean_slate_fails_closed_on_unreadable_goal_acceptance_tree_dirs(
        self, tmp_path: Path
    ) -> None:
        import os

        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("POSIX chmod permission denial does not apply to root uid 0")

        verified_cp = _create_verified_stage1_control_plane_fixture(tmp_path)
        ws = tmp_path / "perm_target"
        ws.mkdir()
        (ws / "README.md").write_text("# Clean Corpus\n", encoding="utf-8")

        # 1. Legitimately absent .loopx metadata passes cleanly:
        cmd_base = [sys.executable, "-m", "loopx.cli", "--format", "json", "benchmark"]
        clean_cli = subprocess.run(
            [
                *cmd_base,
                "audit-clean-slate",
                "--workspace",
                str(ws),
                "--model",
                "gpt-6.2-sol",
                "--effort",
                "xhigh",
                "--workload-class",
                "systems_reasoning",
                "--goal-prompt",
                "Optimize the reference operator while preserving exact numerical equivalence.",
                "--runtime-control-plane-root",
                str(verified_cp),
                "--require-ready",
            ],
            text=True,
            capture_output=True,
            check=True,
        )
        assert json.loads(clean_cli.stdout)["ready"] is True

        # 2. Unreadable .loopx/goals/<goal> containing a hidden acceptance_tree.json fails closed via CLI:
        g_hidden = ws / ".loopx" / "goals" / "g_hidden"
        g_hidden.mkdir(parents=True)
        (g_hidden / "acceptance_tree.json").write_text("{}\n", encoding="utf-8")
        g_hidden.chmod(0o000)
        try:
            unreadable_goal_cli = subprocess.run(
                [
                    *cmd_base,
                    "audit-clean-slate",
                    "--workspace",
                    str(ws),
                    "--model",
                    "gpt-6.2-sol",
                    "--effort",
                    "xhigh",
                    "--workload-class",
                    "systems_reasoning",
                    "--goal-prompt",
                    "Optimize the reference operator while preserving exact numerical equivalence.",
                    "--runtime-control-plane-root",
                    str(verified_cp),
                    "--require-ready",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            assert unreadable_goal_cli.returncode == 1
            unreadable_payload = json.loads(unreadable_goal_cli.stdout)
            assert unreadable_payload["workspace_scan_complete"] is False
            assert unreadable_payload["workspace_clean"] is False
            assert unreadable_payload["ready"] is False
            assert "workspace_scan_incomplete" in unreadable_payload["blocking_reasons"]

            # 3. Readable sibling pre-seeded tree + unreadable sibling goal dir preserves BOTH blockers:
            g_visible = ws / ".loopx" / "goals" / "a_visible"
            g_visible.mkdir(parents=True)
            (g_visible / "acceptance_tree.json").write_text("{}\n", encoding="utf-8")
            both_res = audit_stage2_clean_slate_workspace(
                workspace=ws,
                model_id="gpt-6.2-sol",
                effort="xhigh",
                workload_class="systems_reasoning",
                goal_prompt="Optimize the reference operator.",
                runtime_control_plane_root=verified_cp,
            )
            assert both_res["workspace_scan_complete"] is False
            assert both_res["preseeded_acceptance_tree_present"] is True
            assert both_res["workspace_clean"] is False
            assert both_res["ready"] is False
            assert "preseeded_acceptance_tree_present" in both_res["blocking_reasons"]
            assert "workspace_scan_incomplete" in both_res["blocking_reasons"]
        finally:
            g_hidden.chmod(0o755)

        # 4. Unreadable .loopx/goals root directory itself also fails closed:
        (g_visible / "acceptance_tree.json").unlink()
        (g_hidden / "acceptance_tree.json").unlink()
        goals_root = ws / ".loopx" / "goals"
        goals_root.chmod(0o000)
        try:
            unreadable_goals_root = subprocess.run(
                [
                    *cmd_base,
                    "audit-clean-slate",
                    "--workspace",
                    str(ws),
                    "--model",
                    "gpt-6.2-sol",
                    "--effort",
                    "xhigh",
                    "--workload-class",
                    "systems_reasoning",
                    "--goal-prompt",
                    "Optimize the reference operator.",
                    "--runtime-control-plane-root",
                    str(verified_cp),
                    "--require-ready",
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            assert unreadable_goals_root.returncode == 1
            root_payload = json.loads(unreadable_goals_root.stdout)
            assert root_payload["workspace_scan_complete"] is False
            assert root_payload["workspace_clean"] is False
            assert root_payload["ready"] is False
            assert "workspace_scan_incomplete" in root_payload["blocking_reasons"]
        finally:
            goals_root.chmod(0o755)

    def test_allowlisted_frontier_model_propagates_from_preflight_to_codex_home_and_worker_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from benchmark.runtime.codex import (
            Execution,
            LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV,
            LOOPX_BENCHMARK_WORKLOAD_CLASS_ENV,
            codex_settings,
            enforce_benchmark_model_routing_guard,
            format_frontier_allowlist_env,
            prepare_codex_home,
        )

        monkeypatch.setenv(LOOPX_BENCHMARK_WORKLOAD_CLASS_ENV, "systems_reasoning")
        monkeypatch.delenv(LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV, raising=False)

        workspace = tmp_path / "ws"
        workspace.mkdir()
        custom_slug = "custom-frontier-eval-x1"

        # 1. Without allowlist, both preflight and prepare_codex_home reject custom_slug under systems_reasoning:
        with pytest.raises(FrontierModelQualificationError) as pre_err:
            enforce_benchmark_model_routing_guard(custom_slug, effort="xhigh")
        assert pre_err.value.receipt["rejection_code"] == "unrecognized_non_frontier_model"

        blocked_home = tmp_path / "home_blocked"
        with pytest.raises(FrontierModelQualificationError) as home_err:
            prepare_codex_home(
                blocked_home,
                execution=Execution(mode="plain"),
                workspace=workspace,
                model=custom_slug,
                effort="xhigh",
                base_url="https://gateway.example/v1",
                api_key="test-token",
                wire_api="responses",
                skills=None,
            )
        assert home_err.value.receipt["rejection_code"] == "unrecognized_non_frontier_model"

        # 2. Paired preflight + host prepare_codex_home (official/single SForge path) share workload + allowlist:
        qualified = enforce_benchmark_model_routing_guard(
            custom_slug,
            effort="xhigh",
            workload_class="systems_reasoning",
            explicit_frontier_allowlist=(custom_slug,),
        )
        assert qualified["qualified"] is True
        assert qualified["frontier_family"] == "explicit_allowlist"

        host_home = tmp_path / "home_host"
        prepare_codex_home(
            host_home,
            execution=Execution(mode="plain"),
            workspace=workspace,
            model=custom_slug,
            effort="xhigh",
            base_url="https://gateway.example/v1",
            api_key="test-token",
            wire_api="responses",
            skills=None,
            workload_class=str(qualified["workload_class"]),
            explicit_frontier_allowlist=(custom_slug,),
        )
        assert f'model = "{custom_slug}"' in (host_home / "config.toml").read_text(encoding="utf-8")

        # 3. Container worker path (worker.py -> prepare_codex_home(..., env=worker_env)) honors serialized allowlist:
        worker_env = {
            LOOPX_BENCHMARK_WORKLOAD_CLASS_ENV: str(qualified["workload_class"]),
            LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV: format_frontier_allowlist_env(
                (custom_slug,)
            ),
        }
        worker_home = tmp_path / "home_worker"
        prepare_codex_home(
            worker_home,
            execution=Execution(mode="plain"),
            workspace=workspace,
            model=custom_slug,
            effort="xhigh",
            base_url="https://gateway.example/v1",
            api_key="test-token",
            wire_api="responses",
            skills=None,
            env=worker_env,
        )
        rendered = codex_settings(
            execution=Execution(mode="plain"),
            workspace=workspace,
            model=custom_slug,
            effort="xhigh",
            base_url="https://gateway.example/v1",
            wire_api="responses",
            env=worker_env,
        )
        assert (worker_home / "config.toml").read_text(encoding="utf-8") == rendered

        # Unlisted models still fail closed under the same worker_env:
        with pytest.raises(FrontierModelQualificationError):
            codex_settings(
                execution=Execution(mode="plain"),
                workspace=workspace,
                model="unlisted-non-frontier-v1",
                effort="xhigh",
                base_url="https://gateway.example/v1",
                wire_api="responses",
                env=worker_env,
            )

        # 4. End-to-end launcher -> SForgeWorker -> prepare_codex_home paired regression:
        from dataclasses import dataclass
        import importlib
        import importlib.util
        from types import ModuleType, SimpleNamespace

        used_stubs = (
            importlib.util.find_spec("sforge") is None
            or importlib.util.find_spec("harbor") is None
        )
        with monkeypatch.context() as mp:
            if used_stubs:
                @dataclass
                class _StubSForgeConfig:
                    agent_api_base_url: str | None = None
                    agent_api_key: str | None = None
                    agent_model: str = ""
                    agent_effort: str = ""
                    agent_timeout: int = 60
                    log_dir: Path | None = None
                    tasks_dir: Path | None = None
                    work_cpu_limit: int | None = None
                    work_mem_limit: str | None = None
                    judge_cpu_limit: int | None = None
                    judge_mem_limit: str | None = None
                    agent_extra_env: dict[str, str] | None = None
                    provider_rate_limit_retry_seconds: int = 0

                class _StubCodexAgent:
                    def __init__(self, config: Any) -> None:
                        self._config = config

                    def install_stop_hook(self, *args: Any, **kwargs: Any) -> None:
                        pass

                class _StubBaseEnv:
                    pass

                for mod_name in (
                    "sforge",
                    "sforge.harness",
                    "sforge.harness.agent",
                    "sforge.harness.agent.codex",
                    "sforge.harness.backend",
                    "sforge.harness.backend.docker_backend",
                    "sforge.harness.benchmark",
                    "sforge.harness.config",
                    "sforge.harness.constants",
                    "sforge.harness.network_isolation",
                    "sforge.harness.run_agent",
                    "sforge.harness.selection",
                    "sforge.harness.task_spec",
                    "harbor",
                    "harbor.agents",
                    "harbor.agents.installed",
                    "harbor.agents.installed.base",
                    "harbor.agents.installed.codex",
                    "harbor.environments",
                    "harbor.environments.base",
                    "harbor.models",
                    "harbor.models.agent",
                    "harbor.models.agent.context",
                    "harbor.models.trajectories",
                    "harbor.utils",
                    "harbor.utils.trajectory_utils",
                ):
                    stub_mod = ModuleType(mod_name)
                    stub_mod.__path__ = []  # type: ignore[attr-defined]
                    mp.setitem(sys.modules, mod_name, stub_mod)

                sys.modules["sforge.harness.agent.codex"].CodexAgent = _StubCodexAgent  # type: ignore[attr-defined]
                sys.modules["sforge.harness.backend.docker_backend"].DockerBackend = object  # type: ignore[attr-defined]
                sys.modules["sforge.harness.benchmark"].BENCHMARK_FILENAME = "benchmark.json"  # type: ignore[attr-defined]
                sys.modules["sforge.harness.benchmark"].load_benchmark = lambda _d: SimpleNamespace()  # type: ignore[attr-defined]
                sys.modules["sforge.harness.config"].SForgeConfig = _StubSForgeConfig  # type: ignore[attr-defined]
                sys.modules["sforge.harness.config"].load_config = _StubSForgeConfig  # type: ignore[attr-defined]
                sys.modules["sforge.harness.constants"].get_admin_secret = lambda _d: "secret"  # type: ignore[attr-defined]
                sys.modules["sforge.harness.network_isolation"].AllowedEndpoint = object  # type: ignore[attr-defined]
                sys.modules["sforge.harness.network_isolation"].resolve_hostname = lambda h: h  # type: ignore[attr-defined]
                sys.modules["sforge.harness.run_agent"].run_agent = lambda **_kw: None  # type: ignore[attr-defined]
                sys.modules["sforge.harness.run_agent"]._extract_archive_from_container = lambda *_a: None  # type: ignore[attr-defined]
                sys.modules["sforge.harness.selection"].select_best = lambda *_a, **_kw: None  # type: ignore[attr-defined]
                sys.modules["sforge.harness.task_spec"].make_task_spec = lambda *_a: None  # type: ignore[attr-defined]
                sys.modules["harbor.agents.installed.base"].with_prompt_template = lambda fn: fn  # type: ignore[attr-defined]
                sys.modules["harbor.agents.installed.codex"].Codex = object  # type: ignore[attr-defined]
                sys.modules["harbor.environments.base"].BaseEnvironment = _StubBaseEnv  # type: ignore[attr-defined]
                sys.modules["harbor.models.agent.context"].AgentContext = object  # type: ignore[attr-defined]
                sys.modules["harbor.models.trajectories"].FinalMetrics = object  # type: ignore[attr-defined]
                sys.modules["harbor.models.trajectories"].Trajectory = object  # type: ignore[attr-defined]
                sys.modules["harbor.utils.trajectory_utils"].format_trajectory_json = lambda x: x  # type: ignore[attr-defined]
                online_sampling_stub = ModuleType("benchmark.edgebench.online_sampling")
                online_sampling_stub.OnlineSampler = object  # type: ignore[attr-defined]
                mp.setitem(
                    sys.modules,
                    "benchmark.edgebench.online_sampling",
                    online_sampling_stub,
                )

            before_modules = set(sys.modules)
            try:
                edgebench_run = importlib.import_module("benchmark.edgebench.run")
                tasks_dir = tmp_path / "tasks"
                tasks_dir.mkdir()
                (tasks_dir / "benchmark.json").write_text(
                    json.dumps({"name": "fixture"}), encoding="utf-8"
                )
                (tasks_dir / "fixture.json").write_text(
                    json.dumps({"task_id": "fixture"}), encoding="utf-8"
                )
                log_dir = tmp_path / "logs"

                mp.setenv("OPENAI_BASE_URL", "https://gateway.example/v1")
                mp.setenv("OPENAI_API_KEY", "test-token")
                mp.setenv("LOOPX_SRC_DIR", str(tmp_path))
                mp.setenv("LOOPX_EXPECTED_COMMIT", "0" * 40)
                mp.setattr(edgebench_run, "load_benchmark", lambda _d: SimpleNamespace())
                mp.setattr(
                    edgebench_run,
                    "make_task_spec",
                    lambda _path, _bm: SimpleNamespace(
                        task_id="fixture",
                        cwd=str(workspace),
                        game_mode=False,
                        internet=False,
                        submit_paths=[],
                        work_image_key="work",
                        judge_image_key="judge",
                        judge=SimpleNamespace(selection="best", score_direction="maximize"),
                        work=SimpleNamespace(agent_query="Optimize fixture."),
                    ),
                )
                mp.setattr(
                    edgebench_run, "source_pins", lambda *_a, **_kw: ("0" * 40, "0" * 40)
                )
                mp.setattr(
                    edgebench_run, "active_source_receipt", lambda: {"source": "fixture"}
                )
                mp.setattr(edgebench_run, "archive_source", lambda *_a, **_kw: None)

                captured_launcher: dict[str, Any] = {}
                launcher_home = tmp_path / "home_from_launcher"

                class _VerifyingWorker:
                    name = "verifying-worker"
                    resume_cmd = None

                    def __init__(self, config: Any, **kwargs: Any) -> None:
                        captured_launcher["workload_class"] = kwargs.get("workload_class")
                        captured_launcher["allow_frontier_models"] = kwargs.get(
                            "allow_frontier_models"
                        )
                        self.task_entry = "loopx-planned"
                        self.replan_after_turns = 6
                        self.replan_after_todos = None
                        self.planning_horizon_goal = True
                        self.stride_strategy = "adaptive"
                        prepare_codex_home(
                            launcher_home,
                            execution=Execution(mode="plain"),
                            workspace=workspace,
                            model=config.agent_model,
                            effort=config.agent_effort,
                            base_url=config.agent_api_base_url or "",
                            api_key=config.agent_api_key or "",
                            wire_api="responses",
                            skills=None,
                            workload_class=kwargs.get("workload_class"),
                            explicit_frontier_allowlist=kwargs.get("allow_frontier_models")
                            or (),
                        )

                class _StubBackend:
                    execution_receipt = {
                        "execution_started": True,
                        "exit_code": 0,
                        "timed_out": False,
                    }
                    native_goal_receipt = {}

                    def __init__(self, **_kwargs: Any) -> None:
                        pass

                    def observe_local_images(self, **_kwargs: Any) -> dict[str, Any]:
                        return {}

                    def registration_options(self, _fn: Any) -> dict[str, Any]:
                        return {}

                mp.setattr(edgebench_run, "SForgeWorker", _VerifyingWorker)
                mp.setattr(edgebench_run, "RecordingDockerBackend", _StubBackend)
                mp.setattr(
                    edgebench_run,
                    "run_agent",
                    lambda **_kwargs: SimpleNamespace(
                        runtime_seconds=1.0, timed_out=False, best_score=1.0, total_rounds=1
                    ),
                )
                mp.setattr(
                    edgebench_run, "_write_native_final_result", lambda *_a, **_kw: None
                )

                edgebench_run.main(
                    [
                        "--log-dir",
                        str(log_dir),
                        "--task",
                        "fixture",
                        "--tasks-dir",
                        str(tasks_dir),
                        "--run-id",
                        "run-allowlist-e2e",
                        "--worker",
                        "official",
                        "--model",
                        custom_slug,
                        "--effort",
                        "xhigh",
                        "--workload-class",
                        "systems_reasoning",
                        "--allow-frontier-model",
                        custom_slug,
                        "--timeout",
                        "60",
                        "--judge-url",
                        "http://127.0.0.1:18080",
                    ]
                )
                assert captured_launcher["workload_class"] == "systems_reasoning"
                assert captured_launcher["allow_frontier_models"] == (custom_slug,)
                assert f'model = "{custom_slug}"' in (
                    launcher_home / "config.toml"
                ).read_text(encoding="utf-8")
            finally:
                if used_stubs:
                    for added in set(sys.modules) - before_modules:
                        if added.startswith(("benchmark.edgebench", "benchmark.runtime.sforge", "benchmark.runtime.harbor", "benchmark.runtime.codex_offline")):
                            sys.modules.pop(added, None)

    def test_audit_clean_slate_cli_counts_goal_metadata_and_workspace_files_under_unified_budget(
        self, tmp_path: Path
    ) -> None:
        verified_cp = _create_verified_stage1_control_plane_fixture(tmp_path)
        ws = tmp_path / "unified_budget_ws"
        goal_dir = ws / ".loopx" / "goals" / "g1"
        runs_dir = goal_dir / "runs"
        src_dir = ws / "src"
        runs_dir.mkdir(parents=True)
        src_dir.mkdir(parents=True)

        # 3 supported Goal metadata files under .loopx/goals/g1/:
        for idx in range(3):
            (goal_dir / f"meta_{idx:02d}.json").write_text("{}\n", encoding="utf-8")
        # Nested historical run receipts must NOT inflate supported acceptance-tree scan budget:
        for idx in range(6):
            (runs_dir / f"turn_{idx:02d}.json").write_text("{}\n", encoding="utf-8")
        # 2 regular workspace files => 3 + 2 = 5 supported inspected files total:
        (ws / "README.md").write_text("# Clean Corpus\n", encoding="utf-8")
        (src_dir / "reference.py").write_text("def op(x):\n    return x\n", encoding="utf-8")

        cmd_base = [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            str(ws),
            "--model",
            "gpt-6.2-sol",
            "--effort",
            "xhigh",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "Optimize the reference operator while preserving exact numerical equivalence.",
            "--runtime-control-plane-root",
            str(verified_cp),
            "--require-ready",
        ]

        # 1. Budget=2 truncates inside .loopx/goals/g1/ metadata and blocks --require-ready:
        under_goal_budget = subprocess.run(
            [*cmd_base, "--max-scan-files", "2"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert under_goal_budget.returncode == 1
        p2 = json.loads(under_goal_budget.stdout)
        assert p2["workspace_scan_complete"] is False
        assert p2["ready"] is False
        assert "workspace_scan_incomplete" in p2["blocking_reasons"]
        assert p2["scanned_file_count"] == 2

        # 2. Budget=4 clears 3 Goal metadata files + 1 regular file, truncates on 2nd regular file:
        under_combined_budget = subprocess.run(
            [*cmd_base, "--max-scan-files", "4"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert under_combined_budget.returncode == 1
        p4 = json.loads(under_combined_budget.stdout)
        assert p4["workspace_scan_complete"] is False
        assert p4["ready"] is False
        assert "workspace_scan_incomplete" in p4["blocking_reasons"]
        assert p4["scanned_file_count"] == 4

        # 3. Budget=5 covers all 3 Goal metadata files + 2 regular files (ignoring nested runs/):
        exact_budget = subprocess.run(
            [*cmd_base, "--max-scan-files", "5"],
            text=True,
            capture_output=True,
            check=True,
        )
        p5 = json.loads(exact_budget.stdout)
        assert p5["workspace_scan_complete"] is True
        assert p5["workspace_clean"] is True
        assert p5["ready"] is True
        assert p5["scanned_file_count"] == 5

        # 4. Pre-seeded acceptance_tree.json beyond a truncated Goal metadata budget still fails closed:
        (goal_dir / "z_acceptance_tree.json").write_text("{}\n", encoding="utf-8")
        hidden_by_goal_budget = subprocess.run(
            [*cmd_base, "--max-scan-files", "2"],
            text=True,
            capture_output=True,
            check=False,
        )
        assert hidden_by_goal_budget.returncode == 1
        ph = json.loads(hidden_by_goal_budget.stdout)
        assert ph["ready"] is False
        assert "workspace_scan_incomplete" in ph["blocking_reasons"]
