#!/usr/bin/env python3
"""Run synthetic Domain Pack operators and their independent oracle in a normal worktree."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from itertools import accumulate
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[2]


@dataclass(frozen=True)
class Pack:
    name: str
    invariant: str
    counterexample: str
    cases: tuple[tuple[list[Any], list[Any]], ...]

    @property
    def pack_id(self) -> str:
        return f"sample.{self.name}"

    def manifest(self) -> dict[str, Any]:
        return {
            "schema_version": "loopx_domain_pack_manifest_v0",
            "pack_id": self.pack_id,
            "pack_version": "0.1.0",
            "title": self.invariant,
            "capabilities": [{
                "capability_id": f"{self.pack_id}.simulate",
                "kind": "operator",
                "entrypoint": SCRIPT.relative_to(ROOT).as_posix(),
                "side_effect": "read_only",
                "requires_network": False,
            }],
            "verify_tree_pack": {
                "pack_id": f"{self.pack_id}.tree", "tiers": ["L0_core", "L1_public"],
                "optional_for_public_contributors": False,
            },
            "external_event_ledger": {
                "enabled": True, "schema_version": "loopx_external_event_ledger_v0",
                "editable_by_owner": True, "zero_egress_required": True,
            },
            "byoc_policy": {
                "zero_egress_required": True, "network_policy": "zero_egress",
                "allowed_hosts": [], "require_telemetry_suppressed": True,
            },
            "authority_policy": {
                "grants_goal_authority": False, "grants_merge_authority": False,
                "require_explicit_owner_gate_for_external_writes": True,
            },
        }


def pipeline(latencies: list[int], *, defect: bool) -> list[int]:
    completed = list(accumulate(max(ticks, 1) for ticks in latencies))
    return completed[::-1] if defect else completed


def interaction(events: list[list[Any]], *, defect: bool) -> list[int]:
    revision = commits = 0
    approvals: set[int] = set()
    trace = []
    for event, target in events:
        if event == "revise":
            revision += 1
        elif event == "approve" and target == revision:
            approvals.add(target)
        elif event == "apply" and target in approvals and (target == revision or defect):
            approvals.remove(target)
            commits += 1
        trace.append(commits)
    return trace


def run_json(command: list[str], data: Any) -> Any:
    result = subprocess.run(
        command, cwd=ROOT, input=json.dumps(data), capture_output=True, text=True,
        check=True, timeout=15,
    )
    return json.loads(result.stdout)


def check_contract(pack: Pack, builtins: tuple[str, ...], *, writes: bool = False) -> dict[str, Any]:
    from loopx.capabilities.catalog import domain_pack_capability_observations
    from loopx.control_plane.domain_pack_manifest import (
        qualify_domain_pack_execution,
        validate_domain_pack_manifest,
    )

    manifest = pack.manifest()
    interaction_sample = pack.name == "interaction"
    registry = domain_pack_capability_observations()
    if writes:
        manifest["capabilities"][0]["side_effect"] = "workspace_write"
    manifest["builtin_capabilities"] = [
        {"capability_id": name, "required": True} for name in builtins
    ]
    assert validate_domain_pack_manifest(manifest)["ok"]
    # A local fixture may exercise the providers, never claim BYOC qualification.
    qualification = qualify_domain_pack_execution(manifest, env={}, registered_capabilities=registry)
    codes = [violation["code"] for violation in qualification["violations"]]
    if qualification["qualified"] or set(codes) != {
        "byoc_zero_egress_env_required", "byoc_zero_egress_guard_unavailable",
    }:
        raise RuntimeError(f"unexpected local qualification: {codes}")
    for unavailable_id in builtins:
        unavailable = qualify_domain_pack_execution(
            manifest, env={}, registered_capabilities=[
                {**row, "ready": False} if row["capability_id"] == unavailable_id else row
                for row in registry
            ],
        )
        assert not unavailable["qualified"]
        assert any(v["code"] == "builtin_capability_not_ready" for v in unavailable["violations"])
    tree = run_json(
        ["node", "--no-warnings", str(SCRIPT.with_name("domain-pack-local-tree.mts"))],
        {"packId": f"{pack.pack_id}.tree", "invariant": pack.invariant,
         "counterexample": pack.counterexample, "interactionPack": pack.pack_id if interaction_sample else None,
         "traces": [inputs for inputs, _ in pack.cases] if interaction_sample else []},
    )
    assert not tree["valid"] and tree["violationCodes"] == ["WRITE_BOUNDARY_VIOLATION"], tree
    assert tree["brokenReference"], tree
    return {
        "pack": pack.pack_id,
        "verify_tree_violations": tree["violationCodes"],
        "qualification_violations": codes,
        "ledgers": tree.get("ledgers"),
    }


def evaluate(pack: Pack) -> dict[str, Any]:
    from domain_pack_compute import COMPUTE_BUILTINS, run_compute
    from domain_pack_interaction import BUILTINS, evaluate_replay, score_retries

    interaction_sample = pack.name == "interaction"
    builtins = BUILTINS if interaction_sample else COMPUTE_BUILTINS
    contract = check_contract(pack, builtins, writes=not interaction_sample)
    ledgers = contract.pop("ledgers")
    counterexamples = []
    replays = []
    for index, (inputs, expected) in enumerate(pack.cases):
        command = [sys.executable, "-I", "-S", str(SCRIPT), "--operator", pack.name]
        observed = run_json(command, inputs)
        assert observed == expected
        defective = run_json([*command, "--defect"], inputs)
        assert defective != expected
        counterexamples.append({"code": "sample_trace_mismatch", "expected": expected, "observed": defective})
        if interaction_sample:
            replays.append(evaluate_replay(ledgers[index], inputs, expected, observed, defective))
    report: dict[str, Any]
    if interaction_sample:
        assert [r["diagnostics"]["repetition"] for r in replays] == [False, False, True]
        report = {"replays": replays, "quality": score_retries(run_json)}
    else:
        report = {"compute": run_compute(run_json, pack.cases)}
    return {
        **contract,
        "builtins": builtins,
        **report,
        "cases_passed": len(pack.cases),
        "counterexamples": counterexamples,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", choices=("pipeline", "interaction"), help=argparse.SUPPRESS)
    parser.add_argument("--defect", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.operator:
        operator = pipeline if args.operator == "pipeline" else interaction
        print(json.dumps(operator(json.load(sys.stdin), defect=args.defect)))
        return

    if not __debug__:
        parser.error("local verification requires Python assertions")
    # Pin the checkout even when a host release is already on PYTHONPATH.
    sys.path.insert(0, str(ROOT))
    os.environ["LOOPX_USAGE_PING"] = "0"
    from domain_pack_engineering import ENGINEERING_BUILTINS, run_engineering

    packs = (
        Pack("pipeline", "Completions follow input order", "A later input retires first", (
            ([3, 1, 2], [3, 4, 6]),
            ([2, 7, 1, 4], [2, 9, 10, 14]),
        )),
        Pack("interaction", "Only a current approval applies a revision", "A stale approval changes state", (
            ([["revise", 0], ["approve", 1], ["revise", 1], ["apply", 1]], [0, 0, 0, 0]),
            ([["revise", 0], ["approve", 1], ["revise", 1], ["apply", 1], ["approve", 2], ["apply", 2]],
             [0, 0, 0, 0, 0, 1]),
            ([["revise", 0], ["approve", 1], ["revise", 1], ["apply", 1], ["apply", 1], ["apply", 1]],
             [0, 0, 0, 0, 0, 0]),
        )),
    )
    samples = [evaluate(pack) for pack in packs]
    engineering = Pack(
        "engineering", "Only the verified repair can reuse a quality receipt",
        "Verifier bytes change at the same path after review", (),
    )
    contract = check_contract(engineering, ENGINEERING_BUILTINS, writes=True)
    contract.pop("ledgers")
    samples.append({**contract, **run_engineering()})
    print(json.dumps({"ok": True, "scope": "local_synthetic", "samples": samples}))


if __name__ == "__main__":
    main()
