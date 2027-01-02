"""CLI entrypoint for offline M0/M1/M2-M3 verification of LoopX x LayerFS evaluation."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from .conformance import run_conformance_suite
from .fixture_m0 import (
    baseline_fail_open_spend_accountant,
    evaluate_spend_repair,
    reference_fail_closed_spend_accountant,
)
from .matrix_eval import render_markdown_report, run_synthetic_matrix_demo
from .providers import InMemorySnapshotProvider, LocalWorktreeProvider


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LoopX x LayerFS offline evaluation harness")
    parser.add_argument("command", choices=("m0", "conformance", "matrix"))
    parser.add_argument("--provider", choices=("layerfs-sim", "worktree"), default="layerfs-sim")
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    args = parser.parse_args(argv)

    if args.command == "m0":
        payload = {
            "baseline_fail_open": evaluate_spend_repair(baseline_fail_open_spend_accountant).to_dict(),
            "reference_fail_closed": evaluate_spend_repair(reference_fail_closed_spend_accountant).to_dict(),
        }
        print(json.dumps(payload, indent=2))
        return 0 if payload["reference_fail_closed"]["all_passed"] else 1

    if args.command == "conformance":
        if args.provider == "layerfs-sim":
            results = run_conformance_suite(InMemorySnapshotProvider())
        else:
            with tempfile.TemporaryDirectory() as tmp:
                results = run_conformance_suite(LocalWorktreeProvider(Path(tmp)))
        payload = {
            "provider": args.provider,
            "all_passed": all(r.passed for r in results),
            "checks": [r.to_dict() for r in results],
        }
        print(json.dumps(payload, indent=2))
        return 0 if payload["all_passed"] else 1

    report = run_synthetic_matrix_demo()
    if args.format == "markdown":
        print(render_markdown_report(report))
    else:
        print(json.dumps(report.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
