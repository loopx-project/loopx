from __future__ import annotations

import errno
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import Any, Callable

from ..extensions.process_runtime import (
    _is_link_or_junction,
    force_terminate_process,
    remove_owned_tree,
)
from .catalog_markdown import catalog_profile_id, mapping_list
from .planner import (
    REPO_ROOT,
    build_catalog_canary_plan,
    flatten_catalog_canary_checks,
    resolve_canary_catalog_path,
)
from .smoke_profiles import list_smoke_suite_profiles, resolve_smoke_suite_profiles


CANARY_RUN_SCHEMA_VERSION = "catalog_canary_run_v0"
CANARY_SMOKE_SUITE_RUN_SCHEMA_VERSION = "canary_smoke_suite_run_v0"
CANARY_SMOKE_SUITE_PROFILE_SCHEMA_VERSION = "canary_smoke_suite_profiles_v0"
CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION = "canary_smoke_suite_guard_failure_v0"
NO_WRITE_ARGS_BY_SCRIPT = {
    "canary-promotion-readiness-smoke.py": [
        "--no-write-evidence",
        "--dashboard-mode=skip",
    ],
    "dashboard-demo-readiness-smoke.py": ["--skip-browser"],
}
EXPLICIT_GROUPED_SMOKES = {
    "canary-promotion-readiness-smoke.py",
    "dashboard-demo-readiness-smoke.py",
}
MAINTAINABILITY_RATCHET_SCRIPT = "examples/control_plane/control-plane-maintainability-ratchet-smoke.py"
GIT_REQUIRED_SCRIPTS = {
    Path(MAINTAINABILITY_RATCHET_SCRIPT).name: (
        "requires git ls-files so untracked local artifacts do not enter the report"
    ),
    "repository-hygiene-smoke.py": (
        "requires git ls-files and git tag to validate tracked hygiene files and release history"
    ),
}
SERIAL_SMOKE_SCRIPTS = {
    "issue-fix-acceptance-loop-smoke.py": (
        "creates temporary git repositories and can race host git cleanup when "
        "run beside other git-heavy smokes"
    ),
    "issue-fix-workflow-e2e-smoke.py": (
        "creates a temporary git repository and can race host git cleanup when "
        "run beside other git-heavy smokes"
    ),
    "benchmark-dual-model-microbench-smoke.py": (
        "measures the offline Tier-0 wall time against a 15s budget"
    ),
    "status-quota-perf-budget-smoke.py": (
        "measures status and quota CLI latency against 3.5s budgets on valid and malformed state"
    ),
    "macos-dashboard-launchagent-status-smoke.py": (
        "measures Chat verification deadlines with slow and unresponsive local feeds"
    ),
    "traex-turn-host-adapter-smoke.py": (
        "measures the 4s adapter response budget after a host timeout and checks descendant cleanup"
    ),
    "control-plane-integrated-canary-smoke.py": (
        "enforces a strict <= 60s wall-clock latency budget across real File+SQLite "
        "loops and false-fails under parallel CPU contention"
    ),
}
PYTHON_BINARIES = {"python", "python3"}
NODE_BINARIES = {"node"}
SHELL_TOKENS = {"&&", "||", ";", "|", ">", "<", ">>", "2>", "2>>"}
SMOKE_SUITE_CHOICES = {"default-public", "full-public", "catalog-plan"}
ProgressCallback = Callable[[dict[str, Any]], None]


def build_canary_smoke_suite_profiles() -> dict[str, Any]:
    """List named smoke-suite profiles without reading catalog plans or running checks."""

    profiles = list_smoke_suite_profiles()
    return {
        "ok": True,
        "schema_version": CANARY_SMOKE_SUITE_PROFILE_SCHEMA_VERSION,
        "source": "loopx.canary.smoke_profiles.SMOKE_SUITE_PROFILE_MANIFEST",
        "profile_count": len(profiles),
        "profiles": profiles,
        "executes_checks": False,
        "writes_evidence": False,
        "creates_runtime_contract": False,
        "note": (
            "Named smoke-suite profiles expand to the same canary smoke-suite "
            "runner payload used by CLI, pytest facade, and automation. Unknown "
            "profile ids continue to route to catalog-profile selection."
        ),
    }


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def normalize_canary_command(command: str, repo_root: Path | None = None) -> dict[str, Any]:
    """Parse a planner command into a shell-free, repository-local argv."""
    repo_root = (repo_root or REPO_ROOT).resolve()

    try:
        parts = shlex.split(command)
    except ValueError as exc:
        return {
            "ok": False,
            "command": command,
            "reason": f"could not parse command: {exc}",
            "argv": [],
        }
    if len(parts) < 2:
        return {
            "ok": False,
            "command": command,
            "reason": "command must include an interpreter and examples script",
            "argv": [],
        }
    if any("\n" in part or part in SHELL_TOKENS for part in parts):
        return {
            "ok": False,
            "command": command,
            "reason": "shell control tokens are not allowed in canary commands",
            "argv": [],
        }

    interpreter = parts[0]
    script = (repo_root / parts[1]).resolve()
    examples_root = (repo_root / "examples").resolve()
    if not _is_relative_to(script, examples_root) or not _is_relative_to(script, repo_root):
        return {
            "ok": False,
            "command": command,
            "reason": "canary runner only executes repository-local examples",
            "argv": [],
        }
    if interpreter in PYTHON_BINARIES and script.suffix == ".py":
        argv = [sys.executable, str(script), *parts[2:]]
    elif interpreter in NODE_BINARIES and script.suffix == ".mjs":
        argv = [interpreter, str(script), *parts[2:]]
    else:
        return {
            "ok": False,
            "command": command,
            "reason": "only python examples/*.py and node examples/*.mjs commands are allowed",
            "argv": [],
        }

    injected_args = [
        arg
        for arg in NO_WRITE_ARGS_BY_SCRIPT.get(script.name, [])
        if arg not in argv
    ]
    relative_script = script.relative_to(repo_root).as_posix()
    if relative_script == MAINTAINABILITY_RATCHET_SCRIPT and len(parts) == 2:
        injected_args.append("--format=json")
    if injected_args:
        argv.extend(injected_args)
    return {
        "ok": True,
        "command": command,
        "argv": argv,
        "display_argv": _display_argv(argv, repo_root=repo_root),
        "injected_args": injected_args,
        "script": relative_script,
    }


def _display_argv(argv: list[str], repo_root: Path | None = None) -> list[str]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    displayed = list(argv)
    if displayed and Path(displayed[0]).resolve() == Path(sys.executable).resolve():
        displayed[0] = "python3"
    for index, value in enumerate(displayed[1:], start=1):
        path = Path(value)
        if path.is_absolute() and _is_relative_to(path.resolve(), repo_root.resolve()):
            displayed[index] = path.resolve().relative_to(repo_root.resolve()).as_posix()
    return displayed


def _display_git_path(path: bytes | str) -> str:
    """Render a Git pathname without collapsing undecodable bytes."""

    if isinstance(path, str):
        return path
    try:
        return path.decode("utf-8")
    except UnicodeDecodeError:
        return repr(path)


def _display_git_paths(paths: Sequence[bytes | str]) -> list[str]:
    return [_display_git_path(path) for path in paths]


