from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

from ...control_plane.effect_runtime import (
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
    effect_runtime_result,
)
from ...extensions.process_runtime import retire_owned_process
from .change_quality_regular_file_io import open_regular_binary_read

CHANGE_QUALITY_SCOPE_SCHEMA_VERSION = "change_quality_scope_v0"


# The scope reads a checkout the operator may not control. A repository blocked
# on a stale index lock, a network mount or an oversized history must not hold
# the receipt open with no answer, so every read shares one budget.
GIT_PROBE_TIMEOUT_SECONDS = 10.0


class GitProbeUnavailable(ValueError):
    """Git did not answer inside the read budget, or could not start."""


def _retire_owned_probe(process: subprocess.Popen[Any]) -> None:
    """Stop the read's own session, then drop its pipes unread.

    Git runs helpers -- fsmonitor hooks, pagers -- inside the session it starts
    in, so killing the leader alone leaves them behind. An inherited pipe also
    outlives the leader, so the pipes are closed instead of drained: a drain
    would wait on work this call no longer owns.
    """

    try:
        retire_owned_process(process, process_tree_owned=True)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        # Cleanup is best effort. The read's own timeout or cancellation is the
        # result the caller must receive, even when termination is unconfirmed.
        pass


def _git(
    repo_root: Path,
    *args: str,
    text: bool = False,
) -> subprocess.CompletedProcess[Any]:
    # git emits UTF-8 regardless of the host locale. Pin the codec only in
    # text mode: a non-None encoding would silently flip bytes-mode callers
    # into text mode because CPython treats any of text/encoding/errors as
    # text-mode requests.
    argv = ["git", "-C", str(repo_root), *args]
    budget = GIT_PROBE_TIMEOUT_SECONDS
    try:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
            encoding="utf-8" if text else None,
            errors="replace" if text else None,
            start_new_session=os.name == "posix",
        )
    except OSError as exc:
        raise GitProbeUnavailable(f"git {' '.join(args)} could not start: {exc}") from exc
    try:
        stdout, stderr = process.communicate(timeout=budget)
    except subprocess.TimeoutExpired:
        _retire_owned_probe(process)
        raise GitProbeUnavailable(
            f"git {' '.join(args)} did not answer within {budget:.1f}s"
        ) from None
    except BaseException:
        # A terminal Ctrl-C reaches this process's group, not the session the
        # read started, so the cancellation retires its helpers here and then
        # keeps travelling to its own handler.
        _retire_owned_probe(process)
        raise
    return subprocess.CompletedProcess(
        args=argv, returncode=process.returncode, stdout=stdout, stderr=stderr
    )


def _git_path_text(output: bytes, *, operation: str) -> str:
    """Decode one Git path output without normalizing its contents."""

    raw = bytes(output)
    # Git terminates path output with one LF. Strip only that separator so a
    # repository directory ending in CR or LF keeps its literal name.
    if raw.endswith(b"\n"):
        raw = raw[:-1]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{operation} returned a path that is not valid UTF-8") from None


def resolve_git_root(repo_path: Path) -> Path:
    candidate = repo_path.expanduser().resolve()
    result = _git(candidate, "rev-parse", "--show-toplevel")
    if result.returncode != 0 or not result.stdout:
        detail = bytes(result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise ValueError(f"repo_path is not a git worktree: {candidate}; {detail}")
    root = _git_path_text(result.stdout, operation="git rev-parse --show-toplevel")
    if not root:
        raise ValueError(f"repo_path is not a git worktree: {candidate}")
    return Path(root).resolve()


def _required_git_text(repo_root: Path, *args: str) -> str:
    result = _git(repo_root, *args, text=True)
    value = str(result.stdout or "").strip()
    if result.returncode != 0 or not value:
        detail = str(result.stderr or "").strip()
        raise ValueError(f"git {' '.join(args)} failed: {detail}")
    return value


def _name_only(repo_root: Path, *args: str) -> list[str]:
    """Return the exact paths Git reported, one per NUL-separated record.

    ``-z`` is required at every call site: without it Git quotes non-ASCII
    names (``"\\346\\226\\226..."``) and separates records with newlines, so a
    legal file name that contains a newline, leading or trailing spaces, or a
    literal backslash would arrive as a fragment the caller could not open.
    """

    result = _git(repo_root, *args)
    if result.returncode != 0:
        detail = bytes(result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(args)} failed: {detail}")
    records = bytes(result.stdout or b"").split(b"\0")
    names: list[str] = []
    for record in records:
        if not record:
            continue
        try:
            names.append(record.decode("utf-8"))
        except UnicodeDecodeError:
            raise ValueError(
                "git reported a changed pathname that is not valid UTF-8"
            ) from None
    return names


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def _hash_command_output(
    digest: Any,
    repo_root: Path,
    label: str,
    args: tuple[str, ...],
) -> None:
    result = _git(repo_root, *args)
    if result.returncode != 0:
        detail = bytes(result.stderr or b"").decode("utf-8", errors="replace").strip()
        raise ValueError(f"git {' '.join(args)} failed: {detail}")
    digest.update(label.encode("utf-8"))
    digest.update(b"\0")
    digest.update(bytes(result.stdout or b""))
    digest.update(b"\0")


def _hash_untracked_file(digest: Any, repo_root: Path, relative_path: str) -> None:
    path = repo_root / relative_path
    digest.update(relative_path.encode("utf-8"))
    digest.update(b"\0")
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode):
        digest.update(b"symlink\0")
        digest.update(path.readlink().as_posix().encode("utf-8"))
        digest.update(b"\0")
        return
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(
            f"untracked path is not a regular file or symlink: {relative_path}"
        )
    digest.update(b"file\0")
    with open_regular_binary_read(path, reject_hardlinks=False) as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    digest.update(b"\0")


