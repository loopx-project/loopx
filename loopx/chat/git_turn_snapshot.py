"""Lightweight Git/Worktree turn-level change snapshots for LoopX Chat turns.

Captures a non-invasive snapshot of a repository and its live worktrees before
and after a managed turn using a temporary ``GIT_INDEX_FILE`` + ``git write-tree``.
Never mutates the working tree, real index, refs, or hooks, and never publishes
local absolute paths in the emitted summary payload.
"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
from typing import Any

EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
MAX_WORKTREES = 32
MAX_FILES_PER_SNAPSHOT = 100
DEFAULT_BASE_CANDIDATES = ("origin/main", "main", "origin/master", "master")


@dataclass(frozen=True)
class _WorktreeState:
    path: Path
    rel_path: str
    branch: str | None
    head: str | None
    tree: str


@dataclass(frozen=True)
class GitTurnBaseline:
    repo_root: Path
    worktrees: dict[str, _WorktreeState]


def _git_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        **os.environ,
        "LC_ALL": "C",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "SSH_ASKPASS": "/bin/false",
        "GCM_INTERACTIVE": "never",
    }
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    if extra:
        env.update(extra)
    return env


def _run_git(
    cwd: Path,
    args: list[str],
    *,
    timeout: float = 1.5,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            [
                "git",
                "--literal-pathspecs",
                "--no-pager",
                "-C",
                str(cwd),
                "-c",
                "core.quotepath=false",
                "-c",
                "core.hooksPath=/dev/null",
                *args,
            ],
            env=_git_env(extra_env),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _rel_worktree_label(wt_path: Path, repo_root: Path) -> str:
    try:
        rel = wt_path.resolve().relative_to(repo_root.resolve())
        return "" if str(rel) == "." else rel.as_posix()
    except ValueError:
        return wt_path.name


def _write_worktree_snapshot(wt_path: Path, *, timeout: float) -> str | None:
    """Create a temporary Git tree object representing wt_path without modifying .git/index."""
    git_dir_proc = _run_git(wt_path, ["rev-parse", "--git-dir"], timeout=timeout)
    if git_dir_proc is None or git_dir_proc.returncode != 0:
        return None
    git_dir = Path(git_dir_proc.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (wt_path / git_dir).resolve()
    real_index = git_dir / "index"

    with tempfile.TemporaryDirectory(prefix="loopx-git-snap-") as tmp:
        temp_index = Path(tmp) / "index"
        if real_index.exists():
            try:
                shutil.copy2(real_index, temp_index)
            except OSError:
                return None
        extra_env = {"GIT_INDEX_FILE": str(temp_index)}
        add_proc = _run_git(
            wt_path,
            ["add", "-A", "--", "."],
            timeout=timeout,
            extra_env=extra_env,
        )
        if add_proc is None or add_proc.returncode != 0:
            return None
        tree_proc = _run_git(
            wt_path,
            ["write-tree"],
            timeout=timeout,
            extra_env=extra_env,
        )
        if tree_proc is None or tree_proc.returncode != 0:
            return None
        tree = tree_proc.stdout.strip()
        return tree if len(tree) >= 40 else None


def _worktree_tree_sha(wt_path: Path, head: str | None, *, timeout: float) -> str | None:
    """Fast tree SHA: reuse HEAD^{tree} when clean; use temp GIT_INDEX_FILE only when dirty."""
    status = _run_git(wt_path, ["status", "--porcelain", "-z"], timeout=timeout)
    if status is None or status.returncode != 0:
        return None
    if not status.stdout.strip():
        if head:
            head_tree = _run_git(wt_path, ["rev-parse", f"{head}^{{tree}}"], timeout=timeout)
            if head_tree is not None and head_tree.returncode == 0 and len(head_tree.stdout.strip()) >= 40:
                return head_tree.stdout.strip()
        return EMPTY_TREE_SHA
    return _write_worktree_snapshot(wt_path, timeout=timeout)


def _scan_worktrees(repo_root: Path, *, timeout: float) -> tuple[Path, dict[str, _WorktreeState]]:
    deadline = time.monotonic() + max(timeout, 0.2)
    proc = _run_git(repo_root, ["worktree", "list", "--porcelain"], timeout=timeout)
    if proc is None or proc.returncode != 0:
        return repo_root, {}
    entries: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if not line.strip():
            if current.get("worktree"):
                entries.append(current)
            current = {}
            continue
        if " " in line:
            key, val = line.split(" ", 1)
            current[key] = val.strip()
        else:
            current[line.strip()] = "1"
    if current.get("worktree"):
        entries.append(current)

    main_root = repo_root
    for item in entries:
        if item.get("bare") != "1" and not item.get("prunable"):
            candidate = Path(item["worktree"])
            if candidate.exists():
                main_root = candidate.resolve()
                break

    states: dict[str, _WorktreeState] = {}
    for item in entries[:MAX_WORKTREES]:
        remaining = deadline - time.monotonic()
        if remaining <= 0.05:
            break
        if item.get("bare") == "1" or item.get("prunable"):
            continue
        wt_path = Path(item["worktree"])
        if not wt_path.exists():
            continue
        resolved = wt_path.resolve()
        raw_branch = item.get("branch", "")
        branch = (
            raw_branch.removeprefix("refs/heads/")
            if raw_branch.startswith("refs/heads/")
            else (raw_branch or None)
        )
        head = item.get("HEAD") or None
        if head and len(head) < 40:
            head = None
        tree = _worktree_tree_sha(resolved, head, timeout=min(timeout, remaining))
        if not tree:
            continue
        states[str(resolved)] = _WorktreeState(
            path=resolved,
            rel_path=_rel_worktree_label(resolved, main_root),
            branch=branch,
            head=head,
            tree=tree,
        )
    return main_root, states


def capture_git_turn_baseline(
    work_dir: Path | str | None,
    *,
    timeout: float = 1.5,
) -> GitTurnBaseline | None:
    """Capture repository and worktree tree hashes before a managed turn starts."""
    if not work_dir or os.environ.get("LOOPX_DISABLE_GIT_TURN_SNAPSHOT") == "1":
        return None
    path = Path(work_dir).expanduser()
    if not path.exists():
        return None
    top = _run_git(path, ["rev-parse", "--show-toplevel"], timeout=timeout)
    if top is None or top.returncode != 0:
        return None
    repo_root = Path(top.stdout.strip()).resolve()
    main_root, worktrees = _scan_worktrees(repo_root, timeout=timeout)
    if not worktrees:
        return None
    return GitTurnBaseline(repo_root=main_root, worktrees=worktrees)


def _merge_base_for_new_worktree(wt_path: Path, head: str | None, *, timeout: float) -> str:
    if head:
        for candidate in DEFAULT_BASE_CANDIDATES:
            mb = _run_git(wt_path, ["merge-base", candidate, head], timeout=timeout)
            if mb is not None and mb.returncode == 0 and len(mb.stdout.strip()) >= 40:
                return mb.stdout.strip()
        parent = _run_git(wt_path, ["rev-parse", f"{head}^"], timeout=timeout)
        if parent is not None and parent.returncode == 0 and len(parent.stdout.strip()) >= 40:
            return parent.stdout.strip()
    return EMPTY_TREE_SHA


def _diff_tree_summary(
    wt_path: Path,
    before_ref: str,
    after_ref: str,
    *,
    timeout: float,
    excluded_paths: set[str] | None = None,
) -> tuple[list[dict[str, Any]], int, int, int, bool]:
    numstat = _run_git(
        wt_path,
        ["diff", "--numstat", "--no-renames", "-z", before_ref, after_ref],
        timeout=timeout,
    )
    namestatus = _run_git(
        wt_path,
        ["diff", "--name-status", "--no-renames", "-z", before_ref, after_ref],
        timeout=timeout,
    )
    if numstat is None or numstat.returncode != 0:
        return [], 0, 0, 0, False

    statuses: dict[str, str] = {}
    if namestatus is not None and namestatus.returncode == 0:
        parts = namestatus.stdout.split("\0")
        idx = 0
        while idx + 1 < len(parts):
            code = parts[idx].strip()
            fpath = parts[idx + 1]
            if code and fpath:
                statuses[fpath] = code[0]
            idx += 2

    files: list[dict[str, Any]] = []
    total_added = 0
    total_removed = 0
    for row in numstat.stdout.split("\0"):
        if not row:
            continue
        cols = row.split("\t", 2)
        if len(cols) != 3:
            continue
        raw_add, raw_del, fpath = cols
        if not fpath or (excluded_paths and fpath in excluded_paths):
            continue
        binary = raw_add == "-" or raw_del == "-"
        added = 0 if binary else int(raw_add)
        removed = 0 if binary else int(raw_del)
        total_added += added
        total_removed += removed
        files.append(
            {
                "path": fpath,
                "status": statuses.get(fpath, "M"),
                "added": added,
                "removed": removed,
                **({"binary": True} if binary else {}),
            }
        )

    total_files = len(files)
    truncated = total_files > MAX_FILES_PER_SNAPSHOT
    return files[:MAX_FILES_PER_SNAPSHOT], total_added, total_removed, total_files, truncated


def compute_git_turn_changes(
    baseline: GitTurnBaseline | None,
    *,
    timeout: float = 2.0,
) -> dict[str, Any] | None:
    """Compute bounded, public-safe net Git changes across the repo and worktrees."""
    if baseline is None:
        return None
    _, after_states = _scan_worktrees(baseline.repo_root, timeout=timeout)
    if not after_states:
        return None

    sibling_rels_by_wt: dict[str, set[str]] = {}
    for key, state in after_states.items():
        nested: set[str] = set()
        for other_key, other in after_states.items():
            if other_key == key:
                continue
            try:
                rel = other.path.relative_to(state.path).as_posix()
                if rel and rel != ".":
                    nested.add(rel)
            except ValueError:
                continue
        sibling_rels_by_wt[key] = nested

    candidates: list[dict[str, Any]] = []
    for key, after in after_states.items():
        before = baseline.worktrees.get(key)
        if before is not None:
            if before.tree == after.tree and before.head == after.head:
                continue
            before_ref = before.tree
        else:
            before_ref = _merge_base_for_new_worktree(after.path, after.head, timeout=timeout)
        files, added, removed, total_files, truncated = _diff_tree_summary(
            after.path,
            before_ref,
            after.tree,
            timeout=timeout,
            excluded_paths=sibling_rels_by_wt.get(key),
        )
        if not files:
            continue
        candidates.append(
            {
                "schema_version": "git_turn_changes_v0",
                "worktree_rel": after.rel_path,
                "branch": after.branch,
                "before_ref": before_ref,
                "after_ref": after.tree,
                "files": files,
                "added": added,
                "removed": removed,
                "total_files": total_files,
                "truncated": truncated,
            }
        )

    if not candidates:
        return None
    # Prefer the most active worktree (isolated worktrees ahead of root when multiple changed).
    candidates.sort(key=lambda item: (bool(item["worktree_rel"]), item["total_files"]), reverse=True)
    primary = candidates[0]
    if len(candidates) > 1:
        primary["other_worktrees"] = [
            {
                "worktree_rel": item["worktree_rel"],
                "branch": item["branch"],
                "before_ref": item["before_ref"],
                "after_ref": item["after_ref"],
                "files": item["files"][:25],
                "total_files": item["total_files"],
                "added": item["added"],
                "removed": item["removed"],
                "truncated": item["truncated"] or item["total_files"] > 25,
            }
            for item in candidates[1:4]
        ]
    return primary