def _tracked_change_paths(repo_root: Path | None = None) -> tuple[bool | None, list[bytes], str]:
    """None denotes an unpacked tree. False denotes a failed read, even with no paths."""
    repo_root = (repo_root or REPO_ROOT).resolve()
    git_ok, git_detail = _git_worktree_probe(repo_root)
    if not git_ok:
        for directory in (repo_root, *repo_root.parents):
            try:
                (directory / ".git").lstat()
            except FileNotFoundError:
                continue
            return False, [], git_detail
        return None, [], git_detail

    paths: set[bytes] = set()
    stderr_parts: list[str] = []
    ok = True
    for args in (
        ["diff", "--name-only", "-z"],
        ["diff", "--name-only", "-z", "--cached"],
    ):
        completed = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if completed.returncode != 0:
            ok = False
            stderr_parts.append(
                "git_diff_failed: "
                + completed.stderr.decode("utf-8", "replace")[-400:]
            )
            continue
        paths.update(record for record in completed.stdout.split(b"\0") if record)
    return ok, sorted(paths), "\n".join(part for part in stderr_parts if part)


def _git_worktree_probe(root: Path) -> tuple[bool, str]:
    worktree_probe = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        check=False,
        text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if worktree_probe.returncode != 0 or worktree_probe.stdout.strip() != "true":
        detail = (
            worktree_probe.stderr
            or worktree_probe.stdout
            or "repository root is not a git worktree"
        ).strip()
        return False, f"not_a_git_worktree: {detail[-400:]}"
    return True, ""


def _git_required_skip(normalized: dict[str, Any], repo_root: Path | None = None) -> dict[str, Any] | None:
    repo_root = (repo_root or REPO_ROOT).resolve()
    script_name = Path(str(normalized.get("script") or "")).name
    reason = GIT_REQUIRED_SCRIPTS.get(script_name)
    if not reason:
        return None
    git_ok, git_detail = _git_worktree_probe(repo_root)
    if git_ok:
        return None
    return {
        "status": "skipped_git_required",
        "ok": True,
        "git_required": True,
        "skip_reason": reason,
        "git_status_ok": False,
        "git_status_unavailable_reason": git_detail,
    }


def _serial_smoke_reason(check: dict[str, Any], repo_root: Path | None = None) -> str:
    repo_root = (repo_root or REPO_ROOT).resolve()
    normalized = check.get("normalized")
    if not isinstance(normalized, dict):
        normalized = normalize_canary_command(str(check.get("command") or ""), repo_root=repo_root)
    script_name = Path(str(normalized.get("script") or "")).name
    return SERIAL_SMOKE_SCRIPTS.get(script_name, "")


def _restore_tracked_paths(
    paths: list[bytes],
    repo_root: Path | None = None,
    *,
    expected_paths: list[bytes] | None = None,
) -> dict[str, Any]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    expected_paths = list(expected_paths or [])
    if not paths:
        readback_ok, remaining, readback_stderr = _tracked_change_paths(repo_root=repo_root)
        verified = bool(readback_ok) and set(remaining) == set(expected_paths)
        result = {
            "ok": verified,
            "returncode": 0,
            "restored_paths": [],
            "remaining_paths": _display_git_paths(remaining),
            "git_readback_ok": bool(readback_ok),
            "verified_by_git": verified,
        }
        if readback_stderr:
            result["git_readback_stderr_tail"] = readback_stderr[-800:]
        if not readback_ok:
            result["reason"] = "the tracked state could not be read back"
        elif not verified:
            result["reason"] = "the tracked state did not match the baseline"
        return result
    if os.name == "nt":
        try:
            command_paths = [path.decode("utf-8") for path in paths]
        except UnicodeDecodeError:
            return {
                "ok": False,
                "restored_paths": [],
                "remaining_paths": _display_git_paths(paths),
                "git_readback_ok": False,
                "verified_by_git": False,
                "reason": "non-UTF-8 path cannot be addressed on Windows",
            }
        command: list[str] | list[bytes] = [
            "git",
            "-C",
            os.fspath(repo_root),
            "restore",
            "--staged",
            "--worktree",
            "--",
            *command_paths,
        ]
    else:
        command = [
            b"git",
            b"-C",
            os.fsencode(str(repo_root)),
            b"restore",
            b"--staged",
            b"--worktree",
            b"--",
            *paths,
        ]
    completed = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    readback_ok, remaining, readback_stderr = _tracked_change_paths(repo_root=repo_root)
    verified = bool(readback_ok) and set(remaining) == set(expected_paths)
    result = {
        "ok": completed.returncode == 0 and verified,
        "returncode": completed.returncode,
        "restored_paths": _display_git_paths(paths) if verified else [],
        "remaining_paths": _display_git_paths(remaining),
        "git_readback_ok": bool(readback_ok),
        "verified_by_git": verified,
        "stderr_tail": completed.stderr.decode("utf-8", "replace")[-800:],
    }
    if readback_stderr:
        result["git_readback_stderr_tail"] = readback_stderr[-800:]
    if completed.returncode != 0:
        result["reason"] = "git restore failed"
    elif not readback_ok:
        result["reason"] = "git restore completed but the tracked state could not be read back"
    elif not verified:
        result["reason"] = "git restore completed but the tracked state did not match the baseline"
    return result


_SMOKE_RUNTIME_SCOPE_PREFIX = "loopx-smoke-runtime-"


def _retire_fixture_runtimes(root: Path, *, timeout: float = 15) -> None:
    """Stop all source revisions in this newly created private smoke root."""
    from ..control_plane.effect_runtime import _read_info, _stop_effect_runtime

    if _is_link_or_junction(os.fspath(root)):
        raise OSError(f"refusing to retire runtimes through linked fixture root: {root}")
    deadline = time.monotonic() + timeout
    namespaces = list(root.glob("loopx-effect-runtime-*"))
    # The check owns these explicitly nested scopes even if it was interrupted.
    for scope in root.glob(f"{_SMOKE_RUNTIME_SCOPE_PREFIX}*"):
        if not _is_link_or_junction(os.fspath(scope)) and scope.is_dir():
            namespaces.extend(scope.glob("loopx-effect-runtime-*"))
    locators = (
        path
        for namespace in sorted(namespaces)
        if not _is_link_or_junction(os.fspath(namespace)) and namespace.is_dir()
        for path in sorted(namespace.glob("runtime-*.json"))
    )
    failures: list[str] = []
    for path in locators:
        # Never follow fixture links into an unrelated runtime namespace.
        if path.is_symlink() or not path.is_file():
            continue
        try:
            # The namespace can contain a temporary base checkout's revision.
            # Read and validate one snapshot before retirement removes it.
            info = _read_info(path, fingerprint=None)
            if info is None:
                continue
            if path.name != f"runtime-{info['fingerprint'][:16]}.json":
                raise RuntimeError("invalid managed runtime fingerprint")
            remaining = (deadline - time.monotonic()) / 2
            if remaining <= 0:
                failures.append("managed runtime cleanup deadline exceeded")
                break
            result = _stop_effect_runtime(
                path, info, timeout=min(5, remaining), wait_for_process_exit=True,
            )
            if result["status"] != "stopped":
                raise RuntimeError("managed runtime still exiting")
        except (OSError, RuntimeError, ValueError) as error:
            failures.append(f"{error}: {path.name}")
    # Keep the fixture when any retirement is unresolved, after trying its other runtimes.
    if failures:
        raise RuntimeError("\n".join(failures))


def _remove_fixture_root(
    root: Path, *, remove_tree: Callable[[Path], None] | None = None,
) -> None:
    """Stop every managed runtime in an owned smoke root, then remove the root.

    The root belongs to one check and holds host fixtures, git object stores
    included, so removal tolerates the read-only attributes a host leaves behind.
    A failure still raises, and the caller retains the tree for diagnosis.
    """
    _retire_fixture_runtimes(root)
    (remove_owned_tree if remove_tree is None else remove_tree)(root)


@contextmanager
def smoke_runtime_fixture(
    *, remove_tree: Callable[[Path], None] | None = None,
) -> Iterator[Path]:
    """Own a subprocess runtime scope and retire it before removing its files."""
    root = Path(tempfile.mkdtemp(prefix=_SMOKE_RUNTIME_SCOPE_PREFIX)).resolve()
    try:
        yield root
    finally:
        _remove_fixture_root(root, remove_tree=remove_tree)


