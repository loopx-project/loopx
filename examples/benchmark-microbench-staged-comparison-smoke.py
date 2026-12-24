#!/usr/bin/env python3
"""Exercise the installed comparison CLI with a real Tier-0 all-suite receipt."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> None:
    # A producer from another revision may supply the receipt. Avoid importing
    # its modules into the process under test.
    with tempfile.TemporaryDirectory() as folder:
        original, mutant = Path(folder) / "run.json", Path(folder) / "changed.json"
        if len(sys.argv) == 2:
            original = Path(sys.argv[1])
        else:
            subprocess.run([
                sys.executable, "-m", "benchmark.microbench.run", "--tier", "0", "--suite", "all",
                "--output-json", str(original),
            ], check=True, stdout=subprocess.DEVNULL)
        data = json.loads(original.read_text(encoding="utf-8"))
        if "context_protocol" not in data:
            raise SystemExit("Supply a Tier-0 --suite all receipt from the context replay producer (#12118).")
        command = [
            sys.executable, "-m", "benchmark.microbench.staged_comparison",
            "--stage", f"A={original}", "--stage", f"B={mutant}", "--fail-on-regression",
        ]
        mutant.write_text(json.dumps(data), encoding="utf-8")
        same = subprocess.run(command, text=True, capture_output=True, check=True)
        assert json.loads(same.stdout)["verdict"] == "unchanged"
        data["tier0"]["m4_tier0_gate"]["observed_caps"]["max_hit_chars"] = 421
        mutant.write_text(json.dumps(data), encoding="utf-8")
        breach = subprocess.run([*command, "--format", "markdown"], text=True, capture_output=True)
        assert breach.returncode == 2 and "m4_boundary_failed" in breach.stdout
        assert str(original) not in same.stdout + breach.stdout
        print("staged comparison smoke passed")


if __name__ == "__main__":
    main()
