#!/usr/bin/env python3
"""Run and verify LoopX's three neutral 5-minute Standard Loop Packs.

Each pack pairs a canonical `loopx_domain_pack_manifest_v0` declaration
(validated through the TypeScript single owner `manifest.ts`) with a real
offline verification smoke running inside an isolated temporary runtime root.
No Lark credentials, cloud APIs, or personal LoopX registries are required.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import inspect
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
MAX_MANIFEST_BYTES = 262_144
SMOKE_TIMEOUT_SECONDS = 120
_OS_ROOT_SYMLINK_ALIASES = frozenset({"/tmp", "/var", "/etc"})
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.control_plane.domain_pack_manifest import (  # noqa: E402
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)


@dataclass(frozen=True, slots=True)
class StandardPackSpec:
    slug: str
    pack_id: str
    manifest_relpath: str
    operator_relpath: str
    smoke_relpath: str
    guide_relpath: str


STANDARD_PACKS: tuple[StandardPackSpec, ...] = (
    StandardPackSpec(
        slug="issue-fix",
        pack_id="standard.issue_fix",
        manifest_relpath="examples/loop-packs/issue-fix/manifest.json",
        operator_relpath="loopx/domain_packs/issue_fix.py",
        smoke_relpath="examples/issue-fix-acceptance-loop-smoke.py",
        guide_relpath="docs/guides/first-bugfix-loop.md",
    ),
    StandardPackSpec(
        slug="exact-head-pr-review",
        pack_id="standard.exact_head_pr_review",
        manifest_relpath="examples/loop-packs/exact-head-pr-review/manifest.json",
        operator_relpath="loopx/pr_review.py",
        smoke_relpath="examples/pr-review-command-smoke.py",
        guide_relpath="docs/guides/standard-loop-packs.md",
    ),
    StandardPackSpec(
        slug="long-horizon-ablation",
        pack_id="standard.long_horizon_ablation",
        manifest_relpath="examples/loop-packs/long-horizon-ablation/manifest.json",
        operator_relpath="loopx/domain_packs/ml_experiment.py",
        smoke_relpath="examples/ml-experiment-domain-pack-smoke.py",
        guide_relpath="docs/guides/standard-loop-packs.md",
    ),
)

STANDARD_PACK_BY_SLUG: dict[str, StandardPackSpec] = {
    spec.slug: spec for spec in STANDARD_PACKS
}


def _isolated_smoke_env(temp_home: Path) -> dict[str, str]:
    # All three smokes rely on assertions. Inheriting PYTHONOPTIMIZE can turn
    # a failed check into a successful exit, including in nested CLI processes.
    env = {
        "HOME": str(temp_home),
        "USERPROFILE": str(temp_home),
        "LOOPX_RUNTIME_ROOT": str(temp_home / ".loopx"),
        "LOOPX_USAGE_PING": "0",
        "PATH": os.environ.get("PATH", os.defpath),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUTF8": "1",
    }
    for key in ("SYSTEMROOT", "PATHEXT", "TMPDIR", "TMP", "TEMP", "LOOPX_BYOC_ZERO_EGRESS"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _ensure_no_symlinked_parents(path: Path) -> None:
    abs_path = Path(os.path.abspath(path))
    for ancestor in abs_path.parents:
        if ancestor == ancestor.parent:
            break
        if ancestor.is_symlink():
            if len(ancestor.parts) == 2 and ancestor.as_posix() in _OS_ROOT_SYMLINK_ALIASES:
                continue
            raise ValueError("manifest parent must not traverse a symlink")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError("manifest parent exists and is not a directory")


def _load_manifest_regular_file(
    path: Path, *, max_bytes: int = MAX_MANIFEST_BYTES
) -> dict[str, Any]:
    """Read a manifest JSON object fail-closed (no symlinks, hard links, FIFOs, or oversized files)."""
    _ensure_no_symlinked_parents(path)
    open_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        raise ValueError(
            f"unable to open manifest as a regular file: {exc.strerror or exc}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("manifest path must be a regular file")
        if st.st_nlink > 1:
            raise ValueError("manifest path must not be a hard link")
        if st.st_size > max_bytes:
            raise ValueError(
                f"manifest file exceeds the {max_bytes}-byte size ceiling"
            )
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65_536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(
                    f"manifest file exceeds the {max_bytes}-byte size ceiling"
                )
            chunks.append(chunk)
    finally:
        os.close(fd)

    try:
        parsed = json.loads(b"".join(chunks).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"manifest file must be valid UTF-8 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("manifest file must contain a JSON object")
    return parsed


def verify_manifest_file(
    manifest_path: Path,
    *,
    standard: StandardPackSpec | None = None,
    live_byoc: bool = False,
) -> dict[str, Any]:
    """Validate and qualify a single manifest JSON file fail-closed."""
    slug = standard.slug if standard else "custom"
    observation_mode = (
        "live_host_probe" if live_byoc else "synthetic_offline_preview"
    )
    try:
        raw_manifest = _load_manifest_regular_file(manifest_path)
    except ValueError as exc:
        return {
            "slug": slug,
            "ok": False,
            "stage": "manifest_read",
            "byoc_observation_mode": observation_mode,
            "error": str(exc),
        }

    validation = validate_domain_pack_manifest(raw_manifest)
    if not validation.get("ok"):
        return {
            "slug": slug,
            "ok": False,
            "stage": "manifest_validation",
            "byoc_observation_mode": observation_mode,
            "violations": validation.get("violations", []),
        }

    manifest = validation["manifest"]
    if standard is not None:
        # The smoke exercises one specific operator. A different existing file
        # can pass generic manifest validation without being tested by this smoke.
        bindings = sorted(
            (cap["kind"], cap["entrypoint"])
            for cap in manifest["capabilities"]
            if cap["kind"] in ("operator", "verifier")
        )
        expected = [("operator", standard.operator_relpath), ("verifier", standard.smoke_relpath)]
        if manifest["pack_id"] != standard.pack_id or bindings != expected:
            return {
                "slug": slug,
                "ok": False,
                "stage": "manifest_validation",
                "byoc_observation_mode": observation_mode,
                "error": (
                    f"expected {standard.pack_id} with one operator {standard.operator_relpath} "
                    f"and one verifier {standard.smoke_relpath}"
                ),
                "smoke_executed": False,
            }

        missing_entrypoints = [
            cap["entrypoint"]
            for cap in manifest["capabilities"]
            if not (REPO_ROOT / cap["entrypoint"]).is_file()
        ]
        if missing_entrypoints:
            return {
                "slug": slug,
                "ok": False,
                "stage": "entrypoint_check",
                "byoc_observation_mode": observation_mode,
                "missing_entrypoints": missing_entrypoints,
            }

    # Never forward arbitrary os.environ secrets or self-certify manifest capabilities.
    extra_kwargs: dict[str, Any] = {}
    if "registered_capabilities" in inspect.signature(qualify_domain_pack_execution).parameters:
        from loopx.capabilities import catalog as capability_catalog

        obs_helper = getattr(
            capability_catalog, "domain_pack_capability_observations", None
        )
        if callable(obs_helper):
            extra_kwargs["registered_capabilities"] = obs_helper()

    if live_byoc:
        qualification = qualify_domain_pack_execution(
            raw_manifest,
            mounted_verify_tree_packs=[],
            **extra_kwargs,
        )
    else:
        qualification = qualify_domain_pack_execution(
            raw_manifest,
            env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
            byoc_guard={
                "ready": True,
                "reason": "offline_preview_synthetic",
                "telemetry_suppressed": True,
            },
            mounted_verify_tree_packs=[],
            **extra_kwargs,
        )
    if not qualification.get("qualified"):
        return {
            "slug": slug,
            "ok": False,
            "stage": "qualification",
            "byoc_observation_mode": observation_mode,
            "violations": qualification.get("violations", []),
        }

    authority_policy = manifest.get("authority_policy", {})
    return {
        "slug": slug,
        "pack_id": manifest["pack_id"],
        "title": manifest["title"],
        "manifest_digest": validation["manifest_digest"],
        "receipt_digest": qualification["receipt_digest"],
        "byoc_observation_mode": observation_mode,
        "grants_goal_authority": bool(
            authority_policy.get("grants_goal_authority", False)
        ),
        "grants_merge_authority": bool(
            authority_policy.get("grants_merge_authority", False)
        ),
        "smoke_executed": False,
        "duration_seconds": 0.0,
        "ok": True,
    }


def verify_standard_pack(
    spec: StandardPackSpec,
    *,
    validate_only: bool = False,
    live_byoc: bool = False,
) -> dict[str, Any]:
    manifest_path = REPO_ROOT / spec.manifest_relpath
    smoke_path = REPO_ROOT / spec.smoke_relpath
    record = verify_manifest_file(
        manifest_path,
        standard=spec,
        live_byoc=live_byoc,
    )
    if not record["ok"]:
        return record

    record["smoke"] = spec.smoke_relpath
    record["guide"] = spec.guide_relpath
    if validate_only:
        return record

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"loopx-pack-{spec.slug}-") as tmp:
        try:
            completed = subprocess.run(
                [sys.executable, str(smoke_path)],
                cwd=REPO_ROOT,
                env=_isolated_smoke_env(Path(tmp)),
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=SMOKE_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            record["smoke_executed"] = True
            record["duration_seconds"] = round(time.monotonic() - started, 3)
            record["ok"] = False
            record["stage"] = "smoke_timeout"
            record["stderr_tail"] = f"smoke timed out after {SMOKE_TIMEOUT_SECONDS}s"
            return record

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
        default=None,
        help="Select one standard pack or 'all' (default: all).",
    )
    parser.add_argument(
        "--manifest",
        help="Validate and qualify a single custom manifest.json file.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Validate manifests and qualification receipts without running smokes.",
    )
    parser.add_argument(
        "--live-byoc",
        action="store_true",
        help=(
            "Use the live host BYOC zero-egress probe (live_host_probe) "
            "instead of the synthetic offline preview guard."
        ),
    )
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Output format (default: text).",
    )
    args = parser.parse_args(argv)
    if args.manifest is not None and args.pack is not None:
        parser.error("--manifest cannot be combined with --pack")
    if args.pack is None:
        args.pack = "all"
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    live_byoc = bool(args.live_byoc)
    observation_mode = (
        "live_host_probe" if live_byoc else "synthetic_offline_preview"
    )
    if args.manifest is not None:
        results = [
            verify_manifest_file(
                Path(args.manifest).expanduser(),
                live_byoc=live_byoc,
            )
        ]
        validate_only = True
    else:
        selected = (
            STANDARD_PACKS
            if args.pack == "all"
            else (STANDARD_PACK_BY_SLUG[args.pack],)
        )
        results = [
            verify_standard_pack(
                spec,
                validate_only=args.validate_only,
                live_byoc=live_byoc,
            )
            for spec in selected
        ]
        validate_only = args.validate_only

    all_ok = all(item["ok"] for item in results)
    summary = {
        "schema_version": "loopx_standard_loop_packs_run_v0",
        "ok": all_ok,
        "validate_only": validate_only,
        "byoc_observation_mode": observation_mode,
        "packs": results,
    }
    if args.format == "json":
        print(json.dumps(summary, indent=2))
    else:
        for item in results:
            status = "PASS" if item["ok"] else "FAIL"
            mode = (
                "validated"
                if not item.get("smoke_executed")
                else f"{item['duration_seconds']:.2f}s"
            )
            print(f"[{status}] {item['slug']} ({item.get('pack_id', '?')}) {mode}")
            if not item["ok"]:
                detail = (
                    item.get("error")
                    or item.get("stderr_tail")
                    or item.get("violations")
                )
                print(f"  stage={item.get('stage')} detail={detail}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
