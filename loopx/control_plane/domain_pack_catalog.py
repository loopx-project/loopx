"""Thin Python adapter for the TypeScript Standard Loop Pack catalog & scaffold owner.

All standard-pack definitions, manifest validation, canonical digesting, and
BYOC zero-egress qualification rules remain owned by TypeScript
(`loopx/control_plane/domain_pack/standard_packs.ts` and `manifest.ts`).
This module only handles Node subprocess transport and fail-closed local
regular-file I/O for the `loopx domain-pack` CLI.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from typing import Any

from loopx.control_plane.domain_pack_manifest import (
    DomainPackManifestTransportError,
    qualify_domain_pack_execution,
    validate_domain_pack_manifest,
)

MAX_DOMAIN_PACK_MANIFEST_BYTES = 262_144

_TS_STANDARD_PACKS_MODULE = (
    Path(__file__).resolve().parent / "domain_pack" / "standard_packs.ts"
)


def _resolve_node_binary() -> str:
    node_bin = shutil.which("node")
    if not node_bin:
        raise DomainPackManifestTransportError(
            "node executable is required to invoke loopx/control_plane/domain_pack/standard_packs.ts"
        )
    return node_bin


def _invoke_ts_standard_packs(action: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    node_bin = _resolve_node_binary()
    proc = subprocess.run(
        [
            node_bin,
            "--no-warnings",
            "--experimental-strip-types",
            str(_TS_STANDARD_PACKS_MODULE),
            "--action",
            action,
        ],
        input=json.dumps(payload, separators=(",", ":")),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}"
        raise DomainPackManifestTransportError(
            f"StandardLoopPacks TS bridge failed ({action}): {detail}"
        )
    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise DomainPackManifestTransportError(
            f"StandardLoopPacks TS bridge returned invalid JSON ({action}): {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise DomainPackManifestTransportError(
            f"StandardLoopPacks TS bridge returned non-object JSON ({action})"
        )
    return parsed


def load_domain_pack_manifest_file(
    path: Path, *, max_bytes: int = MAX_DOMAIN_PACK_MANIFEST_BYTES
) -> dict[str, Any]:
    """Read a DomainPack manifest JSON object fail-closed (no symlinks/FIFOs/oversized)."""
    open_flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(path, open_flags)
    except OSError as exc:
        raise ValueError(
            f"unable to open manifest as a regular file (symlinks and special files are rejected): {exc.strerror or exc}"
        ) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("manifest path must be a regular file")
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
        text = b"".join(chunks).decode("utf-8")
        parsed = json.loads(text)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"manifest file must be valid UTF-8 JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("manifest file must contain a top-level JSON object")
    return parsed


def _write_new_regular_file(path: Path, content: str) -> None:
    open_flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
    )
    fd = os.open(path, open_flags, 0o644)
    try:
        data = content.encode("utf-8")
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
    finally:
        os.close(fd)


def _ensure_safe_target_directory(target_dir: Path) -> None:
    """Reject symlinked target directories or non-directory paths fail-closed."""
    if target_dir.is_symlink():
        raise ValueError("destination must not be a symlink")
    if target_dir.exists() and not target_dir.is_dir():
        raise ValueError("destination exists and is not a directory")
    for ancestor in target_dir.parents:
        if ancestor.is_symlink():
            # Existing OS paths like /var -> /private/var on macOS are normal;
            # only stop when a direct non-existent child is reached.
            break


def list_standard_loop_packs() -> dict[str, Any]:
    """Return the validated catalog of neutral Standard Loop Packs from TypeScript."""
    return _invoke_ts_standard_packs("list", {})


def show_standard_loop_pack(slug: str) -> dict[str, Any]:
    """Return one validated Standard Loop Pack entry from TypeScript."""
    return _invoke_ts_standard_packs("show", {"slug": slug})


def scaffold_standard_loop_pack(
    *,
    template: str,
    destination: str | Path | None = None,
    pack_id: str | None = None,
    title: str | None = None,
    pack_version: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Preview (default) or materialize a neutral Standard Loop Pack starter."""
    plan = _invoke_ts_standard_packs(
        "scaffold",
        {
            "template": template,
            "pack_id": pack_id,
            "title": title,
            "pack_version": pack_version,
        },
    )
    if not plan.get("ok"):
        return {
            **plan,
            "operation": "init",
            "dry_run": not execute,
            "executed": False,
        }

    target_dir = (
        Path(destination).expanduser()
        if destination is not None and str(destination).strip() != ""
        else Path("packages") / f"loopx-pack-{template}"
    )
    _ensure_safe_target_directory(target_dir)

    raw_files = plan.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise ValueError("standard loop pack scaffold plan returned no files")

    planned_names: list[str] = []
    for rel_name in sorted(raw_files.keys()):
        if not isinstance(rel_name, str) or "/" in rel_name or "\\" in rel_name or rel_name in {".", ".."}:
            raise ValueError(f"unsafe scaffold filename: {rel_name!r}")
        file_target = target_dir / rel_name
        if file_target.is_symlink() or file_target.exists():
            raise ValueError(
                f"refusing to overwrite existing path: {rel_name}"
            )
        planned_names.append(rel_name)

    base_response: dict[str, Any] = {
        "ok": True,
        "schema_version": plan["schema_version"],
        "operation": "init",
        "template": plan["template"],
        "pack_id": plan["pack_id"],
        "pack_version": plan["pack_version"],
        "title": plan["title"],
        "smoke_relpath": plan["smoke_relpath"],
        "manifest_digest": plan["manifest_digest"],
        "neutral": True,
        "grants_goal_authority": False,
        "grants_merge_authority": False,
        "destination": str(target_dir),
        "planned_files": planned_names,
        "dry_run": not execute,
        "executed": False,
    }
    if not execute:
        return base_response

    target_dir.mkdir(parents=True, exist_ok=True)
    if target_dir.is_symlink() or not target_dir.is_dir():
        raise ValueError("destination must be a real directory")

    written_files: list[str] = []
    for rel_name in planned_names:
        content = raw_files[rel_name]
        if not isinstance(content, str):
            raise ValueError(f"scaffold content for {rel_name} must be text")
        _write_new_regular_file(target_dir / rel_name, content)
        written_files.append(rel_name)

    return {
        **base_response,
        "executed": True,
        "written_files": written_files,
    }