def check_output_tail(output: str | bytes | None) -> str:
    limit = 800
    if isinstance(output, bytes):
        # TimeoutExpired can carry bytes even when the process uses text mode.
        # UTF-8 needs at most four bytes for each character in the tail.
        output = output[-4 * limit :].decode("utf-8", errors="replace")
    return (output or "")[-limit:]


def _record_maintainability_report(
    result: dict[str, Any], stdout: str, *, completed_failure: bool,
) -> None:
    from .maintainability_ratchet import (
        MAINTAINABILITY_REPORT_SCHEMA_VERSION,
        completed_maintainability_failure_paths,
        render_control_plane_maintainability_report,
    )

    try:
        report = json.loads(stdout)
    except json.JSONDecodeError:
        return
    if not isinstance(report, dict) or report.get("schema_version") != MAINTAINABILITY_REPORT_SCHEMA_VERSION:
        return

    if "--format=json" in result["normalized"]["injected_args"]:
        try:
            result["stdout_tail"] = check_output_tail(render_control_plane_maintainability_report(report))
        except (AttributeError, TypeError, ValueError):
            return
    if completed_failure:
        paths = completed_maintainability_failure_paths(report)
        if paths:
            result["maintainability_failure_paths"] = paths


_ACTIVE_NODE_COMPILE_CACHE: ContextVar[Path | None] = ContextVar(
    "loopx_canary_node_compile_cache",
    default=None,
)


def _should_propagate_node_compile_cache() -> bool:
    return (
        os.environ.get("NODE_DISABLE_COMPILE_CACHE") != "1"
        and not os.environ.get("NODE_V8_COVERAGE")
        and "NODE_COMPILE_CACHE" not in os.environ
    )


def _remove_compile_cache(cache_dir: Path, created: os.stat_result) -> None:
    # Node can flush bytecode between rmtree's scan and its final rmdir.
    # Retry that race only, never taking over a replacement directory.
    delays = iter((0.05, 0.2, 0.8))
    while True:
        try:
            if not os.path.samestat(created, cache_dir.lstat()):
                raise OSError("compile cache directory changed during cleanup")
            remove_owned_tree(cache_dir)
            return
        except FileNotFoundError:
            # A missing child alone is not proof the cache is gone.
            try:
                cache_dir.lstat()
            except FileNotFoundError:
                return
            raise
        except OSError as exc:
            delay = next(delays, None)
            if exc.errno != errno.ENOTEMPTY or delay is None:
                raise
            time.sleep(delay)


@contextmanager
def _run_scoped_node_compile_cache(
    cleanup_failures: list[dict[str, object]], *, enabled: bool,
) -> Iterator[None]:
    if (
        not enabled
        or not _should_propagate_node_compile_cache()
        or _ACTIVE_NODE_COMPILE_CACHE.get() is not None
    ):
        yield
        return
    cache_dir = Path(tempfile.mkdtemp(prefix="loopx-smoke-compile-cache-"))
    os.chmod(cache_dir, 0o700)
    created = cache_dir.lstat()
    token = _ACTIVE_NODE_COMPILE_CACHE.set(cache_dir)
    try:
        yield
    finally:
        _ACTIVE_NODE_COMPILE_CACHE.reset(token)
        try:
            _remove_compile_cache(cache_dir, created)
        except OSError as exc:
            cleanup_failures.append({
                "ok": False, "status": "failed",
                "reason": f"Node compile cache cleanup failed for {cache_dir}: {exc}",
            })


CANARY_TIMEOUT_HELP = "Override per-check timeouts (default 600s for local and Codex package installs, 120s otherwise)."


def canary_timeout_seconds(override: float | None, script: str | None = None) -> float:
    if override is not None:
        return max(1.0, override)
    # These checks build and install the distribution in a fresh environment.
    if script in ("examples/install-local-smoke.py", "examples/codex-cli-packaged-install-smoke.py"):
        return 600.0
    return 120.0


def _planned_check(check: dict[str, Any], repo_root: Path, timeout_seconds: float | None) -> dict[str, Any]:
    normalized = normalize_canary_command(str(check.get("command") or ""), repo_root=repo_root)
    timeout = canary_timeout_seconds(timeout_seconds, normalized.get("script"))
    return {**check, "normalized": normalized, "timeout_seconds": timeout}


def _run_check(
    check: dict[str, Any],
    *,
    timeout_seconds: float | None,
    check_index: int | None = None,
    check_count: int | None = None,
    repo_root: Path | None = None,
    cli_output_base_ref: str | None = None,
) -> dict[str, Any]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    result = _planned_check(check, repo_root, timeout_seconds)
    normalized = result["normalized"]
    result.pop("maintainability_failure_paths", None)
    if check_index is not None and check_count is not None:
        result.update({"check_index": check_index, "check_count": check_count})
    if not normalized.get("ok"):
        result.update({"status": "skipped", "ok": False, "reason": normalized.get("reason")})
        return result
    git_required_skip = _git_required_skip(normalized, repo_root=repo_root)
    if git_required_skip:
        result.update(git_required_skip)
        return result

    started = time.monotonic()
    launch_error: OSError | None = None
    cleanup_error: str | None = None
    retain_fixture = False
    root = Path(tempfile.mkdtemp(prefix="loopx-smoke-"))
    try:
        try:
            home = root / "home"
            home.mkdir()
            env = {**os.environ, "LOOPX_USAGE_PING": "0", "HOME": str(home),
                   "CODEX_HOME": str(home / ".codex")}
            if (
                cli_output_base_ref is not None
                and normalized["script"] == "examples/control_plane/cli-output-budget-regression-smoke.py"
            ):
                # Match CI's two-ref handoff so the child uses the selected
                # base's merge-base with HEAD, even for non-main targets.
                env["LOOPX_CLI_OUTPUT_BASE_REF"] = cli_output_base_ref
                env["LOOPX_CLI_OUTPUT_MAIN_REF"] = cli_output_base_ref
            # Python smokes use bare assertions, including in nested processes.
            for name in ("LOOPX_RUNTIME_ROOT", "LOOPX_REGISTRY", "PYTHONOPTIMIZE"):
                env.pop(name, None)
            for name in ("TMPDIR", "TEMP", "TMP"):
                env[name] = str(root)
            compile_cache_dir = _ACTIVE_NODE_COMPILE_CACHE.get()
            if compile_cache_dir is not None and _should_propagate_node_compile_cache():
                env["NODE_COMPILE_CACHE"] = str(compile_cache_dir)
            for name, directory in (
                ("XDG_CONFIG_HOME", ".config"), ("XDG_DATA_HOME", ".local/share"),
                ("XDG_STATE_HOME", ".local/state"), ("XDG_CACHE_HOME", ".cache"),
                ("OPENCODE_CONFIG_DIR", ".config/opencode"),
            ):
                env[name] = str(home / directory)
            try:
                process = subprocess.Popen(
                    normalized["argv"], cwd=repo_root, env=env,
                    text=True, encoding="utf-8", errors="replace",
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    start_new_session=os.name == "posix",
                )
            except OSError as exc:
                launch_error = exc
            else:
                try:
                    stdout, stderr = process.communicate(timeout=result["timeout_seconds"])
                except BaseException as interrupted:
                    # A failed or interrupted shutdown leaves the fixture
                    # available to any children whose exit is still uncertain.
                    retain_fixture = True
                    try:
                        force_terminate_process(process, process_tree_owned=True)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                        cleanup_error = f"command cleanup failed; retained {root}: {error}"
                        interrupted.add_note(cleanup_error)
                    else:
                        retain_fixture = False
                    raise
                else:
                    completed = subprocess.CompletedProcess(
                        normalized["argv"], process.returncode, stdout, stderr,
                    )
                finally:
                    # The Popen context manager also waits for the process.
                    # After uncertain shutdown, a pipe reader can still own
                    # its stream. Leave that stream to its process.
                    if not retain_fixture:
                        for pipe in (process.stdout, process.stderr):
                            if pipe is not None:
                                pipe.close()
        finally:
            # Uncertain process-group exit keeps the files for any surviving
            # writers. The fixture still owns its managed runtime namespaces.
            cleanup = _retire_fixture_runtimes if retain_fixture else _remove_fixture_root
            try:
                cleanup(root)
            except (OSError, RuntimeError, ValueError) as error:
                fixture_error = f"fixture cleanup failed; retained {root}: {error}"
                cleanup_error = f"{cleanup_error}; {fixture_error}" if cleanup_error else fixture_error

    except subprocess.TimeoutExpired as exc:
        result.update(
            {
                "status": "timed_out",
                "ok": False,
                "returncode": None,
                "duration_seconds": round(time.monotonic() - started, 3),
                "stdout_tail": check_output_tail(exc.stdout),
                "stderr_tail": check_output_tail(exc.stderr),
            }
        )
        if cleanup_error:
            result["reason"] = cleanup_error
        return result

    if launch_error is not None:
        reason = f"could not start smoke check: {launch_error}"
        result.update(
            status="failed", ok=False, returncode=None,
            duration_seconds=round(time.monotonic() - started, 3),
            stdout_tail="", stderr_tail="",
            reason=f"{reason}; {cleanup_error}" if cleanup_error else reason,
        )
        return result

    result.update(
        {
            "status": "passed" if completed.returncode == 0 and not cleanup_error else "failed",
            "ok": completed.returncode == 0 and not cleanup_error,
            "returncode": completed.returncode,
            "duration_seconds": round(time.monotonic() - started, 3),
            "stdout_tail": check_output_tail(completed.stdout),
            "stderr_tail": check_output_tail(completed.stderr),
        }
    )
    if cleanup_error:
        result["reason"] = cleanup_error
    if (
        normalized["script"] == MAINTAINABILITY_RATCHET_SCRIPT
        and normalized["argv"][2:] in (["--format=json"], ["--format", "json"])
    ):
        _record_maintainability_report(
            result, completed.stdout, completed_failure=completed.returncode == 1 and not cleanup_error
        )
    return result


