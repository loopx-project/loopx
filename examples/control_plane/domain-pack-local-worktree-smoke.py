#!/usr/bin/env python3
"""Run synthetic Domain Pack operators and their independent oracle in a normal worktree."""

from __future__ import annotations

import argparse
import json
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


def evaluate(pack: Pack) -> dict[str, Any]:
    from loopx.control_plane.domain_pack_manifest import (
        qualify_domain_pack_execution,
        validate_domain_pack_manifest,
    )

    manifest = pack.manifest()
    assert validate_domain_pack_manifest(manifest)["ok"]
    tree = run_json(
        ["node", "--no-warnings", str(SCRIPT.with_name("domain-pack-local-tree.mts"))],
        {"packId": f"{pack.pack_id}.tree", "invariant": pack.invariant, "counterexample": pack.counterexample},
    )
    assert not tree["valid"] and tree["violationCodes"] == ["WRITE_BOUNDARY_VIOLATION"], tree
    assert tree["brokenReference"], tree
    counterexamples = []
    for inputs, expected in pack.cases:
        command = [sys.executable, "-I", "-S", str(SCRIPT), "--operator", pack.name]
        assert run_json(command, inputs) == expected
        defective = run_json([*command, "--defect"], inputs)
        assert defective != expected
        counterexamples.append({"code": "sample_trace_mismatch", "expected": expected, "observed": defective})
    qualification = qualify_domain_pack_execution(manifest, env={})
    codes = [violation["code"] for violation in qualification["violations"]]
    assert not qualification["qualified"] and "byoc_zero_egress_env_required" in codes
    return {
        "pack": pack.pack_id,
        "cases_passed": len(pack.cases),
        "counterexamples": counterexamples,
        "verify_tree_violations": tree["violationCodes"],
        "qualification_violations": codes,
    }


def run_offline() -> None:
    """Launch only the fixed examples. Pass a minimal environment to the workers."""
    import os
    from tempfile import TemporaryDirectory

    prefix = []
    if sys.platform == "darwin":
        sandbox = Path("/usr/bin/sandbox-exec")
        if not sandbox.is_file():
            raise SystemExit("Offline smoke requires sandbox-exec on macOS")
        prefix = [str(sandbox), "-p", "(version 1)(allow default)(deny network*)"]
        policy = "macos_network_denied"
    elif sys.platform == "linux" and os.environ.get("LOOPX_BYOC_ZERO_EGRESS") == "1":
        policy = "linux_loopback_only"
    else:
        raise SystemExit("Offline smoke requires macOS sandbox-exec or an isolated Linux BYOC process")

    with TemporaryDirectory(prefix="domain-pack-") as home:
        env = {
            "PATH": os.environ["PATH"], "HOME": home, "TMPDIR": home, "LOOPX_USAGE_PING": "0",
            # The persistent TypeScript bridge must also work without a TCP listener.
            "LOOPX_EFFECT_RUNTIME_TRANSPORT": "stdio",
        }
        if sys.platform == "linux":
            env["LOOPX_BYOC_ZERO_EGRESS"] = "1"
        result = subprocess.run(
            [*prefix, sys.executable, "-I", "-B", str(SCRIPT), "--offline-worker"],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            text=True, timeout=120,
        )
    if result.returncode:
        raise SystemExit("Offline smoke failed. No unrestricted retry was attempted.")
    report = json.loads(result.stdout)
    print(json.dumps({**report, "network_check": policy}))


def check_worker_network() -> None:
    """Check the executing process before loading operators or dispatching the oracle."""
    if sys.platform == "linux":
        from loopx.control_plane.runtime.byoc_zero_egress import inspect_byoc_zero_egress

        status = inspect_byoc_zero_egress()
        if not status or status["ready"] is not True:
            raise SystemExit("Linux BYOC network guard is unavailable or refused isolation")
        return
    if sys.platform != "darwin":
        raise SystemExit("No offline check for this host")

    import errno
    import socket

    # Only probe loopback. A closed port (ECONNREFUSED) is not a policy denial.
    with socket.socket() as probe:
        probe.settimeout(2)
        if probe.connect_ex(("127.0.0.1", 1)) != errno.EPERM:
            raise SystemExit("Python network denial was not observed")
    probe_js = """
        const socket = require("node:net").connect(1, "127.0.0.1");
        socket.on("connect", () => process.exit(1));
        socket.on("error", error => console.log(error.code));
    """
    child = subprocess.run(["node", "-e", probe_js], capture_output=True, text=True, timeout=5)
    if child.returncode or child.stdout.strip() != "EPERM":
        raise SystemExit("Node network denial was not observed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--operator", choices=("pipeline", "interaction"), help=argparse.SUPPRESS)
    parser.add_argument("--defect", action="store_true", help=argparse.SUPPRESS)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--offline", action="store_true", help="Require OS network isolation for the samples")
    mode.add_argument("--offline-worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.offline or args.offline_worker:
        if args.operator or args.defect:
            parser.error("offline mode runs the complete sample suite")
        if args.offline:
            run_offline()
            return
        if not __debug__:
            parser.error("offline verification requires Python assertions")
        sys.path[:0] = [str(ROOT), str(SCRIPT.parent)]
        check_worker_network()
    if args.operator:
        operator = pipeline if args.operator == "pipeline" else interaction
        print(json.dumps(operator(json.load(sys.stdin), defect=args.defect)))
        return

    packs = (
        Pack("pipeline", "Completions follow input order", "A later input retires first", (
            ([3, 1, 2], [3, 4, 6]),
            ([2, 7, 1, 4], [2, 9, 10, 14]),
        )),
        Pack("interaction", "Only a current approval applies a revision", "A stale approval changes state", (
            ([["revise", 0], ["approve", 1], ["revise", 1], ["apply", 1]], [0, 0, 0, 0]),
            ([["revise", 0], ["approve", 1], ["revise", 1], ["apply", 1], ["approve", 2], ["apply", 2]],
             [0, 0, 0, 0, 0, 1]),
        )),
    )
    print(json.dumps({"ok": True, "scope": "local_synthetic", "samples": [evaluate(pack) for pack in packs]}))


if __name__ == "__main__":
    main()