def validate_domain_pack_manifest_file(path: Path) -> dict[str, Any]:
    """Load a manifest file fail-closed and validate it via TypeScript manifest.ts."""
    raw_manifest = load_domain_pack_manifest_file(path)
    result = validate_domain_pack_manifest(raw_manifest)
    return {
        "operation": "validate",
        **result,
    }


def qualify_domain_pack_manifest_file(
    path: Path,
    *,
    available_capabilities: Sequence[str] | None = None,
    offline_preview: bool = False,
) -> dict[str, Any]:
    """Qualify a manifest file via TypeScript manifest.ts (live probe by default)."""
    raw_manifest = load_domain_pack_manifest_file(path)
    resolved_capabilities: Sequence[str] | None = available_capabilities
    if resolved_capabilities is None:
        raw_caps = raw_manifest.get("capabilities")
        if isinstance(raw_caps, list):
            resolved_capabilities = [
                str(cap["capability_id"])
                for cap in raw_caps
                if isinstance(cap, Mapping) and isinstance(cap.get("capability_id"), str)
            ]

    if offline_preview:
        receipt = qualify_domain_pack_execution(
            raw_manifest,
            env={"LOOPX_BYOC_ZERO_EGRESS": "1"},
            byoc_guard={
                "ready": True,
                "reason": "offline_preview_synthetic",
                "telemetry_suppressed": True,
            },
            mounted_verify_tree_packs=[],
            available_capabilities=resolved_capabilities,
        )
        observation_mode = "synthetic_offline_preview"
    else:
        receipt = qualify_domain_pack_execution(
            raw_manifest,
            mounted_verify_tree_packs=[],
            available_capabilities=resolved_capabilities,
        )
        observation_mode = "live_host_probe"

    return {
        "ok": bool(receipt.get("qualified")),
        "operation": "qualify",
        "byoc_observation_mode": observation_mode,
        "grants_goal_authority": False,
        "grants_merge_authority": False,
        **receipt,
    }
