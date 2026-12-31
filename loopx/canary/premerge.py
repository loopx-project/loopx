from __future__ import annotations

from contextlib import contextmanager
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Callable

from ..capabilities.machine_configuration.verify_tree_packs import (
    resolve_verify_tree_pack_statuses,
)
from ..capabilities.pr_review_queue.visual_assessment import ui_presentation_paths
from ..capabilities.change_quality.scope import build_change_quality_scope
from ..control_plane.effect_runtime import effect_runtime_result
from ..contract import scan_public_boundary
from ..paths import default_runtime_route
from .planner import REPO_ROOT, resolve_canary_catalog_path
from .runner import (
    CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION,
    MAINTAINABILITY_RATCHET_SCRIPT,
    TERMINAL_REUSABLE_STATUSES,
    _coerce_parallel_jobs,
    _run_scoped_node_compile_cache,
    build_canary_smoke_suite_run,
    canary_timeout_seconds,
    check_output_tail,
    normalize_canary_command,
    premerge_check_reuse_key,
)


PREMERGE_GATE_SCHEMA_VERSION = "loopx_premerge_validation_gate_v0"
PREMERGE_VALIDATION_SUMMARY_SCHEMA_VERSION = "premerge_validation_summary_v0"
PREMERGE_VOLUME_BUDGET_SCHEMA_VERSION = "premerge_volume_budget_v0"
ProgressCallback = Callable[[dict[str, Any]], None]

PREMERGE_TIERS = {"quick", "standard", "deep"}

FAST_LANE_MAX_CHANGED_FILES = 10
FAST_LANE_MAX_NET_ADDITIONS = 500
FAST_LANE_MAX_DELETIONS = 300
ARCHITECTURE_BLOAT_MIN_ADDITIONS = 1500
ARCHITECTURE_BLOAT_MAX_DEL_ADD_RATIO = 0.15

CONTROL_PLANE_TS_TYPECHECK_TOKENS = (
    "loopx/control_plane/",
    "tests/control_plane_ts/",
    "loopx/hosts/zcode_goal_mode/",
    "loopx/capabilities/manager_context/discovery_projection.ts",
    "examples/nokv-authority-store/",
    "examples/coordination/",
    "tsconfig.control-plane.json",
)
_PRODUCTION_CODE_SUFFIXES = frozenset({
    ".py", ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".rs", ".go",
})

# These paths need the existing exact-head visual/publication review. This is
# local premerge coverage classification, not a public-boundary allowlist:
# every matching file keeps the overall merge gate held, including media-only
# changes. SVG remains text-scanned. Unknown binary formats still fail closed.
_VISUAL_REVIEW_SUFFIXES = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff", ".avif",
    ".mp4", ".webm", ".mov",
})

CONTROL_PLANE_TOKENS = (
    "loopx/control_plane/",
    "loopx/quota.py",
    "loopx/status.py",
    "loopx/todos.py",
    "loopx/state_refresh.py",
    "loopx/review_packet.py",
    "loopx/heartbeat_prompt.py",
    "loopx/cli_commands/quota",
    "loopx/cli_commands/status",
    "loopx/cli_commands/todo",
    "loopx/cli_commands/refresh",
)
CANARY_TOKENS = (
    "loopx/canary/",
    "loopx/cli_commands/canary.py",
    "examples/canary/",
    "tests/test_smoke_suite.py",
)
INSTALL_RELEASE_TOKENS = (
    "scripts/install",
    "scripts/loopx",
    "loopx/promotion_gate.py",
    "examples/release/",
    "examples/public_entry/",
)
EXTENSION_RUNTIME_TOKENS = (
    "loopx/extensions/",
    "loopx/cli_commands/extension.py",
    "examples/capability-extension",
    "examples/openviking-extension",
)
DSH_LOOPX_PLUGIN_TOKENS = (
    "packages/dsh-loopx-plugin/",
)
DOC_CONTENT_TOKENS = (
    "docs/",
    "README",
    "AGENTS.md",
    "docs/development/contributor-tasks.md",
    "examples/project/",
    "loopx/capabilities/content_ops/",
)
PUBLIC_BOUNDARY_TOKENS = (
    "docs/",
    "examples/",
    "README",
    "AGENTS.md",
    ".github/",
    "package-lock.json",
)
BENCHMARK_SENSITIVE_TOKENS = (
    "benchmark/",
    "loopx/capabilities/benchmark_toolkit/",
    "deprecate/benchmark-legacy/",
    "loopx/worker_bridge.py",
    "examples/benchmark",
)
LARK_KANBAN_TOKENS = (
    "loopx/lark_kanban.py",
    "loopx/cli_commands/lark_kanban.py",
    "examples/lark-kanban",
)
CHANGE_QUALITY_TOKENS = (
    "loopx/capabilities/change_quality/",
    "skills/loopx-change-quality/",
    "tests/capabilities/test_change_quality.py",
    "examples/change-quality-qualification-smoke.py",
)
VERIFY_TREE_STATE_MACHINE_TOKENS = (
    *CONTROL_PLANE_TOKENS,
    "loopx/capabilities/",
    "loopx/hosts/",
    "loopx/cli_commands/turn",
)


def _resolve_premerge_runtime_root(runtime_root: Path | None) -> Path | None:
    if runtime_root is not None:
        return runtime_root.expanduser().resolve(strict=False)
    try:
        route = default_runtime_route()
    except (OSError, ValueError):
        return None
    if route.get("status") in {"conflict", "invalid"}:
        return None
    selected = route.get("selected_runtime_root")
    return Path(str(selected)).expanduser().resolve(strict=False) if selected else None


