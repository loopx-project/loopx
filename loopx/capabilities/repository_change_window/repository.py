from __future__ import annotations

import hashlib
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from ...extensions.process_runtime import retire_owned_process

# A managed commit or push hook must not wait forever on a Git helper. An
# fsmonitor hook, a stale index lock or a checkout on a network mount can
# otherwise hold the hook -- and the operation Git asked it to admit -- open.
GIT_READ_TIMEOUT_SECONDS = 10.0


class RepositoryChangeWindowError(ValueError):
    """A fail-closed repository or pending-change contract error."""


@dataclass(frozen=True, slots=True)
class RepositoryContext:
    root: Path
    common_dir: Path
    repository_id: str
    checkout_kind: str
    checkout_id: str
    branch: str | None
    head_oid: str


def _retire_owned_read(process: subprocess.Popen[bytes]) -> None:
    """Retire the read's own process group and drop its pipes within a deadline.

    The shared runtime bounds termination, Windows ``taskkill`` and pipe
    closure under one budget. Git runs helpers -- fsmonitor hooks, pagers --
    inside the session it starts in, so killing the leader alone leaves them
    behind; an inherited pipe that a descendant still holds must not extend
    the caller's wait either.
    """

    try:
        retire_owned_process(process, process_tree_owned=True)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
        # The answer is already unavailable; cleanup must not replace it with
        # a traceback from a read-only or admission command. The read's own
        # timeout or cancellation remains the caller's result.
        pass


