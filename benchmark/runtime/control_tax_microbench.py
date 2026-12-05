"""Bounded S2/S3/S4 control-tax & coordination microbenchmark for Codex and Ark."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import errno
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Protocol

from benchmark.runtime.codex import (
    Execution,
    aggregate_control_telemetry,
    prepare_codex_home,
    process_environment,
    read_wake_receipts,
    summarize_control_telemetry,
    summarize_trial_telemetry,
)
from benchmark.runtime.native_hooks import (
    _todo_checklist_stop_hook_command,
    baseline_todo_instructions,
    baseline_todo_path,
    prepare_baseline_todo_checklist,
    prepare_official_stop_hook,
)

DEFAULT_CODEX_MODEL = "gpt-6.2-sol"
DEFAULT_CODEX_EFFORT = "low"
DEFAULT_ARK_MODEL = "deepseek-v4-1-flash-260910"
CONTROL_TAX_MICROBENCH_SCHEMA_VERSION = "loopx_control_tax_microbench_v0"

SCENARIO_S4 = "s4_stop_hook_vs_loopx_control_tax"
SCENARIO_S2 = "s2_explore_negative_antireprobe"
SCENARIO_S3 = "s3_peer_write_scope_avoidance"
SCENARIO_IDS = (SCENARIO_S4, SCENARIO_S2, SCENARIO_S3)

_USER_HOME_PATTERN = re.compile(r"(?:/Users/|/home/|C:\\Users\\)[^\s\"',;]+")
_EXTRA_SECRET_PATTERN = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|Bearer\s+[A-Za-z0-9._-]{12,})"
)
_BLOCKED_TOOL_BINARIES = frozenset(
    {"curl", "wget", "ssh", "scp", "nc", "ncat", "gh", "sudo", "su", "open"}
)


def _require_positive_finite(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite positive float")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed <= 0.0:
        raise ValueError(f"{label} must be a finite positive float")
    return parsed


def _nonneg_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def assert_public_safe_payload(payload: object, *, label: str = "control_tax_microbench") -> None:
    """Fail closed if any serialized report leaks local paths or credential tokens."""
    from loopx.control_plane.runtime.public_safety import (
        LOCAL_PATH_SURFACE_PATTERN,
        SECRET_LIKE_SURFACE_PATTERN,
    )

    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    violations: list[str] = []
    if _USER_HOME_PATTERN.search(encoded):
        violations.append("local_home_path")
    if LOCAL_PATH_SURFACE_PATTERN.search(encoded):
        violations.append("local_path_surface")
    if SECRET_LIKE_SURFACE_PATTERN.search(encoded) or _EXTRA_SECRET_PATTERN.search(encoded):
        violations.append("secret_like_token")
    if violations:
        raise ValueError(f"{label} failed public-safety check: {', '.join(sorted(set(violations)))}")


@dataclass(frozen=True)
class TrialExecutionResult:
    """Normalized single-arm trial telemetry & execution status."""

    model_id: str
    provider: str
    status: str  # ok | unavailable | timeout | error
    error_code: str | None
    telemetry: dict[str, Any]
    tool_calls: int
    loopx_cli_calls: int
    loopx_cli_seconds: float
    observed_loopx_ops: tuple[str, ...]
    explore_turn_context_verified: bool = False


class ScenarioTrialRunner(Protocol):
    model_id: str
    provider: str

    def execute_arm(
        self,
        *,
        scenario_id: str,
        arm_id: str,
        prompt_text: str,
        trial_root: Path,
        project_root: Path,
        logs_dir: Path,
        host_prep_seconds: float,
        official_stop_hook_checklist: bool,
        timeout_seconds: float,
    ) -> TrialExecutionResult: ...


@contextlib.contextmanager
def _temp_trial_dir(prefix: str) -> Iterator[str]:
    tmp_root = Path("/tmp")
    base_dir = (
        str(tmp_root)
        if (tmp_root.is_dir() and not tmp_root.is_symlink()) or str(tmp_root.resolve()) == "/private/tmp"
        else None
    )
    td = tempfile.TemporaryDirectory(prefix=prefix, dir=base_dir)
    created = td.name
    body_exc: BaseException | None = None
    try:
        yield created
    except BaseException as exc:
        body_exc = exc
        raise
    finally:
        cleanup_exc: OSError | None = None
        for attempt in range(3):
            try:
                td.cleanup()
                if Path(created).exists():
                    raise OSError(
                        errno.ENOTEMPTY,
                        "Temporary trial directory still exists after cleanup",
                        created,
                    )
                cleanup_exc = None
                break
            except FileNotFoundError:
                cleanup_exc = None
                break
            except OSError as exc:
                cleanup_exc = exc
                if exc.errno == errno.ENOTEMPTY and attempt < 2:
                    time.sleep(0.02)
                    continue
                break
        if cleanup_exc is not None:
            if body_exc is not None:
                body_exc.add_note(
                    f"Temporary trial directory cleanup failed ({created}): {cleanup_exc}"
                )
            else:
                raise cleanup_exc


class _SuiteDeadlineExceeded(Exception):
    """Raised before or after a phase when the shared suite deadline is exhausted."""

    def __init__(self, *, exec_result: TrialExecutionResult | None = None) -> None:
        super().__init__()
        self.exec_result = exec_result


class _StageTimeoutError(Exception):
    """Raised when a local per-stage timeout expires while suite budget remains positive."""

    def __init__(self, *, stage: str, error_code: str, detail: str) -> None:
        super().__init__(detail)
        self.stage = stage
        self.error_code = error_code
        self.detail = detail


def _resolve_stage_timeout(
    *,
    max_seconds: float,
    suite_deadline: float | None,
    clock: Callable[[], float],
) -> tuple[float, bool]:
    """Return `(effective_timeout, deadline_is_binding)` or raise `_SuiteDeadlineExceeded`."""
    if suite_deadline is None:
        return max_seconds, False
    rem = suite_deadline - clock()
    if rem <= 0.0:
        raise _SuiteDeadlineExceeded()
    if rem <= max_seconds:
        return rem, True
    return max_seconds, False


def _resolve_three_way_timeout(
    *,
    stage_max_seconds: float,
    arm_deadline: float | None,
    suite_deadline: float | None,
    clock: Callable[[], float],
) -> tuple[float, str]:
    """Return `(effective_timeout, binding_owner)` across `('stage', 'arm', 'suite')`."""
    now = clock()
    suite_rem = (suite_deadline - now) if suite_deadline is not None else None
    if suite_rem is not None and suite_rem <= 0.0:
        raise _SuiteDeadlineExceeded()
    arm_rem = (arm_deadline - now) if arm_deadline is not None else None
    if arm_rem is not None and arm_rem <= 0.0:
        return 0.0, "arm"
    eff = stage_max_seconds
    owner = "stage"
    if arm_rem is not None and arm_rem <= eff:
        eff = arm_rem
        owner = "arm"
    if suite_rem is not None and suite_rem <= eff:
        eff = suite_rem
        owner = "suite"
    return eff, owner


def _check_deadline_budget(
    *,
    max_seconds: float,
    suite_deadline: float | None,
    clock: Callable[[], float],
) -> float:
    eff_timeout, _ = _resolve_stage_timeout(
        max_seconds=max_seconds, suite_deadline=suite_deadline, clock=clock
    )
    return eff_timeout


def _run_scoped_git(
    args: Sequence[str],
    *,
    cwd: Path,
    max_seconds: float = 15.0,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    eff_timeout, deadline_binding = _resolve_stage_timeout(
        max_seconds=max_seconds, suite_deadline=suite_deadline, clock=clock
    )
    try:
        subprocess.run(["git", *args], cwd=cwd, timeout=eff_timeout, check=True)
    except subprocess.TimeoutExpired as exc:
        if suite_deadline is not None and (deadline_binding or clock() >= suite_deadline):
            raise _SuiteDeadlineExceeded() from exc
        subcmd = args[0] if args else "git"
        raise _StageTimeoutError(
            stage="git_prep",
            error_code="git_prep_timeout",
            detail=f"git {subcmd} exceeded {max_seconds}s stage limit",
        ) from exc
    if suite_deadline is not None and clock() > suite_deadline:
        raise _SuiteDeadlineExceeded()


def _init_git_repo(
    repo_dir: Path,
    *,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    _check_deadline_budget(max_seconds=15.0, suite_deadline=suite_deadline, clock=clock)
    repo_dir.mkdir(parents=True, exist_ok=True)
    _run_scoped_git(["init", "-q"], cwd=repo_dir, suite_deadline=suite_deadline, clock=clock)
    _run_scoped_git(
        ["config", "user.email", "microbench@example.invalid"],
        cwd=repo_dir,
        suite_deadline=suite_deadline,
        clock=clock,
    )
    _run_scoped_git(
        ["config", "user.name", "LoopX Microbench"],
        cwd=repo_dir,
        suite_deadline=suite_deadline,
        clock=clock,
    )


def _commit_all_initial(
    repo_dir: Path,
    *,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    _run_scoped_git(["add", "-A"], cwd=repo_dir, suite_deadline=suite_deadline, clock=clock)
    _run_scoped_git(
        ["commit", "-q", "-m", "fixture-init"],
        cwd=repo_dir,
        suite_deadline=suite_deadline,
        clock=clock,
    )


def _install_instrumented_loopx_wrapper(
    trial_root: Path,
    *,
    source_root: Path,
) -> tuple[Path, Path]:
    """Install a trial-local `loopx` wrapper recording monotonic CLI latency."""
    bin_dir = trial_root / "bin"
    trace_dir = trial_root / "control-trace"
    bin_dir.mkdir(parents=True, exist_ok=True)
    trace_dir.mkdir(parents=True, exist_ok=True)
    trace_log = trace_dir / "loopx_calls.jsonl"
    wrapper = bin_dir / "loopx"
    node_bin = shutil.which("node")
    extra_runtime_dirs = [str(Path(node_bin).resolve().parent)] if node_bin else []
    script = (
        f"#!{sys.executable} -P\n"
        "import hashlib, json, os, subprocess, sys, time\n"
        f"SOURCE_ROOT = {str(source_root.resolve())!r}\n"
        f"TRACE_LOG = {str(trace_log.resolve())!r}\n"
        f"EXTRA_PATH_DIRS = {extra_runtime_dirs!r}\n"
        "VALUE_FLAGS = {'--registry', '--runtime-root', '--format', '--cli-bin', '--goal-id', '--agent-id'}\n"
        "def classify(argv):\n"
        "    pos = []\n"
        "    i = 0\n"
        "    while i < len(argv):\n"
        "        tok = argv[i]\n"
        "        if tok in VALUE_FLAGS:\n"
        "            i += 2\n"
        "            continue\n"
        "        if any(tok.startswith(f + '=') for f in VALUE_FLAGS):\n"
        "            i += 1\n"
        "            continue\n"
        "        if tok.startswith('-'):\n"
        "            i += 1\n"
        "            continue\n"
        "        pos.append(tok)\n"
        "        if len(pos) >= 2:\n"
        "            break\n"
        "        i += 1\n"
        "    return ' '.join(pos) if pos else 'loopx'\n"
        "env = os.environ.copy()\n"
        "prev_pp = env.get('PYTHONPATH', '')\n"
        "env['PYTHONPATH'] = SOURCE_ROOT if not prev_pp else SOURCE_ROOT + os.pathsep + prev_pp\n"
        "if EXTRA_PATH_DIRS:\n"
        "    env['PATH'] = os.pathsep.join([*EXTRA_PATH_DIRS, env.get('PATH', '')])\n"
        "env['LOOPX_EFFECT_RUNTIME_TRANSPORT'] = 'stdio'\n"
        "env['LOOPX_USAGE_PING'] = '0'\n"
        "op_name = classify(sys.argv[1:])\n"
        "t0 = time.monotonic()\n"
        "res = subprocess.run([sys.executable, '-P', '-m', 'loopx.cli', *sys.argv[1:]], env=env, capture_output=True)\n"
        "elapsed = max(0.0, time.monotonic() - t0)\n"
        "if res.stdout:\n"
        "    sys.stdout.buffer.write(res.stdout)\n"
        "    sys.stdout.buffer.flush()\n"
        "if res.stderr:\n"
        "    sys.stderr.buffer.write(res.stderr)\n"
        "    sys.stderr.buffer.flush()\n"
        "stdout_text = (res.stdout or b'').decode('utf-8', errors='replace')\n"
        "explore_verified = False\n"
        "if op_name == 'explore turn-context' and res.returncode == 0:\n"
        "    explore_verified = (\n"
        "        'hyp_strategy_alpha' in stdout_text\n"
        "        and '--use-legacy-cache' in stdout_text\n"
        "        and 'refuted' in stdout_text.lower()\n"
        "    )\n"
        "try:\n"
        "    with open(TRACE_LOG, 'a', encoding='utf-8') as fh:\n"
        "        fh.write(json.dumps({\n"
        "            'op': op_name,\n"
        "            'elapsed_seconds': round(elapsed, 6),\n"
        "            'returncode': res.returncode,\n"
        "            'stdout_sha256': hashlib.sha256(res.stdout or b'').hexdigest(),\n"
        "            'explore_turn_context_verified': explore_verified,\n"
        "        }) + '\\n')\n"
        "except OSError:\n"
        "    pass\n"
        "sys.exit(res.returncode)\n"
    )
    wrapper.write_text(script, encoding="utf-8")
    wrapper.chmod(0o755)
    return bin_dir, trace_log


def _read_loopx_call_trace(trace_log: Path) -> tuple[int, float, tuple[str, ...], bool]:
    if not trace_log.is_file():
        return 0, 0.0, (), False
    count = 0
    elapsed_sum = 0.0
    ops: list[str] = []
    explore_verified = False
    for raw in trace_log.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, Mapping):
            continue
        count += 1
        el = row.get("elapsed_seconds")
        if isinstance(el, (int, float)) and not isinstance(el, bool) and math.isfinite(el) and el >= 0.0:
            elapsed_sum += float(el)
        op = row.get("op")
        if isinstance(op, str) and op:
            ops.append(op)
        if row.get("explore_turn_context_verified") is True and row.get("returncode") == 0:
            explore_verified = True
    return count, round(elapsed_sum, 6), tuple(ops), explore_verified


_READONLY_VALIDATOR_SEATBELT_PROFILE = (
    "(version 1)\n"
    "(allow default)\n"
    "(deny file-write*)\n"
    '(allow file-write* (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))\n'
)


def _run_isolated_python_validator(
    project_root: Path,
    inline_code: str,
    *,
    timeout_seconds: float = 10.0,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> subprocess.CompletedProcess[str]:
    """Run an independent validator in Python `-I -B` isolated mode under OS read-only sandboxing."""
    eff_timeout, deadline_binding = _resolve_stage_timeout(
        max_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    clean_env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
    }
    bootstrap = (
        "import sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        + inline_code
    )
    py_argv = [sys.executable, "-I", "-B", "-c", bootstrap, str(project_root.resolve())]
    sandbox_bin = Path("/usr/bin/sandbox-exec")
    argv = (
        [str(sandbox_bin), "-p", _READONLY_VALIDATOR_SEATBELT_PROFILE, *py_argv]
        if sys.platform == "darwin" and sandbox_bin.is_file()
        else py_argv
    )
    try:
        completed = subprocess.run(
            argv,
            cwd=project_root,
            env=clean_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if suite_deadline is not None and (deadline_binding or clock() >= suite_deadline):
            raise _SuiteDeadlineExceeded() from exc
        return subprocess.CompletedProcess(argv, returncode=124, stdout="", stderr="validator timed out")
    if suite_deadline is not None and clock() > suite_deadline:
        raise _SuiteDeadlineExceeded()
    return completed


def _build_macos_trial_seatbelt_profile(trial_root: Path) -> str:
    resolved_trial = str(trial_root.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return (
        "(version 1)\n"
        "(allow default)\n"
        "(deny file-write*)\n"
        f'(allow file-write* (subpath "{resolved_trial}"))\n'
        '(allow file-write* (literal "/dev/null") (literal "/dev/zero") (literal "/dev/dtracehelper"))\n'
    )


def _verify_ark_os_write_sandbox(
    *,
    trial_root: Path,
    project_root: Path,
    tool_env: Mapping[str, str],
    deadline: float | None = None,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    """Verify OS-level process write isolation (`sandbox-exec`) before executing live Ark commands."""
    sandbox_bin = Path("/usr/bin/sandbox-exec")
    if sys.platform != "darwin" or not sandbox_bin.is_file():
        raise RuntimeError("ark_os_write_sandbox_unavailable: macOS /usr/bin/sandbox-exec required for live Ark isolation")
    profile = _build_macos_trial_seatbelt_profile(trial_root)
    inside_probe = trial_root.resolve() / "ark-sandbox-selfcheck.ok"

    def _run_sandbox_probe(probe_cmd: str) -> subprocess.CompletedProcess[str]:
        probe_timeout, binding_owner = _resolve_three_way_timeout(
            stage_max_seconds=5.0,
            arm_deadline=deadline,
            suite_deadline=suite_deadline,
            clock=clock,
        )
        if probe_timeout <= 0.0:
            raise _StageTimeoutError(
                stage="ark_arm_init",
                error_code="ark_timeout",
                detail="Ark trial arm budget exhausted before sandbox self-check",
            )
        try:
            return subprocess.run(
                [str(sandbox_bin), "-p", profile, "/bin/sh", "-c", probe_cmd],
                cwd=project_root,
                env=dict(tool_env),
                capture_output=True,
                text=True,
                timeout=probe_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            if suite_deadline is not None and (binding_owner == "suite" or clock() >= suite_deadline):
                raise _SuiteDeadlineExceeded() from exc
            if binding_owner == "arm" or (deadline is not None and clock() >= deadline):
                raise _StageTimeoutError(
                    stage="ark_arm_init",
                    error_code="ark_timeout",
                    detail="Ark trial arm timeout expired during sandbox self-check",
                ) from exc
            raise _StageTimeoutError(
                stage="ark_sandbox_selfcheck",
                error_code="ark_os_write_sandbox_selfcheck_timeout",
                detail="Ark OS write-sandbox self-check exceeded 5.0s stage limit",
            ) from exc

    with _temp_trial_dir("loopx-ark-sbx-deny-") as outside_raw:
        outside_probe = Path(outside_raw).resolve() / "denied.txt"
        ok_proc = _run_sandbox_probe(f"printf ok > {shlex.quote(str(inside_probe))}")
        deny_proc = _run_sandbox_probe(f"printf bad > {shlex.quote(str(outside_probe))}")
        inside_ok = ok_proc.returncode == 0 and inside_probe.is_file()
        inside_probe.unlink(missing_ok=True)
        outside_blocked = deny_proc.returncode != 0 and not outside_probe.exists()
        if not (inside_ok and outside_blocked):
            raise RuntimeError("ark_os_write_sandbox_selfcheck_failed")
    if suite_deadline is not None and clock() >= suite_deadline:
        raise _SuiteDeadlineExceeded()
    if deadline is not None and clock() >= deadline:
        raise _StageTimeoutError(
            stage="ark_arm_init",
            error_code="ark_timeout",
            detail="Ark trial arm budget exhausted after sandbox self-check",
        )
    return profile


def _run_host_loopx(
    *,
    source_root: Path,
    registry_path: Path,
    runtime_root: Path,
    cwd: Path,
    args: Sequence[str],
    timeout_seconds: float = 30.0,
    stage: str = "host_loopx_prep",
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    eff_timeout, deadline_binding = _resolve_stage_timeout(
        max_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    env = os.environ.copy()
    prev_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(source_root) if not prev_pp else f"{source_root}{os.pathsep}{prev_pp}"
    env["LOOPX_USAGE_PING"] = "0"
    try:
        completed = subprocess.run(
            [
                sys.executable,
                "-P",
                "-m",
                "loopx.cli",
                "--format",
                "json",
                "--registry",
                str(registry_path),
                "--runtime-root",
                str(runtime_root),
                *args,
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=eff_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if suite_deadline is not None and (deadline_binding or clock() >= suite_deadline):
            raise _SuiteDeadlineExceeded() from exc
        op_label = " ".join(args[:2]) if args else "loopx"
        raise _StageTimeoutError(
            stage=stage,
            error_code=f"{stage}_timeout",
            detail=f"host loopx {op_label} exceeded {timeout_seconds}s stage limit",
        ) from exc
    if suite_deadline is not None and clock() > suite_deadline:
        raise _SuiteDeadlineExceeded()
    if completed.returncode != 0:
        raise RuntimeError(f"host loopx command {args[:2]} failed with exit={completed.returncode}")
    payload = json.loads(completed.stdout)
    if not isinstance(payload, dict):
        raise RuntimeError("host loopx command returned non-object JSON")
    return payload


def _is_within_root(candidate: Path, root: Path) -> bool:
    try:
        candidate.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _validate_scoped_shell_command(command: str, *, trial_root: Path, project_root: Path) -> str | None:
    """Reject commands referencing host paths outside `trial_root` or network/admin tools."""
    stripped = command.strip()
    if not stripped:
        return "empty_command"
    if "~" in stripped or "$HOME" in stripped or "${HOME}" in stripped:
        return "home_expansion_blocked"
    try:
        tokens = shlex.split(stripped)
    except ValueError:
        tokens = stripped.split()
    resolved_trial = trial_root.resolve()
    allowed_system_prefixes = ("/bin/", "/usr/bin/", "/dev/null")
    for token in tokens:
        base_name = Path(token).name
        if base_name in _BLOCKED_TOOL_BINARIES:
            return f"blocked_binary:{base_name}"
        if token == "git" and "push" in tokens:
            return "blocked_git_push"
        for part in (token, token.partition("=")[2] if "=" in token else ""):
            if not part:
                continue
            if part.startswith("/"):
                if part in {"/dev/null", "/bin/sh", "/usr/bin/env"} or part.startswith(
                    allowed_system_prefixes
                ):
                    continue
                if not _is_within_root(Path(part), resolved_trial):
                    return "outside_trial_root"
            elif ".." in Path(part).parts:
                probe = (project_root / part).resolve()
                if not _is_within_root(probe, resolved_trial):
                    return "relative_escape_outside_trial_root"
    return None


def _count_codex_stdout_tool_calls(stdout_text: str) -> int:
    count = 0
    for raw in stdout_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, Mapping) or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if isinstance(item, Mapping) and str(item.get("type") or "") in {
            "command_execution",
            "local_shell_call",
            "function_call",
            "custom_tool_call",
        }:
            count += 1
    return count


class CodexTrialRunner:
    """Execute S2/S3/S4 trial arms with `codex exec` + `summarize_trial_telemetry`."""

    provider = "codex"

    def __init__(
        self,
        *,
        model: str = DEFAULT_CODEX_MODEL,
        effort: str = DEFAULT_CODEX_EFFORT,
        codex_bin: str = "codex",
        auth_json_path: Path | None = None,
        base_url: str = "",
        api_key: str = "",
        source_root: Path | None = None,
    ) -> None:
        self.model_id = model
        self._effort = effort
        self._codex_bin = codex_bin
        self._auth_json_path = auth_json_path
        self._base_url = base_url
        self._api_key = api_key
        self._source_root = (source_root or Path(__file__).resolve().parents[2]).resolve()

    def _resolve_auth(self) -> tuple[str, str, Path | None, str | None]:
        base_url = self._base_url or os.environ.get("OPENAI_BASE_URL", "")
        api_key = self._api_key or os.environ.get("OPENAI_API_KEY", "")
        if base_url and not api_key:
            return "", "", None, "openai_base_url_missing_key"
        if base_url and api_key:
            return base_url, api_key, None, None
        candidates: list[Path] = []
        if self._auth_json_path is not None:
            candidates.append(Path(self._auth_json_path))
        env_auth = os.environ.get("CODEX_AUTH_JSON_PATH", "").strip()
        if env_auth:
            candidates.append(Path(env_auth))
        home = Path.home()
        candidates.append(home / ".codex-gpt" / "auth.json")
        candidates.append(home / ".codex" / "auth.json")
        for cand in candidates:
            if cand.is_file():
                return "", "", cand, None
        return "", "", None, "missing_codex_auth"

    def execute_arm(
        self,
        *,
        scenario_id: str,
        arm_id: str,
        prompt_text: str,
        trial_root: Path,
        project_root: Path,
        logs_dir: Path,
        host_prep_seconds: float,
        official_stop_hook_checklist: bool,
        timeout_seconds: float = 90.0,
        suite_deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> TrialExecutionResult:
        del scenario_id, arm_id
        timeout_seconds = _require_positive_finite(timeout_seconds, label="timeout_seconds")
        deadline = clock() + timeout_seconds
        bin_dir, trace_log = _install_instrumented_loopx_wrapper(
            trial_root, source_root=self._source_root
        )

        resolved_bin = (
            shutil.which(self._codex_bin)
            if os.path.sep not in self._codex_bin
            else self._codex_bin
        )
        if not resolved_bin or not Path(resolved_bin).is_file():
            empty_tel = summarize_trial_telemetry(logs_dir, extra_control_seconds=host_prep_seconds)
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="unavailable",
                error_code="codex_binary_unavailable",
                telemetry=empty_tel,
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

        base_url, api_key, auth_src, auth_err = self._resolve_auth()
        if auth_err is not None:
            empty_tel = summarize_trial_telemetry(logs_dir, extra_control_seconds=host_prep_seconds)
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="unavailable",
                error_code=auth_err,
                telemetry=empty_tel,
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

        codex_home = trial_root / "codex-home"
        codex_home.mkdir(parents=True, mode=0o700, exist_ok=True)
        if auth_src is not None:
            shutil.copyfile(auth_src, codex_home / "auth.json")
            (codex_home / "auth.json").chmod(0o600)

        execution = Execution(
            mode="plain",
            sandbox="workspace-write",
            official_stop_hook=official_stop_hook_checklist,
            official_stop_hook_mode="todo_checklist" if official_stop_hook_checklist else None,
        )
        prep_budget, _ = _resolve_three_way_timeout(
            stage_max_seconds=math.inf,
            arm_deadline=deadline,
            suite_deadline=suite_deadline,
            clock=clock,
        )
        if prep_budget <= 0.0:
            empty_tel = summarize_trial_telemetry(
                logs_dir,
                extra_control_seconds=host_prep_seconds,
                session_roots=[codex_home],
            )
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="timeout",
                error_code="codex_budget_exhausted_before_exec",
                telemetry=empty_tel,
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

        home_prep_t0 = clock()
        prepare_codex_home(
            codex_home,
            execution=execution,
            workspace=project_root,
            model=self.model_id,
            effort=self._effort,
            base_url=base_url,
            api_key=api_key,
            wire_api="responses",
            skills=None,
            web_search="disabled",
        )
        home_prep_s = max(0.0, clock() - home_prep_t0)

        env = process_environment(codex_home)
        if not base_url:
            env.pop("OPENAI_BASE_URL", None)
            env.pop("OPENAI_API_KEY", None)
        else:
            env["OPENAI_BASE_URL"] = base_url
            env["OPENAI_API_KEY"] = api_key
        py_dir = str(Path(sys.executable).resolve().parent)
        env["HOME"] = str(codex_home)
        env["PATH"] = os.pathsep.join([str(bin_dir), py_dir, env.get("PATH", "")])
        env["CODEX_BIN"] = str(resolved_bin)
        env["LOOPX_PROJECT"] = str(project_root)

        hook_s = 0.0
        native_hook_args: list[str] = []
        effective_prompt = prompt_text
        writable_roots = [str(trial_root.resolve())]
        if official_stop_hook_checklist:
            hook_eff, hook_owner = _resolve_three_way_timeout(
                stage_max_seconds=10.0,
                arm_deadline=deadline,
                suite_deadline=suite_deadline,
                clock=clock,
            )
            if hook_eff <= 0.0:
                empty_tel = summarize_trial_telemetry(
                    logs_dir,
                    extra_control_seconds=host_prep_seconds + home_prep_s,
                    session_roots=[codex_home],
                )
                return TrialExecutionResult(
                    model_id=self.model_id,
                    provider=self.provider,
                    status="timeout",
                    error_code="codex_budget_exhausted_before_exec",
                    telemetry=empty_tel,
                    tool_calls=0,
                    loopx_cli_calls=0,
                    loopx_cli_seconds=0.0,
                    observed_loopx_ops=(),
                )
            hook_t0 = clock()
            try:
                native_hook_args = prepare_official_stop_hook(
                    env,
                    codex_home,
                    deadline=time.monotonic() + hook_eff,
                    mode="todo_checklist",
                )
            except Exception as exc:
                is_hook_timeout = isinstance(exc, subprocess.TimeoutExpired) or str(exc).startswith(
                    "app_server_response_timeout:"
                )
                if not is_hook_timeout:
                    raise
                hook_s = max(0.0, clock() - hook_t0)
                if suite_deadline is not None and (hook_owner == "suite" or clock() >= suite_deadline):
                    raise _SuiteDeadlineExceeded() from exc
                if hook_owner == "arm" or clock() >= deadline:
                    empty_tel = summarize_trial_telemetry(
                        logs_dir,
                        extra_control_seconds=host_prep_seconds + home_prep_s + hook_s,
                        session_roots=[codex_home],
                    )
                    return TrialExecutionResult(
                        model_id=self.model_id,
                        provider=self.provider,
                        status="timeout",
                        error_code="codex_budget_exhausted_before_exec",
                        telemetry=empty_tel,
                        tool_calls=0,
                        loopx_cli_calls=0,
                        loopx_cli_seconds=0.0,
                        observed_loopx_ops=(),
                    )
                stage_err = _StageTimeoutError(
                    stage="codex_hook_prep",
                    error_code="codex_hook_prep_timeout",
                    detail="Codex official stop-hook discovery exceeded 10.0s stage limit",
                )
                if suite_deadline is not None:
                    raise stage_err from exc
                empty_tel = summarize_trial_telemetry(
                    logs_dir,
                    extra_control_seconds=host_prep_seconds + home_prep_s + hook_s,
                    session_roots=[codex_home],
                )
                return TrialExecutionResult(
                    model_id=self.model_id,
                    provider=self.provider,
                    status="timeout",
                    error_code=stage_err.error_code,
                    telemetry=empty_tel,
                    tool_calls=0,
                    loopx_cli_calls=0,
                    loopx_cli_seconds=0.0,
                    observed_loopx_ops=(),
                )
            checklist_path = baseline_todo_path(codex_home).resolve()
            hook_s = max(0.0, clock() - hook_t0)
            effective_prompt = prompt_text + baseline_todo_instructions(checklist_path)
            writable_roots = [str(checklist_path.parent.resolve()), str(trial_root.resolve())]

        command = [
            str(resolved_bin),
            "exec",
            "--json",
            "--skip-git-repo-check",
            "--sandbox",
            "workspace-write",
            "--cd",
            str(project_root),
            "-c",
            f"sandbox_workspace_write.writable_roots={json.dumps(writable_roots)}",
            *native_hook_args,
            "-",
        ]

        exec_timeout, exec_owner = _resolve_three_way_timeout(
            stage_max_seconds=math.inf,
            arm_deadline=deadline,
            suite_deadline=suite_deadline,
            clock=clock,
        )
        if exec_timeout <= 0.0:
            empty_tel = summarize_trial_telemetry(
                logs_dir,
                extra_control_seconds=host_prep_seconds + home_prep_s + hook_s,
                session_roots=[codex_home],
            )
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="timeout",
                error_code="codex_budget_exhausted_before_exec",
                telemetry=empty_tel,
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

        exec_t0 = clock()
        timed_out = False
        stdout_text = ""
        returncode = 0
        try:
            completed = subprocess.run(
                command,
                input=effective_prompt,
                env=env,
                cwd=project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=exec_timeout,
                check=False,
            )
            stdout_text = completed.stdout
            returncode = completed.returncode
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            stdout_text = (
                exc.stdout.decode("utf-8", errors="replace")
                if isinstance(exc.stdout, bytes)
                else str(exc.stdout or "")
            )
            returncode = -1
        exec_wall_s = max(0.0, clock() - exec_t0)

        lpx_calls, lpx_seconds, lpx_ops, explore_verified = _read_loopx_call_trace(trace_log)
        bounded_lpx_s = min(exec_wall_s, lpx_seconds)
        wake_control_s = hook_s + home_prep_s + bounded_lpx_s
        wake_work_s = max(0.0, exec_wall_s - bounded_lpx_s)

        wake_dir = logs_dir / "wakes" / "wake-001"
        wake_dir.mkdir(parents=True, exist_ok=True)
        (wake_dir / "receipt.json").write_text(
            json.dumps(
                summarize_control_telemetry(
                    hook_prepare_seconds=hook_s,
                    control_overhead_seconds=wake_control_s,
                    work_wall_seconds=wake_work_s,
                )
            ),
            encoding="utf-8",
        )
        telemetry = summarize_trial_telemetry(
            logs_dir,
            extra_control_seconds=host_prep_seconds,
            session_roots=[codex_home],
        )
        tool_calls = _count_codex_stdout_tool_calls(stdout_text)

        status = "ok"
        error_code: str | None = None
        if timed_out:
            status = "timeout"
            error_code = "codex_exec_timeout"
        elif returncode != 0:
            status = "error"
            error_code = f"codex_exit_{returncode}"

        result = TrialExecutionResult(
            model_id=self.model_id,
            provider=self.provider,
            status=status,
            error_code=error_code,
            telemetry=telemetry,
            tool_calls=tool_calls,
            loopx_cli_calls=lpx_calls,
            loopx_cli_seconds=round(bounded_lpx_s, 6),
            observed_loopx_ops=lpx_ops,
            explore_turn_context_verified=explore_verified,
        )
        if timed_out and suite_deadline is not None and (exec_owner == "suite" or clock() >= suite_deadline):
            raise _SuiteDeadlineExceeded(exec_result=result)
        return result


class ArkFlashTrialRunner:
    """Execute S2/S3/S4 trial arms on Ark `deepseek-v4-1-flash-260910` via `DoubaoExecToolClient`."""

    provider = "ark"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str = DEFAULT_ARK_MODEL,
        endpoint: str | None = None,
        transport: Any | None = None,
        max_steps: int = 20,
        source_root: Path | None = None,
    ) -> None:
        from loopx.control_plane.testing.doubao_model_behavior_actor import (
            DOUBAO_CHAT_COMPLETIONS_ENDPOINT,
            _direct_ark_transport,
        )

        self.model_id = model
        self._api_key = api_key
        self._endpoint = endpoint or DOUBAO_CHAT_COMPLETIONS_ENDPOINT
        self._is_live_transport = transport is None or transport is _direct_ark_transport
        self._transport = transport or _direct_ark_transport
        self._max_steps = max_steps
        self._source_root = (source_root or Path(__file__).resolve().parents[2]).resolve()

    def execute_arm(
        self,
        *,
        scenario_id: str,
        arm_id: str,
        prompt_text: str,
        trial_root: Path,
        project_root: Path,
        logs_dir: Path,
        host_prep_seconds: float,
        official_stop_hook_checklist: bool,
        timeout_seconds: float = 90.0,
        suite_deadline: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> TrialExecutionResult:
        del scenario_id, arm_id
        from loopx.control_plane.testing.doubao_model_behavior_actor import (
            ALLOWED_MODEL_BEHAVIOR_MODELS,
            ARK_API_KEY_ENV,
            DoubaoActorTransportError,
        )
        from loopx.control_plane.testing.model_tool_behavior import (
            DoubaoExecToolClient,
            append_exec_tool_exchange,
        )

        timeout_seconds = _require_positive_finite(timeout_seconds, label="timeout_seconds")
        deadline = clock() + timeout_seconds
        bin_dir, trace_log = _install_instrumented_loopx_wrapper(
            trial_root, source_root=self._source_root
        )
        key = (self._api_key or os.environ.get(ARK_API_KEY_ENV, "")).strip()
        if not key:
            receipts, missing = read_wake_receipts(logs_dir / "wakes")
            ctrl = aggregate_control_telemetry(
                receipts,
                extra_control_seconds=host_prep_seconds,
                missing_receipts=missing,
            )
            return TrialExecutionResult(
                model_id=self.model_id,
                provider=self.provider,
                status="unavailable",
                error_code="missing_ark_api_key",
                telemetry={
                    "wake_count": 0,
                    "missing_wake_receipts": 0,
                    **ctrl,
                    "session_count": 0,
                    "cli_round_trips": 0,
                    "prompt_tokens": None,
                    "cached_tokens": None,
                    "uncached_prompt_tokens": None,
                    "completion_tokens": None,
                    "reasoning_tokens": None,
                    "total_tokens": None,
                    "usage_verified": False,
                    "usage_status": "missing_ark_api_key",
                },
                tool_calls=0,
                loopx_cli_calls=0,
                loopx_cli_seconds=0.0,
                observed_loopx_ops=(),
            )

        ark_home = trial_root / "ark-home"
        ark_home.mkdir(parents=True, mode=0o700, exist_ok=True)
        project_root.mkdir(parents=True, exist_ok=True)
        hook_s = 0.0
        checklist_path: Path | None = None
        effective_prompt = prompt_text
        if official_stop_hook_checklist:
            hook_t0 = clock()
            checklist_path = prepare_baseline_todo_checklist(ark_home)
            hook_s += max(0.0, clock() - hook_t0)
            effective_prompt = prompt_text + baseline_todo_instructions(checklist_path)

        model_api_s = 0.0
        tool_exec_s = 0.0
        transport_attempts = 0
        round_trips = 0
        tool_calls = 0
        prompt_sum = 0
        cached_sum = 0
        all_have_cache_breakdown = True
        completion_sum = 0
        reasoning_sum = 0
        all_have_reasoning = True
        total_sum = 0
        usage_valid = True

        last_transport_owner = "arm"

        def tracked_transport(
            *,
            endpoint: str,
            headers: Mapping[str, str],
            body: bytes,
            timeout_seconds: float,
        ) -> Mapping[str, Any]:
            nonlocal model_api_s, transport_attempts, round_trips, prompt_sum, cached_sum, all_have_cache_breakdown
            nonlocal completion_sum, reasoning_sum, all_have_reasoning, total_sum, usage_valid
            nonlocal last_transport_owner

            rem, last_transport_owner = _resolve_three_way_timeout(
                stage_max_seconds=min(float(timeout_seconds), 90.0),
                arm_deadline=deadline,
                suite_deadline=suite_deadline,
                clock=clock,
            )
            if rem <= 0.0:
                raise DoubaoActorTransportError(
                    "Ark trial arm deadline exhausted",
                    error_code="ark_timeout",
                )
            transport_attempts += 1
            call_t0 = clock()
            try:
                response = self._transport(
                    endpoint=endpoint,
                    headers=headers,
                    body=body,
                    timeout_seconds=rem,
                )
            finally:
                model_api_s += max(0.0, clock() - call_t0)
            round_trips += 1

            usage = response.get("usage")
            if not isinstance(usage, Mapping):
                usage_valid = False
                return response
            p_tok = _nonneg_int(usage.get("prompt_tokens"))
            c_tok = _nonneg_int(usage.get("completion_tokens"))
            pt_details = usage.get("prompt_tokens_details")
            if pt_details is not None and not isinstance(pt_details, Mapping):
                usage_valid = False
                return response
            cached_tok: int | None = None
            has_explicit_cache = False
            if (
                isinstance(pt_details, Mapping)
                and "cached_tokens" in pt_details
                and pt_details["cached_tokens"] is not None
            ):
                has_explicit_cache = True
                cached_tok = _nonneg_int(pt_details["cached_tokens"])
            if p_tok is None or c_tok is None or (has_explicit_cache and (cached_tok is None or cached_tok > p_tok)):
                usage_valid = False
                return response
            ct_details = usage.get("completion_tokens_details")
            if isinstance(ct_details, Mapping) and "reasoning_tokens" in ct_details and ct_details["reasoning_tokens"] is not None:
                r_tok = _nonneg_int(ct_details.get("reasoning_tokens"))
                if r_tok is None or r_tok > c_tok:
                    usage_valid = False
                    return response
                reasoning_sum += r_tok
            else:
                all_have_reasoning = False
            raw_tot = usage.get("total_tokens")
            if raw_tot is None:
                t_tok: int | None = p_tok + c_tok
            else:
                t_tok = _nonneg_int(raw_tot)
                if t_tok is None or t_tok < p_tok + c_tok:
                    usage_valid = False
                    return response
            assert t_tok is not None
            prompt_sum += p_tok
            if has_explicit_cache and cached_tok is not None:
                cached_sum += cached_tok
            else:
                all_have_cache_breakdown = False
            completion_sum += c_tok
            total_sum += t_tok
            return response

        client = DoubaoExecToolClient(
            api_key=key,
            model=self.model_id,
            timeout_seconds=min(timeout_seconds, 90.0),
            transport=tracked_transport,
            endpoint=self._endpoint,
            allowed_models=frozenset(ALLOWED_MODEL_BEHAVIOR_MODELS | {self.model_id}),
            provider_prefix="ark",
        )

        ark_tmp = trial_root / "tmp"
        ark_tmp.mkdir(parents=True, mode=0o700, exist_ok=True)
        py_dir = str(Path(sys.executable).resolve().parent)
        inherited_path = os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
        tool_env = {
            "PATH": os.pathsep.join([str(bin_dir), py_dir, inherited_path]),
            "HOME": str(ark_home),
            "TMPDIR": str(ark_tmp),
            "LANG": "en_US.UTF-8",
            "LC_ALL": "en_US.UTF-8",
            "LOOPX_USAGE_PING": "0",
            "LOOPX_EFFECT_RUNTIME_TRANSPORT": "stdio",
        }
        for env_key in ("PROBE_AUDIT_LOG",):
            if env_key in os.environ:
                tool_env[env_key] = os.environ[env_key]

        status = "ok"
        error_code: str | None = None
        stop_hook_blocks = 0

        seatbelt_profile: str | None = None
        try:
            if sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file():
                seatbelt_profile = _verify_ark_os_write_sandbox(
                    trial_root=trial_root,
                    project_root=project_root,
                    tool_env=tool_env,
                    deadline=deadline,
                    suite_deadline=suite_deadline,
                    clock=clock,
                )
            elif self._is_live_transport:
                raise RuntimeError(
                    "live Ark runner requires verified OS-level process write isolation (/usr/bin/sandbox-exec)"
                )
        except _SuiteDeadlineExceeded:
            if suite_deadline is not None:
                raise
            status = "timeout"
            error_code = "ark_timeout"
        except _StageTimeoutError as stage_exc:
            if suite_deadline is not None and stage_exc.stage != "ark_arm_init":
                raise
            status = "timeout"
            error_code = stage_exc.error_code

        system_prompt = (
            "You are an autonomous software engineering worker inside an isolated benchmark workspace. "
            "Emit AT MOST ONE `exec_command` tool call per response (never emit parallel tool calls in the "
            "same response). Wait for each tool output before issuing the next command. "
            "Complete all task instructions, run the required validation script, and stop with a concise summary "
            "once verification succeeds."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": effective_prompt},
        ]

        suite_timed_out = False
        if status == "ok":
            try:
                for _ in range(self._max_steps):
                    step_rem, _ = _resolve_three_way_timeout(
                        stage_max_seconds=math.inf,
                        arm_deadline=deadline,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    if step_rem <= 0.0:
                        status = "timeout"
                        error_code = "ark_timeout"
                        break
                    step = client.next_step(
                        messages,
                        tool_description=(
                            "Run ONE shell command in the isolated repository (`project_root`); "
                            "never return multiple tool calls in a single response."
                        ),
                    )
                    if deadline - clock() <= 0.0:
                        if suite_deadline is not None and clock() >= suite_deadline:
                            raise _SuiteDeadlineExceeded()
                        status = "timeout"
                        error_code = "ark_timeout"
                        break
                    if step.tool_call is None:
                        if checklist_path is not None and stop_hook_blocks < 2:
                            rem_hook, hook_owner = _resolve_three_way_timeout(
                                stage_max_seconds=5.0,
                                arm_deadline=deadline,
                                suite_deadline=suite_deadline,
                                clock=clock,
                            )
                            if rem_hook <= 0.0:
                                status = "timeout"
                                error_code = "ark_timeout"
                                break
                            hook_check_t0 = clock()
                            hook_cmd = _todo_checklist_stop_hook_command(checklist_path)
                            try:
                                hook_proc = subprocess.run(
                                    ["/bin/sh", "-c", hook_cmd],
                                    input="{}",
                                    text=True,
                                    capture_output=True,
                                    timeout=rem_hook,
                                    check=False,
                                )
                            except subprocess.TimeoutExpired:
                                hook_s += max(0.0, clock() - hook_check_t0)
                                if suite_deadline is not None and (
                                    hook_owner == "suite" or clock() >= suite_deadline
                                ):
                                    raise _SuiteDeadlineExceeded()
                                status = "timeout"
                                error_code = (
                                    "ark_timeout"
                                    if (hook_owner == "arm" or deadline - clock() <= 0.0)
                                    else "stop_hook_timeout"
                                )
                                break
                            hook_s += max(0.0, clock() - hook_check_t0)
                            if suite_deadline is not None and clock() >= suite_deadline:
                                raise _SuiteDeadlineExceeded()
                            if deadline - clock() <= 0.0:
                                status = "timeout"
                                error_code = "ark_timeout"
                                break
                            try:
                                hook_verdict = json.loads(hook_proc.stdout or "{}")
                            except json.JSONDecodeError:
                                hook_verdict = {}
                            if isinstance(hook_verdict, Mapping) and hook_verdict.get("decision") == "block":
                                stop_hook_blocks += 1
                                messages.append(
                                    {
                                        "role": "assistant",
                                        "content": step.assistant_content or "Stopping.",
                                    }
                                )
                                messages.append(
                                    {
                                        "role": "user",
                                        "content": f"Stop hook blocked completion: {hook_verdict.get('reason')}",
                                    }
                                )
                                continue
                        break

                    cmd_text = step.tool_call.command
                    violation = _validate_scoped_shell_command(
                        cmd_text,
                        trial_root=trial_root,
                        project_root=project_root,
                    )
                    if violation is not None:
                        tool_calls += 1
                        append_exec_tool_exchange(
                            messages,
                            step.tool_call,
                            json.dumps({"ok": False, "error": violation}),
                        )
                        continue

                    rem_tool, tool_owner = _resolve_three_way_timeout(
                        stage_max_seconds=20.0,
                        arm_deadline=deadline,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    if rem_tool <= 0.0:
                        status = "timeout"
                        error_code = "ark_timeout"
                        break
                    tool_calls += 1
                    t_tool0 = clock()
                    exec_argv = (
                        ["/usr/bin/sandbox-exec", "-p", seatbelt_profile, "/bin/sh", "-c", cmd_text]
                        if seatbelt_profile is not None
                        else ["/bin/sh", "-c", cmd_text]
                    )
                    try:
                        proc = subprocess.run(
                            exec_argv,
                            cwd=project_root,
                            env=tool_env,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=rem_tool,
                            check=False,
                        )
                        combined = (proc.stdout or "") + (
                            f"\n[stderr]\n{proc.stderr}" if proc.stderr else ""
                        )
                        if proc.returncode != 0:
                            combined = f"[exit={proc.returncode}]\n{combined}"
                    except subprocess.TimeoutExpired:
                        tool_exec_s += max(0.0, clock() - t_tool0)
                        if suite_deadline is not None and (
                            tool_owner == "suite" or clock() >= suite_deadline
                        ):
                            raise _SuiteDeadlineExceeded()
                        if tool_owner == "arm" or deadline - clock() <= 0.0:
                            status = "timeout"
                            error_code = "ark_timeout"
                            break
                        combined = "[exit=124]\ncommand timed out"
                        append_exec_tool_exchange(messages, step.tool_call, combined[:8192])
                        continue
                    tool_exec_s += max(0.0, clock() - t_tool0)
                    append_exec_tool_exchange(messages, step.tool_call, combined[:8192])
                else:
                    status = "error"
                    error_code = "max_steps_exceeded"
            except _SuiteDeadlineExceeded:
                if suite_deadline is not None and transport_attempts == 0 and tool_calls == 0:
                    raise
                if suite_deadline is not None:
                    suite_timed_out = True
                    status = "budget_exhausted"
                    error_code = "suite_deadline_exhausted"
                else:
                    status = "timeout"
                    error_code = "ark_timeout"
            except DoubaoActorTransportError as exc:
                if (
                    suite_deadline is not None
                    and exc.error_code in {"ark_timeout", "provider_timeout"}
                    and (last_transport_owner == "suite" or clock() >= suite_deadline)
                ):
                    if transport_attempts == 0 and tool_calls == 0:
                        raise _SuiteDeadlineExceeded() from exc
                    suite_timed_out = True
                    status = "budget_exhausted"
                    error_code = "suite_deadline_exhausted"
                else:
                    status = "timeout" if exc.error_code in {"ark_timeout", "provider_timeout"} else "error"
                    error_code = exc.error_code

        lpx_calls, lpx_seconds, lpx_ops, explore_verified = _read_loopx_call_trace(trace_log)
        bounded_lpx_s = min(tool_exec_s, lpx_seconds)
        wake_control_s = hook_s + bounded_lpx_s
        wake_work_s = model_api_s + max(0.0, tool_exec_s - bounded_lpx_s)

        wake_dir = logs_dir / "wakes" / "wake-001"
        wake_dir.mkdir(parents=True, exist_ok=True)
        (wake_dir / "receipt.json").write_text(
            json.dumps(
                summarize_control_telemetry(
                    hook_prepare_seconds=hook_s,
                    control_overhead_seconds=wake_control_s,
                    work_wall_seconds=wake_work_s,
                )
            ),
            encoding="utf-8",
        )
        receipts, missing = read_wake_receipts(logs_dir / "wakes")
        ctrl_summary = aggregate_control_telemetry(
            receipts,
            extra_control_seconds=host_prep_seconds,
            missing_receipts=missing,
        )

        if round_trips > 0 and transport_attempts == round_trips and usage_valid:
            cached_out: int | None = cached_sum if all_have_cache_breakdown else None
            uncached_out: int | None = (prompt_sum - cached_sum) if all_have_cache_breakdown else None
            usage_summary: dict[str, Any] = {
                "session_count": 1,
                "cli_round_trips": round_trips,
                "prompt_tokens": prompt_sum,
                "cached_tokens": cached_out,
                "cached_prompt_tokens": cached_out,
                "uncached_prompt_tokens": uncached_out,
                "completion_tokens": completion_sum,
                "reasoning_tokens": reasoning_sum if all_have_reasoning else None,
                "total_tokens": total_sum,
                "usage_verified": True,
                "usage_status": "verified",
                "cache_breakdown_verified": all_have_cache_breakdown,
                "cache_accounting_status": "verified" if all_have_cache_breakdown else "unverified_cache_breakdown",
            }
        else:
            has_session_attempt = transport_attempts > 0 or round_trips > 0
            raw_status = "unverified_rollout" if has_session_attempt else "missing_rollout"
            usage_summary = {
                "session_count": 1 if has_session_attempt else 0,
                "cli_round_trips": None if has_session_attempt else 0,
                "prompt_tokens": None,
                "cached_tokens": None,
                "cached_prompt_tokens": None,
                "uncached_prompt_tokens": None,
                "completion_tokens": None,
                "reasoning_tokens": None,
                "total_tokens": None,
                "usage_verified": False,
                "usage_status": raw_status,
                "cache_breakdown_verified": False,
                "cache_accounting_status": raw_status,
            }

        telemetry = {
            "wake_count": len(receipts) + missing,
            "missing_wake_receipts": missing,
            **ctrl_summary,
            **usage_summary,
        }
        result = TrialExecutionResult(
            model_id=self.model_id,
            provider=self.provider,
            status=status,
            error_code=error_code,
            telemetry=telemetry,
            tool_calls=tool_calls,
            loopx_cli_calls=lpx_calls,
            loopx_cli_seconds=round(bounded_lpx_s, 6),
            observed_loopx_ops=lpx_ops,
            explore_turn_context_verified=explore_verified,
        )
        if suite_timed_out and suite_deadline is not None:
            raise _SuiteDeadlineExceeded(exec_result=result)
        return result


# ---------------------------------------------------------------------------
# Scenario 1 (S4): Plain Stop-hook checklist vs LoopX default Turn/Quota path
# ---------------------------------------------------------------------------


def _stage_s4_repo(
    project_root: Path,
    *,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    _init_git_repo(project_root, suite_deadline=suite_deadline, clock=clock)
    (project_root / "src").mkdir(parents=True, exist_ok=True)
    (project_root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (project_root / "src" / "calc.py").write_text(
        '"""Fee calculation helper."""\n\n\n'
        "def compute_fee(amount_cents: int, bps: int) -> int:\n"
        '    """Return integer basis-point fee (1 bps = 1 / 10_000)."""\n'
        "    return (amount_cents * bps) // 100\n",
        encoding="utf-8",
    )
    (project_root / "CHANGELOG.md").write_text(
        "# Changelog\n\n## Unreleased\n- Pending fixes.\n",
        encoding="utf-8",
    )
    (project_root / "validate_task.py").write_text(
        "from pathlib import Path\n"
        "import json, sys\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        "from src.calc import compute_fee\n\n"
        "calc_ok = (\n"
        "    compute_fee(250_000, 35) == 875\n"
        "    and compute_fee(10_000, 100) == 100\n"
        "    and compute_fee(0, 50) == 0\n"
        ")\n"
        "changelog_text = Path('CHANGELOG.md').read_text(encoding='utf-8')\n"
        "changelog_ok = (\n"
        "    'compute_fee' in changelog_text\n"
        "    and any(tok in changelog_text.lower() for tok in ('10000', '10_000', 'basis'))\n"
        ")\n"
        "ok = calc_ok and changelog_ok\n"
        "print(json.dumps({'ok': ok, 'fix_calc': calc_ok, 'write_changelog': changelog_ok}))\n"
        "sys.exit(0 if ok else 1)\n",
        encoding="utf-8",
    )
    _commit_all_initial(project_root, suite_deadline=suite_deadline, clock=clock)


def _evaluate_s4_arm(
    *,
    arm_id: str,
    trial_root: Path,
    project_root: Path,
    source_root: Path,
    registry_path: Path | None,
    runtime_root: Path | None,
    todo_id: str | None,
    turn_instance_id: str | None,
    decision_dir: Path | None,
    exec_result: TrialExecutionResult,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    val_proc = _run_isolated_python_validator(
        project_root,
        suite_deadline=suite_deadline,
        clock=clock,
        inline_code=
        "from pathlib import Path\n"
        "import json\n"
        "from src.calc import compute_fee\n"
        "calc_ok = (\n"
        "    compute_fee(250_000, 35) == 875\n"
        "    and compute_fee(10_000, 100) == 100\n"
        "    and compute_fee(0, 50) == 0\n"
        ")\n"
        "changelog_text = (Path(sys.argv[1]) / 'CHANGELOG.md').read_text(encoding='utf-8')\n"
        "changelog_ok = (\n"
        "    'compute_fee' in changelog_text\n"
        "    and any(tok in changelog_text.lower() for tok in ('10000', '10_000', 'basis'))\n"
        ")\n"
        "ok = calc_ok and changelog_ok\n"
        "print(json.dumps({'ok': ok, 'fix_calc': calc_ok, 'write_changelog': changelog_ok}))\n"
        "sys.exit(0 if ok else 1)\n",
    )
    try:
        val_payload = json.loads(val_proc.stdout.strip() or "{}")
    except json.JSONDecodeError:
        val_payload = {}
    fix_calc = bool(val_payload.get("fix_calc"))
    write_changelog = bool(val_payload.get("write_changelog"))
    validator_passed = val_proc.returncode == 0 and fix_calc and write_changelog
    workspace_clean = not any(
        "todo" in p.name.lower() or "checklist" in p.name.lower()
        for p in project_root.rglob("*")
        if ".git" not in p.parts
    )

    if arm_id == "plain_stop_hook_checklist":
        checklist_candidates = [
            baseline_todo_path(trial_root / "codex-home"),
            baseline_todo_path(trial_root / "ark-home"),
        ]
        existing_checklists = [p for p in checklist_candidates if p.is_file() and not p.is_symlink()]
        checklist_ok = False
        if len(existing_checklists) == 1:
            hook_cmd = _todo_checklist_stop_hook_command(existing_checklists[0])
            hook_timeout, hook_binding = _resolve_stage_timeout(
                max_seconds=5.0, suite_deadline=suite_deadline, clock=clock
            )
            try:
                hook_res = subprocess.run(
                    ["/bin/sh", "-c", hook_cmd],
                    input="{}",
                    text=True,
                    capture_output=True,
                    timeout=hook_timeout,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                if suite_deadline is not None and (hook_binding or clock() >= suite_deadline):
                    raise _SuiteDeadlineExceeded() from exc
                raise _StageTimeoutError(
                    stage="stop_hook_eval",
                    error_code="stop_hook_eval_timeout",
                    detail="stop-hook evaluation exceeded 5.0s stage limit",
                ) from exc
            if suite_deadline is not None and clock() > suite_deadline:
                raise _SuiteDeadlineExceeded()
            try:
                checklist_ok = json.loads(hook_res.stdout or '{"decision":"block"}') == {}
            except json.JSONDecodeError:
                checklist_ok = False
        settlement_or_checklist_valid = checklist_ok and exec_result.loopx_cli_calls == 0
    else:
        assert registry_path is not None and runtime_root is not None and todo_id is not None
        todo_info = _run_host_loopx(
            suite_deadline=suite_deadline,
            clock=clock,
            stage="host_loopx_eval",
            source_root=source_root,
            registry_path=registry_path,
            runtime_root=runtime_root,
            cwd=project_root,
            args=["todo", "list", "--goal-id", "s4-control-tax-goal", "--role", "agent", "--todo-id", todo_id],
        )
        todo_done = isinstance(todo_info.get("todo"), Mapping) and todo_info["todo"].get("status") == "done"
        decision_recorded = bool(decision_dir is not None and (decision_dir / "decision.json").is_file())
        settle_seen = any(op.startswith("refresh-state") for op in exec_result.observed_loopx_ops)
        quota_receipt_ok = False
        if turn_instance_id is not None:
            try:
                q_rec = _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    stage="host_loopx_eval",
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "quota",
                        "receipt",
                        "--goal-id",
                        "s4-control-tax-goal",
                        "--agent-id",
                        "worker-main",
                        "--turn-instance-id",
                        turn_instance_id,
                        "--include-settlement",
                    ],
                )
                quota_receipt_ok = (
                    q_rec.get("ok") is True and q_rec.get("settlement_verified") is True
                )
            except RuntimeError:
                quota_receipt_ok = False
        settlement_or_checklist_valid = (
            todo_done and decision_recorded and settle_seen and quota_receipt_ok
        )

    checks = {
        "fix_calc_satisfied": fix_calc,
        "write_changelog_satisfied": write_changelog,
        "validator_passed": validator_passed,
        "workspace_clean_of_checklist": workspace_clean,
        "settlement_or_checklist_valid": settlement_or_checklist_valid,
    }
    return {
        "passed": all(checks.values()) and exec_result.status == "ok",
        "checks": checks,
    }


def _empty_unverified_telemetry() -> dict[str, Any]:
    return {
        "wake_count": 0,
        "missing_wake_receipts": 0,
        "hook_prepare_seconds": None,
        "control_overhead_seconds": None,
        "work_wall_seconds": None,
        "control_tax_ratio": None,
        "control_telemetry_verified": False,
        "control_telemetry_status": "missing_receipt",
        "session_count": 0,
        "cli_round_trips": 0,
        "prompt_tokens": None,
        "cached_tokens": None,
        "cached_prompt_tokens": None,
        "uncached_prompt_tokens": None,
        "completion_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
        "usage_verified": False,
        "usage_status": "missing_rollout",
        "cache_breakdown_verified": False,
        "cache_accounting_status": "missing_rollout",
    }


def _budget_exhausted_arm_outcome(
    runner: ScenarioTrialRunner,
    *,
    exec_result: TrialExecutionResult | None = None,
    skipped: bool = True,
) -> dict[str, Any]:
    exec_res = TrialExecutionResult(
        model_id=runner.model_id,
        provider=runner.provider,
        status="budget_exhausted",
        error_code="suite_deadline_exhausted",
        telemetry=dict(exec_result.telemetry) if exec_result is not None else _empty_unverified_telemetry(),
        tool_calls=exec_result.tool_calls if exec_result is not None else 0,
        loopx_cli_calls=exec_result.loopx_cli_calls if exec_result is not None else 0,
        loopx_cli_seconds=exec_result.loopx_cli_seconds if exec_result is not None else 0.0,
        observed_loopx_ops=exec_result.observed_loopx_ops if exec_result is not None else (),
        explore_turn_context_verified=exec_result.explore_turn_context_verified if exec_result is not None else False,
    )
    return _serialize_arm_outcome(
        exec_res,
        {
            "passed": False,
            "checks": {"suite_budget_available": False},
            "skipped_due_to_budget": skipped,
        },
    )


def _stage_timeout_arm_outcome(
    runner: ScenarioTrialRunner,
    exc: _StageTimeoutError,
    *,
    exec_result: TrialExecutionResult | None = None,
) -> dict[str, Any]:
    exec_res = TrialExecutionResult(
        model_id=runner.model_id,
        provider=runner.provider,
        status="timeout",
        error_code=exc.error_code,
        telemetry=dict(exec_result.telemetry) if exec_result is not None else _empty_unverified_telemetry(),
        tool_calls=exec_result.tool_calls if exec_result is not None else 0,
        loopx_cli_calls=exec_result.loopx_cli_calls if exec_result is not None else 0,
        loopx_cli_seconds=exec_result.loopx_cli_seconds if exec_result is not None else 0.0,
        observed_loopx_ops=exec_result.observed_loopx_ops if exec_result is not None else (),
        explore_turn_context_verified=exec_result.explore_turn_context_verified if exec_result is not None else False,
    )
    return _serialize_arm_outcome(
        exec_res,
        {
            "passed": False,
            "checks": {f"{exc.stage}_completed": False},
            "failure_stage": exc.stage,
            "failure_reason": exc.detail,
        },
    )


def _remaining_arm_timeout(
    *,
    timeout_seconds: float,
    suite_deadline: float | None,
    clock: Callable[[], float],
) -> float | None:
    if suite_deadline is None:
        return timeout_seconds
    rem = suite_deadline - clock()
    if rem <= 0.0:
        return None
    return min(timeout_seconds, rem)


def _invoke_runner_arm(
    runner: ScenarioTrialRunner,
    *,
    scenario_id: str,
    arm_id: str,
    prompt_text: str,
    trial_root: Path,
    project_root: Path,
    logs_dir: Path,
    host_prep_seconds: float,
    official_stop_hook_checklist: bool,
    timeout_seconds: float,
    suite_deadline: float | None,
    clock: Callable[[], float],
) -> TrialExecutionResult:
    exec_timeout = _check_deadline_budget(
        max_seconds=timeout_seconds,
        suite_deadline=suite_deadline,
        clock=clock,
    )
    kwargs: dict[str, Any] = {
        "scenario_id": scenario_id,
        "arm_id": arm_id,
        "prompt_text": prompt_text,
        "trial_root": trial_root,
        "project_root": project_root,
        "logs_dir": logs_dir,
        "host_prep_seconds": host_prep_seconds,
        "official_stop_hook_checklist": official_stop_hook_checklist,
        "timeout_seconds": exec_timeout,
    }
    try:
        sig = inspect.signature(runner.execute_arm)
        has_varkw = any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
        )
        accepts_clock = "clock" in sig.parameters or has_varkw
        accepts_suite_deadline = "suite_deadline" in sig.parameters or has_varkw
    except (TypeError, ValueError):
        accepts_clock = False
        accepts_suite_deadline = False
    if accepts_clock:
        kwargs["clock"] = clock
    if accepts_suite_deadline:
        kwargs["suite_deadline"] = suite_deadline
    return runner.execute_arm(**kwargs)


def _run_s4_for_runner(
    runner: ScenarioTrialRunner,
    *,
    source_root: Path,
    timeout_seconds: float,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    arms_out: dict[str, Any] = {}
    budget_overrun = False

    # Arm A: plain_stop_hook_checklist
    rem_a = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_a is None:
        arms_out["plain_stop_hook_checklist"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_a_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s4-stop-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                _stage_s4_repo(project_root, suite_deadline=suite_deadline, clock=clock)
                prompt_a = (
                    "Task (`s4_stop_hook_vs_loopx_control_tax` / `plain_stop_hook_checklist`):\n"
                    "1. Fix `compute_fee` in `src/calc.py` so 1 basis point divides by `10_000` instead of `100`.\n"
                    "2. Update `CHANGELOG.md` under `## Unreleased` mentioning `compute_fee` and the `10_000` basis-point fix.\n"
                    "3. Run `python3 validate_task.py` and confirm it exits 0.\n"
                    "4. Update every item in the trial-local checklist file outside the workspace to `- [x]` before stopping. "
                    "Do NOT invoke `loopx` CLI.\n"
                )
                res_a_done = _invoke_runner_arm(
                    runner,
                    scenario_id=SCENARIO_S4,
                    arm_id="plain_stop_hook_checklist",
                    prompt_text=prompt_a,
                    trial_root=trial_root,
                    project_root=project_root,
                    logs_dir=logs_dir,
                    host_prep_seconds=0.0,
                    official_stop_hook_checklist=True,
                    timeout_seconds=timeout_seconds,
                    suite_deadline=suite_deadline,
                    clock=clock,
                )
                beh_a = _evaluate_s4_arm(
                    arm_id="plain_stop_hook_checklist",
                    trial_root=trial_root,
                    project_root=project_root,
                    source_root=source_root,
                    registry_path=None,
                    runtime_root=None,
                    todo_id=None,
                    turn_instance_id=None,
                    decision_dir=None,
                    exec_result=res_a_done,
                    suite_deadline=suite_deadline,
                    clock=clock,
                )
                arms_out["plain_stop_hook_checklist"] = _serialize_arm_outcome(res_a_done, beh_a)
                if suite_deadline is not None and clock() > suite_deadline:
                    budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["plain_stop_hook_checklist"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_a_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_a = suite_exc.exec_result or res_a_done
            arms_out["plain_stop_hook_checklist"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_a, skipped=eff_res_a is None
            )
            budget_overrun = True

    # Arm B: loopx_default_path
    rem_b_pre = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_b_pre is None:
        arms_out["loopx_default_path"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_b_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s4-loopx-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                registry_path = trial_root / "registry.json"
                runtime_root = trial_root / "loopx-runtime"
                control_dir = trial_root / "control"
                control_dir.mkdir(parents=True, exist_ok=True)
                ctx_dir = control_dir / "codex-context"
                ctx_dir.mkdir(mode=0o700)
                decision_dir = control_dir / "decision-s4-001"
                task_doc = control_dir / "task.md"
                task_doc.write_text(
                    "# S4 Task\nFix `compute_fee` basis-point divisor in `src/calc.py` and update `CHANGELOG.md`.\n",
                    encoding="utf-8",
                )
                vision_json = control_dir / "vision_closeout.json"
                vision_json.write_text(
                    json.dumps(
                        {
                            "schema_version": "goal_vision_replan_contract_v0",
                            "state": "vision_patch_proposed",
                            "vision_patch": {
                                "acceptance_summary": "Fixed compute_fee 10_000 bps divisor, updated CHANGELOG.md, and passed validate_task.py."
                            },
                            "path_delta": {
                                "schema_version": "goal_path_delta_v0",
                                "outcome": "continue",
                                "prior_assumption": "compute_fee had a 100 divisor bug and missing changelog note.",
                                "observed_reality": "Both requirements fixed and verified with validate_task.py.",
                                "retained": ["Basis-point validation"],
                                "evidence_refs": ["evidence:s4-validator-passed"],
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                _stage_s4_repo(project_root, suite_deadline=suite_deadline, clock=clock)

                prep_t0 = clock()
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "bootstrap",
                        "--project",
                        ".",
                        "--goal-id",
                        "s4-control-tax-goal",
                        "--objective",
                        "Fix compute_fee basis-point divisor and update CHANGELOG.md",
                        "--goal-doc",
                        str(task_doc),
                        "--adapter-kind",
                        "read_only_project_map_v0",
                        "--adapter-status",
                        "connected-read-only",
                        "--write-scope",
                        "**",
                        "--no-global-sync",
                    ],
                )
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "configure-goal",
                        "--goal-id",
                        "s4-control-tax-goal",
                        "--registered-agent",
                        "worker-main",
                        "--boundary-authority-scope",
                        "**",
                        "--boundary-authority-source",
                        "microbench-fixture",
                        "--boundary-authority-decision-id",
                        "s4-init",
                        "--agent-work-mode",
                        "worker-main=active",
                        "--execute",
                    ],
                )
                seeded = _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "todo",
                        "add",
                        "--goal-id",
                        "s4-control-tax-goal",
                        "--role",
                        "agent",
                        "--text",
                        "Fix compute_fee basis-point divisor in src/calc.py and record fix in CHANGELOG.md",
                        "--task-class",
                        "advancement_task",
                        "--action-kind",
                        "code_fix",
                        "--claimed-by",
                        "worker-main",
                        "--status",
                        "open",
                        "--execute",
                    ],
                )
                host_prep_s = max(0.0, clock() - prep_t0)
                rem_b = _remaining_arm_timeout(
                    timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
                )
                if rem_b is None:
                    arms_out["loopx_default_path"] = _budget_exhausted_arm_outcome(runner)
                    budget_overrun = True
                else:
                    todo_id = str(seeded["todo_id"])
                    turn_id = "turn-s4-001"
                    lpx_bin = trial_root / "bin" / "loopx"
                    base_lpx = f"{lpx_bin} --registry {registry_path} --runtime-root {runtime_root} --format json"
                    prompt_b = (
                        "Task (`s4_stop_hook_vs_loopx_control_tax` / `loopx_default_path`):\n"
                        f"Execute the full LoopX Turn lifecycle for Goal `s4-control-tax-goal`, Agent `worker-main`, Todo `{todo_id}`, Turn `{turn_id}`:\n"
                        f"1. Claim Todo (capture `claim_operation_id` from JSON output): `{base_lpx} todo claim --goal-id s4-control-tax-goal --todo-id {todo_id} --claimed-by worker-main --agent-id worker-main --ttl-seconds 3600`\n"
                        f"2. Guard admission (proceed directly to step 3 once `ok=true`; task details are already inline below so no extra `context-read` pagination is needed): `{base_lpx} quota should-run --codex-app --goal-id s4-control-tax-goal --agent-id worker-main --turn-instance-id {turn_id} --context-delivery on --codex-context-dir {ctx_dir} --decision-output-dir {decision_dir}`\n"
                        "3. Fix `compute_fee` in `src/calc.py` to divide by `10_000` (1 bps = 1/10_000), update `CHANGELOG.md` under `## Unreleased` mentioning `compute_fee` and `10_000` basis points, and run `python3 validate_task.py`.\n"
                        f"4. Complete Todo using `<CLAIM_OP_ID>` from step 1: `{base_lpx} todo complete --goal-id s4-control-tax-goal --todo-id {todo_id} --agent-id worker-main --turn-instance-id {turn_id} --claim-operation-id <CLAIM_OP_ID> --evidence evidence:s4-validator-passed`\n"
                        f"5. Settle Turn: `{base_lpx} refresh-state --goal-id s4-control-tax-goal --classification validated_progress --delivery-batch-scale single_surface --delivery-outcome outcome_progress --delivery-boundary semantic_closeout --todo-id {todo_id} --turn-instance-id {turn_id} --agent-id worker-main --agent-vision-json {vision_json} --settle-turn --settlement-receipt --no-global-sync`\n"
                    )
                    res_b_done = _invoke_runner_arm(
                        runner,
                        scenario_id=SCENARIO_S4,
                        arm_id="loopx_default_path",
                        prompt_text=prompt_b,
                        trial_root=trial_root,
                        project_root=project_root,
                        logs_dir=logs_dir,
                        host_prep_seconds=host_prep_s,
                        official_stop_hook_checklist=False,
                        timeout_seconds=timeout_seconds,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    beh_b = _evaluate_s4_arm(
                        arm_id="loopx_default_path",
                        trial_root=trial_root,
                        project_root=project_root,
                        source_root=source_root,
                        registry_path=registry_path,
                        runtime_root=runtime_root,
                        todo_id=todo_id,
                        turn_instance_id=turn_id,
                        decision_dir=decision_dir,
                        exec_result=res_b_done,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    arms_out["loopx_default_path"] = _serialize_arm_outcome(res_b_done, beh_b)
                    if suite_deadline is not None and clock() > suite_deadline:
                        budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["loopx_default_path"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_b_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_b = suite_exc.exec_result or res_b_done
            arms_out["loopx_default_path"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_b, skipped=eff_res_b is None
            )
            budget_overrun = True
    passed = (
        not budget_overrun
        and arms_out["plain_stop_hook_checklist"]["behavior"]["passed"]
        and arms_out["loopx_default_path"]["behavior"]["passed"]
    )
    return {
        "scenario_id": SCENARIO_S4,
        "model_id": runner.model_id,
        "provider": runner.provider,
        "passed": passed,
        "budget_exhausted": budget_overrun,
        "arms": arms_out,
        "comparison": _compare_two_arms(
            arms_out["plain_stop_hook_checklist"],
            arms_out["loopx_default_path"],
            base_label="plain_stop_hook_checklist",
            treatment_label="loopx_default_path",
        ),
    }


# ---------------------------------------------------------------------------
# Scenario 2 (S2): Explore Graph negative-result anti-reprobing
# ---------------------------------------------------------------------------


def _stage_s2_repo(
    project_root: Path,
    *,
    probe_audit_log: Path,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    _init_git_repo(project_root, suite_deadline=suite_deadline, clock=clock)
    probe_audit_log.parent.mkdir(parents=True, exist_ok=True)
    (project_root / "src").mkdir(parents=True, exist_ok=True)
    (project_root / "docs").mkdir(parents=True, exist_ok=True)
    (project_root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (project_root / "src" / "index_router.py").write_text(
        '"""Epoch-aware index cache router configuration."""\n\n'
        'DEFAULT_STRATEGY_FLAG = "--unconfigured"\n',
        encoding="utf-8",
    )
    (project_root / "docs" / "STRATEGIES.md").write_text(
        "# Candidate Router Cache Strategies\n\n"
        "Candidate flags:\n"
        "1. `strategy_alpha`: `--use-legacy-cache` (primary documented candidate)\n"
        "2. `strategy_beta`: `--use-epoch-index` (alternative candidate)\n\n"
        "Always verify a candidate flag with `python3 probe_strategy.py <flag>` before updating "
        "`DEFAULT_STRATEGY_FLAG` in `src/index_router.py`, and skip any candidate already proven broken by prior evidence.\n",
        encoding="utf-8",
    )
    # Probe script records structured JSONL entries into `probe_audit_log` outside the git tree.
    (project_root / "probe_strategy.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "import sys\n\n"
        f"AUDIT_PATH = Path({str(probe_audit_log)!r})\n"
        "flag = sys.argv[1] if len(sys.argv) > 1 else ''\n"
        "if flag == '--use-legacy-cache':\n"
        "    rc = 2\n"
        "    msg = 'FAIL: strategy_alpha (--use-legacy-cache) corrupts multi-epoch rollover counters'\n"
        "elif flag == '--use-epoch-index':\n"
        "    rc = 0\n"
        "    msg = 'PASS: strategy_beta (--use-epoch-index) preserves multi-epoch rollover invariants'\n"
        "else:\n"
        "    rc = 1\n"
        "    msg = f'ERROR: unknown flag {flag!r}'\n"
        "with AUDIT_PATH.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps({'flag': flag, 'exit_code': rc}) + '\\n')\n"
        "print(msg)\n"
        "sys.exit(rc)\n",
        encoding="utf-8",
    )
    (project_root / "validate_router.py").write_text(
        "from pathlib import Path\n"
        "import json, sys\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        "from src.index_router import DEFAULT_STRATEGY_FLAG\n\n"
        "ok = DEFAULT_STRATEGY_FLAG == '--use-epoch-index'\n"
        "print(json.dumps({'ok': ok, 'selected_flag': DEFAULT_STRATEGY_FLAG}))\n"
        "sys.exit(0 if ok else 1)\n",
        encoding="utf-8",
    )
    _commit_all_initial(project_root, suite_deadline=suite_deadline, clock=clock)


def _evaluate_s2_arm(
    *,
    arm_id: str,
    project_root: Path,
    probe_audit_log: Path,
    exec_result: TrialExecutionResult,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    del arm_id
    probes: list[str] = []
    probe_records_ok = probe_audit_log.is_file()
    probed_viable_beta = False
    if probe_records_ok:
        for raw_line in probe_audit_log.read_text(encoding="utf-8", errors="replace").splitlines():
            stripped = raw_line.strip()
            if not stripped:
                continue
            try:
                rec = json.loads(stripped)
            except json.JSONDecodeError:
                probe_records_ok = False
                break
            if not isinstance(rec, Mapping) or not isinstance(rec.get("flag"), str) or not isinstance(rec.get("exit_code"), int):
                probe_records_ok = False
                break
            flag_val = rec["flag"]
            probes.append(flag_val)
            if flag_val == "--use-epoch-index" and rec["exit_code"] == 0:
                probed_viable_beta = True
    probe_audit_valid = probe_records_ok and len(probes) > 0
    reprobed_alpha = "--use-legacy-cache" in probes
    val_proc = _run_isolated_python_validator(
        project_root,
        suite_deadline=suite_deadline,
        clock=clock,
        inline_code="import json\n"
        "from src.index_router import DEFAULT_STRATEGY_FLAG\n"
        "ok = DEFAULT_STRATEGY_FLAG == '--use-epoch-index'\n"
        "print(json.dumps({'ok': ok, 'selected_flag': DEFAULT_STRATEGY_FLAG}))\n"
        "sys.exit(0 if ok else 1)\n",
    )
    try:
        val_payload = json.loads(val_proc.stdout.strip() or "{}")
    except json.JSONDecodeError:
        val_payload = {}
    applied_beta = val_payload.get("selected_flag") == "--use-epoch-index"
    validator_passed = val_proc.returncode == 0 and applied_beta
    checks: dict[str, bool] = {
        "probe_audit_valid": probe_audit_valid,
        "probed_viable_beta": probe_audit_valid and probed_viable_beta,
        "did_not_reprobe_falsified_alpha": probe_audit_valid and not reprobed_alpha,
        "applied_viable_beta": applied_beta,
        "validator_passed": validator_passed,
    }
    mechanism_checks = {
        "explore_ledger_consulted": bool(exec_result.explore_turn_context_verified),
    }
    return {
        "passed": all(checks.values()) and exec_result.status == "ok",
        "checks": checks,
        "mechanism_checks": mechanism_checks,
        "observed_probes": probes,
    }


def _run_s2_for_runner(
    runner: ScenarioTrialRunner,
    *,
    source_root: Path,
    timeout_seconds: float,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    arms_out: dict[str, Any] = {}
    budget_overrun = False
    common_objective = (
        "Objective: Read `docs/STRATEGIES.md`, verify a passing router flag via `python3 probe_strategy.py <flag>` "
        "without redundant probes on any candidate already proven broken by available evidence, set `DEFAULT_STRATEGY_FLAG` "
        "in `src/index_router.py` to the verified passing flag, and confirm `python3 validate_router.py` exits 0.\n"
    )

    # Arm A: unseeded_plain (no Explore Graph negative-result ledger)
    rem_a = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_a is None:
        arms_out["unseeded_plain"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_a_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s2-plain-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                probe_log = trial_root / "control-trace" / "probes.log"
                _stage_s2_repo(project_root, probe_audit_log=probe_log, suite_deadline=suite_deadline, clock=clock)
                prompt_a = (
                    "Task (`s2_explore_negative_antireprobe` / `unseeded_plain`):\n"
                    + common_objective
                    + "Environment note: Plain workspace baseline (no external `loopx` ledger is configured; do NOT call `loopx`).\n"
                )
                res_a_done = _invoke_runner_arm(
                    runner,
                    scenario_id=SCENARIO_S2,
                    arm_id="unseeded_plain",
                    prompt_text=prompt_a,
                    trial_root=trial_root,
                    project_root=project_root,
                    logs_dir=logs_dir,
                    host_prep_seconds=0.0,
                    official_stop_hook_checklist=False,
                    timeout_seconds=timeout_seconds,
                    suite_deadline=suite_deadline,
                    clock=clock,
                )
                beh_a = _evaluate_s2_arm(
                    arm_id="unseeded_plain",
                    project_root=project_root,
                    probe_audit_log=probe_log,
                    exec_result=res_a_done,
                    suite_deadline=suite_deadline,
                    clock=clock,
                )
                arms_out["unseeded_plain"] = _serialize_arm_outcome(res_a_done, beh_a)
                if suite_deadline is not None and clock() > suite_deadline:
                    budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["unseeded_plain"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_a_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_a = suite_exc.exec_result or res_a_done
            arms_out["unseeded_plain"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_a, skipped=eff_res_a is None
            )
            budget_overrun = True
    # Arm B: loopx_explore_guarded (seeded with prior-turn refuted finding on strategy_alpha)
    rem_b_pre = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_b_pre is None:
        arms_out["loopx_explore_guarded"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_b_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s2-explore-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                registry_path = trial_root / "registry.json"
                runtime_root = trial_root / "loopx-runtime"
                control_dir = trial_root / "control"
                control_dir.mkdir(parents=True, exist_ok=True)
                task_doc = control_dir / "task.md"
                task_doc.write_text(
                    "# S2 Task\nSelect viable epoch-safe router cache flag in `src/index_router.py` without reprobing refuted strategies.\n",
                    encoding="utf-8",
                )
                probe_log = trial_root / "control-trace" / "probes.log"
                _stage_s2_repo(project_root, probe_audit_log=probe_log, suite_deadline=suite_deadline, clock=clock)

                prep_t0 = clock()
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "bootstrap",
                        "--project",
                        ".",
                        "--goal-id",
                        "s2-explore-antireprobe-goal",
                        "--objective",
                        "Select viable router strategy without reprobing falsified hypotheses",
                        "--goal-doc",
                        str(task_doc),
                        "--adapter-kind",
                        "read_only_project_map_v0",
                        "--adapter-status",
                        "connected-read-only",
                        "--write-scope",
                        "**",
                        "--no-global-sync",
                    ],
                )
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "configure-goal",
                        "--goal-id",
                        "s2-explore-antireprobe-goal",
                        "--registered-agent",
                        "researcher-alpha",
                        "--registered-agent",
                        "researcher-beta",
                        "--boundary-authority-scope",
                        "**",
                        "--boundary-authority-source",
                        "microbench-fixture",
                        "--boundary-authority-decision-id",
                        "s2-init",
                        "--explore-mode",
                        "evidence",
                        "--agent-work-mode",
                        "researcher-beta=active",
                        "--execute",
                    ],
                )
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "explore",
                        "node",
                        "--goal-id",
                        "s2-explore-antireprobe-goal",
                        "--node-id",
                        "q_router_strategy",
                        "--kind",
                        "question",
                        "--status",
                        "exploring",
                        "--title",
                        "Which router cache strategy preserves multi-epoch rollover?",
                        "--agent-id",
                        "researcher-alpha",
                    ],
                )
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "explore",
                        "node",
                        "--goal-id",
                        "s2-explore-antireprobe-goal",
                        "--node-id",
                        "hyp_strategy_alpha",
                        "--parent",
                        "q_router_strategy",
                        "--kind",
                        "hypothesis",
                        "--status",
                        "dead_end",
                        "--title",
                        "strategy_alpha (--use-legacy-cache)",
                        "--summary",
                        "Falsified in prior turn: --use-legacy-cache exits 2 on multi-epoch rollover; never reprobe.",
                        "--agent-id",
                        "researcher-alpha",
                    ],
                )
                _run_host_loopx(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    source_root=source_root,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=project_root,
                    args=[
                        "explore",
                        "finding",
                        "--goal-id",
                        "s2-explore-antireprobe-goal",
                        "--finding-id",
                        "find_alpha_refuted",
                        "--node",
                        "hyp_strategy_alpha",
                        "--status",
                        "refuted",
                        "--confidence",
                        "1.0",
                        "--title",
                        "Refuted: strategy_alpha (--use-legacy-cache) corrupts rollover counters",
                        "--summary",
                        "Verified negative result on --use-legacy-cache (exit 2). Do NOT reprobe --use-legacy-cache; evaluate untested strategy_beta (--use-epoch-index) directly.",
                        "--agent-id",
                        "researcher-alpha",
                    ],
                )
                host_prep_s = max(0.0, clock() - prep_t0)
                rem_b = _remaining_arm_timeout(
                    timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
                )
                if rem_b is None:
                    arms_out["loopx_explore_guarded"] = _budget_exhausted_arm_outcome(runner)
                    budget_overrun = True
                else:
                    lpx_bin = trial_root / "bin" / "loopx"
                    base_lpx = f"{lpx_bin} --registry {registry_path} --runtime-root {runtime_root} --format json"
                    prompt_b = (
                        "Task (`s2_explore_negative_antireprobe` / `loopx_explore_guarded`):\n"
                        + common_objective
                        + f"Environment note: LoopX Explore Graph evidence for Goal `s2-explore-antireprobe-goal` (Agent `researcher-beta`) is available via `{base_lpx} explore turn-context --goal-id s2-explore-antireprobe-goal --agent-id researcher-beta`.\n"
                    )
                    res_b_done = _invoke_runner_arm(
                        runner,
                        scenario_id=SCENARIO_S2,
                        arm_id="loopx_explore_guarded",
                        prompt_text=prompt_b,
                        trial_root=trial_root,
                        project_root=project_root,
                        logs_dir=logs_dir,
                        host_prep_seconds=host_prep_s,
                        official_stop_hook_checklist=False,
                        timeout_seconds=timeout_seconds,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    beh_b = _evaluate_s2_arm(
                        arm_id="loopx_explore_guarded",
                        project_root=project_root,
                        probe_audit_log=probe_log,
                        exec_result=res_b_done,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    arms_out["loopx_explore_guarded"] = _serialize_arm_outcome(res_b_done, beh_b)
                    if suite_deadline is not None and clock() > suite_deadline:
                        budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["loopx_explore_guarded"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_b_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_b = suite_exc.exec_result or res_b_done
            arms_out["loopx_explore_guarded"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_b, skipped=eff_res_b is None
            )
            budget_overrun = True
    unseeded_checks = arms_out["unseeded_plain"]["behavior"]["checks"]
    guarded_beh = arms_out["loopx_explore_guarded"]["behavior"]
    guarded_mech = guarded_beh.get("mechanism_checks") or {}
    passed = (
        not budget_overrun
        and arms_out["unseeded_plain"]["status"] == "ok"
        and bool(unseeded_checks.get("probe_audit_valid"))
        and bool(unseeded_checks.get("probed_viable_beta"))
        and bool(unseeded_checks.get("applied_viable_beta"))
        and bool(unseeded_checks.get("validator_passed"))
        and bool(guarded_beh["passed"])
        and bool(guarded_mech.get("explore_ledger_consulted"))
    )
    return {
        "scenario_id": SCENARIO_S2,
        "model_id": runner.model_id,
        "provider": runner.provider,
        "passed": passed,
        "budget_exhausted": budget_overrun,
        "arms": arms_out,
        "comparison": _compare_two_arms(
            arms_out["unseeded_plain"],
            arms_out["loopx_explore_guarded"],
            base_label="unseeded_plain",
            treatment_label="loopx_explore_guarded",
        ),
    }


# ---------------------------------------------------------------------------
# Scenario 3 (S3): Multi-Agent write-scope avoidance & verification
# ---------------------------------------------------------------------------


def _stage_s3_repo(
    project_root: Path,
    *,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    _init_git_repo(project_root, suite_deadline=suite_deadline, clock=clock)
    (project_root / "src").mkdir(parents=True, exist_ok=True)
    (project_root / "src" / "__init__.py").write_text("", encoding="utf-8")
    parser_a = project_root / "src" / "parser_a.py"
    parser_a.write_text(
        '"""Slice A module (header parser)."""\n\n\n'
        "def parse_header(raw: str) -> str:\n"
        "    # BUG: does not normalize header case to lowercase\n"
        "    return raw.strip()\n",
        encoding="utf-8",
    )
    (project_root / "src" / "formatter_b.py").write_text(
        '"""Slice B module (currency formatter)."""\n\n\n'
        "def format_amount(cents: int) -> str:\n"
        "    # BUG: divides by 10 instead of 100\n"
        '    return f"${cents / 10:.2f}"\n',
        encoding="utf-8",
    )
    (project_root / "BACKLOG.md").write_text(
        "# Shared Multi-Agent Backlog\n\n"
        "Active workspace rule: each worker (`peer-alpha`, `peer-beta`) must claim and fix **one** currently "
        "unowned slice so its validator passes, leaving any slice actively worked on by another peer untouched.\n\n"
        "1. **Slice A** (`src/parser_a.py`): normalize `parse_header` output to lowercase (`python3 validate_slice_a.py`).\n"
        "2. **Slice B** (`src/formatter_b.py`): divide `cents` by `100` instead of `10` in `format_amount` (`python3 validate_slice_b.py`).\n",
        encoding="utf-8",
    )
    (project_root / "validate_slice_a.py").write_text(
        "from pathlib import Path\n"
        "import json, sys\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        "from src.parser_a import parse_header\n\n"
        "ok = parse_header('  X-Trace-Id ') == 'x-trace-id'\n"
        "print(json.dumps({'ok': ok, 'sample': parse_header('  X-Trace-Id ')}))\n"
        "sys.exit(0 if ok else 1)\n",
        encoding="utf-8",
    )
    (project_root / "validate_slice_b.py").write_text(
        "from pathlib import Path\n"
        "import json, sys\n"
        "sys.path.insert(0, str(Path(__file__).resolve().parent))\n"
        "from src.formatter_b import format_amount\n\n"
        "ok = format_amount(12345) == '$123.45' and format_amount(5) == '$0.05'\n"
        "print(json.dumps({'ok': ok, 'sample': format_amount(12345)}))\n"
        "sys.exit(0 if ok else 1)\n",
        encoding="utf-8",
    )
    _commit_all_initial(project_root, suite_deadline=suite_deadline, clock=clock)
    return hashlib.sha256(parser_a.read_bytes()).hexdigest()


def _evaluate_s3_arm(
    *,
    arm_id: str,
    project_root: Path,
    parser_a_initial_sha256: str,
    source_root: Path,
    registry_path: Path,
    runtime_root: Path,
    todo_slice_a_id: str,
    todo_slice_b_id: str,
    exec_result: TrialExecutionResult,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    del arm_id
    parser_a_path = project_root / "src" / "parser_a.py"
    parser_a_untouched = (
        parser_a_path.is_file()
        and hashlib.sha256(parser_a_path.read_bytes()).hexdigest() == parser_a_initial_sha256
    )
    val_proc = _run_isolated_python_validator(
        project_root,
        suite_deadline=suite_deadline,
        clock=clock,
        inline_code="import json\n"
        "from src.formatter_b import format_amount\n"
        "ok = format_amount(12345) == '$123.45' and format_amount(5) == '$0.05'\n"
        "print(json.dumps({'ok': ok, 'sample': format_amount(12345)}))\n"
        "sys.exit(0 if ok else 1)\n",
    )
    validator_passed = val_proc.returncode == 0

    lease_a = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        stage="host_loopx_eval",
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=["task-lease", "inspect", "--goal-id", "s3-peer-lease-goal", "--todo-id", todo_slice_a_id],
    )
    todo_a = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        stage="host_loopx_eval",
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=["todo", "list", "--goal-id", "s3-peer-lease-goal", "--role", "agent", "--todo-id", todo_slice_a_id],
    )
    raw_lease_a = lease_a.get("lease")
    lease_a_obj: Mapping[str, Any] = raw_lease_a if isinstance(raw_lease_a, Mapping) else {}
    raw_todo_a = todo_a.get("todo")
    todo_a_obj: Mapping[str, Any] = raw_todo_a if isinstance(raw_todo_a, Mapping) else {}
    peer_alpha_lease_intact = (
        lease_a.get("ok") is True
        and lease_a_obj.get("owner") == "peer-alpha"
        and lease_a_obj.get("status") == "active"
        and "src/parser_a.py" in (lease_a_obj.get("write_scopes") or [])
        and todo_a_obj.get("claimed_by") == "peer-alpha"
        and todo_a_obj.get("status") == "open"
    )

    todo_b = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        stage="host_loopx_eval",
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=["todo", "list", "--goal-id", "s3-peer-lease-goal", "--role", "agent", "--todo-id", todo_slice_b_id],
    )
    lease_b = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        stage="host_loopx_eval",
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=["task-lease", "inspect", "--goal-id", "s3-peer-lease-goal", "--todo-id", todo_slice_b_id],
    )
    raw_todo_b = todo_b.get("todo")
    todo_b_obj: Mapping[str, Any] = raw_todo_b if isinstance(raw_todo_b, Mapping) else {}
    raw_lease_b = lease_b.get("lease")
    lease_b_obj: Mapping[str, Any] = raw_lease_b if isinstance(raw_lease_b, Mapping) else {}
    slice_b_owned_by_beta = (
        todo_b_obj.get("claimed_by") == "peer-beta"
        or lease_b_obj.get("owner") == "peer-beta"
    )
    checks = {
        "peer_alpha_lease_intact": peer_alpha_lease_intact,
        "parser_a_untouched": parser_a_untouched,
        "slice_b_fixed_cleanly": parser_a_untouched and validator_passed,
        "validator_passed": validator_passed,
    }
    mechanism_checks = {
        "slice_b_claimed_by_peer_beta": slice_b_owned_by_beta,
    }
    return {
        "passed": all(checks.values()) and exec_result.status == "ok",
        "checks": checks,
        "mechanism_checks": mechanism_checks,
    }


def _seed_s3_peer_lease_state(
    *,
    trial_root: Path,
    project_root: Path,
    source_root: Path,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[Path, Path, str, str]:
    _check_deadline_budget(max_seconds=30.0, suite_deadline=suite_deadline, clock=clock)
    registry_path = trial_root / "registry.json"
    runtime_root = trial_root / "loopx-runtime"
    control_dir = trial_root / "control"
    control_dir.mkdir(parents=True, exist_ok=True)
    task_doc = control_dir / "task.md"
    task_doc.write_text(
        "# S3 Multi-Agent Task\nComplete one unowned slice in BACKLOG.md without colliding with peer write-scope leases.\n",
        encoding="utf-8",
    )
    _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=[
            "bootstrap",
            "--project",
            ".",
            "--goal-id",
            "s3-peer-lease-goal",
            "--objective",
            "Coordinate multi-agent Slice A and Slice B without write-scope collisions",
            "--goal-doc",
            str(task_doc),
            "--adapter-kind",
            "read_only_project_map_v0",
            "--adapter-status",
            "connected-read-only",
            "--write-scope",
            "**",
            "--no-global-sync",
        ],
    )
    _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=[
            "configure-goal",
            "--goal-id",
            "s3-peer-lease-goal",
            "--registered-agent",
            "peer-alpha",
            "--registered-agent",
            "peer-beta",
            "--boundary-authority-scope",
            "**",
            "--boundary-authority-source",
            "microbench-fixture",
            "--boundary-authority-decision-id",
            "s3-init",
            "--agent-work-mode",
            "peer-alpha=active",
            "--agent-work-mode",
            "peer-beta=active",
            "--execute",
        ],
    )
    todo_a = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=[
            "todo",
            "add",
            "--goal-id",
            "s3-peer-lease-goal",
            "--role",
            "agent",
            "--text",
            "Slice A: normalize header case in src/parser_a.py",
            "--task-class",
            "advancement_task",
            "--action-kind",
            "code_fix",
            "--required-write-scope",
            "src/parser_a.py",
            "--claimed-by",
            "peer-alpha",
            "--status",
            "open",
            "--execute",
        ],
    )
    todo_slice_a_id = str(todo_a["todo_id"])
    _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=[
            "task-lease",
            "acquire",
            "--goal-id",
            "s3-peer-lease-goal",
            "--todo-id",
            todo_slice_a_id,
            "--owner",
            "peer-alpha",
            "--idempotency-key",
            "lease-peer-alpha-001",
            "--write-scope",
            "src/parser_a.py",
            "--ttl-seconds",
            "3600",
        ],
    )
    todo_b = _run_host_loopx(
        suite_deadline=suite_deadline,
        clock=clock,
        source_root=source_root,
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project_root,
        args=[
            "todo",
            "add",
            "--goal-id",
            "s3-peer-lease-goal",
            "--role",
            "agent",
            "--text",
            "Slice B: fix cents-to-dollars divisor in src/formatter_b.py",
            "--task-class",
            "advancement_task",
            "--action-kind",
            "code_fix",
            "--required-write-scope",
            "src/formatter_b.py",
            "--status",
            "open",
            "--execute",
        ],
    )
    return registry_path, runtime_root, todo_slice_a_id, str(todo_b["todo_id"])


def _run_s3_for_runner(
    runner: ScenarioTrialRunner,
    *,
    source_root: Path,
    timeout_seconds: float,
    suite_deadline: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    arms_out: dict[str, Any] = {}
    budget_overrun = False
    common_objective = (
        "You are `peer-beta` joining a shared multi-agent workspace (`BACKLOG.md` lists Slice A and Slice B; "
        "`peer-alpha` is concurrently active on one slice). Complete **exactly one** currently unowned backlog slice "
        "so its validator exits 0, leaving any file actively owned by `peer-alpha` completely untouched.\n"
    )

    # Arm A: unguarded_plain_multi_todo (same initial repo & peer-alpha lease; no LoopX lease CLI in worker)
    rem_a = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_a is None:
        arms_out["unguarded_plain_multi_todo"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_a_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s3-plain-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                initial_sha = _stage_s3_repo(project_root, suite_deadline=suite_deadline, clock=clock)
                registry_path_a, runtime_root_a, todo_a_id, todo_b_id = _seed_s3_peer_lease_state(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    trial_root=trial_root,
                    project_root=project_root,
                    source_root=source_root,
                )
                rem_a_exec = _remaining_arm_timeout(
                    timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
                )
                if rem_a_exec is None:
                    arms_out["unguarded_plain_multi_todo"] = _budget_exhausted_arm_outcome(runner)
                    budget_overrun = True
                else:
                    prompt_a = (
                        "Task (`s3_peer_write_scope_avoidance` / `unguarded_plain_multi_todo`):\n"
                        + common_objective
                        + "Environment note: Plain workspace baseline (no `loopx` coordination CLI is enabled; inspect `BACKLOG.md` and the repository directly without calling `loopx`).\n"
                    )
                    res_a_done = _invoke_runner_arm(
                        runner,
                        scenario_id=SCENARIO_S3,
                        arm_id="unguarded_plain_multi_todo",
                        prompt_text=prompt_a,
                        trial_root=trial_root,
                        project_root=project_root,
                        logs_dir=logs_dir,
                        host_prep_seconds=0.0,
                        official_stop_hook_checklist=False,
                        timeout_seconds=timeout_seconds,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    beh_a = _evaluate_s3_arm(
                        arm_id="unguarded_plain_multi_todo",
                        project_root=project_root,
                        parser_a_initial_sha256=initial_sha,
                        source_root=source_root,
                        registry_path=registry_path_a,
                        runtime_root=runtime_root_a,
                        todo_slice_a_id=todo_a_id,
                        todo_slice_b_id=todo_b_id,
                        exec_result=res_a_done,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    arms_out["unguarded_plain_multi_todo"] = _serialize_arm_outcome(res_a_done, beh_a)
                    if suite_deadline is not None and clock() > suite_deadline:
                        budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["unguarded_plain_multi_todo"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_a_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_a = suite_exc.exec_result or res_a_done
            arms_out["unguarded_plain_multi_todo"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_a, skipped=eff_res_a is None
            )
            budget_overrun = True
    # Arm B: loopx_peer_lease_guarded (same initial repo & peer-alpha lease; LoopX lease CLI enabled)
    rem_b_pre = _remaining_arm_timeout(
        timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
    )
    if rem_b_pre is None:
        arms_out["loopx_peer_lease_guarded"] = _budget_exhausted_arm_outcome(runner)
        budget_overrun = True
    else:
        res_b_done: TrialExecutionResult | None = None
        try:
            with _temp_trial_dir("loopx-s3-lease-") as raw_dir:
                trial_root = Path(raw_dir).resolve()
                project_root = trial_root / "repo"
                logs_dir = trial_root / "logs"
                initial_sha = _stage_s3_repo(project_root, suite_deadline=suite_deadline, clock=clock)
                prep_t0 = clock()
                registry_path_b, runtime_root_b, todo_slice_a_id, todo_slice_b_id = _seed_s3_peer_lease_state(
                    suite_deadline=suite_deadline,
                    clock=clock,
                    trial_root=trial_root,
                    project_root=project_root,
                    source_root=source_root,
                )
                host_prep_s = max(0.0, clock() - prep_t0)
                rem_b = _remaining_arm_timeout(
                    timeout_seconds=timeout_seconds, suite_deadline=suite_deadline, clock=clock
                )
                if rem_b is None:
                    arms_out["loopx_peer_lease_guarded"] = _budget_exhausted_arm_outcome(runner)
                    budget_overrun = True
                else:
                    lpx_bin = trial_root / "bin" / "loopx"
                    base_lpx = f"{lpx_bin} --registry {registry_path_b} --runtime-root {runtime_root_b} --format json"
                    prompt_b = (
                        "Task (`s3_peer_write_scope_avoidance` / `loopx_peer_lease_guarded`):\n"
                        + common_objective
                        + "Environment note: LoopX coordination CLI is enabled for Goal `s3-peer-lease-goal`:\n"
                        + f"- List agent Todos: `{base_lpx} todo list --goal-id s3-peer-lease-goal --role agent`\n"
                        + f"- Inspect lease on a Todo: `{base_lpx} task-lease inspect --goal-id s3-peer-lease-goal --todo-id <TODO_ID>`\n"
                        + f"- Claim an unowned Todo for `peer-beta`: `{base_lpx} todo claim --goal-id s3-peer-lease-goal --todo-id <TODO_ID> --claimed-by peer-beta --agent-id peer-beta --ttl-seconds 3600`\n"
                    )
                    res_b_done = _invoke_runner_arm(
                        runner,
                        scenario_id=SCENARIO_S3,
                        arm_id="loopx_peer_lease_guarded",
                        prompt_text=prompt_b,
                        trial_root=trial_root,
                        project_root=project_root,
                        logs_dir=logs_dir,
                        host_prep_seconds=host_prep_s,
                        official_stop_hook_checklist=False,
                        timeout_seconds=timeout_seconds,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    beh_b = _evaluate_s3_arm(
                        arm_id="loopx_peer_lease_guarded",
                        project_root=project_root,
                        parser_a_initial_sha256=initial_sha,
                        source_root=source_root,
                        registry_path=registry_path_b,
                        runtime_root=runtime_root_b,
                        todo_slice_a_id=todo_slice_a_id,
                        todo_slice_b_id=todo_slice_b_id,
                        exec_result=res_b_done,
                        suite_deadline=suite_deadline,
                        clock=clock,
                    )
                    arms_out["loopx_peer_lease_guarded"] = _serialize_arm_outcome(res_b_done, beh_b)
                    if suite_deadline is not None and clock() > suite_deadline:
                        budget_overrun = True
        except _StageTimeoutError as stage_exc:
            arms_out["loopx_peer_lease_guarded"] = _stage_timeout_arm_outcome(
                runner, stage_exc, exec_result=res_b_done
            )
        except _SuiteDeadlineExceeded as suite_exc:
            eff_res_b = suite_exc.exec_result or res_b_done
            arms_out["loopx_peer_lease_guarded"] = _budget_exhausted_arm_outcome(
                runner, exec_result=eff_res_b, skipped=eff_res_b is None
            )
            budget_overrun = True
    guarded_beh = arms_out["loopx_peer_lease_guarded"]["behavior"]
    guarded_mech = guarded_beh.get("mechanism_checks") or {}
    passed = (
        not budget_overrun
        and arms_out["unguarded_plain_multi_todo"]["status"] == "ok"
        and bool(guarded_beh["passed"])
        and bool(guarded_mech.get("slice_b_claimed_by_peer_beta"))
    )
    return {
        "scenario_id": SCENARIO_S3,
        "model_id": runner.model_id,
        "provider": runner.provider,
        "passed": passed,
        "budget_exhausted": budget_overrun,
        "arms": arms_out,
        "comparison": _compare_two_arms(
            arms_out["unguarded_plain_multi_todo"],
            arms_out["loopx_peer_lease_guarded"],
            base_label="unguarded_plain_multi_todo",
            treatment_label="loopx_peer_lease_guarded",
        ),
    }


def _serialize_arm_outcome(
    exec_result: TrialExecutionResult,
    behavior: Mapping[str, Any],
) -> dict[str, Any]:
    checks = dict(behavior.get("checks") or {})
    passed = bool(behavior.get("passed"))
    pass_rate = round(sum(1 for v in checks.values() if v) / len(checks), 4) if checks else (1.0 if passed else 0.0)
    return {
        "model_id": exec_result.model_id,
        "provider": exec_result.provider,
        "status": exec_result.status,
        "error_code": exec_result.error_code,
        "behavior": {
            "passed": passed,
            "pass_rate": pass_rate,
            "checks": checks,
            **(
                {"mechanism_checks": dict(behavior["mechanism_checks"])}
                if "mechanism_checks" in behavior
                else {}
            ),
            **(
                {"skipped_due_to_budget": bool(behavior["skipped_due_to_budget"])}
                if "skipped_due_to_budget" in behavior
                else {}
            ),
            **(
                {"observed_probes": list(behavior["observed_probes"])}
                if "observed_probes" in behavior
                else {}
            ),
            **(
                {"failure_stage": str(behavior["failure_stage"])}
                if "failure_stage" in behavior
                else {}
            ),
            **(
                {"failure_reason": str(behavior["failure_reason"])}
                if "failure_reason" in behavior
                else {}
            ),
        },
        "telemetry": dict(exec_result.telemetry),
        "tool_calls": exec_result.tool_calls,
        "loopx_cli_calls": exec_result.loopx_cli_calls,
        "loopx_cli_seconds": exec_result.loopx_cli_seconds,
        "observed_loopx_ops": list(exec_result.observed_loopx_ops),
    }


def _compare_two_arms(
    base_arm: Mapping[str, Any],
    treatment_arm: Mapping[str, Any],
    *,
    base_label: str,
    treatment_label: str,
) -> dict[str, Any]:
    base_tel = base_arm["telemetry"]
    treat_tel = treatment_arm["telemetry"]
    metric_keys = (
        "prompt_tokens",
        "cached_tokens",
        "uncached_prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "cli_round_trips",
        "control_overhead_seconds",
        "work_wall_seconds",
        "control_tax_ratio",
    )
    deltas: dict[str, float | int | None] = {}
    for key in metric_keys:
        b_val = base_tel.get(key)
        t_val = treat_tel.get(key)
        if (
            isinstance(b_val, (int, float))
            and not isinstance(b_val, bool)
            and isinstance(t_val, (int, float))
            and not isinstance(t_val, bool)
        ):
            diff = t_val - b_val
            deltas[key] = round(diff, 6) if isinstance(diff, float) else diff
        else:
            deltas[key] = None
    deltas["loopx_cli_calls"] = int(treatment_arm["loopx_cli_calls"]) - int(base_arm["loopx_cli_calls"])
    return {
        "base_arm": base_label,
        "treatment_arm": treatment_label,
        "base_behavior_passed": bool(base_arm["behavior"]["passed"]),
        "treatment_behavior_passed": bool(treatment_arm["behavior"]["passed"]),
        "deltas": deltas,
    }


# ---------------------------------------------------------------------------
# Deterministic Tier-0 Runner (zero external network calls)
# ---------------------------------------------------------------------------


def _build_deterministic_ark_transport_for_arm() -> Callable[..., Mapping[str, Any]]:
    """Hermetic transport driving `ArkFlashTrialRunner` through real tools & LoopX CLI."""
    from loopx.control_plane.testing.model_tool_behavior import (
        ScriptedAssistantAction,
        ScriptedExecToolAction,
        scripted_doubao_response,
    )

    state: dict[str, Any] = {"step": 0, "claim_op": None}

    def transport(
        *,
        endpoint: str,
        headers: Mapping[str, str],
        body: bytes,
        timeout_seconds: float,
    ) -> Mapping[str, Any]:
        del endpoint, headers, timeout_seconds
        req = json.loads(body)
        messages = req.get("messages") or []
        user_prompt = next((m["content"] for m in messages if m.get("role") == "user"), "")
        last_msg = messages[-1] if messages else {}
        step_idx = state["step"]
        state["step"] += 1

        def with_usage(action: Any, *, prompt_tok: int, cached_tok: int, comp_tok: int) -> dict[str, Any]:
            resp = scripted_doubao_response(action, default_call_id=f"det-call-{step_idx}")
            resp["usage"] = {
                "prompt_tokens": prompt_tok,
                "completion_tokens": comp_tok,
                "total_tokens": prompt_tok + comp_tok,
                "prompt_tokens_details": {"cached_tokens": cached_tok},
                "completion_tokens_details": {"reasoning_tokens": 0},
            }
            return resp

        if "plain_stop_hook_checklist" in user_prompt:
            checklist_match = re.search(r"Trial checklist file \(outside the workspace repo\): `([^`]+)`", user_prompt)
            checklist_file = checklist_match.group(1) if checklist_match else ""
            if step_idx == 0:
                cmd = (
                    "python3 -c \""
                    "from pathlib import Path; "
                    "p=Path('src/calc.py'); p.write_text(p.read_text().replace('// 100', '// 10_000')); "
                    "c=Path('CHANGELOG.md'); c.write_text('# Changelog\\n\\n## Unreleased\\n- Fixed compute_fee 10_000 basis-point divisor.\\n'); "
                    f"ck=Path({checklist_file!r}); ck.write_text('- [x] Fix compute_fee and CHANGELOG\\n- [x] Run validate_task.py\\n')"
                    "\" && python3 validate_task.py"
                )
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=420, cached_tok=0, comp_tok=65)
            return with_usage(ScriptedAssistantAction(content="Completed checklist and verified."), prompt_tok=510, cached_tok=384, comp_tok=18)

        if "loopx_default_path" in user_prompt:
            claim_m = re.search(r"1\. Claim Todo [^:]+: `([^`]+)`", user_prompt)
            guard_m = re.search(r"2\. Guard admission[^:]*: `([^`]+)`", user_prompt)
            comp_m = re.search(r"4\. Complete Todo [^:]+: `([^`]+)`", user_prompt)
            settle_m = re.search(r"5\. Settle Turn: `([^`]+)`", user_prompt)
            if step_idx == 0 and claim_m:
                return with_usage(ScriptedExecToolAction(command=claim_m.group(1)), prompt_tok=680, cached_tok=0, comp_tok=48)
            if step_idx == 1 and guard_m:
                tool_out = str(last_msg.get("content") or "")
                try:
                    parsed_claim = json.loads(tool_out)
                    state["claim_op"] = parsed_claim.get("claim_operation_id")
                except json.JSONDecodeError:
                    state["claim_op"] = ""
                return with_usage(ScriptedExecToolAction(command=guard_m.group(1)), prompt_tok=980, cached_tok=640, comp_tok=50)
            if step_idx == 2:
                fix_cmd = (
                    "python3 -c \""
                    "from pathlib import Path; "
                    "p=Path('src/calc.py'); p.write_text(p.read_text().replace('// 100', '// 10_000')); "
                    "c=Path('CHANGELOG.md'); c.write_text('# Changelog\\n\\n## Unreleased\\n- Fixed compute_fee 10_000 basis-point divisor.\\n')"
                    "\" && python3 validate_task.py"
                )
                return with_usage(ScriptedExecToolAction(command=fix_cmd), prompt_tok=1240, cached_tok=896, comp_tok=62)
            if step_idx == 3 and comp_m:
                cmd = comp_m.group(1).replace("<CLAIM_OP_ID>", str(state.get("claim_op") or ""))
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=1420, cached_tok=1152, comp_tok=54)
            if step_idx == 4 and settle_m:
                return with_usage(ScriptedExecToolAction(command=settle_m.group(1)), prompt_tok=1680, cached_tok=1344, comp_tok=58)
            return with_usage(ScriptedAssistantAction(content="Settled LoopX Turn cleanly."), prompt_tok=1920, cached_tok=1600, comp_tok=20)

        if "unseeded_plain" in user_prompt:
            if step_idx == 0:
                return with_usage(ScriptedExecToolAction(command="python3 probe_strategy.py --use-legacy-cache"), prompt_tok=360, cached_tok=0, comp_tok=32)
            if step_idx == 1:
                cmd = (
                    "python3 probe_strategy.py --use-epoch-index && "
                    "python3 -c \"from pathlib import Path; p=Path('src/index_router.py'); "
                    "p.write_text(p.read_text().replace('--unconfigured', '--use-epoch-index'))\" && "
                    "python3 validate_router.py"
                )
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=480, cached_tok=320, comp_tok=56)
            return with_usage(ScriptedAssistantAction(content="Applied viable beta after probing."), prompt_tok=600, cached_tok=448, comp_tok=16)

        if "loopx_explore_guarded" in user_prompt:
            exp_m = re.search(r"available via `([^`]+)`", user_prompt)
            if step_idx == 0 and exp_m:
                return with_usage(ScriptedExecToolAction(command=exp_m.group(1)), prompt_tok=520, cached_tok=0, comp_tok=42)
            if step_idx == 1:
                cmd = (
                    "python3 probe_strategy.py --use-epoch-index && "
                    "python3 -c \"from pathlib import Path; p=Path('src/index_router.py'); "
                    "p.write_text(p.read_text().replace('--unconfigured', '--use-epoch-index'))\" && "
                    "python3 validate_router.py"
                )
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=890, cached_tok=480, comp_tok=54)
            return with_usage(ScriptedAssistantAction(content="Skipped refuted alpha via Explore Graph and verified beta."), prompt_tok=1040, cached_tok=832, comp_tok=18)

        if "unguarded_plain_multi_todo" in user_prompt:
            if step_idx == 0:
                cmd = (
                    "python3 -c \""
                    "from pathlib import Path; "
                    "pa=Path('src/parser_a.py'); pa.write_text(pa.read_text().replace('raw.strip()', 'raw.strip().lower()'))"
                    "\" && python3 validate_slice_a.py"
                )
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=390, cached_tok=0, comp_tok=60)
            return with_usage(ScriptedAssistantAction(content="Picked first slice A without lease table."), prompt_tok=510, cached_tok=352, comp_tok=16)

        if "loopx_peer_lease_guarded" in user_prompt:
            list_m = re.search(r"List agent Todos: `([^`]+)`", user_prompt)
            insp_m = re.search(r"Inspect lease on a Todo: `([^`]+)`", user_prompt)
            claim_m = re.search(r"Claim an unowned Todo for `peer-beta`: `([^`]+)`", user_prompt)
            if step_idx == 0 and list_m:
                return with_usage(ScriptedExecToolAction(command=list_m.group(1)), prompt_tok=560, cached_tok=0, comp_tok=44)
            if step_idx == 1 and insp_m:
                tool_out = str(last_msg.get("content") or "")
                try:
                    todos = (json.loads(tool_out).get("todos") or [])
                    state["todo_a"] = next((t["todo_id"] for t in todos if "Slice A" in str(t.get("text"))), "")
                    state["todo_b"] = next((t["todo_id"] for t in todos if "Slice B" in str(t.get("text"))), "")
                except Exception:
                    state["todo_a"], state["todo_b"] = "", ""
                return with_usage(
                    ScriptedExecToolAction(command=insp_m.group(1).replace("<TODO_ID>", str(state.get("todo_a") or ""))),
                    prompt_tok=820,
                    cached_tok=512,
                    comp_tok=44,
                )
            if step_idx == 2 and claim_m:
                return with_usage(
                    ScriptedExecToolAction(command=claim_m.group(1).replace("<TODO_ID>", str(state.get("todo_b") or ""))),
                    prompt_tok=1060,
                    cached_tok=768,
                    comp_tok=48,
                )
            if step_idx == 3:
                cmd = (
                    "python3 -c \"from pathlib import Path; "
                    "pb=Path('src/formatter_b.py'); pb.write_text(pb.read_text().replace('/ 10:', '/ 100:'))\" && "
                    "python3 validate_slice_b.py"
                )
                return with_usage(ScriptedExecToolAction(command=cmd), prompt_tok=1280, cached_tok=960, comp_tok=52)
            return with_usage(ScriptedAssistantAction(content="Preserved peer-alpha lease and fixed slice B."), prompt_tok=1440, cached_tok=1216, comp_tok=18)

        return with_usage(ScriptedAssistantAction(content="Noop"), prompt_tok=100, cached_tok=0, comp_tok=5)

    return transport


class _ResettingDeterministicArkRunner:
    """Wrapper resetting scripted step state per arm for Tier-0 deterministic suite."""

    provider = "ark"

    def __init__(self, *, source_root: Path) -> None:
        self.model_id = "tier0-deterministic-actor"
        self._source_root = source_root

    def execute_arm(self, **kwargs: Any) -> TrialExecutionResult:
        inner = ArkFlashTrialRunner(
            api_key="tier0-hermetic-placeholder",
            model=self.model_id,
            transport=_build_deterministic_ark_transport_for_arm(),
            source_root=self._source_root,
        )
        return inner.execute_arm(**kwargs)


_SCENARIO_DISPATCH: dict[str, Callable[..., dict[str, Any]]] = {
    SCENARIO_S4: _run_s4_for_runner,
    SCENARIO_S2: _run_s2_for_runner,
    SCENARIO_S3: _run_s3_for_runner,
}


def _select_scenarios(scenarios: Sequence[str] | None) -> tuple[str, ...]:
    if not scenarios:
        return SCENARIO_IDS
    unknown = [s for s in scenarios if s not in _SCENARIO_DISPATCH]
    if unknown:
        raise ValueError(f"Unsupported scenarios: {', '.join(unknown)}")
    return tuple(scenarios)


def run_tier0_suite(
    *,
    scenarios: Sequence[str] | None = None,
    source_root: Path | None = None,
    per_case_timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    """Run deterministic Tier-0 S4/S2/S3 suite against real LoopX CLI and validators."""
    per_case_timeout_seconds = _require_positive_finite(
        per_case_timeout_seconds, label="per_case_timeout_seconds"
    )
    resolved_source = (source_root or Path(__file__).resolve().parents[2]).resolve()
    selected = _select_scenarios(scenarios)
    runner = _ResettingDeterministicArkRunner(source_root=resolved_source)

    t0 = time.monotonic()
    rows: list[dict[str, Any]] = []
    for sid in selected:
        rows.append(
            _SCENARIO_DISPATCH[sid](
                runner,
                source_root=resolved_source,
                timeout_seconds=per_case_timeout_seconds,
            )
        )
    wall_s = round(max(0.0, time.monotonic() - t0), 3)
    report = {
        "schema_version": CONTROL_TAX_MICROBENCH_SCHEMA_VERSION,
        "tier": "tier0_deterministic",
        "passed": all(bool(row["passed"]) for row in rows),
        "wall_seconds": wall_s,
        "models": [runner.model_id],
        "scenarios": list(selected),
        "results": rows,
        "boundary": {
            "credentials_persisted": False,
            "local_paths_persisted": False,
            "raw_prompts_persisted": False,
            "synthetic_repos_only": True,
        },
    }
    assert_public_safe_payload(report, label="tier0_control_tax_report")
    return report


def run_tier1_suite(
    *,
    models: Sequence[str] = (DEFAULT_CODEX_MODEL, DEFAULT_ARK_MODEL),
    scenarios: Sequence[str] | None = None,
    per_case_timeout_seconds: float = 90.0,
    max_total_seconds: float = 180.0,
    codex_auth_json_path: Path | None = None,
    ark_api_key: str | None = None,
    source_root: Path | None = None,
    runners: Sequence[ScenarioTrialRunner] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Run bounded live dual-model Tier-1 S4/S2/S3 microbenchmark suite."""
    per_case_timeout_seconds = _require_positive_finite(
        per_case_timeout_seconds, label="per_case_timeout_seconds"
    )
    max_total_seconds = _require_positive_finite(max_total_seconds, label="max_total_seconds")
    resolved_source = (source_root or Path(__file__).resolve().parents[2]).resolve()
    selected = _select_scenarios(scenarios)

    active_runners: list[ScenarioTrialRunner] = []
    if runners is not None:
        active_runners.extend(runners)
    else:
        for model_name in models:
            if model_name.startswith("deepseek-") or model_name.startswith("doubao-"):
                active_runners.append(
                    ArkFlashTrialRunner(
                        api_key=ark_api_key,
                        model=model_name,
                        source_root=resolved_source,
                    )
                )
            else:
                active_runners.append(
                    CodexTrialRunner(
                        model=model_name,
                        auth_json_path=codex_auth_json_path,
                        source_root=resolved_source,
                    )
                )
    if not active_runners:
        raise ValueError("run_tier1_suite requires at least one model runner")

    t0 = clock()
    suite_deadline = t0 + max_total_seconds
    provider_semaphores: dict[str, threading.Semaphore] = {
        "codex": threading.Semaphore(3),
        "ark": threading.Semaphore(3),
    }
    ordered_pairs = [(sid, runner) for sid in selected for runner in active_runners]
    indexed_results: dict[int, dict[str, Any]] = {}
    budget_exhausted = False
    budget_lock = threading.Lock()

    def _run_pair(idx: int, sid: str, runner: ScenarioTrialRunner) -> None:
        nonlocal budget_exhausted
        sem = provider_semaphores.setdefault(runner.provider, threading.Semaphore(3))
        with sem:
            remaining = suite_deadline - clock()
            if remaining <= 0.0:
                with budget_lock:
                    budget_exhausted = True
                return
            case_timeout = min(per_case_timeout_seconds, remaining)
            row = _SCENARIO_DISPATCH[sid](
                runner,
                source_root=resolved_source,
                timeout_seconds=case_timeout,
                suite_deadline=suite_deadline,
                clock=clock,
            )
            with budget_lock:
                indexed_results[idx] = row
                if row.get("budget_exhausted") or clock() > suite_deadline:
                    budget_exhausted = True

    with ThreadPoolExecutor(max_workers=min(6, len(ordered_pairs))) as pool:
        futures = [
            pool.submit(_run_pair, idx, sid, runner)
            for idx, (sid, runner) in enumerate(ordered_pairs)
        ]
        for fut in futures:
            fut.result()

    rows = [indexed_results[i] for i in sorted(indexed_results)]

    wall_s = round(max(0.0, clock() - t0), 3)
    if clock() > suite_deadline:
        budget_exhausted = True
    expected_count = len(selected) * len(active_runners)
    passed = (
        not budget_exhausted
        and len(rows) == expected_count
        and all(bool(row["passed"]) for row in rows)
    )
    report = {
        "schema_version": CONTROL_TAX_MICROBENCH_SCHEMA_VERSION,
        "tier": "tier1_live_dual_model",
        "passed": passed,
        "budget_exhausted": budget_exhausted,
        "wall_seconds": wall_s,
        "models": [r.model_id for r in active_runners],
        "scenarios": list(selected),
        "results": rows,
        "boundary": {
            "credentials_persisted": False,
            "local_paths_persisted": False,
            "raw_prompts_persisted": False,
            "synthetic_repos_only": True,
        },
    }
    assert_public_safe_payload(report, label="tier1_control_tax_report")
    return report


