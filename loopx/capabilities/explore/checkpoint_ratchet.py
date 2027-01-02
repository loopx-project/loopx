"""Multi-file Git-tree incumbent checkpoint ratchet & dead-end ledger adapter.

All plateau, yardstick-cliff, noise-floor, and fork-brief decision math lives in
TypeScript (`loopx/control_plane/capabilities/checkpoint_ratchet.ts`). This thin
Python adapter performs preview-by-default Git working-tree capture (`git write-tree`
over an isolated temporary index excluding `.loopx` and `.local`), GC-safe checkpoint
ref pinning (`refs/loopx/checkpoints/...`), atomic multi-file tree restoration,
bounded optional verification probe execution (`shell=False`), and durable Goal
ratchet-ledger persistence.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

from ...control_plane.runtime.file_paths import open_binary_read_sharing_delete
from .explore_regular_file_io import (
    atomic_write_regular_bytes,
    open_regular_binary_read,
    read_regular_bytes,
    read_regular_json,
    reject_symlink_or_non_regular_if_exists,
)
from .quantitative_planning import _as_dict, _as_list, _call_ts_owner

CHECKPOINT_RATCHET_REPORT_SCHEMA = "loopx_explore_checkpoint_ratchet_report_v0"
CHECKPOINT_RATCHET_STORE_SCHEMA = "loopx_explore_checkpoint_ratchet_store_v0"
_OVERVIEW_PREFIX = '{"overview": '
_OVERVIEW_BYTES = 128 * 1024
_OVERVIEW_SERIES = 4
_OVERVIEW_POINTS = 16
_GIT_OID_RE = re.compile(r"^[0-9a-f]{40}$")
_SAFE_REF_TOKEN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_PROTECTED_PREFIXES = (".loopx", ".local", ".git")


def _sanitize_ref_segment(raw: str) -> str:
    cleaned = _SAFE_REF_TOKEN_RE.sub("_", raw.strip()).strip("._-")
    return (cleaned or "default")[:80]


def _is_protected_relpath(rel_posix: str) -> bool:
    first = rel_posix.split("/", 1)[0]
    return first in _PROTECTED_PREFIXES


def _git_run(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=env,
        input=input_bytes,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(args[:2])} failed: {stderr or proc.returncode}")
    return proc


def verify_git_worktree_root(workspace_dir: Path) -> Path:
    resolved = workspace_dir.resolve()
    if not resolved.is_dir():
        raise ValueError("workspace directory does not exist")
    proc = _git_run(["rev-parse", "--show-toplevel"], cwd=resolved)
    toplevel = Path(proc.stdout.decode("utf-8").strip()).resolve()
    if toplevel != resolved:
        raise ValueError("checkpoint-ratchet requires workspace_dir to be a Git working-tree root")
    return resolved


def source_state_sha256_for_tree(tree_oid: str) -> str:
    if not _GIT_OID_RE.match(tree_oid):
        raise ValueError("tree_oid requires a 40-character lowercase hex Git tree OID")
    return hashlib.sha256(f"git-tree:{tree_oid}".encode("utf-8")).hexdigest()


def capture_workspace_git_tree(
    workspace_dir: Path,
    *,
    goal_id: str,
    checkpoint_id: str,
    pin_ref: bool = False,
) -> tuple[str, str, bool]:
    """Snapshot tracked and non-ignored untracked workspace files into a Git tree OID
    using an isolated temporary GIT_INDEX_FILE (leaving HEAD, real index, `.loopx`,
    and `.local` untouched)."""
    root = verify_git_worktree_root(workspace_dir)
    idx_proc = _git_run(["rev-parse", "--git-path", "index"], cwd=root)
    real_index_raw = idx_proc.stdout.decode("utf-8").strip()
    real_index = (root / real_index_raw) if not os.path.isabs(real_index_raw) else Path(real_index_raw)

    with tempfile.TemporaryDirectory(prefix="loopx-cp-idx-") as tmpdir:
        temp_index = Path(tmpdir) / "index"
        try:
            index_bytes = read_regular_bytes(real_index, reject_hardlinks=False)
        except FileNotFoundError:
            index_bytes = None
        if index_bytes is not None:
            atomic_write_regular_bytes(temp_index, index_bytes, mode=0o600, fsync_directory=False)
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = str(temp_index)

        _git_run(["add", "-A", "--", "."], cwd=root, env=env)
        subprocess.run(
            ["git", "rm", "-r", "--cached", "--ignore-unmatch", "--quiet", "--", ".loopx", ".local"],
            cwd=str(root),
            env=env,
            capture_output=True,
            check=False,
        )
        tree_proc = _git_run(["write-tree"], cwd=root, env=env)
        tree_oid = tree_proc.stdout.decode("utf-8").strip().lower()
        if not _GIT_OID_RE.match(tree_oid):
            raise ValueError("git write-tree returned an invalid tree OID")

    state_sha = source_state_sha256_for_tree(tree_oid)
    pinned = False
    if pin_ref:
        commit_env = dict(os.environ)
        commit_env.setdefault("GIT_AUTHOR_NAME", "LoopX Checkpoint Ratchet")
        commit_env.setdefault("GIT_AUTHOR_EMAIL", "checkpoint-ratchet@loopx.local")
        commit_env.setdefault("GIT_COMMITTER_NAME", "LoopX Checkpoint Ratchet")
        commit_env.setdefault("GIT_COMMITTER_EMAIL", "checkpoint-ratchet@loopx.local")
        c_proc = _git_run(
            ["commit-tree", tree_oid, "-m", f"loopx-checkpoint:{checkpoint_id}"],
            cwd=root,
            env=commit_env,
        )
        commit_oid = c_proc.stdout.decode("utf-8").strip().lower()
        ref_name = (
            f"refs/loopx/checkpoints/{_sanitize_ref_segment(goal_id)}/"
            f"{_sanitize_ref_segment(checkpoint_id)}"
        )
        _git_run(["update-ref", ref_name, commit_oid], cwd=root)
        pinned = True
    return tree_oid, state_sha, pinned


class WorkspaceRestoreConflictError(ValueError):
    """Raised before workspace mutation when restoring a Git tree would overwrite or unlink excluded content."""

    def __init__(self, *, target_tree_oid: str, conflicting_paths: list[str]) -> None:
        unique = tuple(sorted(dict.fromkeys(conflicting_paths)))
        self.target_tree_oid = target_tree_oid
        self.conflicting_paths = unique
        joined = ", ".join(unique[:8])
        super().__init__(
            f"workspace restore to {target_tree_oid} blocked by snapshot-excluded path collision: {joined}"
        )


def _parent_within_root_no_symlink(root: Path, rel_posix: str) -> bool:
    parts = [part for part in rel_posix.split("/") if part]
    if not parts or any(part in (".", "..") for part in parts):
        return False
    cur = root
    for seg in parts[:-1]:
        cur = cur / seg
        if cur.is_symlink():
            return False
    try:
        return cur.resolve().is_relative_to(root)
    except OSError:
        return False


def _detect_restore_workspace_conflicts(
    root: Path,
    *,
    target_paths: set[str],
    managed_current_paths: set[str],
) -> list[str]:
    conflicts: set[str] = set()
    for tp in target_paths:
        if _is_protected_relpath(tp):
            conflicts.add(tp)

    ignored_files_proc = _git_run(["ls-files", "-z", "-o", "-i", "--exclude-standard"], cwd=root)
    ignored_files = {
        entry.decode("utf-8").rstrip("/")
        for entry in ignored_files_proc.stdout.split(b"\x00")
        if entry and not _is_protected_relpath(entry.decode("utf-8").rstrip("/"))
    }
    ignored_dirs_proc = _git_run(["ls-files", "-z", "-o", "-i", "--exclude-standard", "--directory"], cwd=root)
    ignored_entries = ignored_files | {
        entry.decode("utf-8").rstrip("/")
        for entry in ignored_dirs_proc.stdout.split(b"\x00")
        if entry and not _is_protected_relpath(entry.decode("utf-8").rstrip("/"))
    }

    target_ancestors: set[str] = set()
    for tp in target_paths:
        parts = tp.split("/")
        for idx in range(1, len(parts)):
            target_ancestors.add("/".join(parts[:idx]))

    for tp in target_paths:
        prefix = f"{tp}/"
        for ig in ignored_entries:
            if ig == tp or ig.startswith(prefix):
                conflicts.add(ig)
        cand = root / tp
        if not os.path.lexists(cand):
            continue
        if not cand.is_symlink() and cand.is_dir():
            for dirpath, dirnames, filenames in os.walk(cand, followlinks=False):
                dir_base = Path(dirpath)
                for dname in list(dirnames):
                    sub_dir = dir_base / dname
                    rel_dir = sub_dir.relative_to(root).as_posix()
                    if sub_dir.is_symlink() and rel_dir not in managed_current_paths:
                        conflicts.add(rel_dir)
                    elif rel_dir in ignored_entries:
                        conflicts.add(rel_dir)
                for fname in filenames:
                    sub_file = dir_base / fname
                    rel_file = sub_file.relative_to(root).as_posix()
                    if _is_protected_relpath(rel_file) or rel_file not in managed_current_paths:
                        conflicts.add(rel_file)
        elif tp not in managed_current_paths:
            conflicts.add(tp)

    for anc in target_ancestors:
        anc_path = root / anc
        if not os.path.lexists(anc_path):
            continue
        if anc_path.is_symlink() or not anc_path.is_dir():
            if _is_protected_relpath(anc) or anc not in managed_current_paths or anc in ignored_entries:
                conflicts.add(anc)

    return sorted(conflicts)


def restore_workspace_git_tree(
    workspace_dir: Path,
    *,
    tree_oid: str,
) -> bool:
    """Atomically restore tracked and non-ignored workspace files to `tree_oid`
    without touching HEAD, real `.git/index`, `.loopx/`, `.local/`, or Git-ignored paths."""
    root = verify_git_worktree_root(workspace_dir)
    normalized_oid = tree_oid.strip().lower()
    if not _GIT_OID_RE.match(normalized_oid):
        raise ValueError("tree_oid requires a 40-character lowercase hex Git tree OID")
    cat_proc = _git_run(["cat-file", "-t", normalized_oid], cwd=root)
    if cat_proc.stdout.decode("utf-8").strip() != "tree":
        raise ValueError(f"Git object {normalized_oid} is not a tree")

    target_proc = _git_run(["ls-tree", "-r", "-z", "--name-only", normalized_oid], cwd=root)
    target_paths = {
        entry.decode("utf-8")
        for entry in target_proc.stdout.split(b"\x00")
        if entry
    }

    current_proc = _git_run(["ls-files", "-z", "-c", "-o", "--exclude-standard"], cwd=root)
    current_paths = [
        entry.decode("utf-8")
        for entry in current_proc.stdout.split(b"\x00")
        if entry
    ]
    managed_current_paths = {
        rel_posix for rel_posix in current_paths if not _is_protected_relpath(rel_posix)
    }

    conflicts = _detect_restore_workspace_conflicts(
        root,
        target_paths=target_paths,
        managed_current_paths=managed_current_paths,
    )
    if conflicts:
        raise WorkspaceRestoreConflictError(
            target_tree_oid=normalized_oid,
            conflicting_paths=conflicts,
        )

    for rel_posix in current_paths:
        if _is_protected_relpath(rel_posix) or rel_posix in target_paths:
            continue
        if not _parent_within_root_no_symlink(root, rel_posix):
            continue
        candidate = root / rel_posix
        if candidate.is_symlink() or candidate.is_file():
            candidate.unlink(missing_ok=True)
            parent = candidate.parent
            while parent != root and parent.is_dir() and not parent.is_symlink():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent

    # Prune any remaining empty non-ignored directories blocking a target leaf file.
    for tp in sorted(target_paths):
        cand = root / tp
        if os.path.lexists(cand) and not cand.is_symlink() and cand.is_dir():
            for dirpath, _dirnames, _filenames in os.walk(cand, topdown=False, followlinks=False):
                Path(dirpath).rmdir()

    with tempfile.TemporaryDirectory(prefix="loopx-cp-restore-") as tmpdir:
        temp_index = Path(tmpdir) / "index"
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = str(temp_index)
        _git_run(["read-tree", normalized_oid], cwd=root, env=env)
        _git_run(["checkout-index", "-f", "-a"], cwd=root, env=env)

    observed_oid, _, _ = capture_workspace_git_tree(
        root,
        goal_id="verify",
        checkpoint_id="verify",
        pin_ref=False,
    )
    return observed_oid == normalized_oid


def run_bounded_probe_command(
    argv: list[str],
    *,
    cwd: Path,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    if not isinstance(argv, list) or not (1 <= len(argv) <= 32):
        raise ValueError("eval_cmd requires an argv list of 1 to 32 strings")
    clean_argv: list[str] = []
    for idx, token in enumerate(argv):
        if not isinstance(token, str) or not token.strip() or any(ord(c) < 32 for c in token):
            raise ValueError(f"eval_cmd[{idx}] requires a non-empty control-free string")
        clean_argv.append(token)
    if timeout_seconds <= 0 or timeout_seconds > 600:
        raise ValueError("eval_timeout_seconds must be within (0, 600]")

    try:
        proc = subprocess.run(
            clean_argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "verification_passed": False,
            "authoritative_value": None,
            "proxy_value": None,
            "repeat_authoritative_values": [],
            "mechanism_family": None,
            "summary": "verification probe timed out",
        }

    stdout_lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
    parsed: dict[str, Any] | None = None
    for candidate_text in ([proc.stdout.strip()] + list(reversed(stdout_lines[-5:]))):
        if not candidate_text.startswith("{"):
            continue
        try:
            obj = json.loads(candidate_text)
            if isinstance(obj, dict):
                parsed = obj
                break
        except json.JSONDecodeError:
            continue

    if parsed is None:
        return {
            "verification_passed": False,
            "authoritative_value": None,
            "proxy_value": None,
            "repeat_authoritative_values": [],
            "mechanism_family": None,
            "summary": f"probe exited {proc.returncode} without JSON measurement output",
        }

    if "verification_passed" in parsed:
        ver_ok = bool(parsed["verification_passed"]) and proc.returncode == 0
    elif "pytest_ok" in parsed:
        ver_ok = bool(parsed["pytest_ok"]) and proc.returncode == 0
    else:
        ver_ok = proc.returncode == 0

    auth_raw = parsed.get("authoritative_value", parsed.get("val_score"))
    proxy_raw = parsed.get("proxy_value", parsed.get("dev_score"))
    repeats_raw = parsed.get("repeat_authoritative_values")
    repeats = (
        [float(x) for x in repeats_raw if isinstance(x, (int, float)) and not isinstance(x, bool)]
        if isinstance(repeats_raw, list)
        else []
    )
    mech = parsed.get("mechanism_family")
    summary = parsed.get("summary")
    return {
        "verification_passed": ver_ok,
        "authoritative_value": float(auth_raw) if isinstance(auth_raw, (int, float)) and not isinstance(auth_raw, bool) else None,
        "proxy_value": float(proxy_raw) if isinstance(proxy_raw, (int, float)) and not isinstance(proxy_raw, bool) else None,
        "repeat_authoritative_values": repeats[:16],
        "mechanism_family": str(mech).strip()[:80] if isinstance(mech, str) and mech.strip() else None,
        "summary": str(summary).strip()[:240] if isinstance(summary, str) and summary.strip() else None,
    }


def _ratchet_store_path(runtime_root: Path, goal_id: str) -> Path:
    return runtime_root / "goals" / goal_id / "explore_checkpoint_ratchet.json"


def _load_ratchet_store(runtime_root: Path, goal_id: str) -> dict[str, Any]:
    path = _ratchet_store_path(runtime_root, goal_id)
    try:
        data = read_regular_json(path)
    except FileNotFoundError:
        return {"schema_version": CHECKPOINT_RATCHET_STORE_SCHEMA, "goal_id": goal_id, "nodes": {}}
    if not isinstance(data, dict):
        return {"schema_version": CHECKPOINT_RATCHET_STORE_SCHEMA, "goal_id": goal_id, "nodes": {}}
    nodes = data.get("nodes")
    return {
        "schema_version": CHECKPOINT_RATCHET_STORE_SCHEMA,
        "goal_id": goal_id,
        "nodes": nodes if isinstance(nodes, dict) else {},
    }


def read_checkpoint_ratchet_overview(runtime_root: Path, goal_id: str) -> dict[str, Any] | None:
    """Read the compact view at the start of the same atomically written store."""
    path = _ratchet_store_path(runtime_root, goal_id)
    try:
        if sys.platform == "win32":
            if reject_symlink_or_non_regular_if_exists(path, reject_hardlinks=True) is None:
                return None
            handle_ctx = open_binary_read_sharing_delete(path)
        else:
            handle_ctx = open_regular_binary_read(path, reject_hardlinks=True)
        with handle_ctx as handle:
            # Legacy state has archived checkpoints, but no per-attempt
            # executed decisions. Do not reconstruct them from scores.
            start = handle.read(len(_OVERVIEW_PREFIX))
            if start != _OVERVIEW_PREFIX.encode("ascii"):
                return None
            preview = handle.read(_OVERVIEW_BYTES).decode("ascii", errors="replace")
            value, _ = json.JSONDecoder().raw_decode(preview)
    except FileNotFoundError:
        return None
    if not isinstance(value, dict) or value.get("goal_id") != goal_id:
        raise ValueError("checkpoint overview Goal mismatch")
    return value


def _checkpoint_plot_point(
    latest: dict[str, Any],
    incumbent: dict[str, Any],
    prior: list[Any],
    *,
    workspace_restored: bool,
    fork_proposed: bool,
) -> dict[str, Any]:
    """Project recorded values and transition flags without computing a decision."""
    # At a scope change, an older incumbent from the node may still exist.
    # Require the same source to have been observed in this series.
    observed = {key: latest[key] for key in ("checkpoint_id", "candidate_ref", "tree_oid")}
    observed["value"] = latest["authoritative_value"]
    candidates = [item["retained"] for item in prior if isinstance(item.get("retained"), dict)]
    retained = next((
        point for point in reversed([*candidates, observed])
        if point["checkpoint_id"] == incumbent.get("checkpoint_id")
        and point["tree_oid"] == incumbent.get("tree_oid")
    ), None)
    return {
        **observed,
        "verification_passed": latest["verification_passed"],
        "retained": retained,
        "restored": workspace_restored,
        "fork_proposed": fork_proposed,
    }


def _checkpoint_overview(goal_id: str, nodes: dict[str, Any]) -> dict[str, Any]:
    populated = [
        {"node_id": node_id, **overview}
        for node_id, node in nodes.items()
        if isinstance(overview := _as_dict(node).get("overview"), dict)
    ]
    return {"goal_id": goal_id, "series": populated[-_OVERVIEW_SERIES:][::-1],
            "partial": len(populated) < len(nodes) or len(populated) > _OVERVIEW_SERIES}


def _atomic_write_json(path: Path, payload: dict[str, Any], *, compact_overview: bool = False) -> None:
    overview = None
    if compact_overview:
        # The preview uses only typed metric fields and fixed-size checkpoint
        # identifiers. Keep the archived state behind a bounded first member.
        overview = json.dumps(payload["overview"], ensure_ascii=True, separators=(",", ":"))
        if len(overview) > _OVERVIEW_BYTES:
            overview = json.dumps({"goal_id": payload["goal_id"], "series": [], "partial": True})
    if overview is not None:
        remainder = {key: value for key, value in payload.items() if key != "overview"}
        chunks = json.JSONEncoder(indent=2, ensure_ascii=False).iterencode(remainder)
        next(chunks)  # The header already opened the object.
        serialized = _OVERVIEW_PREFIX + overview + ",\n" + "".join(chunks) + "\n"
    else:
        serialized = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    atomic_write_regular_bytes(
        path,
        serialized.encode("utf-8"),
        mode=0o600,
        reject_existing_symlink=True,
        reject_existing_hardlinks=True,
        fsync_directory=True,
    )


def evaluate_checkpoint_ratchet_decision(params: dict[str, Any]) -> dict[str, Any]:
    return _call_ts_owner(
        "explore.checkpoint_ratchet.evaluate",
        params,
        path="checkpoint_ratchet",
        large_local_snapshot=True,
    )


def run_goal_checkpoint_ratchet(
    *,
    runtime_root: Path,
    workspace_dir: Path,
    goal_id: str,
    node_id: str,
    authoritative: dict[str, Any],
    proxy: dict[str, Any] | None = None,
    checkpoint_id: str,
    candidate_ref: str | None = None,
    todo_id: str | None = None,
    verification_passed: bool | None = None,
    authoritative_value: float | None = None,
    repeat_authoritative_values: list[float] | None = None,
    proxy_value: float | None = None,
    token_cost: float | None = None,
    mechanism_family: str | None = None,
    summary: str | None = None,
    eval_cmd: list[str] | None = None,
    eval_timeout_seconds: float = 60.0,
    open_todos_remaining: int = 0,
    is_terminal_boundary: bool | None = None,
    min_stall_steps: int | None = None,
    theoretical_bound: float | None = None,
    calibration_repeats: list[float] | None = None,
    fork_on_verification_failure: bool | None = None,
    fork_on_incumbent_regression: bool | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    root = verify_git_worktree_root(workspace_dir)
    if eval_cmd is not None:
        probe = run_bounded_probe_command(eval_cmd, cwd=root, timeout_seconds=eval_timeout_seconds)
        resolved_ver_ok = probe["verification_passed"] if verification_passed is None else bool(verification_passed)
        resolved_auth = probe["authoritative_value"] if authoritative_value is None else float(authoritative_value)
        resolved_proxy = probe["proxy_value"] if proxy_value is None else float(proxy_value)
        resolved_repeats = (
            probe["repeat_authoritative_values"]
            if not repeat_authoritative_values
            else [float(x) for x in repeat_authoritative_values]
        )
        resolved_mech = mechanism_family or probe["mechanism_family"]
        resolved_summary = summary or probe["summary"]
    else:
        if verification_passed is None:
            raise ValueError("checkpoint-ratchet requires --verification-passed/--no-verification-passed or --eval-cmd-json")
        resolved_ver_ok = bool(verification_passed)
        resolved_auth = float(authoritative_value) if authoritative_value is not None else None
        resolved_proxy = float(proxy_value) if proxy_value is not None else None
        resolved_repeats = [float(x) for x in (repeat_authoritative_values or [])]
        resolved_mech = mechanism_family
        resolved_summary = summary

    pin_now = bool(execute and resolved_ver_ok)
    tree_oid, state_sha, ref_pinned = capture_workspace_git_tree(
        root,
        goal_id=goal_id,
        checkpoint_id=checkpoint_id,
        pin_ref=pin_now,
    )

    store = _load_ratchet_store(runtime_root, goal_id)
    node_state = _as_dict(_as_dict(store.get("nodes")).get(node_id))
    prior_checkpoints = [
        dict(item)
        for item in _as_list(node_state.get("checkpoints"))
        if isinstance(item, dict) and item.get("checkpoint_id") != checkpoint_id
    ]
    prior_dead_ends = [
        dict(item)
        for item in _as_list(node_state.get("dead_ends"))
        if isinstance(item, dict)
    ]

    obs: dict[str, Any] = {
        "checkpoint_id": checkpoint_id,
        "candidate_ref": candidate_ref or checkpoint_id,
        "todo_id": todo_id,
        "tree_oid": tree_oid,
        "source_state_sha256": state_sha,
        "verification_passed": resolved_ver_ok,
        "authoritative_value": resolved_auth,
        "proxy_value": resolved_proxy,
        "token_cost": float(token_cost) if token_cost is not None else None,
        "mechanism_family": resolved_mech,
        "summary": resolved_summary,
    }
    if resolved_repeats:
        obs["repeat_authoritative_values"] = resolved_repeats

    all_checkpoints = [*prior_checkpoints, obs][-256:]
    ts_req: dict[str, Any] = {
        "node_id": node_id,
        "authoritative": authoritative,
        "proxy": proxy,
        "checkpoints": all_checkpoints,
        "open_todos_remaining": int(open_todos_remaining),
        "prior_dead_ends": prior_dead_ends[-64:],
    }
    if is_terminal_boundary is not None:
        ts_req["is_terminal_boundary"] = bool(is_terminal_boundary)
    if min_stall_steps is not None:
        ts_req["min_stall_steps"] = int(min_stall_steps)
    if theoretical_bound is not None:
        ts_req["theoretical_bound"] = float(theoretical_bound)
    if calibration_repeats is not None:
        ts_req["calibration_repeats"] = [float(x) for x in calibration_repeats]
    if fork_on_verification_failure is not None:
        ts_req["fork_on_verification_failure"] = bool(fork_on_verification_failure)
    if fork_on_incumbent_regression is not None:
        ts_req["fork_on_incumbent_regression"] = bool(fork_on_incumbent_regression)

    decision = evaluate_checkpoint_ratchet_decision(ts_req)

    workspace_restored = False
    restored_tree_oid: str | None = None
    restored_tree_verified = False

    if execute:
        inc_cp = _as_dict(decision.get("incumbent_checkpoint"))
        target_tree = inc_cp.get("tree_oid")
        if decision.get("should_restore_incumbent") is True and isinstance(target_tree, str) and target_tree:
            try:
                restored_tree_verified = restore_workspace_git_tree(root, tree_oid=target_tree)
            except WorkspaceRestoreConflictError as conflict_exc:
                return {
                    "ok": False,
                    "schema_version": CHECKPOINT_RATCHET_REPORT_SCHEMA,
                    "error": "workspace_restore_conflict",
                    "restore_conflict": {
                        "reason": "ignored_or_excluded_path_collision",
                        "target_tree_oid": conflict_exc.target_tree_oid,
                        "conflicting_paths": list(conflict_exc.conflicting_paths),
                    },
                    "goal_id": goal_id,
                    "node_id": node_id,
                    "executed": False,
                    "captured_tree_oid": tree_oid,
                    "captured_source_state_sha256": state_sha,
                    "incumbent_ref_pinned": ref_pinned,
                    "workspace_restored": False,
                    "restored_tree_oid": None,
                    "restored_tree_verified": False,
                    "decision": decision,
                }
            if not restored_tree_verified:
                raise ValueError(f"restored workspace tree did not match incumbent tree {target_tree}")
            workspace_restored = True
            restored_tree_oid = target_tree

        updated_dead_ends = list(prior_dead_ends)
        new_de = decision.get("new_dead_end_entry")
        if isinstance(new_de, dict):
            updated_dead_ends = [
                d for d in updated_dead_ends if d.get("checkpoint_id") != new_de.get("checkpoint_id")
            ]
            updated_dead_ends.append(new_de)

        nodes = dict(_as_dict(store.get("nodes")))
        previous = _as_dict(_as_dict(nodes.pop(node_id, None)).get("overview"))
        profile = _as_dict(decision["authoritative"])
        prior_points = _as_list(previous.get("points")) if previous.get("profile") == profile else []
        point = _checkpoint_plot_point(
            _as_dict(decision["latest_checkpoint"]), inc_cp, prior_points,
            workspace_restored=workspace_restored, fork_proposed=decision["should_fork_session"] is True,
        )
        points = [item for item in prior_points if item["checkpoint_id"] != checkpoint_id]
        points.append(point)
        nodes[node_id] = {
            "overview": {"profile": profile, "points": points[-_OVERVIEW_POINTS:],
                         "partial": previous.get("partial") is True or len(points) > _OVERVIEW_POINTS
                         or len(points) < len(all_checkpoints)},
            "node_id": node_id,
            "authoritative": authoritative,
            "proxy": proxy,
            "checkpoints": all_checkpoints,
            "dead_ends": updated_dead_ends[-64:],
            "latest_decision": {
                "checkpoint_id": checkpoint_id,
                "ratchet_trigger": decision.get("ratchet_trigger"),
                "ratchet_disposition": decision.get("ratchet_disposition"),
                "incumbent_checkpoint_id": inc_cp.get("checkpoint_id"),
                "incumbent_tree_oid": inc_cp.get("tree_oid"),
            },
        }
        store["nodes"] = nodes
        store["overview"] = _checkpoint_overview(goal_id, nodes)
        _atomic_write_json(_ratchet_store_path(runtime_root, goal_id), store, compact_overview=True)

        local_loopx_dir = root / ".loopx"
        if local_loopx_dir.is_dir():
            _atomic_write_json(
                local_loopx_dir / "h2_dead_end_ledger.json",
                {
                    "schema_version": "loopx_h2_dead_end_ledger_v0",
                    "goal_id": goal_id,
                    "node_id": node_id,
                    "incumbent_checkpoint": inc_cp,
                    "entries": updated_dead_ends[-64:],
                },
            )

    return {
        "ok": True,
        "schema_version": CHECKPOINT_RATCHET_REPORT_SCHEMA,
        "goal_id": goal_id,
        "node_id": node_id,
        "executed": bool(execute),
        "captured_tree_oid": tree_oid,
        "captured_source_state_sha256": state_sha,
        "incumbent_ref_pinned": ref_pinned,
        "workspace_restored": workspace_restored,
        "restored_tree_oid": restored_tree_oid,
        "restored_tree_verified": restored_tree_verified,
        "decision": decision,
    }
