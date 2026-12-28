"""Bind the local pipeline simulator to the existing capability providers."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from loopx.capabilities.benchmark_toolkit.frontier_qualification import (
    build_acceptance_metric_efficiency_receipt,
)
from loopx.capabilities.explore.result_log import (
    append_explore_result_event,
    build_explore_finding_event,
    build_explore_node_event,
    load_explore_result_events_strict,
)

COMPUTE_BUILTINS = ("explore", "benchmark-toolkit", "performance-diagnosis")


def paired_receipt(
    trial: dict[str, Any],
    *,
    metric_node_id: str = "pipeline.cost",
    metric: str = "additions",
    unit: str = "operations",
    stale: bool = False,
) -> dict[str, Any]:
    gates = [
        {
            "gate_id": arm,
            "verdict": "passed" if passed else "failed",
            "candidate_ref": trial["candidate_ref"],
            "acceptance_basis_ref": "other" if stale else trial["acceptance_basis_ref"],
        }
        for arm, passed in trial["checks"].items()
    ]
    return build_acceptance_metric_efficiency_receipt(
        metric_node_id=metric_node_id,
        metric=metric,
        unit=unit,
        higher_is_better=False,
        turn_index=0,
        candidate_ref=trial["candidate_ref"],
        acceptance_basis_ref=trial["acceptance_basis_ref"],
        value=trial["value"],
        baseline_value=trial["baseline_value"],
        previous_best_value=trial["baseline_value"],
        runner_strategy=trial["runner_strategy"],
        relative_variance=trial["relative_variance"],
        prerequisite_gate_ids=("baseline", "candidate"),
        gate_evaluations=gates,
        efficiency={
            "cli_steps": 4,
            "input_tokens": 0,
            "output_tokens": 0,
            "duration_ms": trial["duration_ms"],
        },
    )


def run_compute(
    run_json: Callable[[list[str], Any], Any], cases: tuple[Any, ...]
) -> dict[str, Any]:
    goal_id = "sample.pipeline"
    node = build_explore_node_event(
        goal_id=goal_id,
        node_id="prefix",
        node_kind="hypothesis",
        title="A single scan preserves completion order and reduces additions",
    )
    with TemporaryDirectory() as temp:
        log = Path(temp) / "results.jsonl"
        append_explore_result_event(log, node)
        result = run_json(
            [
                "node",
                "--no-warnings",
                str(Path(__file__).with_name("domain-pack-compute.mts")),
            ],
            cases,
        )
        good, bad = result["trials"]
        assert good["acceptance_basis_ref"] == bad["acceptance_basis_ref"]
        assert good["candidate_ref"] != bad["candidate_ref"]
        assert (
            good["value"]
            == bad["value"]
            < good["baseline_value"]
            == bad["baseline_value"]
        )
        assert good["checks"] == {"baseline": True, "candidate": True}
        assert bad["checks"] == {"baseline": True, "candidate": False}
        stale = paired_receipt(good, stale=True)
        assert not stale["ratchet_eligible"] and stale["mismatched_gate_ids"] == [
            "baseline",
            "candidate",
        ]
        assert stale["metric_trajectory_point"]["status"] == "diagnostic_only"
        failed_base = paired_receipt(
            {**good, "checks": {"baseline": False, "candidate": True}}
        )
        assert not failed_base["ratchet_eligible"]
        assert failed_base["metric_trajectory_point"]["status"] == "diagnostic_only"
        assert failed_base["metric_trajectory_point"]["failing_gate_ids"] == [
            "baseline"
        ]
        events = [node]
        statuses = {}
        for trial in (good, bad):
            receipt = paired_receipt(trial)
            point = receipt["metric_trajectory_point"]
            passed = trial["mode"] == "prefix"
            assert point["status"] == ("promoted" if passed else "diagnostic_only")
            assert receipt["ratchet_eligible"] is passed
            assert point["failing_gate_ids"] == ([] if passed else ["candidate"])
            statuses[trial["mode"]] = point["status"]
            event = build_explore_finding_event(
                goal_id=goal_id,
                node_id=node["result_id"],
                finding_id=trial["mode"],
                title=f"{trial['mode']} on the sealed synthetic cases",
                status="confirmed" if passed else "refuted",
                summary=f"{point['status']}: {point['value']} additions vs {receipt['baseline_value']}",
                evidence_refs=[
                    f"sha256:{receipt['receipt_sha256']}",
                    trial["acceptance_basis_ref"],
                ],
            )
            append_explore_result_event(log, event)
            events.append(event)
        assert load_explore_result_events_strict(log, goal_id=goal_id) == events
        return {
            "baseline_additions": good["baseline_value"],
            "scan_additions": good["value"],
            "status": statuses,
            "profile": result["profile"],
            "tampering_rejected": result["tampering_rejected"],
            "failed_baseline": failed_base["metric_trajectory_point"]["status"],
            "stale_basis": stale["metric_trajectory_point"]["status"],
            "events_read_back": len(events),
        }