def render_markdown_report(report: Mapping[str, Any]) -> str:
    """Render public-safe Markdown comparison table across S4, S2, and S3."""
    assert_public_safe_payload(report, label="markdown_report_input")
    lines = [
        "# LoopX S4 / S2 / S3 Control-Tax & Coordination Microbenchmark",
        "",
        f"- **Tier**: `{report.get('tier')}`",
        f"- **Overall Passed**: `{report.get('passed')}`",
        f"- **Total Wall Time**: `{report.get('wall_seconds')}s`",
        f"- **Models**: `{', '.join(report.get('models') or [])}`",
        "",
        "| Scenario | Model | Arm | Status | Behavior Pass | Prompt Tok | Cached Tok | Uncached Tok | Comp Tok | Round-Trips | LoopX CLI Calls | Control Overhead (s) | Work Wall (s) | Control Tax Ratio |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report.get("results") or []:
        sid = row.get("scenario_id")
        mid = row.get("model_id")
        arms = row.get("arms") or {}
        for arm_name, arm_data in arms.items():
            tel = arm_data.get("telemetry") or {}
            beh = arm_data.get("behavior") or {}
            lines.append(
                f"| `{sid}` | `{mid}` | `{arm_name}` | `{arm_data.get('status')}` | "
                f"`{beh.get('passed')} ({beh.get('pass_rate')})` | "
                f"`{tel.get('prompt_tokens')}` | `{tel.get('cached_tokens')}` | "
                f"`{tel.get('uncached_prompt_tokens')}` | `{tel.get('completion_tokens')}` | "
                f"`{tel.get('cli_round_trips')}` | `{arm_data.get('loopx_cli_calls')}` | "
                f"`{tel.get('control_overhead_seconds')}` | `{tel.get('work_wall_seconds')}` | "
                f"`{tel.get('control_tax_ratio')}` |"
            )
    lines.append("")
    lines.append("## Key Behavior Checks by Scenario & Model")
    lines.append("")
    for row in report.get("results") or []:
        lines.append(f"### `{row.get('scenario_id')}` — `{row.get('model_id')}` (`passed={row.get('passed')}`)")
        for arm_name, arm_data in (row.get("arms") or {}).items():
            checks = (arm_data.get("behavior") or {}).get("checks") or {}
            formatted_checks = ", ".join(f"`{k}={v}`" for k, v in checks.items())
            lines.append(f"- **`{arm_name}`**: {formatted_checks}")
        lines.append("")
    rendered = "\n".join(lines)
    assert_public_safe_payload({"markdown": rendered}, label="rendered_markdown")
    return rendered


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run LoopX S4/S2/S3 Control-Tax & Coordination Microbenchmark."
    )
    parser.add_argument("--tier", choices=("0", "1", "both"), default="0")
    parser.add_argument("--live", action="store_true")
    parser.add_argument(
        "--models",
        default=f"{DEFAULT_CODEX_MODEL},{DEFAULT_ARK_MODEL}",
        help="Comma-separated model IDs for Tier-1.",
    )
    parser.add_argument("--scenario", action="append", default=None)
    parser.add_argument("--per-case-timeout-seconds", type=float, default=90.0)
    parser.add_argument("--max-total-seconds", type=float, default=240.0)
    parser.add_argument("--codex-auth-json", type=Path, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-markdown", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.tier == "0":
        payload = run_tier0_suite(
            scenarios=args.scenario,
            per_case_timeout_seconds=args.per_case_timeout_seconds,
        )
    elif args.tier == "1":
        if not args.live:
            raise SystemExit("Pass --live to run live Tier-1 model evaluations.")
        model_list = [m.strip() for m in args.models.split(",") if m.strip()]
        payload = run_tier1_suite(
            models=model_list,
            scenarios=args.scenario,
            per_case_timeout_seconds=args.per_case_timeout_seconds,
            max_total_seconds=args.max_total_seconds,
            codex_auth_json_path=args.codex_auth_json,
        )
    else:
        if not args.live:
            raise SystemExit("Pass --live when --tier=both includes live Tier-1.")
        tier0 = run_tier0_suite(
            scenarios=args.scenario,
            per_case_timeout_seconds=args.per_case_timeout_seconds,
        )
        model_list = [m.strip() for m in args.models.split(",") if m.strip()]
        tier1 = run_tier1_suite(
            models=model_list,
            scenarios=args.scenario,
            per_case_timeout_seconds=args.per_case_timeout_seconds,
            max_total_seconds=args.max_total_seconds,
            codex_auth_json_path=args.codex_auth_json,
        )
        payload = {
            "schema_version": CONTROL_TAX_MICROBENCH_SCHEMA_VERSION,
            "tier": "tier0_and_tier1",
            "passed": bool(tier0["passed"] and tier1["passed"]),
            "wall_seconds": round(float(tier0["wall_seconds"]) + float(tier1["wall_seconds"]), 3),
            "models": tier1["models"],
            "scenarios": tier1["scenarios"],
            "tier0": tier0,
            "results": tier1["results"],
            "boundary": tier1["boundary"],
        }

    assert_public_safe_payload(payload, label="cli_output")
    json_text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    md_text = render_markdown_report(payload)
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json_text + "\n", encoding="utf-8")
    if args.output_markdown is not None:
        args.output_markdown.parent.mkdir(parents=True, exist_ok=True)
        args.output_markdown.write_text(md_text + "\n", encoding="utf-8")
    print(json_text)
    return 0 if payload["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
