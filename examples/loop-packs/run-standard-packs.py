#!/usr/bin/env python3
"""Run and verify LoopX's three neutral 5-minute Standard Loop Packs.

Each pack pairs a canonical `loopx_domain_pack_manifest_v0` declaration
(validated through the TypeScript single owner `manifest.ts`) with a real
offline verification smoke running inside an isolated temporary runtime root.
No Lark credentials, cloud APIs, or personal LoopX registries are required.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKS_DIR = Path(__file__).resolve().parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.control_plane.domain_pack_manifest import (  # noqa: E402
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)


@dataclass(frozen=True, slots=True)
class StandardPackSpec:
    slug: str
    manifest_relpath: str
    smoke_relpath: str
    guide_relpath: str


STANDARD_PACKS: tuple[StandardPackSpec, ...] = (
    StandardPackSpec(
        slug="issue-fix",
        manifest_relpath="examples/loop-packs/issue-fix/manifest.json",
        smoke_relpath="examples/issue-fix-acceptance-loop-smoke.py",
        guide_relpath="docs/guides/first-bugfix-loop.md",
    ),
    StandardPackSpec(
        slug="exact-head-pr-review",
        manifest_relpath="examples/loop-packs/exact-head-pr-review/manifest.json",
        smoke_relpath="examples/pr-review-command-smoke.py",
        guide_relpath="docs/guides/standard-loop-packs.md",
    ),
    StandardPackSpec(
        slug="long-horizon-ablation",
        manifest_relpath="examples/loop-packs/long-horizon-ablation/manifest.json",
        smoke_relpath="examples/ml-experiment-domain-pack-smoke.py",
        guide_relpath="docs/guides/standard-loop-packs.md",
    ),
)

STANDARD_PACK_BY_SLUG: dict[str, StandardPackSpec] = {
    spec.slug: spec for spec in STANDARD_PACKS
}


def _isolated_smoke_env(temp_home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(temp_home)
    env["LOOPX_RUNTIME_ROOT"] = str(temp_home / ".loopx")
    env.pop("LOOPX_REGISTRY", None)
    return env


def verify_standard_pack(
    spec: StandardPackSpec, *, validate_only: bool = False
) -> dict[str, Any]:
    manifest_path = REPO_ROOT / spec.manifest_relpath
    smoke_path = REPO_ROOT / spec.smoke_relpath
    raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    validation = validate_domain_pack_manifest(raw_manifest)
    if not validation.get("ok"):
        return {
            "slug": spec.slug,
            "ok": False,
            "stage": "manifest_validation",
            "violations": validation.get("violations", []),
        }

    manifest = validation["manifest"]
    capability_ids = [cap["capability_id"] for cap in manifest["capabilities"]]
    missing_entrypoints = [
        cap["entrypoint"]
        for cap in manifest["capabilities"]
        if not (REPO_ROOT / cap["entrypoint"]).is_file()
    ]
    if missing_entrypoints:
        return {
            "slug": spec.slug,
            "ok": False,
            "stage": "entrypoint_check",
            "missing_entrypoints": missing_entrypoints,
        }

    qualification = qualify_domain_pack_execution(
        raw_manifest,
        env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
        byoc_guard={
            "ready": True,
            "reason": "loopback_only",
            "telemetry_suppressed": True,
        },
        mounted_verify_tree_packs=[],
        available_capabilities=capability_ids,
    )
    if not qualification.get("qualified"):
        return {
            "slug": spec.slug,
            "ok": False,
            "stage": "qualification",
            "violations": qualification.get("violations", []),
        }

    record: dict[str, Any] = {
        "slug": spec.slug,
        "pack_id": manifest["pack_id"],
        "title": manifest["title"],
        "manifest_digest": validation["manifest_digest"],
        "receipt_digest": qualification["receipt_digest"],
        "smoke": spec.smoke_relpath,
        "guide": spec.guide_relpath,
        "smoke_executed": False,
        "duration_seconds": 0.0,
        "ok": True,
    }
    if validate_only:
        return record

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"loopx-pack-{spec.slug}-") as tmp:
        completed = subprocess.run(
            [sys.executable, str(smoke_path)],
            cwd=REPO_ROOT,
            env=_isolated_smoke_env(Path(tmp)),
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
    record["smoke_executed"] = True
    record["duration_seconds"] = round(time.monotonic() - started, 3)
    record["returncode"] = completed.returncode
    record["ok"] = completed.returncode == 0
    if completed.returncode != 0:
        record["stage"] = "smoke_execution"
        record["stderr_tail"] = (completed.stderr or completed.stdout).strip()[-400:]
    return record


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate and run LoopX's neutral Standard Loop Packs."
    )
    parser.add_argument(
        "--pack",
        choices=("all", *STANDARD_PACK_BY_SLUG.keys()),
        default="all",
        help="Select one standard pack or 'all' (default: all).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate manifests and qualification receipts without running smokes.",
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    selected = (
        STANDARD_PACKS
        if args.pack == "all"
        else (STANDARD_PACK_BY_SLUG[args.pack],)
    )
    results = [
        verify_standard_pack(spec, validate_only=args.validate_only)
        for spec in selected
    ]
    all_ok = all(item["ok"] for item in results)
    summary = {
        "schema_version": "loopx_standard_loop_packs_run_v0",
        "ok": all_ok,
        "validate_only": args.validate_only,
        "packs": results,
    }
    if args.format == "json":
        print(json.dumps(summary, indent=2))
    else:
        for item in results:
            status = "PASS" if item["ok"] else "FAIL"
            mode = "validated" if not item.get("smoke_executed") else f"{item['duration_seconds']:.2f}s"
            print(f"[{status}] {item['slug']} ({item.get('pack_id', '?')}) {mode}")
            if not item["ok"]:
                print(f"  stage={item.get('stage')} detail={item.get('stderr_tail') or item.get('violations')}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