def _build_verify_tree_pack_advisory(
    changed_files: list[str],
    *,
    repo_root: Path,
    runtime_root: Path | None,
) -> dict[str, Any] | None:
    if not changed_files:
        return None
    matched_paths = [
        path for path in changed_files if _path_matches(path, VERIFY_TREE_STATE_MACHINE_TOKENS)
    ]
    if not matched_paths:
        return None
    resolved_root = _resolve_premerge_runtime_root(runtime_root)
    if resolved_root is None:
        return None
    try:
        packs = resolve_verify_tree_pack_statuses(
            resolved_root,
            repo_root=repo_root,
            include_mount_flag=True,
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None
    rw_mounted = [
        {key: value for key, value in pack.items() if key != "mounted"}
        for pack in packs
        if pack.get("access_mode") == "read_write_pr"
        and pack.get("mounted") is True
        and pack.get("status") in {"mounted_verified", "mounted_unverified"}
    ]
    if not rw_mounted:
        return None
    return {
        "schema_version": "verify_tree_pack_advisory_v0",
        "advisory": True,
        "blocking": False,
        "recommended_action": "consider_followup_pr_in_mounted_verify_tree_pack",
        "matched_paths": matched_paths[:12],
        "packs": rw_mounted,
        "note": (
            "Core control-plane, capability, or host state-machine paths changed; "
            "consider opening an L2/L3 verification follow-up PR in the mounted "
            "read_write_pr VerifyTree pack. This advisory never blocks premerge."
        ),
    }
def _synthetic_smoke_suite_run(
    *,
    suite: str,
    execute: bool,
    timeout_seconds: float,
    selected_checks: list[dict[str, Any]],
    note: str,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    executed_checks = selected_checks if execute else []
    failures = [item for item in selected_checks if item.get("ok") is False]
    return {
        "ok": not failures,
        "schema_version": "canary_smoke_suite_run_v0",
        "suite": suite,
        "repo_root": str(repo_root),
        "dry_run": not execute,
        "executes_checks": execute,
        "writes_evidence": False,
        "creates_runtime_contract": False,
        "timeout_seconds": max(1.0, timeout_seconds),
        "fail_fast": False,
        "side_effect_guard": {},
        "offset": 0,
        "limit": len(selected_checks),
        "matched_check_count": len(selected_checks),
        "selected_check_count": len(selected_checks),
        "executed_check_count": len(executed_checks),
        "reused_check_count": 0,
        "failure_count": len(failures),
        "git_required_skip_count": 0,
        "timeout_count": 0,
        "tracked_side_effect_failure_count": 0,
        "unsafe_command_count": 0,
        "warning_count": 0,
        "warnings": [],
        "selection_inputs": {"suite": suite, "changed_files": []},
        "catalog_plan": None,
        "selected_checks": selected_checks,
        "failures": failures,
        "git_required_skips": [],
        "note": note,
    }


def _empty_smoke_suite_run(
    *,
    suite: str,
    reason: str,
    execute: bool,
    timeout_seconds: float,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    return _synthetic_smoke_suite_run(
        suite=suite,
        execute=execute,
        timeout_seconds=timeout_seconds,
        selected_checks=[],
        note=reason,
        repo_root=repo_root,
    )


def _visual_review_paths(changed_files: list[str], repo_root: Path) -> list[str]:
    visual_paths = []
    for path in _dedupe(changed_files):
        target = repo_root / path
        suffix = target.suffix.lower()
        if suffix not in _VISUAL_REVIEW_SUFFIXES or not target.is_file() or target.is_symlink():
            continue
        if suffix in {".mp4", ".mov", ".webm"}:
            # Preserve image routing; new video types need a container header, not just a suffix.
            try:
                with target.open("rb") as stream:
                    header = stream.read(16)
                file_size = target.stat().st_size
            except OSError:
                continue  # Unreadable inputs stay in the fail-closed text scan.
            if suffix == ".webm":
                if not header.startswith(b"\x1a\x45\xdf\xa3"):
                    continue
            elif (
                len(header) < 16
                or header[4:8] != b"ftyp"
                or not 16 <= int.from_bytes(header[:4], "big") <= file_size
            ):
                continue
        visual_paths.append(path)
    return visual_paths


def _public_boundary_changed_files_run(
    *,
    changed_files: list[str],
    execute: bool,
    timeout_seconds: float,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    visual_paths = _visual_review_paths(changed_files, repo_root)
    visual_files = {(repo_root / path).resolve() for path in visual_paths}
    existing_paths = [
        (repo_root / path).resolve()
        for path in _dedupe(changed_files)
        if (repo_root / path).exists() and (repo_root / path).resolve() not in visual_files
    ]
    display_paths: list[str] = []
    for path in existing_paths:
        try:
            display_paths.append(path.relative_to(repo_root.resolve()).as_posix())
        except ValueError:
            display_paths.append(str(path))
    display_argv = ["loopx", "check"]
    for display_path in display_paths:
        display_argv.extend(["--scan-path", display_path])
    check: dict[str, Any] = {
        "source": "premerge_public_boundary",
        "tier": "default",
        "command": " ".join(display_argv),
        "reason": (
            "scans changed text for private material; binary media require visual review"
            if visual_paths else "scans changed public-boundary files for private material"
        ),
        "normalized": {
            "ok": True,
            "display_argv": display_argv,
        },
        "status": "ready",
        "ok": True,
    }
    if execute:
        started = time.monotonic()
        if not existing_paths:
            check.update(
                {
                    "status": "skipped_no_text_files" if visual_paths else "skipped_no_existing_files",
                    "ok": True,
                    "duration_seconds": 0.0,
                    "stdout_tail": (
                        "no changed text files; binary media require visual review"
                        if visual_paths else "no existing changed public-boundary files to scan"
                    ),
                }
            )
        else:
            boundary = scan_public_boundary(existing_paths, registry={})
            hits = [str(item) for item in boundary.get("hits") or []]
            # A directory this scan could not list is an unscanned input, not a
            # clean one, so the check fails closed like a recorded hit.
            unreadable_directories = [
                str(item) for item in boundary.get("unreadable_directories") or []
            ]
            unreadable_files = [str(item) for item in boundary.get("unreadable_files") or []]
            missing_roots = [str(item) for item in boundary.get("missing_scan_roots") or []]
            warnings = [str(item) for item in boundary.get("warnings") or []]
            credential_refs = [str(item) for item in boundary.get("credential_reference_hits") or []]
            complete_ok = bool(boundary.get("ok")) and not (
                unreadable_directories or unreadable_files or missing_roots
            )
            label = "completed with warnings" if warnings or credential_refs else "clean"
            check.update(
                {
                    "status": "passed" if complete_ok else "failed",
                    "ok": complete_ok,
                    "duration_seconds": round(time.monotonic() - started, 3),
                    "stdout_tail": (
                        f"public boundary scan {label}: {boundary.get('scanned_files')} files"
                        if complete_ok
                        else ""
                    ),
                    "stderr_tail": "\n".join(dict.fromkeys(
                        hits + warnings + credential_refs + unreadable_files + unreadable_directories + missing_roots
                    ))[-800:],
                    "boundary": {
                        "scanned_files": boundary.get("scanned_files"),
                        "skipped_private_state_files": boundary.get("skipped_private_state_files"),
                        "allowed_hits": boundary.get("allowed_hits"),
                        "hit_count": len(hits),
                        "credential_reference_count": len(credential_refs),
                        "unreadable_directory_count": len(unreadable_directories),
                    },
                }
            )
    payload = _synthetic_smoke_suite_run(
        suite="premerge-public-boundary",
        execute=execute,
        timeout_seconds=timeout_seconds,
        selected_checks=[check],
        note=(
            "Premerge public-boundary validation scans the changed public text files "
            "directly. The full fresh-directory contract smoke remains available "
            "through the canary catalog/profile suites. Binary media require the "
            "existing exact-head visual review; text success does not qualify them."
            if visual_paths else
            "Premerge public-boundary validation scans the changed public files "
            "directly. The full fresh-directory contract smoke remains available "
            "through the canary catalog/profile suites."
        ),
        repo_root=repo_root,
    )
    payload["selection_inputs"] = {
        "suite": "premerge-public-boundary",
        "changed_files": list(changed_files),
        "scan_paths": display_paths,
    }
    if visual_paths:
        payload["selection_inputs"]["visual_review_paths"] = visual_paths
    return payload


def _norm_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def _path_matches(path: str, tokens: tuple[str, ...]) -> bool:
    normalized = _norm_path(path)
    lowered = normalized.lower()
    for token in tokens:
        token_lower = token.lower()
        if lowered == token_lower or lowered.startswith(token_lower):
            return True
        if token_lower in lowered:
            return True
    return False


def _dedupe(values: list[str]) -> list[str]:
    """Deduplicate path identities without rewriting Git-provided values."""
    return list(dict.fromkeys(value for value in values if value))


def classify_premerge_surfaces(
    changed_files: list[str],
    *,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    files = _dedupe(changed_files)
    python_files = [
        path for path in files
        if path.endswith(".py") and (repo_root / path).exists()
    ]
    surfaces: list[str] = []
    risk_profiles: list[str] = []
    manual_holds: list[dict[str, str]] = []

    def mark(surface: str, profile: str | None = None) -> None:
        if surface not in surfaces:
            surfaces.append(surface)
        if profile and profile not in risk_profiles:
            risk_profiles.append(profile)

    # Co-located packages need their own toolchain checks before the shared
    # profile limit is consumed by broad repository surfaces in a large diff.
    if any(_path_matches(path, DSH_LOOPX_PLUGIN_TOKENS) for path in files):
        mark("dsh_loopx_plugin", "dsh-loopx-plugin")
    if any(_path_matches(path, CONTROL_PLANE_TOKENS) for path in files):
        mark("control_plane", "core-control-plane")
    if any(_path_matches(path, CANARY_TOKENS) for path in files):
        mark("canary_runner", "canary-runner")
    if any(_path_matches(path, INSTALL_RELEASE_TOKENS) for path in files):
        mark("install_release", "public-entry-install-release")
    if any(_path_matches(path, EXTENSION_RUNTIME_TOKENS) for path in files):
        mark("extension_runtime", "extension-runtime")
    if any(_path_matches(path, DOC_CONTENT_TOKENS) for path in files):
        mark("docs_project_content", "docs-project-content-ops")
    if any(
        _path_matches(path, PUBLIC_BOUNDARY_TOKENS)
        or Path(path).suffix.lower() in _VISUAL_REVIEW_SUFFIXES
        for path in files
    ):
        mark("public_boundary")
    for path in _visual_review_paths(files, repo_root):
        manual_holds.append({
            "kind": "visual_evidence",
            "path": path,
            "reason": (
                f"{path}: binary media is outside text-scan coverage; inspect content, "
                "metadata and source for private material in the existing exact-head "
                "PR review. This hold is not a passing privacy check or merge authority."
            ),
        })
    ui_paths = ui_presentation_paths(files)
    if ui_paths:
        mark("ui_presentation")
        manual_holds.append({
            "kind": "first_screen_visual_evidence",
            "path": ui_paths[0],
            "reason": (
                f"{len(ui_paths)} rendered UI file(s) changed ({', '.join(ui_paths[:3])}); "
                "inspect actual desktop and narrow viewports and embed public-safe "
                "before/after screenshots directly in the PR description before review/merge."
            ),
        })
    if any(_path_matches(path, BENCHMARK_SENSITIVE_TOKENS) for path in files):
        mark("benchmark_sensitive")
        manual_holds.append(
            {
                "kind": "benchmark_sensitive",
                "reason": (
                    "Review benchmark behavior and evidence on this exact head. With explicit "
                    "self-merge authority, record the authorized self-review. Otherwise seek maintainer review."
                ),
            }
        )
    if any(_path_matches(path, LARK_KANBAN_TOKENS) for path in files):
        mark("lark_kanban")
    if any(_path_matches(path, CHANGE_QUALITY_TOKENS) for path in files):
        mark("change_quality", "change-quality-exact-receipt")
    if python_files:
        mark("python")
    if not surfaces and files:
        mark("general")

    if "control_plane" in surfaces and "canary-runner" not in risk_profiles:
        # Control-plane refactors often depend on planner selection staying honest.
        risk_profiles.append("canary-runner")

    return {
        "changed_files": files,
        "changed_file_count": len(files),
        "python_files": python_files,
        "surfaces": surfaces,
        "risk_profiles": risk_profiles,
        "manual_holds": manual_holds,
        "public_boundary_scan_recommended": "public_boundary" in surfaces,
    }


def _display_argv(argv: list[str], *, repo_root: Path = REPO_ROOT) -> list[str]:
    displayed = list(argv)
    if displayed and Path(displayed[0]).resolve() == Path(sys.executable).resolve():
        displayed[0] = "python3"
    for index, value in enumerate(displayed[1:], start=1):
        path = Path(value)
        try:
            displayed[index] = path.resolve().relative_to(repo_root.resolve()).as_posix()
        except (OSError, ValueError):
            displayed[index] = value
    return displayed


def _run_gate_check(
    *,
    check_id: str,
    argv: list[str],
    reason: str,
    execute: bool,
    timeout_seconds: float,
    progress_callback: ProgressCallback | None = None,
    section: str = "direct_checks",
    check_index: int | None = None,
    check_count: int | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    display_argv = _display_argv(argv, repo_root=repo_root)
    check = {
        "id": check_id,
        "kind": "direct_command",
        "argv": argv,
        "display_argv": display_argv,
        "command": " ".join(display_argv),
        "reason": reason,
        "status": "ready",
        "ok": True,
    }
    if check_index is not None and check_count is not None:
        check.update({"check_index": check_index, "check_count": check_count})
    if not execute:
        return check

    started = time.monotonic()
    if progress_callback:
        progress_callback(
            {
                "schema_version": "canary_premerge_progress_v0",
                "event": "check_started",
                "section": section,
                "check_id": check_id,
                "check_index": check_index,
                "check_count": check_count,
                "command": check["command"],
            }
        )
    try:
        completed = subprocess.run(
            argv,
            cwd=repo_root,
            text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(1.0, timeout_seconds),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        check.update(
            {
                "ok": False,
                "status": "timed_out",
                "returncode": None,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout_tail": check_output_tail(exc.stdout),
                "stderr_tail": check_output_tail(exc.stderr),
            }
        )
        if progress_callback:
            progress_callback(
                {
                    "schema_version": "canary_premerge_progress_v0",
                    "event": "check_finished",
                    "section": section,
                    "check_id": check_id,
                    "check_index": check_index,
                    "check_count": check_count,
                    "status": check.get("status"),
                    "ok": False,
                    "duration_seconds": check.get("duration_seconds"),
                }
            )
        return check

    check.update(
        {
            "ok": completed.returncode == 0,
            "status": "passed" if completed.returncode == 0 else "failed",
            "returncode": completed.returncode,
            "duration_seconds": round(time.monotonic() - started, 3),
            "stdout_tail": check_output_tail(completed.stdout),
            "stderr_tail": check_output_tail(completed.stderr),
        }
    )
    if progress_callback:
        progress_callback(
            {
                "schema_version": "canary_premerge_progress_v0",
                "event": "check_finished",
                "section": section,
                "check_id": check_id,
                "check_index": check_index,
                "check_count": check_count,
                "status": check.get("status"),
                "ok": bool(check.get("ok")),
                "duration_seconds": check.get("duration_seconds"),
            }
        )
    return check


def _diff_hygiene_checks(
    *,
    base_ref: str,
    execute: bool,
    timeout_seconds: float,
    progress_callback: ProgressCallback | None = None,
    repo_root: Path = REPO_ROOT,
) -> list[dict[str, Any]]:
    base = (base_ref or "origin/main").strip() or "origin/main"
    specs = [
        (
            "diff_check_committed",
            ["git", "diff", "--check", f"{base}...HEAD"],
            "checks committed PR diff whitespace/conflict-marker hygiene",
        ),
        (
            "diff_check_staged",
            ["git", "diff", "--cached", "--check"],
            "checks staged changes not yet committed",
        ),
        (
            "diff_check_unstaged",
            ["git", "diff", "--check"],
            "checks unstaged changes not yet committed",
        ),
    ]
    rfc_checker = "scripts/check_rfc_bilingual.py"
    checker_registered = (repo_root / rfc_checker).is_file() or subprocess.run(
        ["git", "cat-file", "-e", f"{base}:{rfc_checker}"],
        cwd=repo_root, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    ).returncode == 0
    if checker_registered:
        specs.append((
            "rfc_bilingual_diff",
            [sys.executable, rfc_checker, "--base", base, "--head", "HEAD"],
            "requires both existing RFC mirrors in the committed PR diff before merge",
        ))
    checks: list[dict[str, Any]] = []
    for index, (check_id, argv, reason) in enumerate(specs, start=1):
        checks.append(
            _run_gate_check(
                check_id=check_id,
                argv=argv,
                reason=reason,
                execute=execute,
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
                section="direct_checks",
                check_index=index,
                check_count=len(specs),
                repo_root=repo_root,
            )
        )
    return checks


def _module_ceiling_colocation_check(
    *,
    changed_files: list[str],
    base_ref: str,
    execute: bool,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any] | None:
    from loopx.canary.maintainability_ratchet import (
        diff_scoped_module_ceiling_violations,
        is_module_metric_ratchet_path,
    )

    ratchet_files = [
        str(path) for path in changed_files
        if is_module_metric_ratchet_path(str(path))
        and (repo_root / str(path)).is_file()
    ]
    if not ratchet_files:
        return None
    base = (base_ref or "origin/main").strip() or "origin/main"
    if not execute:
        return {
            "id": "module_ceiling_colocation",
            "kind": "direct_import",
            "command": "python3 examples/control_plane/control-plane-maintainability-ratchet-smoke.py",
            "reason": "module growth that crossed its reviewed ceiling must settle in the same diff",
            "status": "ready",
            "ok": True,
        }

    violations = diff_scoped_module_ceiling_violations(
        repo_root, ratchet_files, base_ref=base
    )
    ok = not violations
    check: dict[str, Any] = {
        "id": "module_ceiling_colocation",
        "kind": "direct_import",
        "command": "python3 examples/control_plane/control-plane-maintainability-ratchet-smoke.py",
        "reason": "module growth that crossed its reviewed ceiling must settle in the same diff",
        "status": "passed" if ok else "failed",
        "ok": ok,
    }
    if violations:
        check["detail"] = [
            f"{item['path']}: grew {item['base_lines']} -> {item['head_lines']} lines "
            f"past its inherited ceiling {item['base_ceiling']}; settle the ceiling in "
            f"this diff (loopx/canary/module_metric_baseline.json)"
            for item in violations
        ]
    return check


def _py_compile_check(
    *,
    python_files: list[str],
    execute: bool,
    timeout_seconds: float,
    progress_callback: ProgressCallback | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any] | None:
    if not python_files:
        return None
    return _run_gate_check(
        check_id="changed_python_py_compile",
        argv=[sys.executable, "-m", "py_compile", *python_files],
        reason="compiles changed Python files that still exist in the worktree",
        execute=execute,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
        section="python_compile",
        check_index=1,
        check_count=1,
        repo_root=repo_root,
    )


def _git_common_checkout_root(repo_root: Path) -> Path | None:
    completed = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"], cwd=repo_root,
        text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
    )
    raw = completed.stdout.strip() if completed.returncode == 0 else ""
    common_git_dir = (repo_root / raw).resolve() if raw else None
    if common_git_dir and common_git_dir.name == ".git" and common_git_dir.parent != repo_root.resolve():
        return common_git_dir.parent
    return None


@contextmanager
def _borrowed_worktree_node_modules(repo_root: Path, relative_dir: str = "") -> Iterator[None]:
    target_dir = (repo_root / relative_dir) if relative_dir else repo_root
    target_nm = target_dir / "node_modules"
    if not target_dir.is_dir() or target_nm.exists() or target_nm.is_symlink():
        yield
        return
    common_root = _git_common_checkout_root(repo_root)
    source_nm = (((common_root / relative_dir) if relative_dir else common_root) / "node_modules") if common_root else None
    created = False
    if source_nm is not None and source_nm.is_dir():
        try:
            target_nm.symlink_to(source_nm, target_is_directory=True)
            created = True
        except OSError:
            created = False
    try:
        yield
    finally:
        if created:
            target_nm.unlink(missing_ok=True)


def _needs_control_plane_typecheck(changed_files: list[str], *, repo_root: Path) -> bool:
    if not (repo_root / "tsconfig.control-plane.json").is_file() or not (repo_root / "package.json").is_file():
        return False
    return any(
        _norm_path(p) == "tsconfig.control-plane.json"
        or (_path_matches(_norm_path(p), CONTROL_PLANE_TS_TYPECHECK_TOKENS) and _norm_path(p).endswith((".ts", ".mts", ".json")))
        for p in changed_files
    )


def _touched_workbench_typecheck_packages(changed_files: list[str], *, repo_root: Path) -> list[str]:
    seen: set[str] = set()
    for raw_path in changed_files:
        norm = _norm_path(raw_path)
        parts = norm.split("/") if norm.startswith("apps/workbench/packages/") else []
        if len(parts) < 4 or not parts[3] or parts[3] in seen:
            continue
        if not norm.endswith((".ts", ".tsx", ".mts", ".mjs", "tsconfig.json", "package.json")):
            continue
        pkg_json_path = repo_root / "apps" / "workbench" / "packages" / parts[3] / "package.json"
        try:
            pkg_meta = json.loads(pkg_json_path.read_text(encoding="utf-8")) if pkg_json_path.is_file() else {}
        except (OSError, json.JSONDecodeError):
            pkg_meta = {}
        scripts = pkg_meta.get("scripts") if isinstance(pkg_meta, dict) else None
        if isinstance(scripts, dict) and isinstance(scripts.get("typecheck"), str) and scripts["typecheck"].strip():
            seen.add(parts[3])
    return sorted(seen)


def _typescript_typecheck_checks(
    *, changed_files: list[str], execute: bool, timeout_seconds: float,
    progress_callback: ProgressCallback | None = None, repo_root: Path = REPO_ROOT,
) -> list[dict[str, object]]:
    npm_bin = shutil.which("npm") or "npm"
    specs: list[tuple[str, list[str], str, str]] = []
    if _needs_control_plane_typecheck(changed_files, repo_root=repo_root):
        specs.append((
            "control_plane_typecheck", [npm_bin, "run", "typecheck:control-plane"],
            "runs strict TypeScript typecheck when control-plane or TS test files change", "",
        ))
    for pkg in _touched_workbench_typecheck_packages(changed_files, repo_root=repo_root):
        specs.append((
            f"workbench_{pkg.replace('-', '_')}_typecheck",
            [npm_bin, "--prefix", f"apps/workbench/packages/{pkg}", "run", "typecheck"],
            f"runs Workbench {pkg} package typecheck when apps/workbench/packages/{pkg} changes",
            "apps/workbench",
        ))
    checks: list[dict[str, object]] = []
    for index, (check_id, argv, reason, nm_rel_dir) in enumerate(specs, start=1):
        with _borrowed_worktree_node_modules(repo_root, nm_rel_dir):
            check = _run_gate_check(
                check_id=check_id, argv=argv, reason=reason, execute=execute,
                timeout_seconds=timeout_seconds, progress_callback=progress_callback,
                section="typescript_typecheck", check_index=index, check_count=len(specs), repo_root=repo_root,
            )
            check["display_argv"] = ["npm", *argv[1:]]
            check["command"] = " ".join(["npm", *argv[1:]])
            checks.append(check)
    return checks


def _is_production_code_path(path: str) -> bool:
    norm = _norm_path(path)
    lowered = norm.lower()
    if not norm or Path(norm).suffix.lower() not in _PRODUCTION_CODE_SUFFIXES:
        return False
    if lowered.startswith(("tests/", "test/", "docs/", "examples/", "benchmark/tests/")):
        return False
    if any(seg in lowered for seg in ("/test/", "/tests/", "/__tests__/")):
        return False
    name = Path(lowered).name
    return not (name.startswith("test_") or name.endswith(("_test.py", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx", ".spec.mjs")))


def compute_premerge_volume_budget(
    changed_files: list[str], *, base_ref: str = "origin/main", repo_root: Path = REPO_ROOT,
) -> dict[str, object]:
    files = _dedupe(changed_files)
    base = (base_ref or "origin/main").strip() or "origin/main"
    redline_tokens = (
        *CONTROL_PLANE_TOKENS, "loopx/contract.py", "loopx/authority.py",
        "loopx/presentation/public_safety.py", "schema", "sqlite", "migration", "lease",
    )
    touches_redline = any(_path_matches(path, redline_tokens) for path in files)
    measured, additions, deletions = False, 0, 0
    added_production_files: list[str] = []
    if files and (repo_root / ".git").exists():
        allowed = {_norm_path(path) for path in files}
        for diff_target in (f"{base}...HEAD", "HEAD"):
            completed = subprocess.run(
                ["git", "diff", "--numstat", diff_target, "--"], cwd=repo_root,
                text=True, encoding="utf-8", errors="replace",
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            )
            if completed.returncode != 0:
                continue
            measured, cur_add, cur_del = True, 0, 0
            for line in completed.stdout.splitlines():
                parts = line.split("\t", 2)
                if len(parts) != 3:
                    continue
                raw_add, raw_del, raw_path = parts
                norm_path = _norm_path(raw_path)
                matched = any(t in norm_path for t in allowed) if " => " in norm_path else (norm_path in allowed)
                if not matched:
                    continue
                cur_add += int(raw_add) if raw_add.isdigit() else 0
                cur_del += int(raw_del) if raw_del.isdigit() else 0
            additions, deletions = cur_add, cur_del
            added_cmd = subprocess.run(
                ["git", "diff", "--diff-filter=A", "--name-only", diff_target, "--"], cwd=repo_root,
                text=True, encoding="utf-8", errors="replace",
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False,
            )
            if added_cmd.returncode == 0:
                added_production_files = sorted(
                    _norm_path(line) for line in added_cmd.stdout.splitlines()
                    if _norm_path(line) in allowed and _is_production_code_path(line)
                )
            if additions > 0 or deletions > 0 or added_production_files:
                break
    net_additions = additions - deletions
    del_add_ratio = round(deletions / additions, 4) if additions > 0 else 1.0
    bloat_detected = bool(
        measured and additions > ARCHITECTURE_BLOAT_MIN_ADDITIONS and del_add_ratio < ARCHITECTURE_BLOAT_MAX_DEL_ADD_RATIO
    )
    reasons: list[str] = []
    if len(files) > FAST_LANE_MAX_CHANGED_FILES:
        reasons.append("exceeds_fast_lane_file_limit")
    if measured and net_additions > FAST_LANE_MAX_NET_ADDITIONS:
        reasons.append("exceeds_fast_lane_net_additions")
    if measured and deletions > FAST_LANE_MAX_DELETIONS:
        reasons.append("exceeds_fast_lane_deletions")
    if touches_redline:
        reasons.append("touches_redline_surface")
    if bloat_detected:
        reasons.append("architecture_bloat_pure_additive")
    fast_lane_eligible = bool(
        len(files) <= FAST_LANE_MAX_CHANGED_FILES
        and (not measured or (net_additions <= FAST_LANE_MAX_NET_ADDITIONS and deletions <= FAST_LANE_MAX_DELETIONS))
        and not touches_redline and not bloat_detected
    )
    return {
        "schema_version": PREMERGE_VOLUME_BUDGET_SCHEMA_VERSION,
        "measured": measured, "changed_file_count": len(files),
        "additions": additions, "deletions": deletions, "net_additions": net_additions,
        "del_add_ratio": del_add_ratio, "added_production_files": added_production_files,
        "touches_redline_surface": touches_redline, "fast_lane_eligible": fast_lane_eligible,
        "review_lane": "fast_lane" if fast_lane_eligible else "slow_lane",
        "architecture_bloat_detected": bloat_detected, "reasons": reasons,
    }


def _gate_status(
    *,
    execute: bool,
    changed_files: list[str],
    direct_checks: list[dict[str, Any]],
    catalog_run: dict[str, Any],
    risk_profile_run: dict[str, Any] | None,
    boundary_run: dict[str, Any] | None,
    manual_holds: list[dict[str, str]],
    self_review_head: str | None = None,
    self_merge_delegation: str = "unknown",
) -> dict[str, Any]:
    runs = (catalog_run, risk_profile_run, boundary_run)
    return dict(effect_runtime_result("capabilities.pr_review.premerge", {
        "self_merge_delegation": self_merge_delegation,
        "execute": execute, "changed": bool(changed_files),
        "direct_failures": sum(check.get("ok") is not True for check in direct_checks),
        "run_failures": sum(isinstance(run, dict) and run.get("ok") is not True for run in runs),
        "manual_holds": len(manual_holds), "self_review_head": self_review_head,
    }))


def _check_command(check: dict[str, Any]) -> str:
    normalized_value = check.get('normalized')
    normalized = normalized_value if isinstance(normalized_value, dict) else {}
    display_argv = normalized.get("display_argv")
    if isinstance(display_argv, list) and display_argv:
        return " ".join(str(part) for part in display_argv)
    return str(check.get("command") or "")


def _run_summary(run: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(run, dict):
        return None
    selected_checks = [c for c in run.get("selected_checks", []) if isinstance(c, dict)]
    failures = [c for c in selected_checks if c.get("ok") is False]
    executed = run.get("executed_check_count")
    if executed is None:
        executed = sum(
            1 for c in selected_checks
            if not c.get("reused") and str(c.get("status") or "") not in {"", "ready", "skipped"}
        )
    reused = run.get("reused_check_count")
    if reused is None:
        reused = sum(1 for c in selected_checks if c.get("reused"))
    failed = run.get("failure_count")
    return {
        "ok": bool(run.get("ok")),
        "selected_check_count": int(run.get("selected_check_count") or len(selected_checks)),
        "executed_check_count": int(executed),
        "reused_check_count": int(reused),
        "failure_count": int(failed) if failed is not None else len(failures),
        "warning_count": int(run.get("warning_count") or 0),
        "advisory_failure_count": int(run.get("advisory_failure_count") or 0),
        "selected_commands": [_check_command(check) for check in selected_checks],
        "failed_commands": [_check_command(check) for check in failures],
    }


def build_validation_summary(
    *,
    direct_checks: list[dict[str, Any]],
    catalog_run: dict[str, Any],
    risk_profile_run: dict[str, Any] | None,
    boundary_run: dict[str, Any] | None,
    parallel_jobs: int | None = None,
) -> dict[str, Any]:
    direct_failures = [check for check in direct_checks if check.get("ok") is False]
    direct_commands = [str(check.get("command") or "") for check in direct_checks]
    run_summaries = {
        "catalog_run": _run_summary(catalog_run),
        "risk_profile_run": _run_summary(risk_profile_run),
        "boundary_run": _run_summary(boundary_run),
    }
    active = [run for run in run_summaries.values() if run is not None]
    selected_commands = [cmd for run in active for cmd in run["selected_commands"]]
    failed_commands = [cmd for run in active for cmd in run["failed_commands"]]
    failed_commands.extend(str(check.get("command") or "") for check in direct_failures)

    def total(field: str) -> int:
        return sum(int(run[field]) for run in active)

    summary_payload: dict[str, Any] = {
        "schema_version": PREMERGE_VALIDATION_SUMMARY_SCHEMA_VERSION,
        "direct_check_count": len(direct_checks),
        "direct_failure_count": len(direct_failures),
        "selected_check_count": total("selected_check_count"),
        "executed_check_count": total("executed_check_count"),
        "reused_check_count": total("reused_check_count"),
        "failure_count": len(direct_failures) + total("failure_count"),
        "warning_count": total("warning_count"),
        "advisory_failure_count": total("advisory_failure_count"),
        "direct_commands": [command for command in direct_commands if command],
        "selected_commands": selected_commands,
        "all_commands": [command for command in [*direct_commands, *selected_commands] if command],
        "failed_commands": [command for command in failed_commands if command],
        "runs": run_summaries,
    }
    limited_out = (catalog_run.get("catalog_plan") or {}).get("limited_out_commands")
    if limited_out:
        # Sections share the same checkout and base. Compare argv, never display
        # strings or script names. Selection alone says nothing about success.
        selected_keys = {
            premerge_check_reuse_key(norm)
            for run in (catalog_run, risk_profile_run, boundary_run) if run
            for check in run.get("selected_checks", [])
            if isinstance(check, dict) and (norm := check.get("normalized")) and norm.get("ok")
        }
        unselected = []
        for command in limited_out:
            try:
                normalized = normalize_canary_command(command, repo_root=Path(catalog_run["repo_root"]))
            except (ValueError, OSError, RuntimeError):
                # An unselected path may be malformed or a symlink loop.
                normalized = {}
            if not normalized.get("ok"):
                unselected.append("<invalid catalog command>")
            elif premerge_check_reuse_key(normalized) not in selected_keys:
                unselected.append(shlex.join(normalized["display_argv"]))
        summary_payload["catalog_overflow"] = {
            "limit": catalog_run["limit"],
            "matched_check_count": catalog_run["matched_check_count"],
            "unselected_check_count": len(unselected),
            "unselected_commands": unselected[:12],
        }
    if parallel_jobs is not None:
        summary_payload["parallel_jobs"] = _coerce_parallel_jobs(parallel_jobs)
    return summary_payload


def apply_change_quality_verification(
    payload: dict[str, Any],
    verification: dict[str, Any],
) -> dict[str, Any]:
    """Attach goal policy evidence and fail the merge gate when strict receipt fails."""

    payload["change_quality_qualification"] = {
        key: value for key, value in verification.items() if key != "receipt_path"
    }
    enforced_failure = bool(
        verification.get("enforcement_applied")
        and verification.get("ok") is False
    )
    gate_value = payload.get('gate')
    gate = gate_value if isinstance(gate_value, dict) else {}
    summary_value = payload.get('validation_summary')
    summary = summary_value if isinstance(summary_value, dict) else {}
    gate["quality_receipt_failure_count"] = 1 if enforced_failure else 0
    summary["policy_failure_count"] = 1 if enforced_failure else 0
    if enforced_failure:
        gate.pop("self_review_head", None)
        status = str(verification.get("status") or "receipt_invalid")
        gate.update(
            {
                "status": f"quality_{status}",
                "automated_checks_passed": False,
                "merge_gate_passed": False,
                "self_merge_allowed": False,
                "self_merge_validation_passed": False,
            }
        )
        summary["failure_count"] = int(summary.get("failure_count") or 0) + 1
        payload["ok"] = False
    payload["gate"] = gate
    payload["validation_summary"] = summary
    fields = payload.get("recommended_pr_comment_fields")
    if isinstance(fields, list) and "change_quality_receipt" not in fields:
        fields.append("change_quality_receipt")
    return payload


def _is_suite_level_failure(
    item: Mapping[str, Any],
    *,
    selected_check_ids: set[int],
    suite_failure_ids: set[int],
    selected_checks: list[dict[str, Any]],
    downgraded_checks: list[dict[str, Any]],
) -> bool:
    if id(item) in suite_failure_ids:
        return True
    if item.get("schema_version") == CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION:
        return True
    if id(item) in selected_check_ids:
        return False
    item_command = item.get("command")
    item_normalized = item.get("normalized")
    item_script = (
        item_normalized.get("script")
        if isinstance(item_normalized, Mapping)
        else None
    )
    if item_command is None and item_script is None:
        return True
    item_index = item.get("check_index")
    for check in (*downgraded_checks, *selected_checks):
        check_normalized = check.get("normalized")
        check_script = (
            check_normalized.get("script")
            if isinstance(check_normalized, Mapping)
            else None
        )
        same_command = item_command is not None and item_command == check.get("command")
        same_script = item_script is not None and item_script == check_script
        if not (same_command or same_script):
            continue
        if (
            item_index is not None
            and check.get("check_index") is not None
            and item_index != check.get("check_index")
        ):
            continue
        return False
    return True


def _recompute_smoke_run_status(
    run: dict[str, Any],
    *,
    downgraded_checks: list[dict[str, Any]] | None = None,
) -> None:
    selected_checks = [
        item for item in run.get("selected_checks", [])
        if isinstance(item, dict)
    ]
    results = [item for item in selected_checks if item.get("status")]
    check_failures = [item for item in results if not item.get("ok")]

    selected_check_ids = {id(item) for item in selected_checks}
    downgraded = list(downgraded_checks or [])
    explicit_suite_guard_failures = [
        item for item in run.get("suite_guard_failures", [])
        if isinstance(item, dict)
    ]
    explicit_cleanup_failures = [
        item for item in run.get("cleanup_failures", [])
        if isinstance(item, dict)
    ]
    explicit_side_effect_failures = [
        item for item in run.get("side_effect_failures", [])
        if isinstance(item, dict) and id(item) not in selected_check_ids
    ]
    suite_failure_ids = {
        id(item)
        for item in (
            *explicit_suite_guard_failures,
            *explicit_cleanup_failures,
            *explicit_side_effect_failures,
        )
    }

    preserved_suite_failures: list[dict[str, Any]] = []
    preserved_ids: set[int] = set()

    def _append_suite_failure(entry: dict[str, Any]) -> None:
        if id(entry) in preserved_ids:
            return
        if any(entry == existing for existing in preserved_suite_failures):
            return
        preserved_ids.add(id(entry))
        preserved_suite_failures.append(entry)

    for existing_failure in run.get("failures", []):
        if not isinstance(existing_failure, dict):
            continue
        if _is_suite_level_failure(
            existing_failure,
            selected_check_ids=selected_check_ids,
            suite_failure_ids=suite_failure_ids,
            selected_checks=selected_checks,
            downgraded_checks=downgraded,
        ):
            _append_suite_failure(existing_failure)
    for extra_failure in (
        *explicit_suite_guard_failures,
        *explicit_cleanup_failures,
        *explicit_side_effect_failures,
    ):
        _append_suite_failure(extra_failure)

    failures = [*check_failures, *preserved_suite_failures]
    check_side_effect_count = sum(
        1
        for item in check_failures
        if item.get("status") == "failed_tracked_side_effect"
        or bool(item.get("tracked_side_effects"))
    )
    suite_side_effect_count = sum(
        1
        for item in preserved_suite_failures
        if item.get("schema_version") == CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION
        or item.get("status") == "failed_tracked_side_effect"
        or bool(item.get("tracked_side_effects"))
    )
    guard = run.get("side_effect_guard")
    guard_has_side_effects = isinstance(guard, Mapping) and bool(guard.get("tracked_side_effects"))
    unrepresented_side_effect_count = max(
        0,
        int(run.get("tracked_side_effect_failure_count") or 0)
        - (check_side_effect_count + suite_side_effect_count),
    )
    if (
        guard_has_side_effects
        and (check_side_effect_count + suite_side_effect_count + unrepresented_side_effect_count) == 0
    ):
        unrepresented_side_effect_count = 1

    total_failure_count = len(failures) + unrepresented_side_effect_count
    has_warnings = bool(run.get("warning_count")) or bool(run.get("warnings"))
    has_dry_run_unsafe = bool(run.get("dry_run")) and int(run.get("unsafe_command_count") or 0) > 0

    run["failures"] = failures
    run["failure_count"] = total_failure_count
    run["advisory_failure_count"] = sum(
        1 for item in results if item.get("status") == "advisory_inherited_failure"
    )
    run["ok"] = total_failure_count == 0 and not has_warnings and not has_dry_run_unsafe
    if "status" in run:
        if run["ok"] and run.get("status") == "failed":
            run["status"] = "passed"
        elif not run["ok"] and run.get("status") == "passed":
            run["status"] = "failed"


def downgrade_inherited_baseline_failures(
    run: dict[str, Any] | None,
    *,
    changed_files: list[str],
) -> dict[str, Any] | None:
    """Apply the baseline exception only to attributable findings in a completed report."""

    if not isinstance(run, dict):
        return run
    changed = {_norm_path(path) for path in changed_files if _norm_path(path)}
    changed_mentions = {path for path in changed}
    for path in list(changed):
        basename = Path(path).name
        if Path(path).suffix:
            changed_mentions.add(basename)

    downgraded_checks: list[dict[str, Any]] = []
    for check in run.get("selected_checks", []):
        if not isinstance(check, dict) or check.get("ok") or check.get("status") != "failed":
            continue
        if check.get("returncode") != 1 or check.get("tracked_side_effects"):
            continue
        normalized = check.get("normalized")
        if not isinstance(normalized, dict) or normalized.get("script") != MAINTAINABILITY_RATCHET_SCRIPT:
            continue
        # The runner derives these paths from the complete JSON report before
        # clipping display output. A traceback or incomplete report has none.
        paths = check.get("maintainability_failure_paths")
        if not isinstance(paths, list) or not paths or not all(isinstance(path, str) and path.strip() for path in paths):
            continue
        finding_paths = {_norm_path(path) for path in paths}
        finding_mentions = finding_paths | {Path(path).name for path in finding_paths if Path(path).suffix}
        if not changed_mentions.isdisjoint(finding_mentions):
            continue
        check.update(
            {
                "ok": True,
                "status": "advisory_inherited_failure",
                "inherited_baseline_failure": True,
                "advisory_reason": (
                    "completed maintainability findings did not involve changed files; "
                    "record it in the PR comment but do not block this diff"
                ),
            }
        )
        downgraded_checks.append(check)
    if downgraded_checks:
        _recompute_smoke_run_status(run, downgraded_checks=downgraded_checks)
    else:
        advisory_count = sum(
            1
            for item in run.get("selected_checks", [])
            if isinstance(item, Mapping) and item.get("status") == "advisory_inherited_failure"
        )
        if advisory_count > 0 or "advisory_failure_count" in run:
            run["advisory_failure_count"] = advisory_count
    return run


def _tier_limits(tier: str) -> dict[str, int | bool]:
    normalized = tier if tier in PREMERGE_TIERS else "standard"
    if normalized == "quick":
        return {"catalog_limit": 3, "profile_limit": 0, "deep": False}
    if normalized == "deep":
        return {"catalog_limit": 0, "profile_limit": 0, "deep": True}
    # Reserve the added vocabulary check without displacing the existing
    # state-machine and heartbeat/quota checks in the standard catalog slice.
    return {"catalog_limit": 10, "profile_limit": 8, "deep": False}


def default_premerge_parallel_jobs(*, fail_fast: bool = False) -> int:
    """Return bounded default parallelism for premerge canary smoke sections."""
    if fail_fast:
        return 1
    return min(4, max(1, (os.cpu_count() or 2) // 2))


def _side_effect_guard_allows_reuse(run: Mapping[str, Any]) -> bool:
    if int(run.get("tracked_side_effect_failure_count") or 0) > 0:
        return False
    if (
        run.get("tracked_side_effects")
        or run.get("suite_guard_failures")
        or run.get("side_effect_failures")
    ):
        return False
    for failure in run.get("failures", []):
        if not isinstance(failure, Mapping):
            continue
        if (
            failure.get("schema_version") == CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION
            or failure.get("status") == "failed_tracked_side_effect"
            or bool(failure.get("tracked_side_effects"))
        ):
            return False
    selected_checks = [
        check for check in run.get("selected_checks", [])
        if isinstance(check, Mapping)
    ]
    for check in selected_checks:
        if check.get("status") == "failed_tracked_side_effect" or bool(check.get("tracked_side_effects")):
            return False
    guard = run.get("side_effect_guard")
    if isinstance(guard, Mapping) and bool(guard.get("tracked_side_effects")):
        return False

    raw_executed = run.get("executed_check_count")
    if raw_executed is not None:
        executed_count = int(raw_executed)
    else:
        executed_count = sum(
            1
            for check in selected_checks
            if check.get("status") in TERMINAL_REUSABLE_STATUSES
            and not check.get("reused")
        )
    if executed_count > 0:
        if not isinstance(guard, Mapping):
            return False
        if guard.get("enforced") is not True:
            return False
        has_initial_key = "git_status_initial_ok" in guard or "git_status_ok" in guard
        if not has_initial_key:
            return False
        if "git_status_initial_ok" in guard and guard.get("git_status_initial_ok") is not True:
            return False
        if "git_status_ok" in guard and guard.get("git_status_ok") is not True:
            return False
        if guard.get("git_status_final_ok") is not True:
            return False
    return True


def _reusable_results_from_run(
    run: Mapping[str, Any] | None,
    *,
    section: str,
    cli_output_base_ref: str,
) -> dict[tuple[tuple[str, ...], str], dict[str, Any]]:
    if not isinstance(run, Mapping):
        return {}
    if not _side_effect_guard_allows_reuse(run):
        return {}
    reusable: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}
    for check in run.get("selected_checks", []):
        if not isinstance(check, dict):
            continue
        if check.get("status") not in TERMINAL_REUSABLE_STATUSES:
            continue
        if check.get("tracked_side_effects"):
            continue
        normalized = check.get("normalized")
        if (
            not isinstance(normalized, dict)
            or not normalized.get("ok")
            or not normalized.get("argv")
        ):
            continue
        key = premerge_check_reuse_key(
            normalized,
            cli_output_base_ref=cli_output_base_ref,
        )
        reusable[key] = {**check, "section": check.get("section") or section}
    return reusable


def _attach_compile_cache_cleanup_failures(
    cleanup_failures: list[dict[str, object]],
    *,
    target_run: dict[str, Any] | None,
) -> None:
    if not cleanup_failures or not isinstance(target_run, dict):
        return
    existing_cleanup = target_run.get("cleanup_failures")
    cleanup_list = list(existing_cleanup) if isinstance(existing_cleanup, list) else []
    cleanup_list.extend(cleanup_failures)
    target_run["cleanup_failures"] = cleanup_list
    existing_failures = target_run.get("failures")
    failure_list = list(existing_failures) if isinstance(existing_failures, list) else []
    failure_list.extend(cleanup_failures)
    target_run["failures"] = failure_list
    target_run["failure_count"] = int(target_run.get("failure_count") or 0) + len(cleanup_failures)
    target_run["ok"] = False


def _review_scope(root: Path, base: str, files: list[str]) -> tuple[str, str]:
    scope = build_change_quality_scope(repo_path=root, base_ref=base, committed_only=True)
    if set(scope["changed_files"]) != set(files):
        raise ValueError("Self-review requires the complete committed diff")
    return scope["head_commit"], scope["scope_fingerprint"]


def build_premerge_validation_gate(
    *,
    self_merge_delegation: str = "unknown",
    changed_files: list[str] | None = None,
    base_ref: str = "origin/main",
    tier: str = "standard",
    execute: bool = True,
    timeout_seconds: float | None = None,
    fail_fast: bool = False,
    include_deep_checks: bool | None = None,
    parallel_jobs: int | None = None,
    progress_callback: ProgressCallback | None = None,
    repo_root: Path | None = None,
    catalog_path: Path | None = None,
    runtime_root: Path | None = None,
) -> dict[str, Any]:
    target_repo_root = (repo_root or REPO_ROOT).resolve()
    base_ref = (base_ref or "origin/main").strip() or "origin/main"
    files = _dedupe(list(changed_files or []))
    scope = _review_scope(target_repo_root, base_ref, files) if execute and self_merge_delegation == "yes" else None
    if files:
        catalog_path = resolve_canary_catalog_path(catalog_path, repo_root=target_repo_root)
    classification = dict(classify_premerge_surfaces(files, repo_root=target_repo_root))
    volume_budget = compute_premerge_volume_budget(files, base_ref=base_ref, repo_root=target_repo_root)
    effective_manual_holds = list(classification.get("manual_holds") or [])
    if volume_budget["architecture_bloat_detected"] and not any(
        isinstance(hold, dict) and hold.get("kind") == "architecture_volume_budget" for hold in effective_manual_holds
    ):
        effective_manual_holds.append({
            "kind": "architecture_volume_budget",
            "reason": (
                f"Diff adds +{volume_budget['additions']}/-{volume_budget['deletions']} lines "
                f"(del/add={float(volume_budget['del_add_ratio']):.2f} < {ARCHITECTURE_BLOAT_MAX_DEL_ADD_RATIO:.2f} "
                f"across {len(files)} files); split into <=500 net-line slices or converge into existing canonical "
                "owners and obtain architectural review before merge."
            ),
        })
    classification["manual_holds"] = effective_manual_holds
    classification["review_lane"] = volume_budget["review_lane"]
    classification["volume_budget"] = volume_budget
    limits = _tier_limits(tier)
    include_deep = bool(limits["deep"] if include_deep_checks is None else include_deep_checks)
    effective_parallel_jobs = (
        1
        if fail_fast
        else (
            _coerce_parallel_jobs(parallel_jobs)
            if parallel_jobs is not None
            else default_premerge_parallel_jobs(fail_fast=False)
        )
    )
    if progress_callback and execute:
        progress_callback(
            {
                "schema_version": "canary_premerge_progress_v0",
                "event": "premerge_started",
                "tier": tier if tier in PREMERGE_TIERS else "standard",
                "changed_file_count": len(files),
                "surfaces": list(classification["surfaces"]),
                "risk_profiles": list(classification["risk_profiles"]),
            }
        )

    direct_timeout = canary_timeout_seconds(timeout_seconds)
    direct_checks = _diff_hygiene_checks(
        base_ref=base_ref,
        execute=execute,
        timeout_seconds=direct_timeout,
        progress_callback=progress_callback,
        repo_root=target_repo_root,
    )
    py_compile = _py_compile_check(
        python_files=list(classification["python_files"]),
        execute=execute,
        timeout_seconds=direct_timeout,
        progress_callback=progress_callback,
        repo_root=target_repo_root,
    )
    if py_compile is not None:
        direct_checks.append(py_compile)

    direct_checks.extend(_typescript_typecheck_checks(
        changed_files=files, execute=execute, timeout_seconds=direct_timeout,
        progress_callback=progress_callback, repo_root=target_repo_root,
    ))

    module_colocation = _module_ceiling_colocation_check(
        changed_files=files,
        base_ref=base_ref,
        execute=execute,
        repo_root=target_repo_root,
    )
    if module_colocation is not None:
        direct_checks.append(module_colocation)

    catalog_run: dict[str, Any]
    risk_profiles = list(classification["risk_profiles"])
    risk_profile_run: dict[str, Any] | None = None
    profile_limit = int(limits["profile_limit"])
    run_risk_profiles = bool(risk_profiles) and not (
        tier == "quick" and profile_limit == 0
    )
    cache_cleanup_failures: list[dict[str, object]] = []
    with _borrowed_worktree_node_modules(target_repo_root), _run_scoped_node_compile_cache(
        cache_cleanup_failures,
        enabled=execute and bool(files),
    ):
        if files:
            catalog_progress = _section_progress_callback(
                progress_callback,
                section="catalog_canaries",
            )
            _emit_section_progress(
                catalog_progress,
                event="section_started",
                selected_hint=int(limits["catalog_limit"]),
            )
            catalog_run = build_canary_smoke_suite_run(
                suite="catalog-plan",
                repo_root=target_repo_root,
                catalog_path=catalog_path,
                changed_files=files,
                include_deep_checks=include_deep,
                max_checks_per_family=3,
                max_checks_per_profile=4,
                limit=int(limits["catalog_limit"]),
                execute=execute,
                timeout_seconds=timeout_seconds,
                fail_fast=fail_fast,
                parallel_jobs=effective_parallel_jobs,
                progress_callback=catalog_progress if execute else None,
                cli_output_base_ref=base_ref,
            )
            _emit_section_progress(
                catalog_progress,
                event="section_finished",
                status="passed" if catalog_run.get("ok") else "failed",
                ok=bool(catalog_run.get("ok")),
                selected_check_count=catalog_run.get("selected_check_count"),
                executed_check_count=catalog_run.get("executed_check_count"),
                reused_check_count=catalog_run.get("reused_check_count"),
                failure_count=catalog_run.get("failure_count"),
            )
            adjusted_catalog_run = downgrade_inherited_baseline_failures(
                catalog_run,
                changed_files=files,
            )
            assert adjusted_catalog_run is not None  # A dictionary input retains a result.
            catalog_run = adjusted_catalog_run
        else:
            catalog_run = _empty_smoke_suite_run(
                suite="catalog-plan",
                reason=(
                    "No changed files were provided, so premerge only runs direct "
                    "diff hygiene checks and skips catalog/risk/boundary smokes."
                ),
                execute=execute,
                timeout_seconds=direct_timeout,
                repo_root=target_repo_root,
            )

        reusable_results = (
            _reusable_results_from_run(
                catalog_run,
                section="catalog_canaries",
                cli_output_base_ref=base_ref,
            )
            if execute and files
            else {}
        )
        if run_risk_profiles:
            risk_progress = _section_progress_callback(
                progress_callback,
                section="risk_profile_smokes",
            )
            _emit_section_progress(
                risk_progress,
                event="section_started",
                profiles=risk_profiles,
                selected_hint=profile_limit,
            )
            risk_profile_run = build_canary_smoke_suite_run(
                suite="default-public",
                repo_root=target_repo_root,
                catalog_path=catalog_path,
                profiles=risk_profiles,
                include_deep_checks=include_deep,
                limit=profile_limit,
                execute=execute,
                timeout_seconds=timeout_seconds,
                fail_fast=fail_fast,
                parallel_jobs=effective_parallel_jobs,
                progress_callback=risk_progress if execute else None,
                cli_output_base_ref=base_ref,
                reusable_results_by_command=reusable_results or None,
            )
            _emit_section_progress(
                risk_progress,
                event="section_finished",
                status="passed" if risk_profile_run.get("ok") else "failed",
                ok=bool(risk_profile_run.get("ok")),
                selected_check_count=risk_profile_run.get("selected_check_count"),
                executed_check_count=risk_profile_run.get("executed_check_count"),
                reused_check_count=risk_profile_run.get("reused_check_count"),
                failure_count=risk_profile_run.get("failure_count"),
            )
            risk_profile_run = downgrade_inherited_baseline_failures(
                risk_profile_run,
                changed_files=files,
            )
    if cache_cleanup_failures:
        _attach_compile_cache_cleanup_failures(
            cache_cleanup_failures,
            target_run=risk_profile_run if isinstance(risk_profile_run, dict) else catalog_run,
        )

    boundary_run: dict[str, Any] | None = None
    if classification["public_boundary_scan_recommended"]:
        boundary_progress = _section_progress_callback(
            progress_callback,
            section="public_boundary",
        )
        _emit_section_progress(boundary_progress, event="section_started", selected_hint=1)
        boundary_run = _public_boundary_changed_files_run(
            changed_files=files,
            execute=execute,
            timeout_seconds=direct_timeout,
            repo_root=target_repo_root,
        )
        _emit_section_progress(
            boundary_progress,
            event="section_finished",
            status="passed" if boundary_run.get("ok") else "failed",
            ok=bool(boundary_run.get("ok")),
            selected_check_count=boundary_run.get("selected_check_count"),
            executed_check_count=boundary_run.get("executed_check_count"),
            failure_count=boundary_run.get("failure_count"),
        )
        boundary_run = downgrade_inherited_baseline_failures(
            boundary_run,
            changed_files=files,
        )

    if scope and scope != _review_scope(target_repo_root, base_ref, files):
        raise ValueError("Self-review scope changed during validation")
    gate = _gate_status(
        self_review_head=scope[0] if scope else None,
        self_merge_delegation=self_merge_delegation,
        execute=execute,
        changed_files=files,
        direct_checks=direct_checks,
        catalog_run=catalog_run,
        risk_profile_run=risk_profile_run,
        boundary_run=boundary_run,
        manual_holds=list(classification["manual_holds"]),
    )
    validation_summary = build_validation_summary(
        direct_checks=direct_checks,
        catalog_run=catalog_run,
        risk_profile_run=risk_profile_run,
        boundary_run=boundary_run,
        parallel_jobs=effective_parallel_jobs,
    )
    ok = gate["status"] in {"passed", "no_changes"} or (
        not execute and gate["status"] in {"preview_only", "manual_review_required", "no_changes"}
    )
    advisory = _build_verify_tree_pack_advisory(
        files,
        repo_root=target_repo_root,
        runtime_root=runtime_root,
    )
    payload = {
        "ok": ok,
        "schema_version": PREMERGE_GATE_SCHEMA_VERSION,
        "repo_root": str(target_repo_root),
        "base_ref": base_ref,
        "tier": tier if tier in PREMERGE_TIERS else "standard",
        "dry_run": not execute,
        "executes_checks": execute,
        "writes_evidence": False,
        "creates_runtime_contract": False,
        "parallel_jobs": effective_parallel_jobs,
        "reused_check_count": validation_summary["reused_check_count"],
        "changed_files": files,
        "classification": classification,
        "volume_budget": volume_budget,
        "direct_checks": direct_checks,
        "catalog_run": catalog_run,
        "risk_profile_run": risk_profile_run,
        "boundary_run": boundary_run,
        **({"cleanup_failures": cache_cleanup_failures} if cache_cleanup_failures else {}),
        "validation_summary": validation_summary,
        "gate": gate,
        **({"verify_tree_pack_advisory": advisory} if advisory is not None else {}),
        "recommended_pr_comment_fields": [
            "changed_surfaces",
            "direct_checks",
            "catalog_canaries",
            "risk_profile_smokes",
            "public_private_boundary",
            "failures_or_skips",
            "manual_holds",
            "merge_decision",
        ],
        "note": (
            "Pre-merge validation is a risk-based gate: it runs diff hygiene, "
            "changed Python compile checks, catalog-selected canaries, risk-profile "
            "smokes, and public/private boundary checks. It reports manual holds for "
            "benchmark-sensitive or reviewer-gated surfaces. Passing validation is "
            "not merge authority: repository policy and exact-head merge readiness "
            "remain separate mandatory gates."
        ),
    }
    if progress_callback and execute:
        progress_callback(
            {
                "schema_version": "canary_premerge_progress_v0",
                "event": "premerge_finished",
                "status": gate["status"],
                "ok": ok,
                "selected_check_count": validation_summary["selected_check_count"],
                "failure_count": validation_summary["failure_count"],
                "manual_hold_count": gate["manual_hold_count"],
            }
        )
    return payload


def _section_progress_callback(
    progress_callback: ProgressCallback | None,
    *,
    section: str,
) -> ProgressCallback | None:
    if progress_callback is None:
        return None

    def callback(event: dict[str, Any]) -> None:
        updated = dict(event)
        updated.setdefault("schema_version", "canary_premerge_progress_v0")
        updated["section"] = section
        progress_callback(updated)

    return callback


def _emit_section_progress(
    progress_callback: ProgressCallback | None,
    *,
    event: str,
    **fields: Any,
) -> None:
    if progress_callback is None:
        return
    progress_callback(
        {
            "schema_version": "canary_premerge_progress_v0",
            "event": event,
            **fields,
        }
    )


def render_premerge_validation_gate_markdown(payload: dict[str, Any]) -> str:
    gate_value = payload.get('gate')
    gate = gate_value if isinstance(gate_value, dict) else {}
    classification_value = payload.get('classification')
    classification = classification_value if isinstance(classification_value, dict) else {}
    lines = [
        "# Pre-Merge Validation Gate",
        "",
        f"- status: `{gate.get('status')}`",
        *([f"- self_review_head: `{gate['self_review_head']}`"] if "self_review_head" in gate else []),
        f"- ok: `{str(payload.get('ok')).lower()}`",
        f"- automated_checks_passed: `{str(gate.get('automated_checks_passed')).lower()}`",
        f"- merge_gate_passed: `{str(gate.get('merge_gate_passed')).lower()}`",
        f"- self_merge_allowed: `{str(gate.get('self_merge_allowed')).lower()}`",
        f"- self_merge_validation_passed: "
        f"`{str(gate.get('self_merge_validation_passed')).lower()}`",
        f"- self_merge_authority: "
        f"`{str((gate.get('self_merge_authority') or {}).get('reason') or '')}`",
        f"- tier: `{payload.get('tier')}`",
        f"- dry_run: `{str(payload.get('dry_run')).lower()}`",
        f"- parallel_jobs: `{payload.get('parallel_jobs')}`",
        f"- reused_checks: `{payload.get('reused_check_count') or 0}`",
        f"- changed_files: `{classification.get('changed_file_count')}`",
        f"- review_lane: `{classification.get('review_lane') or 'fast_lane'}`",
        f"- surfaces: `{', '.join(classification.get('surfaces') or [])}`",
        f"- risk_profiles: `{', '.join(classification.get('risk_profiles') or [])}`",
        f"- manual_holds: `{gate.get('manual_hold_count')}`",
        "",
        str(payload.get("note") or ""),
        "",
        "## Direct Checks",
    ]
    for check in payload.get("direct_checks", []):
        if not isinstance(check, dict):
            continue
        lines.extend(
            [
                f"- `{check.get('id')}`: `{check.get('status')}` "
                f"`{check.get('command')}`",
            ]
        )
        if check.get("stderr_tail"):
            lines.append(f"  stderr_tail: `{str(check.get('stderr_tail')).strip()[-240:]}`")

    def append_run(title: str, run: Any) -> None:
        if not isinstance(run, dict):
            return
        lines.extend(
            [
                "",
                f"## {title}",
                f"- ok: `{str(run.get('ok')).lower()}`",
                f"- selected_checks: `{run.get('selected_check_count')}`",
                f"- executed_checks: `{run.get('executed_check_count')}`",
                f"- reused_checks: `{run.get('reused_check_count') or 0}`",
                f"- failures: `{run.get('failure_count')}`",
                f"- advisory_failures: `{run.get('advisory_failure_count') or 0}`",
                f"- warnings: `{run.get('warning_count')}`",
            ]
        )
        for check in run.get("selected_checks", [])[:12]:
            if not isinstance(check, dict):
                continue
            reused_suffix = " (reused)" if check.get("reused") else ""
            lines.append(f"- `{check.get('status') or 'ready'}` {_check_command(check)}{reused_suffix}")
            if check.get("advisory_reason"):
                lines.append(f"  advisory_reason: {check.get('advisory_reason')}")

    append_run("Catalog Canaries", payload.get("catalog_run"))
    overflow = (payload.get("validation_summary") or {}).get("catalog_overflow")
    if overflow:
        lines.append(
            f"- Catalog limit {overflow['limit']} of {overflow['matched_check_count']} matched. "
            f"Unselected across smoke sections: {overflow['unselected_check_count']}."
        )
        for command in overflow["unselected_commands"]:
            lines.append(f"  - Unselected: `{command}`")
    append_run("Risk Profile Smokes", payload.get("risk_profile_run"))
    append_run("Public Boundary", payload.get("boundary_run"))

    cleanup_failures = payload.get("cleanup_failures") or []
    if cleanup_failures:
        lines.extend(["", "## Cleanup Failures"])
        for failure in cleanup_failures:
            if isinstance(failure, dict):
                lines.append(f"- {failure.get('reason')}")

    quality = payload.get("change_quality_qualification")
    if isinstance(quality, dict):
        evidence_value = quality.get('pr_evidence')
        evidence = evidence_value if isinstance(evidence_value, dict) else {}
        lines.extend(
            [
                "",
                "## Change Quality Receipt",
                f"- status: `{quality.get('status')}`",
                f"- state: `{evidence.get('state')}`",
                f"- ok: `{str(quality.get('ok')).lower()}`",
                f"- enforcement_applied: `{str(quality.get('enforcement_applied')).lower()}`",
                f"- blocking: `{str(evidence.get('blocking')).lower()}`",
                (
                    "- requalification_required: "
                    f"`{str(evidence.get('requalification_required')).lower()}`"
                ),
                f"- summary: {evidence.get('summary')}",
            ]
        )
        if evidence.get("receipt_id"):
            lines.append(f"- receipt_id: `{evidence.get('receipt_id')}`")
        if evidence.get("previous_receipt_id"):
            lines.append(
                f"- previous_receipt_id: `{evidence.get('previous_receipt_id')}`"
            )
        if evidence.get("required_action"):
            lines.append(f"- required_action: {evidence.get('required_action')}")

    manual_holds = classification.get("manual_holds") or []
    if manual_holds:
        lines.extend(["", "## Manual Holds"])
        for hold in manual_holds:
            if isinstance(hold, dict):
                lines.append(f"- `{hold.get('kind')}`: {hold.get('reason')}")
    pack_advisory = payload.get("verify_tree_pack_advisory")
    if isinstance(pack_advisory, dict):
        lines.extend(
            [
                "",
                "## VerifyTree Pack Advisory",
                f"- blocking: `{str(pack_advisory.get('blocking')).lower()}`",
                f"- recommended_action: `{pack_advisory.get('recommended_action')}`",
                f"- matched_paths: `{', '.join(pack_advisory.get('matched_paths') or [])}`",
                f"- note: {pack_advisory.get('note')}",
            ]
        )
        for pack in pack_advisory.get("packs") or []:
            if isinstance(pack, dict):
                lines.append(
                    f"- `{pack.get('pack_id')}` (`{pack.get('repository')}`): "
                    f"status=`{pack.get('status')}`, tiers=`{','.join(pack.get('tiers') or [])}`"
                )
    return "\n".join(lines).rstrip() + "\n"