def build_change_quality_scope(
    *,
    repo_path: Path,
    base_ref: str = "origin/main",
    committed_only: bool = False,
) -> dict[str, Any]:
    repo_root = resolve_git_root(repo_path)
    normalized_base_ref = str(base_ref or "origin/main").strip() or "origin/main"
    if normalized_base_ref.startswith("-"):
        raise ValueError("base_ref cannot start with '-'")
    base_commit = _required_git_text(
        repo_root,
        "rev-parse",
        "--verify",
        "--end-of-options",
        f"{normalized_base_ref}^{{commit}}",
    )
    head_commit = _required_git_text(repo_root, "rev-parse", "--verify", "HEAD^{commit}")
    committed_range = f"{base_commit}...{head_commit}"
    committed = _name_only(
        repo_root,
        "diff",
        "--name-only",
        "-z",
        committed_range,
        "--",
    )
    staged = _name_only(repo_root, "diff", "--name-only", "-z", "--cached")
    unstaged = _name_only(repo_root, "diff", "--name-only", "-z")
    untracked = _name_only(
        repo_root, "ls-files", "--others", "--exclude-standard", "-z"
    )
    if committed_only and (staged or unstaged or untracked):
        raise ValueError("Self-review requires a clean checkout")
    changed_files = _dedupe([*committed, *staged, *unstaged, *untracked])

    digest = hashlib.sha256()
    digest.update(CHANGE_QUALITY_SCOPE_SCHEMA_VERSION.encode("utf-8"))
    digest.update(b"\0")
    digest.update(base_commit.encode("utf-8"))
    digest.update(b"\0")
    digest.update(head_commit.encode("utf-8"))
    digest.update(b"\0")
    _hash_command_output(
        digest,
        repo_root,
        "committed",
        ("diff", "--binary", "--full-index", committed_range, "--"),
    )
    _hash_command_output(
        digest,
        repo_root,
        "staged",
        ("diff", "--binary", "--full-index", "--cached"),
    )
    _hash_command_output(
        digest,
        repo_root,
        "unstaged",
        ("diff", "--binary", "--full-index"),
    )
    for relative_path in sorted(untracked):
        _hash_untracked_file(digest, repo_root, relative_path)

    return {
        "schema_version": CHANGE_QUALITY_SCOPE_SCHEMA_VERSION,
        "base_ref": normalized_base_ref,
        "base_commit": base_commit,
        "head_commit": head_commit,
        "scope_fingerprint": digest.hexdigest(),
        "changed_files": changed_files,
        "changed_file_count": len(changed_files),
        "sources": {
            "committed": committed,
            "staged": staged,
            "unstaged": unstaged,
            "untracked": untracked,
        },
    }


def assess_committed_scope_budget(repo_path: Path, scope: dict[str, Any]) -> dict[str, Any] | None:
    """An advisory over the same committed tree that a PR reviewer can observe."""
    sources = scope["sources"]
    if not sources["committed"] or any(sources[key] for key in ("staged", "unstaged", "untracked")):
        return None
    base, head = scope["base_commit"], scope["head_commit"]
    try:
        result = _git(repo_path, "--no-replace-objects", "diff", "--no-ext-diff", "--no-textconv",
                      "--numstat", "-z", f"{base}...{head}", "--")
        if result.returncode != 0:
            return None
        entries = iter(result.stdout.split(b"\0")[:-1])
        additions = deletions = 0
        for entry in entries:
            added, deleted, path = entry.split(b"\t", 2)
            if not path:  # Git's -z rename/copy format carries two following path records.
                next(entries)
                next(entries)
            if added != b"-" or deleted != b"-":
                additions += int(added)
                deletions += int(deleted)
        history = {}
        if _required_git_text(repo_path, "rev-parse", "--is-shallow-repository") == "false":
            revision_range = f"{base}..{head}"
            history = {
                "commit_count": int(_required_git_text(repo_path, "--no-replace-objects",
                                                       "rev-list", "--count", revision_range)),
                "merge_commit_count": int(_required_git_text(repo_path, "--no-replace-objects",
                                                             "rev-list", "--merges", "--count", revision_range)),
            }
        assessment = effect_runtime_result(
            "capabilities.change_scope_budget.assess",
            {"changed_files": scope["changed_file_count"], "additions": additions,
             "deletions": deletions, **history},
        )
        return assessment if isinstance(assessment, dict) else None
    except (ValueError, StopIteration, EffectRuntimeRemoteError, EffectRuntimeStartupError):
        return None
