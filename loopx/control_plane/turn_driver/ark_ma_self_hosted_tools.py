"""Workspace-scoped host tool executor for Ark Managed Agent self-hosted sessions.

Handles the six standard self-hosted builtin tools (``bash``, ``read``,
``write``, ``edit``, ``glob``, ``grep``) when an Ark Managed Agent session runs
with a ``self_hosted`` environment and pauses on ``requires_action``.
Opt-in via ``LOOPX_ARK_MA_SELF_HOSTED_TOOLS=1`` (default off).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import glob as glob_mod
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import time
from typing import Any

DEFAULT_ARK_MA_SELF_HOSTED_TOOLS_ENV = "LOOPX_ARK_MA_SELF_HOSTED_TOOLS"
_MAX_TOOL_OUTPUT_CHARS = 60_000
_DEFAULT_BASH_TIMEOUT_SECONDS = 120.0
_MAX_BASH_TIMEOUT_SECONDS = 300.0
_MAX_GLOB_RESULTS = 200
_MAX_GREP_MATCHES = 200
_GREP_FALLBACK_MAX_FILE_BYTES = 2 * 1024 * 1024
_GREP_FALLBACK_TIMEOUT_SECONDS = 25.0
_GREP_FALLBACK_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
    }
)
_FORBIDDEN_READ_ONLY_SHELL_SUBSTRINGS = (
    "\n",
    "\r",
    "\x00",
    ";",
    "&&",
    "||",
    "|",
    "`",
    "$(",
    "${",
    ">",
    "<",
)


def self_hosted_tools_enabled(environ: Mapping[str, str] | None = None) -> bool:
    source = environ if environ is not None else os.environ
    raw = str(source.get(DEFAULT_ARK_MA_SELF_HOSTED_TOOLS_ENV) or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def _truncate_output(text: str, *, limit: int = _MAX_TOOL_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return text[:limit] + f"\n... [truncated {omitted} chars]"


def _resolve_workspace_path(
    work_dir: Path,
    raw_path: Any,
    *,
    require_inside_workspace: bool,
) -> Path:
    path_str = str(raw_path or "").strip()
    if not path_str:
        raise ValueError("path is required")
    root = work_dir.resolve()
    candidate = Path(path_str).expanduser()
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    if require_inside_workspace:
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"path '{path_str}' escapes workspace root") from exc
    return resolved


def _parse_read_only_bash_argv(
    command: str,
    prefixes: Sequence[str],
) -> tuple[list[str] | None, str | None]:
    if not prefixes:
        return None, "bash is disabled in read-only mode"
    for forbidden in _FORBIDDEN_READ_ONLY_SHELL_SUBSTRINGS:
        if forbidden in command:
            return None, "bash command rejected in read-only mode: shell operators and redirection are not allowed"
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return None, f"bash command rejected in read-only mode: invalid command syntax ({exc})"
    if not argv:
        return None, "command is required"
    if any(token == "&" or token.endswith("&") for token in argv):
        return None, "bash command rejected in read-only mode: background operators are not allowed"
    for raw_prefix in prefixes:
        prefix_text = str(raw_prefix or "").strip()
        if not prefix_text:
            continue
        try:
            prefix_argv = shlex.split(prefix_text)
        except ValueError:
            continue
        if prefix_argv and len(argv) >= len(prefix_argv) and argv[: len(prefix_argv)] == prefix_argv:
            return argv, None
    return None, "bash command is not permitted by read-only prefix allowlist"


def _run_bash(
    work_dir: Path,
    tool_input: Mapping[str, Any],
    *,
    read_only: bool,
    timeout_seconds: float | None,
    read_only_bash_prefixes: Sequence[str] = (),
) -> tuple[str, bool]:
    command = str(tool_input.get("command") or "").strip()
    read_only_argv: list[str] | None = None
    if read_only:
        if not read_only_bash_prefixes:
            return "bash is disabled in read-only mode", True
        if not command:
            return "command is required", True
        read_only_argv, rejection = _parse_read_only_bash_argv(command, read_only_bash_prefixes)
        if rejection is not None or read_only_argv is None:
            return rejection or "bash is disabled in read-only mode", True
    if not command:
        return "command is required", True
    raw_timeout = tool_input.get("timeout") or tool_input.get("timeout_seconds")
    cmd_timeout = _DEFAULT_BASH_TIMEOUT_SECONDS
    if isinstance(raw_timeout, (int, float)) and raw_timeout > 0:
        parsed = float(raw_timeout) / 1000.0 if raw_timeout > 300 else float(raw_timeout)
        cmd_timeout = min(_MAX_BASH_TIMEOUT_SECONDS, max(1.0, parsed))
    if timeout_seconds is not None and timeout_seconds > 0:
        cmd_timeout = min(cmd_timeout, max(1.0, timeout_seconds))
    if read_only_argv is not None:
        exec_argv: list[str] = read_only_argv
    else:
        shell_bin = "/bin/bash" if Path("/bin/bash").exists() else "/bin/sh"
        exec_argv = [shell_bin, "-lc", command]
    try:
        proc = subprocess.run(
            exec_argv,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=cmd_timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        out = f"exit_code: 124 (timed out after {cmd_timeout:.1f}s)\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
        return _truncate_output(out), True
    except OSError as exc:
        return f"bash failed to launch: {exc}", True
    out = f"exit_code: {proc.returncode}\n--- stdout ---\n{proc.stdout}\n--- stderr ---\n{proc.stderr}"
    return _truncate_output(out), proc.returncode != 0


def _run_read(work_dir: Path, tool_input: Mapping[str, Any]) -> tuple[str, bool]:
    raw_path = tool_input.get("file_path") or tool_input.get("path")
    try:
        target = _resolve_workspace_path(work_dir, raw_path, require_inside_workspace=False)
    except ValueError as exc:
        return str(exc), True
    if not target.exists():
        return f"file not found: {raw_path}", True
    if target.is_dir():
        entries = sorted(p.name for p in target.iterdir())[:200]
        return "\n".join(entries), False
    try:
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"failed to read file: {exc}", True
    offset = tool_input.get("offset")
    limit = tool_input.get("limit")
    start = max(0, int(offset) - 1) if isinstance(offset, int) and offset > 0 else 0
    end = start + int(limit) if isinstance(limit, int) and limit > 0 else len(lines)
    sliced = [f"{idx + 1}: {line}" for idx, line in enumerate(lines[start:end], start=start)]
    return _truncate_output("\n".join(sliced)), False


def _run_write(work_dir: Path, tool_input: Mapping[str, Any], *, read_only: bool) -> tuple[str, bool]:
    if read_only:
        return "write is disabled in read-only mode", True
    raw_path = tool_input.get("file_path") or tool_input.get("path")
    try:
        target = _resolve_workspace_path(work_dir, raw_path, require_inside_workspace=True)
    except ValueError as exc:
        return str(exc), True
    content = tool_input.get("content")
    if not isinstance(content, str):
        return "content must be a string", True
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except OSError as exc:
        return f"failed to write file: {exc}", True
    return f"wrote {len(content.encode('utf-8'))} bytes to {target}", False


def _run_edit(work_dir: Path, tool_input: Mapping[str, Any], *, read_only: bool) -> tuple[str, bool]:
    if read_only:
        return "edit is disabled in read-only mode", True
    raw_path = tool_input.get("file_path") or tool_input.get("path")
    try:
        target = _resolve_workspace_path(work_dir, raw_path, require_inside_workspace=True)
    except ValueError as exc:
        return str(exc), True
    old_str = tool_input.get("old_string")
    new_str = tool_input.get("new_string")
    if not isinstance(old_str, str) or not isinstance(new_str, str) or not old_str:
        return "non-empty old_string and string new_string are required", True
    try:
        current = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return f"failed to read file for edit: {exc}", True
    count = current.count(old_str)
    if count == 0:
        return "old_string not found in target file", True
    replace_all = bool(tool_input.get("replace_all", False))
    if count > 1 and not replace_all:
        return f"old_string matched {count} times; provide more context or set replace_all=true", True
    updated = current.replace(old_str, new_str) if replace_all else current.replace(old_str, new_str, 1)
    try:
        target.write_text(updated, encoding="utf-8")
    except OSError as exc:
        return f"failed to write edited file: {exc}", True
    return f"edited {target} ({count if replace_all else 1} replacement)", False


def _run_glob(work_dir: Path, tool_input: Mapping[str, Any]) -> tuple[str, bool]:
    pattern = str(tool_input.get("pattern") or "").strip()
    if not pattern:
        return "pattern is required", True
    base_raw = tool_input.get("path")
    try:
        base = (
            _resolve_workspace_path(work_dir, base_raw, require_inside_workspace=False)
            if base_raw
            else work_dir.resolve()
        )
    except ValueError as exc:
        return str(exc), True
    matches = sorted(glob_mod.glob(str(base / pattern), recursive=True))[:_MAX_GLOB_RESULTS]
    return _truncate_output("\n".join(matches)), False


def _run_grep(work_dir: Path, tool_input: Mapping[str, Any]) -> tuple[str, bool]:
    pattern = str(tool_input.get("pattern") or "").strip()
    if not pattern:
        return "pattern is required", True
    base_raw = tool_input.get("path")
    try:
        base = (
            _resolve_workspace_path(work_dir, base_raw, require_inside_workspace=False)
            if base_raw
            else work_dir.resolve()
        )
    except ValueError as exc:
        return str(exc), True
    rg_bin = shutil.which("rg")
    if rg_bin:
        argv = [rg_bin, "-n", "--max-count", "50", pattern, str(base)]
        glob_filter = tool_input.get("glob")
        if isinstance(glob_filter, str) and glob_filter.strip():
            argv.extend(["--glob", glob_filter.strip()])
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"grep failed: {exc}", True
        if proc.returncode in (0, 1):
            lines = proc.stdout.splitlines()[:_MAX_GREP_MATCHES]
            return _truncate_output("\n".join(lines)), False
        return _truncate_output(proc.stderr or proc.stdout or "grep failed"), True
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return f"invalid regex pattern: {exc}", True
    results: list[str] = []
    deadline = time.monotonic() + _GREP_FALLBACK_TIMEOUT_SECONDS
    timed_out = False
    candidate_files: list[Path]
    if base.is_file():
        candidate_files = [base]
    else:
        candidate_files = []
        for current_root, dirnames, filenames in os.walk(base):
            dirnames[:] = [name for name in sorted(dirnames) if name not in _GREP_FALLBACK_SKIP_DIRS]
            if time.monotonic() > deadline:
                timed_out = True
                break
            root_path = Path(current_root)
            for filename in sorted(filenames):
                candidate_files.append(root_path / filename)
    for fpath in candidate_files:
        if len(results) >= _MAX_GREP_MATCHES:
            break
        if time.monotonic() > deadline:
            timed_out = True
            break
        try:
            if fpath.is_symlink() or not fpath.is_file():
                continue
            if fpath.stat().st_size > _GREP_FALLBACK_MAX_FILE_BYTES:
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                results.append(f"{fpath}:{lineno}:{line}")
                if len(results) >= _MAX_GREP_MATCHES:
                    break
    output = "\n".join(results)
    if timed_out:
        suffix = f"... [grep fallback timed out after {_GREP_FALLBACK_TIMEOUT_SECONDS:.0f}s]"
        output = f"{output}\n{suffix}" if output else suffix
    return _truncate_output(output), False


def build_workspace_self_hosted_tool_executor(
    *,
    work_dir: Path,
    read_only: bool = False,
    read_only_bash_prefixes: Sequence[str] = (),
) -> Callable[[Mapping[str, Any], float | None], tuple[str, bool]]:
    """Build a workspace-bounded local executor for RFC-0049 self-hosted builtin tools."""
    root = work_dir.resolve()
    normalized_prefixes = tuple(str(item).strip() for item in read_only_bash_prefixes if str(item).strip())

    def execute(tool_use_event: Mapping[str, Any], remaining_seconds: float | None = None) -> tuple[str, bool]:
        name = str(tool_use_event.get("name") or "").strip().lower()
        raw_input = tool_use_event.get("input")
        tool_input: Mapping[str, Any] = raw_input if isinstance(raw_input, Mapping) else {}
        if name == "bash":
            return _run_bash(
                root,
                tool_input,
                read_only=read_only,
                timeout_seconds=remaining_seconds,
                read_only_bash_prefixes=normalized_prefixes,
            )
        if name == "read":
            return _run_read(root, tool_input)
        if name == "write":
            return _run_write(root, tool_input, read_only=read_only)
        if name == "edit":
            return _run_edit(root, tool_input, read_only=read_only)
        if name == "glob":
            return _run_glob(root, tool_input)
        if name == "grep":
            return _run_grep(root, tool_input)
        return f"unsupported self-hosted builtin tool: {name or 'unknown'}", True

    return execute
