#!/usr/bin/env python3
"""Deterministic offline smoke for benchmark.runtime.abba_study_manifest.

Composes a 12-group (48-slot, 384 pure-active-hour) 4-factor ABBA manifest
across 3 diversified checkpoints, audits both planned and violated states via
the CLI in JSON and Markdown modes, and verifies public-safe output cleanliness.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.abba_study_manifest import ABBA_STUDY_MANIFEST_SCHEMA_VERSION  # noqa: E402
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def _h(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="loopx-abba-manifest-smoke-") as tmp_dir:
        tmp = Path(tmp_dir).resolve()
        pins_path = tmp / "pins.json"
        pins_path.write_text(
            json.dumps(
                [
                    {
                        "checkpoint_label": "vliw_deep_1098",
                        "task_id": "vliw_kernel_optimization",
                        "stage": "deep_high_context",
                        "checkpoint_sha256": _h("smoke-vliw"),
                        "tool_schema_sha256": _h("smoke-tool-vliw"),
                        "frozen_judge_digest": _h("smoke-judge-vliw"),
                        "paired_eligible": True,
                    },
                    {
                        "checkpoint_label": "frontier_mid_01",
                        "task_id": "frontiercs_algo_opt",
                        "stage": "mid_plateau",
                        "checkpoint_sha256": _h("smoke-frontier"),
                        "tool_schema_sha256": _h("smoke-tool-frontier"),
                        "frozen_judge_digest": _h("smoke-judge-frontier"),
                        "paired_eligible": True,
                    },
                    {
                        "checkpoint_label": "swe_deep_02",
                        "task_id": "swebench_pro_patch",
                        "stage": "deep_multi_dead_end",
                        "checkpoint_sha256": _h("smoke-swe"),
                        "tool_schema_sha256": _h("smoke-tool-swe"),
                        "frozen_judge_digest": _h("smoke-judge-swe"),
                        "paired_eligible": True,
                    },
                ]
            ),
            encoding="utf-8",
        )

        env = dict(os.environ)
        existing_py = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_py}" if existing_py else str(REPO_ROOT)

        compose_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.abba_study_manifest",
                "compose",
                "--study-id",
                "smoke_abba_384h",
                "--checkpoints-json",
                str(pins_path),
                "--model-id",
                "gpt-5.4",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert compose_proc.returncode == 0, compose_proc.stderr
        manifest = json.loads(compose_proc.stdout)
        assert manifest["schema_version"] == ABBA_STUDY_MANIFEST_SCHEMA_VERSION
        assert len(manifest["groups"]) == 12
        assert str(tmp) not in compose_proc.stdout
        assert classify_private_text(compose_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        manifest_path = tmp / "manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        md_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.abba_study_manifest",
                "audit",
                "--manifest-json",
                str(manifest_path),
                "--format",
                "markdown",
                "--fail-on-violations",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert md_proc.returncode == 0, md_proc.stderr
        assert "384.00h" in md_proc.stdout
        assert str(tmp) not in md_proc.stdout
        assert classify_private_text(md_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        # Inject a <8h completed slot violation and verify exit code 2.
        manifest["groups"][0]["slots"][0]["status"] = "completed"
        manifest["groups"][0]["slots"][0]["active_compute_seconds"] = 1800.0
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        fail_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.abba_study_manifest",
                "audit",
                "--manifest-json",
                str(manifest_path),
                "--fail-on-violations",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert fail_proc.returncode == 2
        audit_payload = json.loads(fail_proc.stdout)
        assert any("under_active_hour_floor" in v for v in audit_payload["violations"])
        assert str(tmp) not in fail_proc.stdout
        assert classify_private_text(fail_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        print(
            json.dumps(
                {
                    "ok": True,
                    "schema_version": audit_payload["schema_version"],
                    "total_groups": audit_payload["total_groups"],
                    "total_slots": audit_payload["total_slots"],
                    "target_active_compute_hours": audit_payload["target_active_compute_hours"],
                },
                sort_keys=True,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
