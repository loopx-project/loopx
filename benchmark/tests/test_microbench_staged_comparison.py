"""Receipt contract tests independent of any local producer revision."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from benchmark.microbench import metrics
from benchmark.microbench.staged_comparison import compare_stages


def offline() -> dict[str, Any]:
    def row(sid: str, samples: list[int]) -> dict[str, Any]:
        return {
            "scenario_id": sid, "passed": True,
            "source_attribution": {"comparison_kind": "scripted"},
            "comparison": {"behavior_preserved": True},
            "head": {
                "behavior_constraint": {"passed": True, "violations": [], "checks": {"recovered": True}},
                "efficiency": {
                    "occupancy_measurement_kind": "offline_context_replay_v1",
                    "per_turn_context_tokens": samples, "peak_context_tokens": max(samples),
                    "replay_input_tokens": sum(samples), "round_trips": len(samples),
                    "wire_bytes": 2000, "prompt_tokens": 300, "tool_calls": len(samples),
                },
            },
        }

    m1 = row("m1_envelope_scoped_recovery", [10, 40, 100])
    peer = dict(row("M5a_peer_work_wait", [10, 30, 40, 50]), quiet_checks=4, spurious_wakes=0)
    return {"context_protocol": "microbench_context_behavior_v1", "passed": True,
            "context_delivery_mode": "auto", "tier0": {
                "passed": True, "tier": "tier0_deterministic", "schema_version": metrics.MICROBENCH_DIFF_SCHEMA_VERSION,
                "head_commit": "b" * 40, "base_ref": "local_arm_contrast", "context_delivery_mode": "auto",
                "scenarios": [m1, peer],
            }}


def test_missing_coverage_and_changed_behavior_block_comparison() -> None:
    a = offline()
    assert compare_stages({"A": a, "B": a})["verdict"] == "unchanged"
    for field in ("wire_bytes", "replay_input_tokens", "peak_context_tokens", "per_turn_context_tokens"):
        b = deepcopy(a)
        del b["tier0"]["scenarios"][0]["head"]["efficiency"][field]
        assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"
    b = deepcopy(a)
    b["tier0"]["scenarios"][0]["head"]["behavior_constraint"]["checks"]["recovered"] = False
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"
    b = deepcopy(a)
    b["context_delivery_mode"] = b["tier0"]["context_delivery_mode"] = "on"
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"
    b = deepcopy(a)
    b["tier0"]["scenarios"].pop()
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"
    b = deepcopy(a)
    del b["context_protocol"]
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"


def test_smaller_packet_cannot_mask_larger_vision_input() -> None:
    a, b = offline(), offline()
    m1, peer = b["tier0"]["scenarios"]
    m1["head"]["efficiency"]["wire_bytes"] -= 1
    peer["head"]["efficiency"].update(
        per_turn_context_tokens=[100, 300, 400, 500], peak_context_tokens=500, replay_input_tokens=1300,
    )
    report = compare_stages({"A": a, "B": b})
    assert report["verdict"] == "increased"
    assert report["cumulative"]["deltas"]["M5a_peer_work_wait"] == {
        "peak_context_tokens": 450, "replay_input_tokens": 1170,
    }
    peer["spurious_wakes"] = 1
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"


@pytest.mark.parametrize("rate", [False, 0.9, 1.1, None])
def test_m4_boundary_required_and_exact(rate: object) -> None:
    a = offline()
    m4 = {"scenario_id": "M4a_handoff_and_peer_diagnosis", "passed": True}
    a["tier0"]["scenarios"].append(m4)
    a["tier0"]["m4_tier0_gate"] = {
        "passed": True, "scenarios": [m4],
        "boundary": {"rejection_rate": 1.0, "disabled_ok": True, "preview_ok": True},
        "observed_caps": {"max_hit_chars": 420, "max_search_total_chars": 3400, "max_slice_chars": 8000},
    }
    b = deepcopy(a)
    assert compare_stages({"A": a, "B": b})["verdict"] == "unchanged"
    b["tier0"]["m4_tier0_gate"]["boundary"]["rejection_rate"] = rate
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"
    del b["tier0"]["m4_tier0_gate"]
    assert compare_stages({"A": a, "B": b})["verdict"] == "incomparable"


def test_live_peak_can_drop_while_total_rises() -> None:
    def receipt(requests: list[int]) -> dict[str, Any]:
        arm = {
            "status": "ok", "telemetry_source": "ark_usage",
            "behavior_constraint": {"passed": True, "violations": [], "checks": {"recovered": True}},
            "telemetry_coverage": {"metrics": {
                k: {"status": "complete"} for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            }},
            "efficiency": {
                "occupancy_measurement_kind": "per_request_input_proxy", "per_turn_context_tokens": requests,
                "peak_context_tokens": max(requests), "prompt_tokens": sum(requests),
                "round_trips": len(requests), "completion_tokens": 20, "total_tokens": sum(requests) + 20,
            },
        }
        return {"context_protocol": "microbench_context_behavior_v1", "passed": True, "context_delivery_mode": "on", "tier1": {
            "passed": True, "tier": "tier1_dual_model", "schema_version": metrics.MICROBENCH_RECEIPT_SCHEMA_VERSION,
            "head_commit": "a" * 40, "base_ref": "local_arm_contrast", "context_delivery_mode": "on",
            "within_budget": True, "budget_seconds": 180, "results": [{
                "passed": True, "scenario_id": "m1_envelope_scoped_recovery", "provider": "ark", "model_id": "stub",
                "source_attribution": {"comparison_kind": "same_commit_arm_contrast"},
                "comparison": {"behavior_preserved": True},
                "head": dict(arm, arm="head"), "base": dict(arm, arm="base"),
            }],
        }}

    a, b = receipt([100]), receipt([65, 70])
    report = compare_stages({"A": a, "B": b, "C": b, "D": b}, "tier1")
    assert report["verdict"] == "mixed" and len(report["transitions"]) == 3
    for d in report["cumulative"]["deltas"].values():
        assert d["peak_context_tokens"] == -30 and d["total_tokens"] == 35
    b["tier1"]["results"][0]["head"]["telemetry_coverage"]["metrics"]["total_tokens"]["status"] = "partial"
    assert compare_stages({"A": a, "B": b}, "tier1")["verdict"] == "incomparable"