def run_canary_smoke_check(
    check: dict[str, Any],
    *,
    timeout_seconds: float | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Execute one normalized canary smoke-suite check through the runner contract."""
    repo_root = (repo_root or REPO_ROOT).resolve()

    return _run_check(check, timeout_seconds=timeout_seconds, repo_root=repo_root)


def _smoke_script_relative(script: Path, repo_root: Path | None = None) -> str:
    repo_root = (repo_root or REPO_ROOT).resolve()
    return script.relative_to(repo_root).as_posix()


def _smoke_script_filter_keys(script: Path, repo_root: Path | None = None) -> set[str]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    examples_root = repo_root / "examples"
    return {
        script.name,
        _smoke_script_relative(script, repo_root=repo_root),
        script.relative_to(examples_root).as_posix(),
    }


def _smoke_script_check(script: Path, *, source: str = "suite", repo_root: Path | None = None) -> dict[str, Any]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    return {
        "source": source,
        "profile_id": "smoke-suite",
        "profile_title": "Smoke suite",
        "tier": "default",
        "command": f"python3 {_smoke_script_relative(script, repo_root=repo_root)}",
        "reason": "tracked public smoke script",
    }


def _normalize_script_filter(script: str) -> str:
    value = script.strip().replace("\\", "/")
    if not value:
        return ""
    path = Path(value)
    if path.parts and path.parts[0] == "examples":
        if path.suffix and len(path.parts) == 2:
            return path.name
        return path.as_posix()
    if path.suffix and len(path.parts) > 1:
        return path.as_posix()
    return path.name if path.suffix else value


def _matches_modules(script: Path, modules: list[str], repo_root: Path | None = None) -> bool:
    repo_root = (repo_root or REPO_ROOT).resolve()
    if not modules:
        return True
    examples_relative = script.relative_to(repo_root / "examples").as_posix().lower()
    haystack = f"{script.name.lower()} {examples_relative}"
    stem_tokens = {
        token for token in re.split(r"[-_./]+", examples_relative.removesuffix(script.suffix)) if token
    }
    for module in modules:
        needle = module.strip().lower()
        if not needle:
            continue
        needle_variants = {
            needle,
            needle.replace("-", "_"),
            needle.replace("_", "-"),
        }
        needle_tokens = {
            token for token in re.split(r"[-_./]+", needle) if token
        }
        if (
            any(variant in haystack or variant in stem_tokens for variant in needle_variants)
            or (needle_tokens and needle_tokens.issubset(stem_tokens))
        ):
            return True
    return False


def _discover_smoke_suite_checks(
    *,
    suite: str,
    modules: list[str] | None = None,
    exclude_modules: list[str] | None = None,
    scripts: list[str] | None = None,
    repo_root: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    normalized_suite = suite if suite in SMOKE_SUITE_CHOICES else "default-public"
    modules = list(modules or [])
    exclude_modules = list(exclude_modules or [])
    requested_scripts = {
        script for script in (_normalize_script_filter(item) for item in (scripts or [])) if script
    }
    if not (repo_root / "examples").is_dir():
        raise ValueError("canary examples are missing; run from a complete source checkout")
    all_scripts = sorted(path for path in (repo_root / "examples").rglob("*-smoke.py") if path.is_file())
    if normalized_suite == "default-public":
        all_scripts = [
            script for script in all_scripts
            if script.name not in EXPLICIT_GROUPED_SMOKES
        ]
    selected: list[Path] = []
    missing_scripts = set(requested_scripts)
    for script in all_scripts:
        script_filter_keys = _smoke_script_filter_keys(script, repo_root=repo_root)
        if requested_scripts and requested_scripts.isdisjoint(script_filter_keys):
            continue
        if not _matches_modules(script, modules, repo_root=repo_root):
            continue
        if exclude_modules and _matches_modules(script, exclude_modules, repo_root=repo_root):
            missing_scripts.difference_update(script_filter_keys)
            continue
        selected.append(script)
        missing_scripts.difference_update(script_filter_keys)
    warnings = [
        {
            "kind": "unknown_script",
            "script": script,
            "message": "requested script was not found in selected smoke suite",
        }
        for script in sorted(missing_scripts)
    ]
    return [_smoke_script_check(script, repo_root=repo_root) for script in selected], warnings


def _dedupe_checks(checks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for check in checks:
        command = str(check.get("command") or "")
        if not command or command in seen:
            continue
        seen.add(command)
        deduped.append(check)
    return deduped


def _coerce_parallel_jobs(value: int | None) -> int:
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def _progress_check_started(
    progress_callback: ProgressCallback | None,
    *,
    index: int,
    total: int,
    check: dict[str, Any],
    repo_root: Path | None = None,
) -> None:
    repo_root = (repo_root or REPO_ROOT).resolve()
    if not progress_callback:
        return
    normalized_check = normalize_canary_command(str(check.get("command") or ""), repo_root=repo_root)
    progress_callback(
        {
            "schema_version": "canary_smoke_suite_progress_v0",
            "event": "check_started",
            "check_index": index,
            "check_count": total,
            "command": " ".join(
                str(part) for part in normalized_check.get("display_argv") or []
            )
            or str(check.get("command") or ""),
        }
    )


TERMINAL_REUSABLE_STATUSES = frozenset({
    "passed",
    "failed",
    "advisory_inherited_failure",
    "timed_out",
})


def premerge_check_reuse_key(
    normalized: Mapping[str, Any] | None,
    *,
    cli_output_base_ref: str | None = None,
) -> tuple[tuple[str, ...], str]:
    """Build the command/environment identity key used for premerge cross-section reuse."""
    argv = normalized.get("argv") if isinstance(normalized, Mapping) else None
    return (tuple(str(part) for part in (argv or ())), cli_output_base_ref or "")


def _reused_check_result(
    check: Mapping[str, Any],
    prior: Mapping[str, Any],
    *,
    check_index: int,
    check_count: int,
) -> dict[str, Any]:
    result: dict[str, Any] = {**check}
    for field in ("profile_id", "family", "module"):
        if field in check:
            result[field] = check[field]
    result["check_index"] = check_index
    result["check_count"] = check_count
    for field in (
        "ok",
        "status",
        "returncode",
        "stdout_tail",
        "stderr_tail",
        "normalized",
        "maintainability_failure_paths",
        "tracked_side_effects",
        "inherited_baseline_failure",
        "advisory_reason",
    ):
        if field in prior:
            result[field] = deepcopy(prior[field])
    if not prior.get("ok") and "reason" in prior:
        result["reason"] = deepcopy(prior["reason"])
    result["duration_seconds"] = 0.0
    result["reused"] = True
    result["reused_from_section"] = prior.get("section") or "catalog_canaries"
    return result


def _progress_check_finished(
    progress_callback: ProgressCallback | None,
    *,
    index: int,
    total: int,
    result: dict[str, Any],
) -> None:
    if not progress_callback:
        return
    progress_callback(
        {
            "schema_version": "canary_smoke_suite_progress_v0",
            "event": "check_finished",
            "check_index": index,
            "check_count": total,
            "status": result.get("status"),
            "ok": bool(result.get("ok")),
            "duration_seconds": result.get("duration_seconds"),
            **({"reused": True} if result.get("reused") else {}),
        }
    )


def build_canary_smoke_suite_run(
    *,
    suite: str = "default-public",
    modules: list[str] | None = None,
    exclude_modules: list[str] | None = None,
    scripts: list[str] | None = None,
    catalog_path: Path | None = None,
    changed_files: list[str] | None = None,
    surfaces: list[str] | None = None,
    families: list[str] | None = None,
    profiles: list[str] | None = None,
    include_deep_checks: bool = False,
    max_checks_per_family: int = 3,
    max_checks_per_profile: int = 3,
    offset: int = 0,
    limit: int = 0,
    execute: bool = True,
    timeout_seconds: float | None = None,
    fail_fast: bool = False,
    allow_tracked_side_effects: bool = False,
    parallel_jobs: int = 1,
    progress_callback: ProgressCallback | None = None,
    repo_root: Path | None = None,
    cli_output_base_ref: str | None = None,
    reusable_results_by_command: Mapping[tuple[tuple[str, ...], str], dict[str, Any]] | None = None,
    supplement_diff: bool = False,
) -> dict[str, Any]:
    """Build and optionally execute a continue-on-failure smoke suite.

    This runner is intentionally bounded to repository-local `examples/**/*-smoke.py`
    commands plus catalog-plan checks. It gives maintainers a full regression
    sweep without hiding the smaller profile/module loops used while developing.
    """
    repo_root = (repo_root or REPO_ROOT).resolve()

    modules = list(modules or [])
    exclude_modules = list(exclude_modules or [])
    scripts = list(scripts or [])
    families = list(families or [])
    profiles = list(profiles or [])
    changed_files = list(changed_files or [])
    surfaces = list(surfaces or [])
    profile_resolution = resolve_smoke_suite_profiles(
        suite=suite,
        suite_choices=SMOKE_SUITE_CHOICES,
        modules=modules,
        exclude_modules=exclude_modules,
        # Premerge accepts catalog IDs, not named smoke-suite expansions.
        profiles=[] if supplement_diff else profiles,
    )
    normalized_suite = str(profile_resolution["suite"])
    modules = list(profile_resolution["modules"])
    exclude_modules = list(profile_resolution["exclude_modules"])
    smoke_profiles = list(profile_resolution["smoke_profiles"])
    catalog_profiles = profiles if supplement_diff else list(profile_resolution["catalog_profiles"])
    profile_expansions = list(profile_resolution["profile_expansions"])
    catalog_selector_requested = bool(families or catalog_profiles or changed_files or surfaces)
    suite_requested = normalized_suite != "catalog-plan"
    if (
        catalog_selector_requested
        and not modules
        and not scripts
        and not smoke_profiles
        and normalized_suite == "default-public"
    ):
        suite_requested = False

    selected: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    plan: dict[str, Any] | None = None
    if suite_requested:
        suite_checks, suite_warnings = _discover_smoke_suite_checks(
            suite=normalized_suite,
            modules=modules,
            exclude_modules=exclude_modules,
            scripts=scripts,
            repo_root=repo_root,
        )
        selected.extend(suite_checks)
        warnings.extend(suite_warnings)
    if catalog_selector_requested or normalized_suite == "catalog-plan":
        plan = build_catalog_canary_plan(
            catalog_path=resolve_canary_catalog_path(catalog_path, repo_root=repo_root),
            changed_files=[] if supplement_diff else changed_files,
            surfaces=surfaces,
            families=families,
            profiles=catalog_profiles,
            include_deep_checks=include_deep_checks,
            max_checks_per_family=max_checks_per_family,
            max_checks_per_profile=max_checks_per_profile,
        )
        catalog_checks = flatten_catalog_canary_checks(plan)
        if supplement_diff:
            if not catalog_checks:
                raise ValueError("No catalog checks matched the explicit premerge selectors")
            if changed_files:
                # Profile/family filters and caller limits must never remove or
                # displace an automatic check from the bounded premerge tier.
                automatic = build_catalog_canary_plan(
                    catalog_path=catalog_path, changed_files=changed_files,
                    include_deep_checks=include_deep_checks, max_checks_per_profile=4,
                )
                required = flatten_catalog_canary_checks(automatic)
                combined = _dedupe_checks([*required, *catalog_checks])
                if limit and len(combined) > limit:
                    visible = {check["command"] for check in combined[:limit]}
                    if any(check["command"] not in visible for check in catalog_checks[:limit]):
                        raise ValueError(
                            "Additional catalog checks exceed the premerge tier. "
                            "Use a wider tier or run them separately."
                        )
                catalog_checks = combined
                for group, checks in (("profiles", "candidate_checks"), ("domain_profiles", "checks")):
                    # Both plans select prefixes from the same catalog.
                    by_id: dict[str, Mapping[str, object]] = {}
                    for row in mapping_list(automatic, group) + mapping_list(plan, group):
                        name = catalog_profile_id(row)
                        prior = by_id.get(name)
                        if prior is None or len(mapping_list(row, checks)) > len(mapping_list(prior, checks)):
                            by_id[name] = row
                    plan[group] = list(by_id.values())
        if catalog_profiles:
            # Explicit catalog profiles are targeted validation, so do not let
            # a global limit get consumed first by broader named-suite matches.
            selected = [*catalog_checks, *selected]
        else:
            selected.extend(catalog_checks)

    selected = _dedupe_checks(selected)
    matched_check_count = len(selected)
    normalized_offset = max(0, int(offset or 0))
    if normalized_offset:
        selected = selected[normalized_offset:]
    if limit and limit > 0:
        selected = selected[:limit]
    normalized = [_planned_check(check, repo_root, timeout_seconds) for check in selected]

    results: list[dict[str, Any]] = []
    suite_guard_failures: list[dict[str, Any]] = []
    cleanup_failures: list[dict[str, object]] = []
    requested_parallel_jobs = _coerce_parallel_jobs(parallel_jobs)
    effective_parallel_jobs = 1
    serial_check_count = 0
    side_effect_guard: dict[str, Any] = {
        "schema_version": "canary_smoke_suite_side_effect_guard_v0",
        "tracked_side_effects_allowed": allow_tracked_side_effects,
        "enforced": False,
        "enforcement_reason": "not_executed",
        "clean_start": None,
        "tracked_before": [],
        "tracked_side_effects": [],
        "auto_restored": False,
    }
    reused_check_count = 0
    if execute:
        reusable_matches: dict[int, dict[str, Any]] = {}
        if reusable_results_by_command:
            for index, (check, item) in enumerate(zip(selected, normalized, strict=True), start=1):
                norm = item.get("normalized")
                if not isinstance(norm, dict) or not norm.get("ok") or not norm.get("argv"):
                    continue
                key = premerge_check_reuse_key(norm, cli_output_base_ref=cli_output_base_ref)
                prior = reusable_results_by_command.get(key)
                if (
                    isinstance(prior, Mapping)
                    and not prior.get("tracked_side_effects")
                    and prior.get("status") in TERMINAL_REUSABLE_STATUSES
                ):
                    reusable_matches[index] = _reused_check_result(
                        check,
                        prior,
                        check_index=index,
                        check_count=len(selected),
                    )
        uncached_indexes = [
            index for index in range(1, len(selected) + 1) if index not in reusable_matches
        ]

        def read_guard_paths(stage: str) -> tuple[bool, list[bytes], str]:
            try:
                ok, paths, detail = _tracked_change_paths(repo_root=repo_root)
            except OSError as exc:
                detail = f"{type(exc).__name__} (errno {exc.errno})"
            else:
                # An unpacked release can start outside Git. Once the guard is
                # active, a partial diff cannot authorize restoring any path.
                if ok or (stage == "initial" and ok is None):
                    return bool(ok), paths, detail
            suite_guard_failures.append({
                "schema_version": CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION,
                "status": "failed",
                "ok": False,
                "reason": f"Tracked path check failed ({stage}): {detail[-400:]}",
            })
            return False, [], detail

        reuse_all = bool(selected) and not uncached_indexes
        git_ok, tracked_before, git_stderr = (
            (False, [], "") if reuse_all else read_guard_paths("initial")
        )
        if suite_guard_failures:
            side_effect_guard.update(
                git_status_ok=False, enforcement_reason="git_worktree_unavailable",
                git_status_stderr_tail=git_stderr[-800:],
            )
        elif reuse_all:
            side_effect_guard["enforcement_reason"] = "all_checks_reused"
            for index, check in enumerate(selected, start=1):
                _progress_check_started(
                    progress_callback,
                    index=index,
                    total=len(selected),
                    check=check,
                    repo_root=repo_root,
                )
                result = reusable_matches[index]
                _progress_check_finished(
                    progress_callback,
                    index=index,
                    total=len(selected),
                    result=result,
                )
                results.append(result)
                if fail_fast and not result.get("ok"):
                    break
        else:
            run_check = partial(
                _run_check,
                timeout_seconds=timeout_seconds,
                check_count=len(selected),
                repo_root=repo_root,
            )
            if cli_output_base_ref is not None:
                run_check = partial(run_check, cli_output_base_ref=cli_output_base_ref)
            clean_start = git_ok and not tracked_before
            if allow_tracked_side_effects:
                enforcement_reason = "tracked_side_effects_explicitly_allowed"
            elif not git_ok:
                enforcement_reason = "git_worktree_unavailable"
            else:
                enforcement_reason = "tracked_side_effect_guard_active"
            side_effect_guard.update(
                {
                    "git_status_ok": git_ok,
                    "clean_start": clean_start,
                    "tracked_before": _display_git_paths(tracked_before),
                    "enforced": bool(git_ok and not allow_tracked_side_effects),
                    "enforcement_reason": enforcement_reason,
                }
            )
            if git_stderr:
                side_effect_guard["git_status_unavailable_reason"] = git_stderr[-800:]
            serial_indexes = {
                index
                for index in uncached_indexes
                if _serial_smoke_reason(selected[index - 1], repo_root=repo_root)
            }
            serial_check_count = len(serial_indexes)
            parallel_check_count = len(uncached_indexes) - serial_check_count
            if uncached_indexes and not fail_fast and parallel_check_count:
                effective_parallel_jobs = min(requested_parallel_jobs, parallel_check_count)
            with _run_scoped_node_compile_cache(cleanup_failures, enabled=bool(uncached_indexes)):
                if effective_parallel_jobs <= 1:
                    for index, check in enumerate(selected, start=1):
                        _progress_check_started(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            check=check,
                            repo_root=repo_root,
                        )
                        if index in reusable_matches:
                            result = reusable_matches[index]
                        else:
                            result = run_check(check, check_index=index)
                            if side_effect_guard["enforced"]:
                                after_ok, tracked_after, after_stderr = read_guard_paths(f"after check {index}")
                                side_effects = sorted(set(tracked_after) - set(tracked_before))
                                if side_effects:
                                    result.update(
                                        {
                                            "ok": False,
                                            "status": "failed_tracked_side_effect",
                                            "tracked_side_effects": _display_git_paths(side_effects),
                                        }
                                    )
                                    if clean_start:
                                        restore = _restore_tracked_paths(
                                            side_effects,
                                            repo_root=repo_root,
                                            expected_paths=tracked_before,
                                        )
                                        result["tracked_side_effect_restore"] = restore
                                        side_effect_guard["auto_restored"] = (
                                            bool(side_effect_guard.get("auto_restored"))
                                            or bool(restore.get("ok"))
                                        )
                                if not after_ok and after_stderr:
                                    result["tracked_side_effect_stderr_tail"] = after_stderr[-800:]
                        _progress_check_finished(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            result=result,
                        )
                        results.append(result)
                        if suite_guard_failures or (fail_fast and not result.get("ok")):
                            break
                else:
                    indexed_results: dict[int, dict[str, Any]] = {}
                    for index in sorted(reusable_matches):
                        check = selected[index - 1]
                        reused = reusable_matches[index]
                        _progress_check_started(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            check=check,
                            repo_root=repo_root,
                        )
                        indexed_results[index] = reused
                        _progress_check_finished(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            result=reused,
                        )
                    with ThreadPoolExecutor(max_workers=effective_parallel_jobs) as executor:
                        futures = {}
                        for index in uncached_indexes:
                            if index in serial_indexes:
                                continue
                            check = selected[index - 1]
                            _progress_check_started(
                                progress_callback,
                                index=index,
                                total=len(selected),
                                check=check,
                                repo_root=repo_root,
                            )
                            future = executor.submit(copy_context().run, run_check, check, check_index=index)
                            futures[future] = (index, check)
                        for future in as_completed(futures):
                            index, check = futures[future]
                            try:
                                result = future.result()
                            except Exception as exc:
                                result = {
                                    **check,
                                    "status": "failed",
                                    "ok": False,
                                    "reason": f"smoke runner exception: {exc}",
                                    "returncode": None,
                                    "duration_seconds": None,
                                    "check_index": index,
                                    "check_count": len(selected),
                                }
                            indexed_results[index] = result
                            _progress_check_finished(
                                progress_callback,
                                index=index,
                                total=len(selected),
                                result=result,
                            )
                    for index in uncached_indexes:
                        if index not in serial_indexes:
                            continue
                        check = selected[index - 1]
                        _progress_check_started(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            check=check,
                            repo_root=repo_root,
                        )
                        result = run_check(check, check_index=index)
                        result["serial_execution_required"] = True
                        result["serial_execution_reason"] = _serial_smoke_reason(check, repo_root=repo_root)
                        indexed_results[index] = result
                        _progress_check_finished(
                            progress_callback,
                            index=index,
                            total=len(selected),
                            result=result,
                        )
                    results = [indexed_results[index] for index in sorted(indexed_results)]
            if side_effect_guard["enforced"]:
                final_ok, tracked_after, final_stderr = read_guard_paths("final")
                side_effects = sorted(set(tracked_after) - set(tracked_before))
                side_effect_guard.update(
                    {
                        "git_status_final_ok": final_ok,
                        "tracked_after": _display_git_paths(tracked_after),
                        "tracked_side_effects": _display_git_paths(side_effects),
                    }
                )
                if final_stderr:
                    side_effect_guard["git_status_final_stderr_tail"] = final_stderr[-800:]
                if effective_parallel_jobs > 1 and side_effects:
                    guard_failure = {
                        "schema_version": CANARY_SMOKE_SUITE_GUARD_FAILURE_SCHEMA_VERSION,
                        "status": "failed_tracked_side_effect",
                        "ok": False,
                        "reason": (
                            "parallel smoke-suite run produced tracked side effects; "
                            "rerun with --jobs 1 to attribute the script precisely"
                        ),
                        "tracked_side_effects": _display_git_paths(side_effects),
                    }
                    if clean_start:
                        restore = _restore_tracked_paths(
                            side_effects,
                            repo_root=repo_root,
                            expected_paths=tracked_before,
                        )
                        guard_failure["tracked_side_effect_restore"] = restore
                        side_effect_guard["auto_restored"] = (
                            bool(side_effect_guard.get("auto_restored")) or bool(restore.get("ok"))
                        )
                    suite_guard_failures.append(guard_failure)
        reused_check_count = sum(1 for item in results if item.get("reused"))

    display_items = results if execute else normalized
    failures = [item for item in results if not item.get("ok")] + suite_guard_failures + cleanup_failures
    git_required_skips = [
        item for item in results if item.get("status") == "skipped_git_required"
    ]
    timed_out = [item for item in results if item.get("status") == "timed_out"]
    side_effect_failures = [
        item for item in results if item.get("status") == "failed_tracked_side_effect"
    ] + suite_guard_failures
    unsafe = [
        item
        for item in normalized
        if not isinstance((norm := item.get("normalized")), dict) or not norm.get("ok")
    ]
    ok = not failures and (execute or not unsafe) and not warnings
    return {
        "ok": ok,
        "schema_version": CANARY_SMOKE_SUITE_RUN_SCHEMA_VERSION,
        "suite": normalized_suite,
        "repo_root": str(repo_root),
        "dry_run": not execute,
        "executes_checks": execute,
        "writes_evidence": bool(allow_tracked_side_effects),
        "creates_runtime_contract": False,
        "timeout_seconds": canary_timeout_seconds(timeout_seconds),
        "fail_fast": fail_fast,
        "parallel_jobs": requested_parallel_jobs,
        "effective_parallel_jobs": effective_parallel_jobs,
        "serial_check_count": serial_check_count,
        "side_effect_guard": side_effect_guard,
        "offset": normalized_offset,
        "limit": max(0, limit),
        "matched_check_count": matched_check_count,
        "selected_check_count": len(selected),
        "executed_check_count": len(results) - reused_check_count,
        "reused_check_count": reused_check_count,
        "failure_count": len(failures),
        **({"cleanup_failures": cleanup_failures} if cleanup_failures else {}),
        "git_required_skip_count": len(git_required_skips),
        "timeout_count": len(timed_out),
        "tracked_side_effect_failure_count": len(side_effect_failures),
        "unsafe_command_count": len(unsafe),
        "warning_count": len(warnings),
        "warnings": warnings,
        "selection_inputs": {
            "suite": normalized_suite,
            "modules": modules,
            "exclude_modules": exclude_modules,
            "scripts": scripts,
            "changed_files": changed_files,
            "surfaces": surfaces,
            "families": families,
            "profiles": profiles,
            "smoke_profiles": smoke_profiles,
            "catalog_profiles": catalog_profiles,
            "profile_expansions": profile_expansions,
            "include_deep_checks": include_deep_checks,
            "max_checks_per_family": max_checks_per_family,
            "max_checks_per_profile": max_checks_per_profile,
            "offset": normalized_offset,
            "limit": max(0, limit),
            "parallel_jobs": requested_parallel_jobs,
            "effective_parallel_jobs": effective_parallel_jobs,
            "serial_check_count": serial_check_count,
        },
        "catalog_plan": {
            "schema_version": plan.get("schema_version"),
            "planned_check_count": len(flatten_catalog_canary_checks(plan)),
            "profiles": plan.get("profiles", []),
            "domain_profiles": plan.get("domain_profiles", []),
        } if isinstance(plan, dict) else None,
        "selected_checks": display_items,
        "failures": failures,
        "git_required_skips": git_required_skips,
        "note": (
            "Smoke-suite run executes repository-local public smoke scripts with "
            "shell-free argv, per-check timeouts, and continue-on-failure reporting. "
            "Use --suite full-public for a full sweep, --module/--script for local "
            "development, recognized --profile values for named smoke-suite profiles, "
            "or catalog selectors such as --profile for canary-plan modules. Use "
            "--offset with --limit to sweep large profiles in stable windows."
        ),
    }


def build_catalog_canary_run(
    *,
    catalog_path: Path | None = None,
    changed_files: list[str] | None = None,
    surfaces: list[str] | None = None,
    families: list[str] | None = None,
    profiles: list[str] | None = None,
    include_deep_checks: bool = False,
    max_checks_per_family: int = 3,
    max_checks_per_profile: int = 3,
    check_limit: int = 3,
    execute: bool = True,
    timeout_seconds: float | None = None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    repo_root = (repo_root or REPO_ROOT).resolve()
    plan = build_catalog_canary_plan(
        catalog_path=resolve_canary_catalog_path(catalog_path, repo_root=repo_root),
        changed_files=changed_files,
        surfaces=surfaces,
        families=families,
        profiles=profiles,
        include_deep_checks=include_deep_checks,
        max_checks_per_family=max_checks_per_family,
        max_checks_per_profile=max_checks_per_profile,
    )
    planned = flatten_catalog_canary_checks(plan)
    selected = planned[: max(0, check_limit)]
    normalized = [_planned_check(check, repo_root, timeout_seconds) for check in selected]
    results = []
    cleanup_failures: list[dict[str, object]] = []
    if execute:
        with _run_scoped_node_compile_cache(cleanup_failures, enabled=bool(selected)):
            results = [
                _run_check(
                    check,
                    timeout_seconds=timeout_seconds,
                    repo_root=repo_root,
                )
                for check in selected
            ]

    failures = [item for item in results if not item.get("ok")] + cleanup_failures
    git_required_skips = [
        item for item in results if item.get("status") == "skipped_git_required"
    ]
    unsafe = [
        item
        for item in normalized
        if not isinstance((norm := item.get("normalized")), dict) or not norm.get("ok")
    ]
    ok = not failures and (execute or not unsafe)
    return {
        "ok": ok,
        "schema_version": CANARY_RUN_SCHEMA_VERSION,
        "plan_schema_version": plan.get("schema_version"),
        "source": plan.get("source"),
        "dry_run": not execute,
        "executes_checks": execute,
        "writes_evidence": False,
        "creates_runtime_contract": False,
        "check_limit": max(0, check_limit),
        "timeout_seconds": canary_timeout_seconds(timeout_seconds),
        "planned_check_count": len(planned),
        "selected_check_count": len(selected),
        "executed_check_count": len(results),
        "failure_count": len(failures),
        **({"cleanup_failures": cleanup_failures} if cleanup_failures else {}),
        "git_required_skip_count": len(git_required_skips),
        "unsafe_command_count": len(unsafe),
        "selection_inputs": plan.get("selection_inputs"),
        "profiles": plan.get("profiles", []),
        "domain_profiles": plan.get("domain_profiles", []),
        "selected_checks": normalized if not execute else results,
        "git_required_skips": git_required_skips,
        "note": (
            "Canary run consumes the catalog plan and executes only selected "
            "repository-local examples with shell-free argv. It never writes "
            "promotion evidence or creates runtime contracts."
        ),
    }


def render_catalog_canary_run_markdown(payload: dict[str, Any]) -> str:
    mode = "execute" if payload.get("executes_checks") else "preview"
    lines = [
        "# Catalog Canary Run",
        "",
        f"- mode: `{mode}`",
        f"- ok: `{str(payload.get('ok')).lower()}`",
        f"- source: `{payload.get('source')}`",
        f"- planned_checks: `{payload.get('planned_check_count')}`",
        f"- selected_checks: `{payload.get('selected_check_count')}`",
        f"- executed_checks: `{payload.get('executed_check_count')}`",
        f"- git_required_skips: `{payload.get('git_required_skip_count')}`",
        "- writes_evidence: `false`",
        "- creates_runtime_contract: `false`",
        "",
        str(payload.get("note") or ""),
        "",
    ]
    for failure in payload.get("cleanup_failures", []):
        lines.append(f"- {failure['reason']}")
    for check in payload.get("selected_checks", []):
        if not isinstance(check, dict):
            continue
        normalized_value = check.get('normalized')
        normalized = normalized_value if isinstance(normalized_value, dict) else {}
        command = " ".join(str(part) for part in normalized.get("display_argv") or [])
        status = check.get("status") or ("ready" if normalized.get("ok") else "skipped")
        lines.extend(
            [
                f"## {check.get('profile_title') or check.get('profile_id')}",
                f"- status: `{status}`",
                f"- tier: `{check.get('tier')}`",
                f"- command: `{command or check.get('command')}`",
                f"- reason: {check.get('reason')}",
            ]
        )
        if check.get("injected_args") or normalized.get("injected_args"):
            lines.append(
                "- injected_args: `"
                + ", ".join(str(arg) for arg in normalized.get("injected_args") or check.get("injected_args") or [])
                + "`"
            )
        if check.get("returncode") is not None:
            lines.append(f"- returncode: `{check.get('returncode')}`")
        if check.get("skip_reason"):
            lines.append(f"- skip_reason: {check.get('skip_reason')}")
        if check.get("stderr_tail"):
            lines.append(f"- stderr_tail: `{str(check.get('stderr_tail')).strip()[-300:]}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_canary_smoke_suite_run_markdown(payload: dict[str, Any]) -> str:
    mode = "execute" if payload.get("executes_checks") else "preview"
    guard = payload.get("side_effect_guard")
    guard_value = guard
    guard = guard_value if isinstance(guard_value, dict) else {}
    lines = [
        "# Canary Smoke Suite",
        "",
        f"- mode: `{mode}`",
        f"- ok: `{str(payload.get('ok')).lower()}`",
        f"- suite: `{payload.get('suite')}`",
        f"- matched_checks: `{payload.get('matched_check_count')}`",
        f"- offset: `{payload.get('offset')}`",
        f"- limit: `{payload.get('limit')}`",
        f"- selected_checks: `{payload.get('selected_check_count')}`",
        f"- executed_checks: `{payload.get('executed_check_count')}`",
        f"- reused_checks: `{payload.get('reused_check_count') or 0}`",
        f"- parallel_jobs: `{payload.get('parallel_jobs')}`",
        f"- effective_parallel_jobs: `{payload.get('effective_parallel_jobs')}`",
        f"- serial_check_count: `{payload.get('serial_check_count')}`",
        f"- failures: `{payload.get('failure_count')}`",
        f"- git_required_skips: `{payload.get('git_required_skip_count')}`",
        f"- timeouts: `{payload.get('timeout_count')}`",
        f"- tracked_side_effect_failures: `{payload.get('tracked_side_effect_failure_count')}`",
        f"- warnings: `{payload.get('warning_count')}`",
        f"- writes_evidence: `{str(payload.get('writes_evidence')).lower()}`",
        "- creates_runtime_contract: `false`",
        f"- read_only_guard_enforced: `{str(guard.get('enforced')).lower()}`",
        f"- read_only_guard_reason: `{guard.get('enforcement_reason')}`",
        f"- read_only_guard_clean_start: `{str(guard.get('clean_start')).lower()}`",
        "",
        str(payload.get("note") or ""),
        "",
    ]
    for failure in payload.get("cleanup_failures", []):
        lines.append(f"- {failure['reason']}")
    for warning in payload.get("warnings", []):
        if isinstance(warning, dict):
            lines.append(f"- warning: `{warning.get('kind')}` {warning.get('script')}: {warning.get('message')}")
    if payload.get("warnings"):
        lines.append("")
    for check in payload.get("selected_checks", []):
        if not isinstance(check, dict):
            continue
        normalized_value = check.get('normalized')
        normalized = normalized_value if isinstance(normalized_value, dict) else {}
        command = " ".join(str(part) for part in normalized.get("display_argv") or [])
        status = check.get("status") or ("ready" if normalized.get("ok") else "skipped")
        title = check.get("profile_title") or check.get("profile_id") or "smoke"
        lines.extend(
            [
                f"## {title}",
                f"- status: `{status}`",
                f"- source: `{check.get('source')}`",
                f"- command: `{command or check.get('command')}`",
            ]
        )
        if normalized.get("injected_args"):
            lines.append(
                "- injected_args: `"
                + ", ".join(str(arg) for arg in normalized.get("injected_args") or [])
                + "`"
            )
        if check.get("serial_execution_required"):
            lines.append(
                f"- serial_execution_reason: `{check.get('serial_execution_reason')}`"
            )
        if check.get("returncode") is not None:
            lines.append(f"- returncode: `{check.get('returncode')}`")
        elif status == "failed" and check.get("reason"):
            lines.append(f"- reason: {check['reason']}")
        if check.get("duration_seconds") is not None:
            lines.append(f"- duration_seconds: `{check.get('duration_seconds')}`")
        if check.get("skip_reason"):
            lines.append(f"- skip_reason: {check.get('skip_reason')}")
        if check.get("tracked_side_effects"):
            lines.append(
                "- tracked_side_effects: `"
                + ", ".join(_display_git_paths(check.get("tracked_side_effects") or []))
                + "`"
            )
        restore = check.get("tracked_side_effect_restore")
        if isinstance(restore, dict):
            lines.append(f"- tracked_side_effect_restore_ok: `{str(restore.get('ok')).lower()}`")
        if check.get("stderr_tail"):
            lines.append(f"- stderr_tail: `{str(check.get('stderr_tail')).strip()[-300:]}`")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_canary_smoke_suite_profiles_markdown(payload: dict[str, Any]) -> str:
    lines = [
        "# Canary Smoke Suite Profiles",
        "",
        f"- source: `{payload.get('source')}`",
        f"- profiles: `{payload.get('profile_count')}`",
        "- dry_run: `true`",
        "- executes_checks: `false`",
        "- writes_evidence: `false`",
        "- creates_runtime_contract: `false`",
        "",
        str(payload.get("note") or ""),
        "",
    ]
    for profile in payload.get("profiles", []):
        if not isinstance(profile, dict):
            continue
        lines.extend(
            [
                f"## {profile.get('id')}",
                f"- suite: `{profile.get('suite')}`",
                f"- modules: `{', '.join(profile.get('modules') or [])}`",
                f"- exclude_modules: `{', '.join(profile.get('exclude_modules') or [])}`",
                f"- description: {profile.get('description')}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"
