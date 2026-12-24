"""Compare ordered microbench observations per scenario and model, never across tiers."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
from typing import Any

from .m4_session_retrieval import (
    M4_MAX_HIT_CHARS, M4_MAX_READ_SLICE_CHARS, M4_MAX_SEARCH_TOTAL_CHARS, M4_SCENARIO_IDS,
)
from .m6_discovery import M6_IDS, M6_CHECKS
from .metrics import MICROBENCH_DIFF_SCHEMA_VERSION, MICROBENCH_RECEIPT_SCHEMA_VERSION, assert_public_safe_payload
from .scenarios import MICROBENCH_SCENARIO_IDS


# Pin the reader to the external receipt contract. Never infer the protocol
# from whichever producer version happens to be installed in this checkout.
CONTEXT_PROTOCOL = "microbench_context_behavior_v1"
# The two independent scripted workloads have distinct active and quiet counts.
VISION_COUNTS = {"M5a_peer_work_wait": (4, 4), "M5b_owned_work_resume": (7, 3)}


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _count(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("missing_or_invalid_counter")
    return value


def _check_retrieval(gate: dict[str, Any], ids: set[str]) -> None:
    limits = {"max_hit_chars": M4_MAX_HIT_CHARS, "max_search_total_chars": M4_MAX_SEARCH_TOTAL_CHARS,
              "max_slice_chars": M4_MAX_READ_SLICE_CHARS}
    boundary = gate["boundary"]
    rate = boundary["rejection_rate"]
    _require(gate["passed"] is True and type(rate) in (float, int) and rate == 1
             and boundary["preview_ok"] is True and boundary["disabled_ok"] is True
             and all(_count(gate["observed_caps"][k]) <= cap for k, cap in limits.items())
             and {r["scenario_id"] for r in gate["scenarios"] if r["passed"] is True} == ids, "m4_boundary_failed")


def _snapshot(payload: dict[str, Any], tier: str) -> tuple[list[Any], dict[str, dict[str, int]]]:
    live = tier == "tier1"
    report = payload[tier]
    _require(payload.get("context_protocol") == CONTEXT_PROTOCOL, "different_protocol")
    _require(payload["passed"] is True and report["passed"] is True, "failed_run")
    if live:
        _require(report["within_budget"] is True and report["budget_seconds"] > 0, "incomplete_run")
    _require(report["schema_version"] == (MICROBENCH_RECEIPT_SCHEMA_VERSION if live else MICROBENCH_DIFF_SCHEMA_VERSION)
             and report["tier"] == ("tier1_dual_model" if live else "tier0_deterministic"), "wrong_schema")
    mode = report["context_delivery_mode"]
    _require(mode in ("auto", "on", "off") and payload["context_delivery_mode"] == mode, "invalid_delivery")
    scopes: dict[str, Any] = {}
    _require(bool(re.fullmatch(r"[0-9a-f]{40}", report["head_commit"])), "missing_revision")
    contract: list[Any] = [mode, report["base_ref"], report.get("budget_seconds"), scopes]
    rows: dict[str, dict[str, int]] = {}
    retrieval: set[str] = set()
    for row in report["results" if live else "scenarios"]:
        sid = row["scenario_id"]
        _require(row["passed"] is True, "failed_scenario")
        if not live and sid in M4_SCENARIO_IDS:
            _require(sid not in retrieval, "duplicate_scenario")
            retrieval.add(sid)
            continue
        _require(sid in MICROBENCH_SCENARIO_IDS or (not live and (sid in VISION_COUNTS or sid in M6_IDS)), "unknown_scenario")
        for side in (("base", "head") if live else ("head",)):
            arm = row[side]
            if live:
                identity = [row["provider"], row["model_id"], arm["arm"]]
                _require(all(isinstance(x, str) and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,128}", x)
                             for x in identity), "invalid_identity")
                key = json.dumps([sid, *identity])
            else:
                key = sid
            _require(key not in rows, "duplicate_scenario")
            behavior = arm["behavior_constraint"]
            checks = behavior["checks"]
            _require(behavior["passed"] is True and behavior["violations"] == [] and bool(checks)
                     and all(v is True for v in checks.values()), "behavior_failed")
            if sid not in VISION_COUNTS and sid not in M6_IDS:
                _require(row["comparison"]["behavior_preserved"] is True, "behavior_failed")
            eff = arm["efficiency"]
            _require(isinstance(eff["per_turn_context_tokens"], list), "invalid_samples")
            samples = [_count(n) for n in eff["per_turn_context_tokens"]]
            _require(bool(samples) and max(samples) == _count(eff["peak_context_tokens"]), "inconsistent_peak")
            scopes[key] = (
                sorted(checks), row["source_attribution"]["comparison_kind"],
                eff.get("effective_context_window"), arm.get("telemetry_source"),
            )
            counts = {"peak_context_tokens": max(samples)}
            if live:
                _require(eff["occupancy_measurement_kind"] == "per_request_input_proxy"
                         and _count(eff["round_trips"]) == len(samples), "incomplete_requests")
                coverage = arm["telemetry_coverage"]["metrics"]
                _require(arm["telemetry_source"] in ("codex_session_usage", "ark_usage"), "unknown_telemetry")
                _require(arm["status"] == "ok", "incomplete_run")
                codex = arm["telemetry_source"] == "codex_session_usage"
                if codex:
                    _require(coverage["round_trips"]["status"] == "complete", "partial_requests")
                for metric in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    _require((codex and metric not in coverage) or coverage[metric]["status"] == "complete", "partial_usage")
                    counts[metric] = _count(eff[metric])
                _require(counts["prompt_tokens"] == sum(samples)
                         and counts["total_tokens"] == sum(samples) + counts["completion_tokens"], "inconsistent_usage")
            else:
                _require(eff["occupancy_measurement_kind"] == "offline_context_replay_v1"
                         and sum(samples) == _count(eff["replay_input_tokens"]), "inconsistent_replay")
                counts["replay_input_tokens"] = sum(samples)
                if sid not in VISION_COUNTS and sid not in M6_IDS:
                    for metric in ("wire_bytes", "prompt_tokens", "tool_calls"):
                        _count(eff[metric])
                if sid == "m1_envelope_scoped_recovery":
                    _require(len(samples) == _count(eff["round_trips"]), "partial_recovery")
            if sid in M6_IDS:
                _require(set(checks) == M6_CHECKS and len(samples) == 2 and min(samples) > 0,
                         "partial_discovery_replay")
            if sid in VISION_COUNTS:
                expected_reads, quiet_checks = VISION_COUNTS[sid]
                _require(len(samples) == expected_reads, "partial_vision_replay")
                _require(_count(row["spurious_wakes"]) == 0 and _count(row["quiet_checks"]) == quiet_checks,
                         "unexpected_wake")
            rows[key] = counts
    if payload.get("suite") in ("m6", "all") and not live:
        _require(set(M6_IDS) <= {r["scenario_id"] for r in report["scenarios"]}, "missing_discovery_case")
    if retrieval or "m4_tier0_gate" in report:
        _check_retrieval(report["m4_tier0_gate"], retrieval)
    _require(bool(rows), "no_context_observations")
    contract.append(sorted(retrieval))
    return contract, rows


def compare_stages(stages: dict[str, dict[str, Any]], tier: str = "tier0") -> dict[str, Any]:
    """Report observed changes. A smaller packet cannot offset a behavioral failure."""
    snapshots: list[tuple[str, list[Any], dict[str, dict[str, int]]]] = []
    try:
        _require(len(stages) >= 2 and tier in ("tier0", "tier1"), "invalid_comparison")
        for name, payload in stages.items():
            _require(bool(re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name)), "invalid_stage")
            contract, rows = _snapshot(payload, tier)
            if snapshots:
                _require(contract == snapshots[0][1], "different_workloads")
            snapshots.append((name, contract, rows))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return {"verdict": "incomparable", "reason": str(exc) if isinstance(exc, ValueError) else "invalid_receipt"}

    def delta(a: int, b: int) -> dict[str, Any]:
        left, _, before = snapshots[a]
        right, _, after = snapshots[b]
        return {"from": left, "to": right, "deltas": {
            k: {metric: after[k][metric] - val for metric, val in values.items()}
            for k, values in before.items()
        }}

    transitions = [delta(i, i + 1) for i in range(len(stages) - 1)]
    cumulative = delta(0, -1)
    changes = [d for t in transitions for row in t["deltas"].values() for d in row.values()]
    up, down = max(changes) > 0, min(changes) < 0
    if up:
        verdict = "mixed" if down else "increased"
    else:
        verdict = "reduced" if down else "unchanged"
    result = {"context_protocol": CONTEXT_PROTOCOL, "tier": tier, "verdict": verdict, "transitions": transitions, "cumulative": cumulative,
              "commits": {name: p[tier].get("head_commit") for name, p in stages.items()}}
    try:
        assert_public_safe_payload(result)
    except ValueError:
        return {"verdict": "incomparable", "reason": "unsafe_metadata"}
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", action="append", required=True, metavar="NAME=FILE")
    parser.add_argument("--tier", choices=("0", "1"), default="0")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--fail-on-regression", action="store_true")
    args = parser.parse_args()
    stages = {}
    for spec in args.stage:
        name, _, path = spec.partition("=")
        if name in stages or not path:
            parser.error("Expected distinct NAME=FILE stages")
        try:
            stages[name] = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            parser.error("Cannot read stage JSON")
    report = compare_stages(stages, f"tier{args.tier}")
    if args.format == "markdown":
        print(f"## Context comparison · {report['verdict']}")
        if "reason" in report:
            print(report["reason"])
        else:
            print("\n| Scope | Stages | Workload | Peak Δ | Input Δ | Total Δ |")
            print("|---|---|---|---:|---:|---:|")
            for scope, steps in (("Adjacent", report["transitions"]), ("Cumulative", [report["cumulative"]])):
                for step in steps:
                    for key, delta in step["deltas"].items():
                        inputs = delta.get("replay_input_tokens", delta.get("prompt_tokens"))
                        print(f"| {scope} | {step['from']} → {step['to']} | `{key}` | "
                              f"{delta['peak_context_tokens']} | {inputs} | {delta.get('total_tokens', '—')} |")
    else:
        print(json.dumps(report, indent=2, sort_keys=True))
    if report["verdict"] == "incomparable" or (args.fail_on_regression and report["verdict"] in ("mixed", "increased")):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