def git(
    repo: Path,
    *args: str,
    check: bool = True,
    input_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one Git read, or refuse when it cannot answer inside its budget.

    An unanswered read is not an empty result. Callers fingerprint a pending
    change, evaluate provider state and install or remove hooks from this one
    entry point; raising here makes those paths fail closed instead of
    reporting a clean worktree they never observed.
    """

    argv = ["git", "-C", str(repo), *args]
    process = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE if input_bytes is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=os.name == "posix",
    )
    try:
        stdout, stderr = process.communicate(
            input=input_bytes, timeout=GIT_READ_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired:
        _retire_owned_read(process)
        raise RepositoryChangeWindowError(
            "git "
            + " ".join(args)
            + f" did not answer within {GIT_READ_TIMEOUT_SECONDS:g} seconds"
        ) from None
    except BaseException:
        # A terminal cancellation reaches this process, not the session the
        # read owns. Retire that session before letting the cancellation
        # continue to its handler.
        _retire_owned_read(process)
        raise
    result = subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
    if check and result.returncode != 0:
        detail = (
            result.stderr.decode("utf-8", errors="replace").strip()
            or result.stdout.decode("utf-8", errors="replace").strip()
            or "git command failed"
        )
        raise RepositoryChangeWindowError(detail)
    return result


def git_text(repo: Path, *args: str, check: bool = True) -> str:
    return (
        git(repo, *args, check=check).stdout.decode("utf-8", errors="replace").strip()
    )


def expand_user_path(raw: str | Path, *, field: str) -> Path:
    """Expand ``~`` safely without leaking local paths or raising raw RuntimeError."""

    text = os.fspath(raw) if isinstance(raw, Path) else str(raw)
    if "\0" in text:
        raise RepositoryChangeWindowError(f"{field} must not contain NUL bytes")
    if not text.strip():
        raise RepositoryChangeWindowError(f"{field} must not be empty")
    try:
        return Path(text).expanduser()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RepositoryChangeWindowError(
            f"{field} could not resolve user home directory"
        ) from exc


def read_bounded_regular_file_bytes(
    path: Path,
    *,
    field: str,
    max_bytes: int,
) -> bytes | None:
    """Read a regular file up to ``max_bytes`` without blocking on POSIX FIFOs.

    Returns ``None`` only when ``path`` is truly absent (not a dangling symlink).
    """

    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        return None
    except NotADirectoryError as exc:
        raise RepositoryChangeWindowError(
            f"{field} has a non-directory parent path"
        ) from exc
    except OSError as exc:
        raise RepositoryChangeWindowError(f"{field} cannot be accessed") from exc

    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            os.stat(path)
        except FileNotFoundError as exc:
            raise RepositoryChangeWindowError(
                f"{field} is a dangling symlink"
            ) from exc
        except OSError as exc:
            raise RepositoryChangeWindowError(f"{field} cannot be accessed") from exc

    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except IsADirectoryError as exc:
        raise RepositoryChangeWindowError(f"{field} must be a regular file") from exc
    except OSError as exc:
        raise RepositoryChangeWindowError(f"{field} cannot be opened") from exc

    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise RepositoryChangeWindowError(f"{field} must be a regular file")
        chunks: list[bytes] = []
        total = 0
        chunk_size = 65536
        while total <= max_bytes:
            remaining = max_bytes + 1 - total
            chunk = os.read(fd, min(chunk_size, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > max_bytes:
            raise RepositoryChangeWindowError(
                f"{field} exceeds maximum size of {max_bytes} bytes"
            )
        return b"".join(chunks)
    finally:
        os.close(fd)


def _git_path_line(repo: Path, *args: str) -> str:
    return (
        git(repo, *args, check=True)
        .stdout.decode("utf-8", errors="replace")
        .rstrip("\r\n")
    )


def _validated_repo_dir(repo_path: str | Path) -> Path:
    expanded = expand_user_path(repo_path, field="repo_path")
    try:
        lstat_result = os.lstat(expanded)
    except FileNotFoundError as exc:
        raise RepositoryChangeWindowError("repo_path does not exist") from exc
    except NotADirectoryError as exc:
        raise RepositoryChangeWindowError(
            "repo_path has a non-directory parent path"
        ) from exc
    except OSError as exc:
        raise RepositoryChangeWindowError("repo_path cannot be accessed") from exc

    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            target_stat = os.stat(expanded)
        except FileNotFoundError as exc:
            raise RepositoryChangeWindowError("repo_path is a dangling symlink") from exc
        except OSError as exc:
            raise RepositoryChangeWindowError("repo_path cannot be accessed") from exc
    else:
        target_stat = lstat_result

    if not stat.S_ISDIR(target_stat.st_mode):
        raise RepositoryChangeWindowError("repo_path must be a directory")

    return expanded.resolve()


def repository_root(repo_path: str | Path) -> Path:
    requested = _validated_repo_dir(repo_path)
    return Path(_git_path_line(requested, "rev-parse", "--show-toplevel")).resolve()


def repository_paths(
    repo_path: str | Path,
    *,
    require_commit: bool = False,
    include_hooks_path: bool = False,
) -> tuple[Path, Path, Path | None, str | None]:
    """Resolve root, common_dir, optional hooks_path, and optional HEAD commit in one git call."""
    requested = _validated_repo_dir(repo_path)
    rev_args = ["rev-parse", "--show-toplevel", "--git-common-dir"]
    if include_hooks_path:
        rev_args.extend(["--git-path", "hooks"])
    if require_commit:
        rev_args.extend(["--verify", "HEAD^{commit}"])
    expected_lines = 2 + int(include_hooks_path) + int(require_commit)
    output = _git_path_line(requested, *rev_args)
    lines = output.splitlines()
    if len(lines) != expected_lines or any(not line for line in lines):
        root = Path(_git_path_line(requested, "rev-parse", "--show-toplevel")).resolve()
        common_dir = repository_common_dir(root, require_commit=require_commit)
        hooks_path: Path | None = None
        if include_hooks_path:
            raw_hooks = Path(git_text(root, "rev-parse", "--git-path", "hooks"))
            hooks_path = (raw_hooks if raw_hooks.is_absolute() else root / raw_hooks).resolve()
        head_oid = (
            git_text(root, "rev-parse", "--verify", "HEAD^{commit}")
            if require_commit
            else None
        )
        return root, common_dir, hooks_path, head_oid
    root = Path(lines[0]).resolve()
    raw_common = Path(lines[1])
    common_dir = (raw_common if raw_common.is_absolute() else requested / raw_common).resolve()
    cursor = 2
    hooks_path = None
    if include_hooks_path:
        raw_hooks = Path(lines[cursor])
        hooks_path = (raw_hooks if raw_hooks.is_absolute() else requested / raw_hooks).resolve()
        cursor += 1
    head_oid = lines[cursor].strip() if require_commit else None
    return root, common_dir, hooks_path, head_oid


def effective_config_scopes(
    repo: Path,
    keys: tuple[str, ...],
) -> dict[str, str | None]:
    """Resolve effective git config scopes for multiple keys in one git call."""
    scopes: dict[str, str | None] = {key: None for key in keys}
    if not keys:
        return scopes
    key_by_lower = {key.lower(): key for key in keys}
    pattern = "^(" + "|".join(re.escape(key.lower()) for key in keys) + ")$"
    result = git(
        repo,
        "config",
        "--show-scope",
        "--null",
        "--get-regexp",
        pattern,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        return scopes
    valid_scopes = {"system", "global", "local", "worktree", "command"}
    tokens = result.stdout.split(b"\0")
    for index in range(0, len(tokens) - 1, 2):
        raw_scope = tokens[index]
        raw_entry = tokens[index + 1]
        if not raw_scope or not raw_entry:
            continue
        key_name = raw_entry.split(b"\n", 1)[0].decode("utf-8", errors="replace").strip().lower()
        canonical_key = key_by_lower.get(key_name)
        if canonical_key is None:
            continue
        scope_name = raw_scope.decode("utf-8", errors="replace").strip().lower()
        scopes[canonical_key] = scope_name if scope_name in valid_scopes else "unknown"
    return scopes


def repository_common_dir(repo: Path, *, require_commit: bool = False) -> Path:
    if require_commit:
        output = _git_path_line(repo, "rev-parse", "--git-common-dir", "--verify", "HEAD^{commit}")
        directory, separator, _head = output.rpartition("\n")
        if not separator or not directory:
            raise RepositoryChangeWindowError("git omitted the repository common directory")
    else:
        directory = _git_path_line(repo, "rev-parse", "--git-common-dir")
    raw = Path(directory.rstrip("\r\n"))
    return (raw if raw.is_absolute() else repo / raw).resolve()


def repository_git_dir(repo: Path) -> Path:
    raw = Path(_git_path_line(repo, "rev-parse", "--git-dir"))
    return (raw if raw.is_absolute() else repo / raw).resolve()


def _credential_free_remote(value: str) -> str | None:
    remote = str(value or "").strip()
    if not remote:
        return None
    scp_match = re.fullmatch(r"(?:[^@/:]+@)?([^/:]+):(.+)", remote)
    if scp_match and "://" not in remote:
        host = scp_match.group(1).lower()
        path = scp_match.group(2)
    else:
        parsed = urlsplit(remote)
        if not parsed.hostname:
            return None
        host = parsed.hostname.lower()
        path = unquote(parsed.path).lstrip("/")
    normalized_path = path.removesuffix(".git").strip("/")
    if not normalized_path or any(char.isspace() for char in normalized_path):
        return None
    return f"git:{host}/{normalized_path}"


def repository_identity(repo: Path, common_dir: Path) -> str:
    remote = git_text(repo, "remote", "get-url", "origin", check=False)
    normalized = _credential_free_remote(remote)
    if normalized:
        return normalized
    digest = hashlib.sha256(str(common_dir).encode("utf-8")).hexdigest()[:20]
    return f"git-local:{digest}"


def resolve_repository_context(repo_path: str | Path) -> RepositoryContext:
    root, common_dir, _hooks_path, head_oid = repository_paths(
        repo_path, require_commit=True
    )
    assert head_oid is not None
    branch = (
        git_text(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        or None
    )
    checkout_kind = "branch" if branch else "detached"
    checkout_id = branch or (
        "worktree_"
        + hashlib.sha256(str(repository_git_dir(root)).encode("utf-8")).hexdigest()[:20]
    )
    return RepositoryContext(
        root=root,
        common_dir=common_dir,
        repository_id=repository_identity(root, common_dir),
        checkout_kind=checkout_kind,
        checkout_id=checkout_id,
        branch=branch,
        head_oid=head_oid,
    )


def repository_worktree_roots(context: RepositoryContext) -> tuple[Path, ...]:
    output = git(
        context.root,
        "worktree",
        "list",
        "--porcelain",
        "-z",
    ).stdout
    roots: list[Path] = []
    for record in output.split(b"\0\0"):
        if not record:
            continue
        worktree_field = next(
            (field for field in record.split(b"\0") if field.startswith(b"worktree ")),
            None,
        )
        if worktree_field is None:
            raise RepositoryChangeWindowError(
                "git worktree inventory omitted a worktree locator"
            )
        root = Path(os.fsdecode(worktree_field.removeprefix(b"worktree "))).resolve()
        if root not in roots:
            roots.append(root)
    if context.root not in roots:
        raise RepositoryChangeWindowError(
            "current checkout is absent from the Git worktree inventory"
        )
    return tuple(roots)


def repository_changed_paths(context: RepositoryContext) -> tuple[str, ...]:
    names: set[str] = set()
    for args in (
        ("diff", "--cached", "--name-only", "-z", "--no-ext-diff"),
        ("diff", "--name-only", "-z", "--no-ext-diff"),
        ("ls-files", "--others", "--exclude-standard", "-z"),
    ):
        for raw_name in git(context.root, *args).stdout.split(b"\0"):
            if not raw_name:
                continue
            name = os.fsdecode(raw_name)
            path = Path(name)
            if path.is_absolute() or ".." in path.parts:
                raise RepositoryChangeWindowError(
                    "Git reported a path outside the repository worktree"
                )
            names.add(name)
    return tuple(sorted(names, key=os.fsencode))


def repository_has_changes(repo_path: str | Path) -> bool:
    root = Path(repo_path).expanduser().resolve()
    return bool(
        git(
            root,
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
        ).stdout
    )


def _digest_git_output(repo: Path, *args: str) -> str:
    return hashlib.sha256(git(repo, *args).stdout).hexdigest()


def _path_count(repo: Path, *args: str) -> int:
    output = git(repo, *args).stdout
    return len([item for item in output.split(b"\0") if item])


# A wholly-untracked directory arrives from ``git ls-files --others`` as one
# entry, and ``git hash-object`` refuses a directory path. Descending into every
# such tree is unbounded -- a build or dependency directory can be large -- so a
# directory entry contributes a bounded, sorted inventory of the files inside
# it, and says plainly when that inventory was cut short.
UNTRACKED_DIRECTORY_ENTRY_LIMIT = 512


def _untracked_directory_entries(repo: Path, path: str) -> tuple[list[str], bool]:
    """Return the bounded file inventory inside one untracked directory entry."""

    entries: list[str] = []
    truncated = False
    for current, dirnames, filenames in os.walk(os.path.join(repo, path)):
        dirnames.sort()
        for name in sorted(filenames):
            if len(entries) >= UNTRACKED_DIRECTORY_ENTRY_LIMIT:
                truncated = True
                break
            entries.append(os.path.relpath(os.path.join(current, name), repo))
        if truncated:
            break
    return entries, truncated


def _untracked_directory_digest(repo: Path, path: str) -> bytes:
    """Digest one untracked directory by its bounded, sorted file inventory."""

    entries, truncated = _untracked_directory_entries(repo, path)
    digest = hashlib.sha256()
    digest.update(b"untracked_directory\0")
    digest.update(path.encode("utf-8", "surrogateescape"))
    for entry in entries:
        digest.update(b"\0")
        digest.update(entry.encode("utf-8", "surrogateescape"))
    if truncated:
        digest.update(b"\0truncated")
    return digest.hexdigest().encode("ascii")


def _untracked_symlink_digest(repo: Path, path: str) -> bytes:
    """Digest a symlink by the target text git would store as its blob.

    ``git hash-object`` refuses a symlink whose target is a directory, so a
    checkout holding one linked directory used to fail the whole repository
    fingerprint instead of describing it.
    """

    digest = hashlib.sha256()
    digest.update(b"symlink\0")
    digest.update(os.readlink(os.path.join(repo, path)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest().encode("ascii")


def _untracked_content_digest(repo: Path, names: bytes) -> str:
    paths = [os.fsdecode(item) for item in names.split(b"\0") if item]
    combined = hashlib.sha256(names)
    directories: list[str] = []
    symlinks: list[str] = []
    files: list[str] = []
    for path in paths:
        # An entry ``git hash-object`` cannot read still has to contribute to
        # the fingerprint, because skipping it would drop content from the
        # ledger. Each kind is digested by the fact that describes it.
        target = os.path.join(repo, path)
        if os.path.islink(target):
            symlinks.append(path)
        elif os.path.isdir(target):
            directories.append(path)
        else:
            files.append(path)
    for offset in range(0, len(files), 128):
        object_ids = git(
            repo,
            "hash-object",
            "--no-filters",
            "--",
            *files[offset : offset + 128],
        ).stdout
        combined.update(b"\0")
        combined.update(object_ids)
    for path in directories:
        combined.update(b"\0")
        combined.update(_untracked_directory_digest(repo, path))
    for path in symlinks:
        combined.update(b"\0")
        combined.update(_untracked_symlink_digest(repo, path))
    return combined.hexdigest()


def repository_change_fingerprint(context: RepositoryContext) -> dict[str, object]:
    repo = context.root
    staged_count = _path_count(
        repo,
        "diff",
        "--cached",
        "--name-only",
        "-z",
        "--no-ext-diff",
    )
    unstaged_count = _path_count(
        repo,
        "diff",
        "--name-only",
        "-z",
        "--no-ext-diff",
    )
    untracked_names = git(
        repo,
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
    ).stdout
    untracked_count = len([item for item in untracked_names.split(b"\0") if item])
    combined = hashlib.sha256()
    for label, digest in (
        (
            "staged",
            _digest_git_output(
                repo,
                "diff",
                "--cached",
                "--binary",
                "--no-ext-diff",
            ),
        ),
        (
            "unstaged",
            _digest_git_output(repo, "diff", "--binary", "--no-ext-diff"),
        ),
        ("untracked_content", _untracked_content_digest(repo, untracked_names)),
    ):
        combined.update(label.encode("utf-8"))
        combined.update(b"\0")
        combined.update(digest.encode("ascii"))
        combined.update(b"\0")
    return {
        "schema_version": "repository_change_fingerprint_v0",
        "digest": combined.hexdigest(),
        "head_oid": context.head_oid,
        "staged_path_count": staged_count,
        "unstaged_path_count": unstaged_count,
        "untracked_path_count": untracked_count,
        "contains_diff_body": False,
        "contains_path_names": False,
    }
