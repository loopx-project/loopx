#!/usr/bin/env python3
"""Deterministic offline smoke for benchmark.runtime.checkpoint_inventory.

Packs synthetic sealed bench_ckpt entity bundles plus a saturated sidecar
qualification JSON in a temporary directory, runs the read-only inventory CLI
in both JSON and Markdown modes, verifies readiness classification, exit-code
gating, and public-safe path redaction.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.bench_ckpt import pack_bench_ckpt  # noqa: E402
from benchmark.runtime.checkpoint_inventory import CHECKPOINT_INVENTORY_SCHEMA_VERSION  # noqa: E402
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def _pack_fixture(root: Path, *, name: str, task_id: str, stage: str, score: float) -> Path:
    src = root / f"src-{name}"
    ws = src / "workspace"
    ws.mkdir(parents=True)
    (ws / "kernel.py").write_text(f"CYCLES = {score}\n", encoding="utf-8")

    ext = src / "external_state"
    ext.mkdir(parents=True)
    (ext / "native_judge_manifest.json").write_text(
        json.dumps({"task_id": task_id, "sealed": True}, sort_keys=True),
        encoding="utf-8",
    )
    (ext / "score_fixture.py").write_text(
        f"import json\nprint(json.dumps({{'score': {score}, 'passed': True}}))\n",
        encoding="utf-8",
    )

    loopx_dir = src / "loopx_state"
    loopx_dir.mkdir(parents=True)
    (loopx_dir / "todos.json").write_text("[]\n", encoding="utf-8")
    (loopx_dir / "quota.json").write_text("{}\n", encoding="utf-8")
    (loopx_dir / "cooldown.json").write_text("{}\n", encoding="utf-8")

    rollout = src / "rollout.jsonl"
    rollout.write_text(
        "\n".join(
            [
                json.dumps({"type": "session_meta", "turn_id": "t0", "seq": 1}),
                json.dumps({"type": "turn_end", "turn_id": "t1", "seq": 5}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    dest = root / "inventory" / name / "bundle"
    dest.parent.mkdir(parents=True, exist_ok=True)
    pack_bench_ckpt(
        destination=dest,
        task_id=task_id,
        stage=stage,
        workspace=ws,
        external_state=ext,
        rollout_path=rollout,
        turn_id="t1",
        seq=5,
        loopx_state=loopx_dir,
        scorer_argv=[sys.executable, str(ext / "score_fixture.py")],
        dead_end_fingerprints=[],
    )
    return dest


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="loopx-ckpt-inventory-smoke-") as tmp_dir:
        tmp = Path(tmp_dir).resolve()
        _pack_fixture(
            tmp,
            name="sealed-demo-mid",
            task_id="demo_kernel_opt",
            stage="mid_plateau",
            score=1108.0,
        )
        _pack_fixture(
            tmp,
            name="sealed-demo-deep",
            task_id="demo_kernel_opt",
            stage="deep_high_context",
            score=1098.0,
        )
        sidecar = tmp / "inventory" / "saturated_baseline.json"
        sidecar.write_text(
            json.dumps(
                {
                    "CASES_OK": 50.0,
                    "CASES_TOTAL": 50.0,
                    "TOTAL_SCORE": 2154.0,
                    "prior": 2154.0,
                    "paired_eligible": False,
                }
            ),
            encoding="utf-8",
        )

        inv_root = tmp / "inventory"
        sub_env = dict(os.environ)
        existing_py = sub_env.get("PYTHONPATH", "")
        sub_env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_py}" if existing_py else str(REPO_ROOT)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.checkpoint_inventory",
                "--root",
                str(inv_root),
                "--qualification-json",
                str(sidecar),
                "--fail-on-unverified",
            ],
            capture_output=True,
            text=True,
            env=sub_env,
            check=False,
        )
        if proc.returncode != 0:
            raise SystemExit(f"inventory CLI failed: {proc.stderr}")

        payload = json.loads(proc.stdout)
        assert payload["schema_version"] == CHECKPOINT_INVENTORY_SCHEMA_VERSION
        summary = payload["summary"]
        assert summary["verified_bundles"] == 2
        assert summary["reseal_recommended_count"] == 2
        assert summary["single_task_concentration_warning"] is True
        assert "saturated_baselines_excluded" in summary["diversity_warnings"]
        assert str(tmp) not in proc.stdout
        assert classify_private_text(proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        md_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.checkpoint_inventory",
                "--root",
                str(inv_root),
                "--qualification-json",
                str(sidecar),
                "--format",
                "markdown",
            ],
            capture_output=True,
            text=True,
            env=sub_env,
            check=False,
        )
        assert md_proc.returncode == 0, md_proc.stderr
        assert "# Benchmark Checkpoint Readiness Inventory" in md_proc.stdout
        assert "saturated_baseline_matches_prior_ceiling" in md_proc.stdout
        assert str(tmp) not in md_proc.stdout
        assert classify_private_text(md_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": payload["schema_version"],
                    "verified_bundles": summary["verified_bundles"],
                    "reseal_recommended_count": summary["reseal_recommended_count"],
                    "warnings": summary["diversity_warnings"],
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
