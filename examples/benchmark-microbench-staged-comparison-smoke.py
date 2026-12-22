#!/usr/bin/env python3
"""Deterministic offline smoke for benchmark.microbench.staged_comparison.

Captures a real Tier-0 receipt from ``python -m benchmark.microbench.run --tier 0 --suite all``,
constructs staged A -> B -> C -> D progression plus an M4-cap-violation negative case,
runs the staged_comparison CLI in JSON and Markdown modes, and verifies exit codes and
public-safe cleanliness.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.microbench.staged_comparison import STAGED_COMPARISON_SCHEMA_VERSION  # noqa: E402
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def main() -> int:
    env = dict(os.environ)
    existing_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_py}" if existing_py else str(REPO_ROOT)

    with tempfile.TemporaryDirectory(prefix="loopx-microbench-staged-smoke-") as tmp_dir:
        tmp = Path(tmp_dir).resolve()
        real_proc = subprocess.run(
            [sys.executable, "-m", "benchmark.microbench.run", "--tier", "0", "--suite", "all", "--format", "json"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert real_proc.returncode == 0, real_proc.stderr
        stage_a = json.loads(real_proc.stdout)

        stage_b = copy.deepcopy(stage_a)
        for sc in stage_b["tier0"]["scenarios"]:
            if sc["scenario_id"] == "m1_envelope_scoped_recovery":
                sc["head"]["efficiency"]["wire_bytes"] = max(1, sc["head"]["efficiency"]["wire_bytes"] - 3000)
                sc["head"]["efficiency"]["prompt_tokens"] = max(1, sc["head"]["efficiency"]["prompt_tokens"] - 750)

        stage_c = copy.deepcopy(stage_b)
        for sc in stage_c["tier0"]["scenarios"]:
            if sc["scenario_id"] == "m2_epoch_prefetch_semantic_fold":
                sc["head"]["efficiency"]["wire_bytes"] = max(1, sc["head"]["efficiency"]["wire_bytes"] - 400)
                sc["head"]["efficiency"]["prompt_tokens"] = max(1, sc["head"]["efficiency"]["prompt_tokens"] - 100)

        stage_d = copy.deepcopy(stage_c)
        stage_d["tier0"]["m4_tier0_gate"]["observed_caps"]["max_search_total_chars"] = 980

        stage_bad = copy.deepcopy(stage_a)
        stage_bad["tier0"]["m4_tier0_gate"]["observed_caps"]["max_hit_chars"] = 450

        paths = {}
        for name, data in (
            ("stage_a", stage_a),
            ("stage_b", stage_b),
            ("stage_c", stage_c),
            ("stage_d", stage_d),
            ("stage_bad", stage_bad),
        ):
            p = tmp / f"{name}.json"
            p.write_text(json.dumps(data), encoding="utf-8")
            paths[name] = p

        ok_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.microbench.staged_comparison",
                "--stage",
                f"stage_a={paths['stage_a']}",
                "--stage",
                f"stage_b={paths['stage_b']}",
                "--stage",
                f"stage_c={paths['stage_c']}",
                "--stage",
                f"stage_d={paths['stage_d']}",
                "--fail-on-regression",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert ok_proc.returncode == 0, ok_proc.stderr
        parsed = json.loads(ok_proc.stdout)
        assert parsed["schema_version"] == STAGED_COMPARISON_SCHEMA_VERSION
        assert parsed["verdict"] == "improved"
        assert parsed["cumulative"]["delta_total_wire_bytes"] == -3400
        assert parsed["cumulative"]["delta_total_prompt_tokens"] == -850
        assert str(tmp) not in ok_proc.stdout
        assert classify_private_text(ok_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        fail_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.microbench.staged_comparison",
                "--stage",
                f"stage_a={paths['stage_a']}",
                "--stage",
                f"stage_bad={paths['stage_bad']}",
                "--format",
                "markdown",
                "--fail-on-regression",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert fail_proc.returncode == 2
        assert "m4_cap_violated:stage_bad" in fail_proc.stdout
        assert str(tmp) not in fail_proc.stdout
        assert classify_private_text(fail_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": parsed["schema_version"],
                    "stages": parsed["stage_ids"],
                    "verdict": parsed["verdict"],
                    "cumulative_delta_wire_bytes": parsed["cumulative"]["delta_total_wire_bytes"],
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
