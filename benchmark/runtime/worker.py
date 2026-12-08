#!/usr/bin/env python3
"""Execute one admitted wake in the task environment, through product APIs."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import signal
import subprocess
import time
import uuid
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path

from collections.abc import Mapping

from benchmark.runtime.codex import (
    Execution,
    LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV,
    LOOPX_BENCHMARK_FOLD_MODE_ENV,
    LOOPX_BENCHMARK_RESEARCH_MODE_ENV,
    LOOPX_BENCHMARK_RESEARCH_MODE_JSON_ENV,
    LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
    claim_ttl_seconds_from_env,
    normalize_fold_mode,
    normalize_research_mode_json,
    normalize_semantic_unit_fold_json,
    reject_retired_turn_display,
    prepare_codex_home,
    process_environment,
    summarize_control_telemetry,
)

from benchmark.runtime.scheduler import PHASE_WORK_RESERVE_SECONDS as PHASE_WORK_RESERVE_SECONDS
from benchmark.runtime.scheduler import phase_work_reserve

# Built-in Codex CLI adapter enforces max(1.0, timeout_seconds - 5.0)
# (loopx/cli_commands/turn_host_request.py:build_codex_cli_host_runner).
# Any remaining Turn work window below 1.0s cannot fit the native 1.0s floor.
TURN_NATIVE_HOST_MIN_TIMEOUT_SECONDS = 1.0


def _turn_phase_work_budget_exhausted(
    remaining_seconds: float, reserve_seconds: float
) -> bool:
    return remaining_seconds - reserve_seconds < TURN_NATIVE_HOST_MIN_TIMEOUT_SECONDS


def _is_predispatch_superseded_turn_rejection(result: Mapping[str, object]) -> bool:
    """Return True only when a pre-dispatch rejection proves zero effects."""
    if result.get("error_code") not in {
        "current_turn_work_changed",
        "current_turn_selection_changed",
        "goal_launch_not_allowed",
    }:
        return False
    effects = result.get("effects")
    if not isinstance(effects, Mapping) or "host_invoked" not in effects:
        return False
    # `build_turn_error_payload(..., execution_started=True)` emits `effects["host_invoked"] = None`
    # for `current_invocation` exceptions unless explicit `execution_effects` are attached,
    # while `journal_observation.recorded_effects` carries the authoritative original-turn proof.
    invoked = effects.get("host_invoked")
    if invoked is not False and invoked is not None:
        return False
    if effects.get("durable_writeback") or effects.get("quota_spent"):
        return False
    journal_obs = result.get("journal_observation")
    if not isinstance(journal_obs, Mapping):
        return False
    if journal_obs.get("available") is False:
        return False
    if journal_obs.get("status") != "observed" or journal_obs.get("scope") != "original_turn":
        return False
    if journal_obs.get("error") is not None or journal_obs.get("readback_error") is not None:
        return False
    if journal_obs.get("journal_consistent") is not True:
        return False
    recorded = journal_obs.get("recorded_effects")
    if not isinstance(recorded, Mapping):
        return False
    state_written = (
        recorded.get("state_written")
        if "state_written" in recorded
        else recorded.get("durable_writeback")
    )
    if any(value is not False for value in (
        state_written, recorded.get("quota_spent"), recorded.get("scheduler_acknowledged"),
    )):
        return False
    host_recorded = recorded.get("host_invoked")
    if host_recorded is False:
        return True
    # When Core increments `host_attempt_count` to 1 immediately before running
    # a pre-dispatch guard (`current_turn_work_changed`), `recorded_effects["host_invoked"]`
    # conservatively reports `None`; only accept that on a first attempt where
    # `effects["host_invoked"]` is explicitly `False`, `completed_phases` is `[]`,
    # and `host_failure` confirms `contract_rejected` on `attempt == 1`.
    host_failure = result.get("host_failure")
    return (
        host_recorded is None
        and effects.get("host_invoked") is False
        and journal_obs.get("completed_phases") == []
        and isinstance(host_failure, Mapping)
        and host_failure.get("kind") == "contract_rejected"
        and type(host_failure.get("attempt")) is int
        and host_failure["attempt"] == 1
    )


def read_json(text: str) -> dict:
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("expected a JSON object")
    return payload


def host_output_paths(wake: Path) -> tuple[Path, Path]:
    """Paths written by a native Host attempt, in stdout/stderr order."""
    return wake / "stdout.jsonl", wake / "stderr.log"


def heartbeat_host_failure(wake: Path, receipt: dict) -> dict:
    """Adapt completed native process errors to the existing Host policy record.

    A missing/truncated exchange or a harness/session error stays unknown; the
    shell supervisor must not replay it as a transient provider failure.
    """
    from loopx.control_plane.turn_driver.codex_cli import CodexFailureObservation
    from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
    from loopx.control_plane.turn_driver.host_process_transport import HostOutputLines

    failure = CodexFailureObservation()
    complete = not receipt.get("timed_out") and not receipt.get("error_kind")

    def observe_stdout(line: str) -> None:
        nonlocal complete
        if line.strip() and not failure.observe_stdout(line):
            complete = False

    for path, consume in zip(host_output_paths(wake), (observe_stdout, failure.observe_stderr)):
        lines = HostOutputLines(consume)
        try:
            with path.open(encoding="utf-8") as stream:
                while chunk := stream.read(65536):
                    lines.feed(chunk)
            lines.finish()
        except (OSError, UnicodeError):
            complete = False
        complete = complete and lines.complete
    return build_host_failure_record(failure.failure_kind(complete=bool(complete)), attempt=1)


def loopx_command(env: dict[str, str]) -> list[str]:
    return [
        env["LOOPX_CLI"],
        "--format",
        "json",
        "--registry",
        env["LOOPX_REGISTRY"],
        "--runtime-root",
        env["LOOPX_RUNTIME_ROOT"],
    ]


def _claim_ttl_guidance(env: Mapping[str, str]) -> str:
    ttl = claim_ttl_seconds_from_env(env)
    if ttl is None:
        return ""
    return (
        f"\nLong-wake lease TTL opt-in (`LOOPX_BENCHMARK_CLAIM_TTL_SECONDS={ttl}`): "
        f"when claiming a Todo with `loopx todo claim`, pass `--ttl-seconds {ttl}` "
        f"(or renew via `loopx task-lease renew --ttl-seconds {ttl}` before expiry) "
        "so long execution wakes retain their lease.\n"
    )


def heartbeat_body(env: dict[str, str], turn_id: str, *, native_goal: bool,
                   decision_handoff_socket: str | None = None,
                   resume_codex_session_id: str | None = None) -> str:
    command = loopx_command(env) + [
        "heartbeat-prompt",
        "--thin",
        "--runtime-profile",
        "codex_app_ssh_goal" if native_goal else "generic_cli",
        "--goal-id",
        env["LOOPX_GOAL_ID"],
        "--agent-id",
        env["LOOPX_AGENT_ID"],
        "--cli-bin",
        env["LOOPX_CLI"],
        "--available-capability",
        "shell",
        "--available-capability",
        "filesystem_write",
    ]
    if not native_goal:
        command += ["--turn-instance-id", turn_id]
        if resume_codex_session_id:
            command += ["--resume-codex-session-id", resume_codex_session_id]
    reject_retired_turn_display(env)
    context_dir = env.get("LOOPX_CODEX_CONTEXT_DIR") if env.get("LOOPX_CONTEXT_DELIVERY") == "on" else None
    if decision_handoff_socket is not None or context_dir:
        if native_goal:
            raise ValueError("TurnEnvelope capture requires a host-owned heartbeat Turn")
        # Wake identity comes from this worker, never from model-authored text.
        root = Path(env["LOOPX_WAKE_LOG_DIR"]) / turn_id / "decisions"
        root.mkdir(mode=0o700, exist_ok=False)
        command += ["--decision-output-root", str(root)]
        if decision_handoff_socket is not None:
            command += ["--decision-handoff-socket", decision_handoff_socket]
        if context_dir:
            command += ["--context-delivery", "on", "--codex-context-dir", context_dir]
    result = subprocess.run(
        command,
        cwd=env["LOOPX_PROJECT"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    payload = read_json(result.stdout)
    if payload.get("ok") is not True or not payload.get("task_body"):
        raise RuntimeError("formal LoopX heartbeat renderer is not ready")
    if not native_goal and payload.get("turn_instance_id") != turn_id:
        raise RuntimeError("heartbeat Turn identity mismatch")
    body = payload["task_body"].replace(
        "$HOME/.codex/loopx/registry.global.json", env["LOOPX_REGISTRY"]
    )
    from .research_probe import runtime_execution_guidance

    from .interruption_recovery import recovery_handoff
    _, handoff = recovery_handoff(env)
    return (
        body
        + runtime_execution_guidance(env)
        + _claim_ttl_guidance(env)
        + ("\nRecovery handoff (content only):\n" + handoff if handoff else "")
    )


class _TurnLaunchBudgetExhausted(Exception):
    """Raised right before Popen when post-pending phase budget is exhausted."""


@contextmanager
def child_process(command: list[str], *, env: dict[str, str], stdout, stderr,
                  goal_admission=None, check_current_launch=None, process_observation=None,
                  before_popen_guard=None):
    process = None
    scope_error = None
    try:
        if check_current_launch is not None and goal_admission is None:
            raise ValueError("current Host launch check requires its original Goal admission")
        if check_current_launch is not None:
            goal_admission = goal_admission.with_launch_decision(check_current_launch)
        # Session selection may precede rendering/capture. Serialize only actual
        # launch with the existing Goal lifetime owner, never the whole model run.
        with (goal_admission.launch_lifetime(operation="codex_agent_host_launch")
              if goal_admission is not None else nullcontext()):
            if before_popen_guard is not None:
                updated_command = before_popen_guard()
                if updated_command is not None:
                    command = updated_command
            # The child can write a native event before Popen returns.
            launch_started_at_unix = time.time()
            process = subprocess.Popen(
                command,
                cwd=env["LOOPX_PROJECT"],
                env=env,
                stdin=subprocess.PIPE,
                stdout=stdout,
                stderr=stderr,
                text=True,
                start_new_session=True,
                # Opted-in replay checkpoints require owner-only native writes.
                # This affects the isolated child, never the parent or off mode.
                umask=0o077 if os.name == "posix" and env.get("LOOPX_CONTEXT_DELIVERY") == "on" else -1,
            )
        if process_observation is not None:
            process_observation.started(process, launch_started_at_unix=launch_started_at_unix)
        yield process
    except BaseException as exc:
        scope_error = type(exc).__name__
        raise
    finally:
        if process is not None:
            cleanup_error = None
            try:
                if process_observation is not None:
                    process_observation.before_cleanup(process, scope_error)
            finally:
                try:
                    _reap_child_process(process, process_observation=process_observation)
                except BaseException as exc:
                    cleanup_error = type(exc).__name__
                    raise
                finally:
                    if process_observation is not None:
                        process_observation.after_cleanup(process, cleanup_error)


def heartbeat_launch_check(env, session_wake, *, original_quota=None):
    """Carry the Host's real Turn inputs into the product's current quota owner."""
    if session_wake is None:
        return None  # Plain/native-Goal transports have no LoopX heartbeat owner.
    from loopx.cli_commands.turn_decision import current_heartbeat_host_launch_decision

    def check(registry_path):
        return current_heartbeat_host_launch_decision(
            registry_path=registry_path, runtime_root=Path(env["LOOPX_RUNTIME_ROOT"]),
            project=Path(env["LOOPX_PROJECT"]), goal_id=env["LOOPX_GOAL_ID"],
            agent_id=env["LOOPX_AGENT_ID"], turn_instance_id=env["LOOPX_TURN"],
            original_quota=original_quota, goal_ref=session_wake.goal_ref,
        )
    return check


@contextmanager
def native_child_process(command, *, env, stdout, stderr, session_wake, receipt, wake,
                         timeout=None, original_quota=None, before_popen_guard=None):
    """Share invocation ownership across ordinary and checkpoint launches."""
    guard = None
    scope = nullcontext(command)
    if env.get("LOOPX_PROVIDER_REQUEST_ADMISSION", "off") == "on":
        from .provider_request_admission import ProviderRequestAdmission

        guard = ProviderRequestAdmission(env, session_wake, receipt, wake,
            timeout=timeout, original_quota=original_quota)
        scope = guard.serve(command)
    native_observation = None
    if env.get("LOOPX_HOST_ATTEMPT_ID") and session_wake is not None:
        from loopx.capabilities.benchmark_toolkit.native_codex_process import NativeCodexProcessObservation

        native_observation = NativeCodexProcessObservation(lambda value: receipt.update(native_process=value))
    observation = None
    if native_observation is not None or guard is not None:
        from .interruption_recovery import ProcessObservers

        observation = ProcessObservers(native_observation, guard)
    with scope as routed:
        with child_process(routed, env=env, stdout=stdout, stderr=stderr,
                goal_admission=session_wake.admission if session_wake is not None else None,
                check_current_launch=heartbeat_launch_check(env, session_wake, original_quota=original_quota),
                **({"process_observation": observation} if observation is not None else {}),
                **({"before_popen_guard": before_popen_guard} if before_popen_guard is not None else {})) as process:
            yield process
    if guard is not None and guard.refusal_code is not None:
        from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected

        raise FirstPartyHostRuntimeRejected(guard.refusal_code)


def _reap_child_process(process, *, process_observation=None):
    """Reap the process group created by child_process, including descendants."""
    def signal_group(number):
        if process_observation is not None:
            process_observation.signal_requested(number)
        try:
            os.killpg(process.pid, number)
        except ProcessLookupError:
            pass
        except PermissionError:
            from loopx.extensions.process_runtime import _darwin_owned_group_has_exited

            # Darwin may refuse a signal to a reaped group. The shared
            # observer checks descendants before accepting that as cleanup.
            if not _darwin_owned_group_has_exited(process):
                raise

    signal_group(signal.SIGINT)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    signal_group(signal.SIGKILL)
    process.wait(timeout=10)


def interrupt_checkpoint_process(process, *, timeout: float = 10) -> int:
    """Close an owned native CLI before inspecting a mid-wake checkpoint.

    A held tool response is not a native execution barrier: the native tool can
    yield and schedule more inference. Require graceful leader exit so native
    history can flush, then reap its group. An unacknowledged interruption is a
    missed capture, not a completed cursor or permission to continue elsewhere.
    This does not freeze independent workspace writers.
    """
    import math

    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("checkpoint interruption requires a finite positive timeout")
    if (not isinstance(process, subprocess.Popen) or process.poll() is not None or
            os.getpgid(process.pid) != process.pid or os.getsid(process.pid) != process.pid):
        raise ValueError("checkpoint interruption requires a live owned child process group")
    try:
        os.killpg(process.pid, signal.SIGINT)
        return process.wait(timeout=timeout)
    finally:
        _reap_child_process(process)


def _resolved_semantic_unit_fold(
    execution: Execution,
    env: Mapping[str, str] | None = None,
) -> tuple[str | None, str | None]:
    raw_fold = execution.semantic_unit_fold_json
    if raw_fold is None and env is not None:
        raw_fold = env.get(LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV) or None
    fold_json = normalize_semantic_unit_fold_json(raw_fold)
    if fold_json is not None and execution.mode != "turn":
        raise ValueError("semantic_unit_fold_json requires mode=turn")
    fold_sha256 = (
        hashlib.sha256(fold_json.encode("utf-8")).hexdigest()
        if fold_json is not None
        else None
    )
    return fold_json, fold_sha256


def pending_turn(
    path: Path,
    turn_id: str,
    execution: Execution,
    env: Mapping[str, str] | None = None,
) -> dict:
    """The caller holds the trial lock until the product returns or the wake exits."""
    from loopx.control_plane.runtime.document_io import atomic_write_private_json

    validator = execution.validation_receipt()
    fold_json, fold_sha256 = _resolved_semantic_unit_fold(execution, env)
    fold_mode = normalize_fold_mode(
        execution.fold_mode
        if execution.fold_mode is not None
        else (env.get(LOOPX_BENCHMARK_FOLD_MODE_ENV) if env is not None else None)
    )
    raw_rm = (
        execution.research_mode
        if execution.research_mode is not None
        else (
            (env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() == "1")
            if (env is not None and LOOPX_BENCHMARK_RESEARCH_MODE_ENV in env and env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() != "")
            else None
        )
    )
    rm_json = normalize_research_mode_json(
        execution.research_mode_json
        if execution.research_mode_json is not None
        else (env.get(LOOPX_BENCHMARK_RESEARCH_MODE_JSON_ENV) or None if env is not None else None)
    )
    rm_sha256 = hashlib.sha256(rm_json.encode("utf-8")).hexdigest() if rm_json is not None else None
    expected_mode = execution.context_strategy_mode if execution.context_strategy_mode != "off" else None
    preview = execution.codex_controller_worker_preview
    if preview is not None and (fold_json is not None or fold_mode is not None or raw_rm is not None or rm_json is not None):
        raise ValueError("Controller/Worker preview cannot combine with semantic-unit fold")
    if not path.exists():
        pending = {
            "turn_instance_id": turn_id,
            **validator,
            "semantic_unit_fold_sha256": fold_sha256,
            **({"semantic_unit_fold_json": fold_json} if fold_json is not None else {}),
            **({"fold_mode": fold_mode} if fold_mode is not None else {}),
            **({"research_mode": raw_rm} if raw_rm is not None else {}),
            **({"research_mode_sha256": rm_sha256} if rm_sha256 is not None else {}),
            **({"context_strategy_mode": expected_mode} if expected_mode is not None else {}),
        }
        if preview is not None:
            if execution.timeout_seconds is None:
                raise ValueError("Controller/Worker preview requires one finite Turn deadline")
            pending["codex_controller_worker_preview"] = preview
            pending["codex_role_timeout_seconds"] = execution.timeout_seconds
        atomic_write_private_json(path, pending)
        return pending
    pending = read_json(path.read_text())
    if pending.get("validation_argv_sha256") != validator["validation_argv_sha256"]:
        raise ValueError("Pending Turn requires its original validation command")
    # Historical pending records without semantic_unit_fold_sha256 default to omitted (None).
    if pending.get("semantic_unit_fold_sha256") != fold_sha256:
        raise ValueError("Pending Turn requires its original semantic_unit_fold configuration")
    if pending.get("fold_mode") != fold_mode:
        raise ValueError("Pending Turn requires its original fold_mode")
    if pending.get("research_mode") != raw_rm or pending.get("research_mode_sha256") != rm_sha256:
        raise ValueError("Pending Turn requires its original research_mode configuration")
    if pending.get("context_strategy_mode") != expected_mode:
        raise ValueError("Pending Turn requires its original context_strategy_mode")
    if pending.get("codex_controller_worker_preview") != preview:
        raise ValueError("Pending Turn requires its original Controller/Worker selection")
    if preview is not None:
        original_timeout = pending.get("codex_role_timeout_seconds")
        if (type(original_timeout) not in (int, float) or not math.isfinite(original_timeout)
                or original_timeout <= 0):
            raise ValueError("Pending Controller/Worker Turn has no original deadline")
    return pending


def turn_command(
    env: dict[str, str],
    execution: Execution,
    turn_id: str,
    resume_turn_key: str | None = None,
    *, recover_instance: bool = False,
) -> list[str]:
    address = ["--turn-instance-id", turn_id]
    if resume_turn_key:
        address = ["--resume-turn-key", resume_turn_key, "--retry-failed-turn"]
    elif recover_instance:
        address = ["--resume-turn-instance-id", turn_id, "--retry-failed-turn"]
    fold_json, _ = _resolved_semantic_unit_fold(execution, env)
    fold_mode = normalize_fold_mode(
        execution.fold_mode
        if execution.fold_mode is not None
        else (env.get(LOOPX_BENCHMARK_FOLD_MODE_ENV) if env is not None else None)
    )
    raw_rm = (
        execution.research_mode
        if execution.research_mode is not None
        else (
            (env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() == "1")
            if (env is not None and LOOPX_BENCHMARK_RESEARCH_MODE_ENV in env and env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() != "")
            else None
        )
    )
    rm_json = normalize_research_mode_json(
        execution.research_mode_json
        if execution.research_mode_json is not None
        else (env.get(LOOPX_BENCHMARK_RESEARCH_MODE_JSON_ENV) or None if env is not None else None)
    )
    preview = execution.codex_controller_worker_preview
    return loopx_command(env) + [
        "turn",
        "run-once",
        "--execute",
        "--no-global-sync",
        "--host",
        "codex-cli",
        "--project",
        env["LOOPX_PROJECT"],
        "--goal-id",
        env["LOOPX_GOAL_ID"],
        "--agent-id",
        env["LOOPX_AGENT_ID"],
        "--scheduler-owner",
        "outer_controller",
        *address,
        "--iteration-context",
        execution.context,
        "--session-scope",
        "agent",
        "--codex-reasoning-effort",
        env["REASONING_EFFORT"],
        "--codex-bin",
        env["CODEX_BIN"],
        "--codex-model",
        env["MODEL_NAME"],
        "--codex-sandbox",
        execution.sandbox,
        *(["--codex-controller-worker-preview", preview] if preview is not None else []),
        *(["--timeout-seconds", str(execution.timeout_seconds)]
          if execution.timeout_seconds is not None else []),
        "--validation-command-json",
        json.dumps(execution.validation_command),
        *(["--validation-command-scope", "selected_todo"] if execution.validation_command else []),
        *(["--semantic-unit-fold-json", fold_json] if fold_json is not None else []),
        *(["--fold-mode", fold_mode] if fold_mode is not None else []),
        *(
            ["--research-mode"]
            if raw_rm is True
            else (["--no-research-mode"] if raw_rm is False else [])
        ),
        *(["--research-mode-json", rm_json] if rm_json is not None else []),
        "--context-strategy-mode",
        execution.context_strategy_mode,
        "--available-capability",
        "shell",
        "--available-capability",
        "filesystem_write",
    ]


NATIVE_GOAL_CONTINUE_RESERVE_SECONDS = 300


def native_goal_rounds(run_round, *, budget_seconds, continue_after_complete, clock=time.monotonic,
                       reserve_seconds=NATIVE_GOAL_CONTINUE_RESERVE_SECONDS):
    """Drive one native Goal and, when opted in, continuation Goals until the budget ends.

    ``run_round(objective_suffix, timeout_sec)`` runs one Goal to a terminal status and
    returns its typed outcome. Only ``complete`` may start an explicitly opted-in
    continuation. Failure, blocking, cancellation and unknown outcomes stop.
    """
    from loopx.capabilities.benchmark_toolkit.native_codex_goal import NativeGoalDeadlineExceeded

    deadline = None if budget_seconds is None else clock() + budget_seconds
    rounds = 0
    suffix = ""
    while True:
        remaining = None if deadline is None else deadline - clock()
        if remaining is not None and remaining <= 0:
            return rounds, "budget_exhausted"
        try:
            status = run_round(suffix, remaining)
        except NativeGoalDeadlineExceeded:
            return rounds + 1, "budget_exhausted"
        rounds += 1
        if status != "complete" or not continue_after_complete:
            return rounds, status
        remaining = None if deadline is None else deadline - clock()
        if remaining is not None and remaining <= reserve_seconds:
            return rounds, "complete"
        suffix = (
            f"\n\nContinuation {rounds}: the time budget is not exhausted "
            f"({int(remaining) if remaining is not None else 'unbounded'} seconds remain). "
            "The previous Goal declared completion. Continue the original task under "
            "its existing requirements and evaluation rules. Submission eligibility "
            "is determined by those rules, not by a prior improvement claim."
        )


def run_native_goal(
    env: dict[str, str], execution: Execution, body: str, receipt: dict, stderr,
    *, process_evidence_path: Path | None = None,
) -> None:
    from loopx.capabilities.benchmark_toolkit.native_codex_goal import (
        NativeGoalConfig,
        compact_native_goal_receipt,
        native_goal_outcome,
        refresh_native_goal_status,
        run_native_goal_until_terminal,
    )
    from loopx.capabilities.benchmark_toolkit.native_codex_process import (
        NativeCodexProcessObservation, ObservedStdioNativeGoalTransport,
        write_process_observation,
    )

    def publish_process(snapshot):
        receipt["native_process"] = snapshot
        if process_evidence_path is not None:
            write_process_observation(process_evidence_path, snapshot)

    process_observation = NativeCodexProcessObservation(publish_process)

    required_skills = ()
    if execution.uses_loopx:
        from loopx.capabilities.benchmark_toolkit.native_codex_profile import (
            NATIVE_CODEX_PROFILE_REQUIRED_SKILL_IDS,
        )

        required_skills = NATIVE_CODEX_PROFILE_REQUIRED_SKILL_IDS
    if env.get("LOOPX_NATIVE_GOAL_CONTINUE", "0") not in {"0", "1"}:
        raise ValueError("LOOPX_NATIVE_GOAL_CONTINUE must be 0 or 1")
    continue_after_complete = env.get("LOOPX_NATIVE_GOAL_CONTINUE") == "1"

    observed = []
    base = dict(
        cwd=env["LOOPX_PROJECT"],
        task_instruction=Path(env["LOOPX_TASK_DOC"]).read_text(encoding="utf-8"),
        model=env["MODEL_NAME"],
        effort=env["REASONING_EFFORT"],
        sandbox=execution.sandbox,
        approval_policy="never",
        required_skill_ids=required_skills,
    )
    with child_process(
        [env["CODEX_BIN"], "app-server"], env=env, stdout=subprocess.PIPE, stderr=stderr,
        process_observation=process_observation,
    ) as process:
        transport = ObservedStdioNativeGoalTransport(
            process, observation=process_observation, response_timeout_sec=120,
        )

        def run_round(suffix, timeout_sec):
            turn = run_native_goal_until_terminal(
                transport, NativeGoalConfig(objective=body + suffix, **base),
                timeout_sec=timeout_sec, on_turn_started=observed.append,
            )
            if not turn.post_goal_status:
                refresh_native_goal_status(transport, turn)
            return native_goal_outcome(turn)

        try:
            rounds, outcome = native_goal_rounds(
                run_round, budget_seconds=execution.timeout_seconds,
                continue_after_complete=continue_after_complete,
            )
            receipt["native_goal_rounds"] = rounds
            receipt["native_goal_outcome"] = outcome
            if outcome == "budget_exhausted":
                # Reaching the budget with an active Goal is normal exhaustion for
                # a native-Goal worker, not a runner failure.
                receipt["budget_exhausted"] = True
            receipt["ok"] = outcome in {"complete", "blocked", "paused", "budget_exhausted"}
        finally:
            if observed:
                receipt["native_goal"] = compact_native_goal_receipt(observed[-1])


def _normalize_runtime_root(runtime_root: str, project: str) -> str:
    """Resolve LOOPX_RUNTIME_ROOT in filesystem order relative to LOOPX_PROJECT."""
    root = Path(runtime_root)
    if root.is_absolute():
        return os.path.realpath(root)
    return os.path.realpath(os.path.join(os.path.realpath(project), root))


def _plan_sandbox_args(env: dict[str, str], execution: Execution, stage: str) -> list[str]:
    if stage != "plan" or execution.sandbox != "workspace-write":
        return []
    runtime_root = env.get("LOOPX_RUNTIME_ROOT")
    if not runtime_root:
        return []
    normalized = _normalize_runtime_root(runtime_root, env["LOOPX_PROJECT"])
    return ["-c", f"sandbox_workspace_write.writable_roots={json.dumps([normalized])}"]


def native_command(env, execution, stage, wake, session_wake, *, native_hook_args=()):
    if session_wake is None:
        # Preserve the baseline/Goal-planning entrypoint and its transport inputs.
        checklist_sandbox_args: list[str] = []
        if execution.official_stop_hook_mode == "todo_checklist" and execution.sandbox == "workspace-write":
            from benchmark.runtime.native_hooks import baseline_todo_path

            checklist_dir = str(baseline_todo_path(Path(env["LOOPX_CODEX_HOME"])).parent.resolve())
            checklist_sandbox_args = [
                "-c",
                f"sandbox_workspace_write.writable_roots={json.dumps([checklist_dir])}",
            ]
        return [
            env["CODEX_BIN"], "exec", "--json", "--skip-git-repo-check",
            "--sandbox", execution.sandbox, "--cd", env["LOOPX_PROJECT"],
            *(["-c", "features.goals=false", *_plan_sandbox_args(env, execution, stage),
               "--output-schema", str(wake / "planning-schema.json"),
               "--output-last-message", str(wake / "planning-result.json")] if stage == "plan" else []),
            *checklist_sandbox_args,
            *native_hook_args,
            "-",
        ]
    from loopx.control_plane.turn_driver.codex_cli import _codex_command

    command = _codex_command(
        codex_bin=env["CODEX_BIN"], project=Path(env["LOOPX_PROJECT"]),
        schema_path=wake / "planning-schema.json" if stage == "plan" else None,
        output_path=wake / "planning-result.json" if stage == "plan" else None,
        sandbox=execution.sandbox, model=env["MODEL_NAME"],
        reasoning_effort=env["REASONING_EFFORT"],
        session_id=session_wake.session_id if session_wake else None,
        mcp_server=None,
        mcp_turn_environment={},
    )
    if execution.context_delivery != "off":
        command[-1:-1] = json.loads(env.get("LOOPX_CODEX_CONTEXT_TRUST_ARGS", "[]"))
        if env.get("LOOPX_CONTEXT_DELIVERY") == "off":
            # Setup failure narrows this wake to full delivery, including the
            # native shell whose frozen settings still record the requested on.
            command[-1:-1] = ["-c", 'shell_environment_policy.set.LOOPX_CONTEXT_DELIVERY="off"']
    if stage == "plan":
        command[-1:-1] = ["-c", "features.goals=false", *_plan_sandbox_args(env, execution, stage)]
    return command


class _InertCheckpointWake:
    """No checkpoint listener: plain, native-Goal, Turn and loopx-goal wakes."""

    socket_path = None
    listener = None


def _error_tail(exc: BaseException) -> dict[str, str]:
    """Private wake evidence: the class plus a bounded message, never a traceback."""
    return {"error_kind": type(exc).__name__, "error": " ".join(str(exc).split())[:500]}


def _phase_timeout(timeout: float | None, deadline: float | None) -> tuple[float | None, bool]:
    """Keep the phase clock absolute across preparation and launch admission."""
    if deadline is not None:
        remaining = max(0, deadline - time.time())
        if timeout is None or remaining <= timeout:
            return remaining, True
    return timeout, False


def run_once(env: dict[str, str], *, codex_controller_worker_preview: str | None = None) -> dict:
    if env.get("LOOPX_CONTEXT_DELIVERY", "off") not in {"off", "on"}:
        raise ValueError("LOOPX_CONTEXT_DELIVERY supports only off or on")
    stop_hook = env.get("LOOPX_OFFICIAL_STOP_HOOK", "0")
    if stop_hook not in {"0", "1"}:
        raise ValueError("LOOPX_OFFICIAL_STOP_HOOK must be 0 or 1")
    stop_hook_mode = env.get("LOOPX_OFFICIAL_STOP_HOOK_MODE", "").strip() or None
    reject_retired_turn_display(env)
    execution = Execution(
        mode=env.get("LOOPX_EXECUTION_MODE", "heartbeat"),
        context=env.get("LOOPX_ITERATION_CONTEXT"),
        sandbox=env.get("LOOPX_CODEX_SANDBOX", "danger-full-access"),
        timeout_seconds=(float(env["LOOPX_CODEX_TURN_TIMEOUT_SEC"])
                         if env.get("LOOPX_CODEX_TURN_TIMEOUT_SEC") else None),
        validation_command=json.loads(env.get("LOOPX_VALIDATION_COMMAND_JSON", "[]")),
        task_entry=env.get("LOOPX_TASK_ENTRY"),
        context_delivery=env.get("LOOPX_CONTEXT_DELIVERY"),
        native_child_limit=(int(env["LOOPX_NATIVE_CHILD_LIMIT"])
                            if env.get("LOOPX_NATIVE_CHILD_LIMIT") else None),
        official_stop_hook=stop_hook == "1",
        official_stop_hook_mode=stop_hook_mode,
        semantic_unit_fold_json=(env.get(LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV) or None),
        fold_mode=(env.get(LOOPX_BENCHMARK_FOLD_MODE_ENV) or None),
        research_mode=(
            None
            if env.get(LOOPX_BENCHMARK_RESEARCH_MODE_ENV) in (None, "")
            else (
                True
                if env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() == "1"
                else (
                    False
                    if env[LOOPX_BENCHMARK_RESEARCH_MODE_ENV].strip() == "0"
                    else (_ for _ in ()).throw(
                        ValueError("LOOPX_BENCHMARK_RESEARCH_MODE must be '0' or '1'")
                    )
                )
            )
        ),
        research_mode_json=(env.get(LOOPX_BENCHMARK_RESEARCH_MODE_JSON_ENV) or None),
        context_strategy_mode=(
            "off"
            if env.get(LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV) is None
            else env[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV].strip()
        ),
        codex_controller_worker_preview=codex_controller_worker_preview,
    )
    request_admission = False
    if env.get("LOOPX_PROVIDER_REQUEST_ADMISSION", "off") != "off":
        from .provider_request_admission import request_admission_enabled

        request_admission = request_admission_enabled(env, execution.mode)
    stage = env.get("LOOPX_TASK_STAGE", "execute")
    if stage not in {"plan", "execute"} or (stage == "plan" and execution.task_entry != "loopx-planned"):
        raise ValueError("invalid task-entry stage")
    if codex_controller_worker_preview is not None and stage != "execute":
        raise ValueError("Controller/Worker preview applies to an admitted execution wake")
    from .research_probe import execution_observation_from_env

    observation_producer = execution_observation_from_env(env)
    if observation_producer is not None and execution.mode != "heartbeat":
        raise ValueError("execution_observation requires heartbeat execution")
    turn_id = f"wake-{time.time_ns()}-{uuid.uuid4().hex[:12]}"
    log_root = Path(env["LOOPX_WAKE_LOG_DIR"])
    wake = log_root / turn_id
    wake.mkdir(parents=True, exist_ok=False)
    stdout_path, stderr_path = host_output_paths(wake)
    home = Path(env["LOOPX_CODEX_HOME"])
    env = process_environment(
        home,
        base=env,
        semantic_unit_fold_json=execution.semantic_unit_fold_json,
        fold_mode=execution.fold_mode,
        research_mode=execution.research_mode,
        research_mode_json=execution.research_mode_json,
        context_strategy_mode=execution.context_strategy_mode,
    )
    if env.get("LOOPX_RUNTIME_ROOT"):
        env["LOOPX_RUNTIME_ROOT"] = _normalize_runtime_root(
            env["LOOPX_RUNTIME_ROOT"], env["LOOPX_PROJECT"]
        )
    # Preserve this trial's resolved off/on choice in both preflight and solver
    # subprocesses; an explicit off must not inherit a machine-wide default.
    env["LOOPX_CONTEXT_DELIVERY"] = execution.context_delivery
    # The resolved trial treatment must not inherit an ambient parent opt-in.
    if request_admission:
        env["LOOPX_PROVIDER_REQUEST_ADMISSION"] = "on"
    else:
        env.pop("LOOPX_PROVIDER_REQUEST_ADMISSION", None)
    if execution.context_delivery == "on":
        # The CLI validates this declaration before enabling native transport.
        # Carry the resolved default as well as an explicitly supplied mode.
        env["LOOPX_EXECUTION_MODE"] = execution.mode
    # Internal transport arguments are derived afresh, never ambient authority.
    env.pop("LOOPX_CODEX_CONTEXT_DIR", None)
    env.pop("LOOPX_CODEX_CONTEXT_TRUST_ARGS", None)
    env["LOOPX_TURN"] = turn_id
    receipt = {
        "turn_id": turn_id,
        "mode": execution.mode,
        **execution.validation_receipt(),
        **execution.semantic_unit_fold_receipt(),
        **execution.turn_execution_receipt(),
        "context": execution.context,
        "task_entry": execution.task_entry,
        **({"execution_observation": observation_producer}
           if observation_producer is not None else {}),
        **({"context_delivery": "on"} if execution.context_delivery != "off" else {}),
        **({"official_stop_hook": True} if execution.official_stop_hook else {}),
        **execution.context_strategy_receipt(),
        **({"official_stop_hook_mode": execution.official_stop_hook_mode}
           if execution.official_stop_hook_mode is not None else {}),
        **({"native_child_limit": execution.native_child_limit}
           if execution.native_child_limit is not None else {}),
        **({"provider_request_admission": "on"} if request_admission else {}),
        "stage": stage,
        "home_scope": "trial",
        "ok": False,
        "timed_out": False,
    }
    if env.get("LOOPX_HOST_ATTEMPT_ID"):
        # The scheduler supplies the transport identity, never model prose.
        receipt.update(host_attempt_id=env["LOOPX_HOST_ATTEMPT_ID"],
            goal_id=env.get("LOOPX_GOAL_ID"), agent_id=env.get("LOOPX_AGENT_ID"),
            phase_deadline_epoch=env.get("LOOPX_PHASE_DEADLINE_EPOCH"))
    session_wake = None
    phase_work_deadline = None
    turn_phase_deadline: float | None = None
    turn_phase_reserve = 0.0
    initial_turn_timeout = execution.timeout_seconds
    phase_selected_turn_timeout = False
    pending: dict[str, object] = {}
    official_worker_deadline = (
        time.time() + execution.timeout_seconds
        if execution.official_stop_hook and execution.timeout_seconds is not None
        else None
    )
    wake_started = time.monotonic()
    hook_prepare_seconds = 0.0
    work_wall_seconds = 0.0
    wake_context = ExitStack()
    pending_path = (
        Path(env.get("LOOPX_RUNTIME_ROOT", str(home))) / "benchmark-pending-turn.json"
    )
    try:
        from .interruption_recovery import recovery_handoff
        handoff, _ = recovery_handoff(env)
        if handoff is not None:
            receipt["recovery_handoff_sha256"] = handoff["sha256"]
        if stage == "execute" and env.get("LOOPX_PHASE_DEADLINE_EPOCH"):
            phase_deadline = float(env["LOOPX_PHASE_DEADLINE_EPOCH"])
            if execution.official_stop_hook and not math.isfinite(phase_deadline):
                raise ValueError("official_stop_hook requires a finite phase deadline")
            remaining = phase_deadline - time.time()
            reserve = phase_work_reserve(execution.mode, official_stop_hook=execution.official_stop_hook)
            if remaining <= reserve or (
                execution.mode == "turn"
                and math.isfinite(phase_deadline)
                and _turn_phase_work_budget_exhausted(remaining, reserve)
            ):
                receipt.update(ok=True, budget_exhausted=True, host_invoked=False)
                return receipt
            if execution.mode == "heartbeat" or execution.official_stop_hook or codex_controller_worker_preview is not None:
                phase_work_deadline = phase_deadline - reserve
            elif execution.mode == "turn" and math.isfinite(phase_deadline):
                # Do not clamp outer communicate at phase_deadline: keep the
                # 150s allowance so a dispatched Turn child can finish reporting
                # codex_cli_stop_unconfirmed and resume_turn_key cleanly.
                turn_phase_deadline = phase_deadline
                turn_phase_reserve = reserve
            execution = replace(
                execution, timeout_seconds=(remaining - reserve if initial_turn_timeout is None
                                             else min(initial_turn_timeout, remaining - reserve))
            )
        claim_ttl_seconds = claim_ttl_seconds_from_env(env)
        prepare_codex_home(
            home,
            execution=execution,
            workspace=Path(env["LOOPX_PROJECT"]),
            model=env["MODEL_NAME"],
            effort=env["REASONING_EFFORT"],
            base_url=env.get("OPENAI_BASE_URL", ""),
            api_key=env.get("OPENAI_API_KEY", ""),
            wire_api=env.get("CODEX_WIRE_API", "responses"),
            skills=Path(env["LOOPX_SHARED_SKILLS"]) if execution.uses_loopx else None,
            web_search=env.get("LOOPX_WEB_SEARCH", "disabled"),
            model_catalog=(
                Path(env["LOOPX_MODEL_CATALOG"]) if env.get("LOOPX_MODEL_CATALOG") else None
            ),
            claim_ttl_seconds=claim_ttl_seconds,
        )
        native_hook_args = ()
        if execution.official_stop_hook:
            from benchmark.runtime.native_hooks import prepare_official_stop_hook

            worker_remaining = (
                None if official_worker_deadline is None else official_worker_deadline - time.time()
            )
            remaining, phase_limited = _phase_timeout(worker_remaining, phase_work_deadline)
            hook_started = time.monotonic()
            try:
                native_hook_args = prepare_official_stop_hook(
                    env, home,
                    deadline=None if remaining is None else time.monotonic() + remaining,
                    mode=execution.official_stop_hook_mode,
                )
            except subprocess.TimeoutExpired:
                receipt["host_invoked"] = False
                if phase_limited:
                    receipt["budget_exhausted"] = True
                raise
            finally:
                hook_prepare_seconds += max(0.0, time.monotonic() - hook_started)
            receipt["official_stop_hook_verified"] = True
        if execution.mode == "heartbeat":
            # Checkpoint capture needs the LoopX control plane, which only
            # heartbeat workers stage; other modes must not import it.
            from benchmark.runtime.checkpoint_wake import CheckpointWake

            checkpoint_wake = wake_context.enter_context(CheckpointWake(env, receipt))
        else:
            checkpoint_wake = _InertCheckpointWake()
        if execution.context_delivery != "off":
            from benchmark.runtime.context_delivery import prepare_context_delivery

            context_hook_started = time.monotonic()
            try:
                context_env = dict(env)
                prepare_context_delivery(context_env, home)
                env.update(context_env)
                receipt["context_transport"] = {"available": True}
            except Exception as exc:
                # Optional presentation cannot block an otherwise admitted
                # trial. Unavailable native hooks keep ordinary full IO.
                env.pop("LOOPX_CODEX_CONTEXT_DIR", None)
                env.pop("LOOPX_CODEX_CONTEXT_TRUST_ARGS", None)
                env["LOOPX_CONTEXT_DELIVERY"] = "off"
                receipt["context_transport"] = {"available": False, **_error_tail(exc)}
            finally:
                hook_prepare_seconds += max(0.0, time.monotonic() - context_hook_started)
        body = "Finish the task."
        if stage == "plan":
            from benchmark.runtime.planning import render_planning_prompt, task_plan_packet

            planning_before = task_plan_packet(env, loopx_command(env))
            body = render_planning_prompt(planning_before, env)
            (wake / "planning-input.json").write_text(body, encoding="utf-8")
            (wake / "planning-schema.json").write_text(json.dumps(planning_before["result_schema"]))
        elif execution.mode == "plain":
            body = Path(env["LOOPX_TASK_DOC"]).read_text(encoding="utf-8")
            if execution.official_stop_hook_mode == "todo_checklist":
                from benchmark.runtime.native_hooks import baseline_todo_instructions, baseline_todo_path

                body += baseline_todo_instructions(baseline_todo_path(home).resolve())
        session_wake = None
        fresh_context_prefix = ""
        resumed_session_id = None
        if execution.mode in {"heartbeat", "turn"} and not (execution.mode == "turn" and stage == "execute"):
            from benchmark.runtime.sessions import BenchmarkSessionWake

            expected_session = env.get("LOOPX_HOST_RETRY_SESSION_ID")
            # A failed fresh wake may already have a durable native identity.
            # Retry that conversation; ordinary fresh wakes still start fresh.
            session_execution = replace(execution, context="resume") if expected_session else execution
            session_wake = BenchmarkSessionWake(env, session_execution, receipt)
            if expected_session and session_wake.session_id != expected_session:
                raise ValueError("Host retry requires its original Codex session")
            if not expected_session and session_wake.binding is not None:
                resumed_session_id = session_wake.session_id
            receipt["host_invoked"] = False
            if stage == "execute" and execution.mode == "heartbeat" and env.get("LOOPX_WARM_START"):
                from benchmark.runtime.checkpoint_session_refresh import prepare_session_refresh

                fresh_context_prefix = prepare_session_refresh(env, session_wake, wake)
                if expected_session and session_wake.session_id != expected_session:
                    raise ValueError("Host retry cannot replace its original Codex session")
                if fresh_context_prefix or session_wake.session_id != resumed_session_id:
                    resumed_session_id = None
        if stage != "plan" and execution.mode in {"heartbeat", "loopx-goal"}:
            body = fresh_context_prefix + heartbeat_body(env, turn_id, native_goal=execution.native_goal,
                decision_handoff_socket=checkpoint_wake.socket_path, resume_codex_session_id=resumed_session_id)
        if stage == "execute" and execution.mode == "heartbeat" and env.get("LOOPX_CHECKPOINT_REQUEST"):
            from benchmark.runtime.checkpoint import capture_before_replan

            # The prepared Codex exec session carries the complete read guide
            # in developer instructions, including after compaction.
            body = capture_before_replan(env, receipt, body,
                guide_in_host=not execution.native_goal and receipt.get("context_transport", {}).get("available") is True)
        if phase_work_deadline is not None and time.time() >= phase_work_deadline:
            receipt.update(ok=True, budget_exhausted=True, host_invoked=False)
            return receipt
        if official_worker_deadline is not None and time.time() >= official_worker_deadline:
            raise subprocess.TimeoutExpired(env["CODEX_BIN"], execution.timeout_seconds)
        with stderr_path.open("w") as stderr:
            if execution.native_goal and stage == "execute":
                work_started = time.monotonic()
                try:
                    run_native_goal(env, execution, body, receipt, stderr,
                                    process_evidence_path=wake / "native-process.json")
                finally:
                    work_wall_seconds += max(0.0, time.monotonic() - work_started)
            else:
                pending = {}
                created_new_pending = False
                if execution.mode == "turn" and stage == "execute":
                    from loopx.file_lock import try_exclusive_file_lock

                    lock = wake_context.enter_context(try_exclusive_file_lock(pending_path))
                    if lock is None:
                        raise RuntimeError("Another benchmark wake owns the pending Turn")
                    if turn_phase_deadline is not None and _turn_phase_work_budget_exhausted(
                        turn_phase_deadline - time.time(), turn_phase_reserve
                    ):
                        receipt.update(ok=True, budget_exhausted=True, host_invoked=False)
                        return receipt
                    had_existing_pending = pending_path.exists()
                    pending = pending_turn(pending_path, turn_id, execution, env=env)
                    receipt["turn_instance_id"] = pending["turn_instance_id"]
                    created_new_pending = not had_existing_pending

                def _abort_turn_launch_on_budget() -> dict:
                    if created_new_pending:
                        pending_path.unlink(missing_ok=True)
                        receipt.pop("turn_instance_id", None)
                    else:
                        receipt["turn_instance_id"] = pending["turn_instance_id"]
                    receipt.update(ok=True, budget_exhausted=True, host_invoked=False)
                    return receipt

                def _turn_command_for_current_execution() -> list[str]:
                    command_execution = (
                        replace(
                            execution,
                            timeout_seconds=pending["codex_role_timeout_seconds"],
                        )
                        if codex_controller_worker_preview is not None
                        else execution
                    )
                    return turn_command(
                        env,
                        command_execution,
                        pending["turn_instance_id"],
                        pending.get("resume_turn_key"),
                        recover_instance=pending["turn_instance_id"] != turn_id,
                    )

                def _apply_turn_phase_budget(remaining_budget: float) -> list[str]:
                    nonlocal execution, phase_selected_turn_timeout
                    turn_work_budget = remaining_budget - turn_phase_reserve
                    phase_selected_turn_timeout = (
                        initial_turn_timeout is None
                        or turn_work_budget <= initial_turn_timeout
                    )
                    execution = replace(
                        execution,
                        timeout_seconds=(
                            turn_work_budget
                            if initial_turn_timeout is None
                            else min(initial_turn_timeout, turn_work_budget)
                        ),
                    )
                    return _turn_command_for_current_execution()

                with stdout_path.open("w") as stdout:
                    command = None
                    if execution.mode == "turn" and stage == "execute":
                        if turn_phase_deadline is not None:
                            remaining_at_dispatch = turn_phase_deadline - time.time()
                            if _turn_phase_work_budget_exhausted(
                                remaining_at_dispatch, turn_phase_reserve
                            ):
                                return _abort_turn_launch_on_budget()
                            command = _apply_turn_phase_budget(remaining_at_dispatch)
                        else:
                            command = _turn_command_for_current_execution()
                        receipt["turn_instance_id"] = pending["turn_instance_id"]
                    else:
                        command = native_command(
                            env, execution, stage, wake, session_wake, native_hook_args=native_hook_args
                        )
                    allowance = 150 if execution.mode == "turn" and stage == "execute" else 0
                    if stage == "plan":
                        # Planning and execution consume the same phase budget.
                        phase_end = env.get("LOOPX_PHASE_DEADLINE_EPOCH")
                        timeout = (max(0, float(phase_end) - time.time())
                                   if phase_end else execution.timeout_seconds)
                    else:
                        timeout = execution.timeout_seconds
                        if execution.official_stop_hook:
                            timeout = (None if official_worker_deadline is None
                                       else max(0, official_worker_deadline - time.time()))
                        elif timeout is not None:
                            timeout += allowance
                    if checkpoint_wake.listener is not None:
                        timeout, phase_limited = _phase_timeout(timeout, phase_work_deadline)
                        work_started = time.monotonic()
                        try:
                            receipt["return_code"] = checkpoint_wake.run(
                                execution, body, wake, session_wake, stdout, stderr, timeout,
                                phase_limited=phase_limited)
                        finally:
                            work_wall_seconds += max(0.0, time.monotonic() - work_started)
                        receipt["ok"] = receipt["return_code"] == 0
                    else:
                        def _turn_before_popen_guard() -> list[str]:
                            nonlocal timeout
                            remaining_at_popen = turn_phase_deadline - time.time()
                            if _turn_phase_work_budget_exhausted(
                                remaining_at_popen, turn_phase_reserve
                            ):
                                raise _TurnLaunchBudgetExhausted()
                            rebuilt_command = _apply_turn_phase_budget(remaining_at_popen)
                            timeout = execution.timeout_seconds + allowance
                            return rebuilt_command

                        work_started = time.monotonic()
                        try:
                            try:
                                with native_child_process(command, env=env, stdout=stdout, stderr=stderr,
                                        session_wake=session_wake, receipt=receipt, wake=wake,
                                        timeout=timeout,
                                        **({"before_popen_guard": _turn_before_popen_guard}
                                           if execution.mode == "turn" and stage == "execute" and turn_phase_deadline is not None
                                           else {})) as process:
                                    if session_wake is not None:
                                        receipt["host_invoked"] = True
                                    timeout, phase_limited = _phase_timeout(timeout, phase_work_deadline)
                                    try:
                                        process.communicate(input=body, timeout=timeout)
                                    except subprocess.TimeoutExpired:
                                        # This specific wait selected the phase cap. A
                                        # renderer/provider/independent timeout is not it.
                                        if phase_limited and execution.mode != "turn":
                                            receipt["budget_exhausted"] = True
                                        raise
                                    receipt["return_code"] = process.returncode
                                    receipt["ok"] = process.returncode == 0
                            except _TurnLaunchBudgetExhausted:
                                return _abort_turn_launch_on_budget()
                        finally:
                            work_wall_seconds += max(0.0, time.monotonic() - work_started)
                if stage == "plan" and receipt["ok"]:
                    from benchmark.runtime.planning import (
                        parse_planning_result_payload,
                        task_plan_packet,
                        validate_plan_readback,
                    )

                    result = parse_planning_result_payload(
                        (wake / "planning-result.json").read_text(encoding="utf-8")
                    )
                    receipt["planning"] = validate_plan_readback(
                        result, planning_before, task_plan_packet(env, loopx_command(env)),
                    )
                    target = Path(env["LOOPX_PLANNING_RESULT"])
                    temporary = target.with_suffix(".tmp")
                    temporary.write_text(json.dumps(receipt["planning"]))
                    temporary.replace(target)
                elif execution.mode == "turn" and stage == "execute":
                    raw_stdout = stdout_path.read_text(encoding="utf-8", errors="replace")
                    try:
                        result = read_json(raw_stdout)
                    except (ValueError, json.JSONDecodeError) as exc:
                        stderr_tail = (
                            " ".join(
                                stderr_path.read_text(encoding="utf-8", errors="replace").split()
                            )[-300:]
                            if stderr_path.is_file()
                            else ""
                        )
                        stdout_tail = " ".join(raw_stdout.split())[-200:]
                        raise RuntimeError(
                            "Turn CLI returned non-JSON output "
                            f"(returncode={receipt.get('return_code')}, "
                            f"stdout={stdout_tail!r}, stderr={stderr_tail!r})"
                        ) from exc
                    receipt["turn_execution"] = result
                    receipt["ok"] = receipt["ok"] and result.get("ok") is True
                    had_resume_key = bool(pending.get("resume_turn_key"))
                    effects = result.get("effects") if isinstance(result.get("effects"), Mapping) else {}
                    validation = result.get("validation") if isinstance(result.get("validation"), Mapping) else {}
                    frozen_postcondition_failed = (
                        had_resume_key
                        and result.get("result_kind") == "validation_failed"
                        and result.get("validation_stage") == "task_postcondition"
                        and effects.get("host_invoked") is False
                        and validation.get("status") == "failed"
                    )
                    journal_obs = (
                        result.get("journal_observation")
                        if isinstance(result.get("journal_observation"), Mapping)
                        else {}
                    )
                    recovery_section = (
                        result.get("recovery")
                        if isinstance(result.get("recovery"), Mapping)
                        else {}
                    )
                    recovery_decision = (
                        journal_obs.get("recovery_decision")
                        if isinstance(journal_obs.get("recovery_decision"), Mapping)
                        else (
                            result.get("recovery_decision")
                            if isinstance(result.get("recovery_decision"), Mapping)
                            else (
                                recovery_section.get("planned")
                                if isinstance(recovery_section.get("planned"), Mapping)
                                else {}
                            )
                        )
                    )
                    frozen_writeback_failed = had_resume_key and (
                        (
                            effects.get("host_invoked") is False
                            and result.get("result_kind") == "writeback_failed"
                        )
                        or (
                            effects.get("host_invoked") in (False, None)
                            and result.get("error_code") == "refresh_task_lease_unavailable"
                            and recovery_decision.get("resume_from") == "durable_writeback"
                            and recovery_decision.get("reinvoke_host") is False
                        )
                    )
                    if receipt["ok"]:
                        pending_path.unlink()
                    elif _is_predispatch_superseded_turn_rejection(result):
                        pending_path.unlink(missing_ok=True)
                        receipt["pending_turn_retired_reason"] = str(result["error_code"])
                    elif frozen_postcondition_failed:
                        if recovery_decision.get("can_continue") is False:
                            pending_path.unlink(missing_ok=True)
                            receipt["pending_turn_retired_reason"] = "frozen_task_postcondition_failed"
                        else:
                            # Preserve the original Turn while signaling an unattended
                            # scheduler stop so identical retries do not spin.
                            from loopx.control_plane.runtime.document_io import (
                                atomic_write_private_json,
                            )

                            pending["resume_turn_key"] = (
                                result.get("resume_turn_key") or pending["resume_turn_key"]
                            )
                            pending["frozen_postcondition_failures"] = (
                                int(pending.get("frozen_postcondition_failures") or 0) + 1
                            )
                            atomic_write_private_json(pending_path, pending)
                            receipt["frozen_postcondition_paused"] = True
                    elif frozen_writeback_failed:
                        pending_path.unlink(missing_ok=True)
                        receipt["pending_turn_retired_reason"] = "frozen_writeback_failed"
                    elif result.get("resume_turn_key"):
                        # Product recovery owns eligibility and retry limits.
                        # Never disguise a failed transaction as a fresh Turn.
                        pending["resume_turn_key"] = result["resume_turn_key"]
                        from loopx.control_plane.runtime.document_io import atomic_write_private_json

                        atomic_write_private_json(pending_path, pending)
                    effects = result.get("effects")
                    # The phase chose the actual CLI timeout at dispatch. Core
                    # reserves closeout time within that timeout, so use its
                    # supervised Host result instead of the outer wall clock.
                    if (
                        not receipt["ok"]
                        and phase_selected_turn_timeout
                        and result.get("result_kind") == "host_failure"
                        and result.get("reason") == "codex_cli_timeout"
                        and result.get("replayed") is False
                        and isinstance(effects, Mapping)
                        and effects.get("host_invoked") is True
                    ):
                        raw_host_failure = result.get("host_failure")
                        normalized_failure: Mapping[str, object] | None = None
                        if isinstance(raw_host_failure, Mapping):
                            try:
                                from loopx.control_plane.turn_driver.host_failure import (
                                    normalize_host_failure_record,
                                )

                                normalized_failure = normalize_host_failure_record(raw_host_failure)
                            except (TypeError, ValueError):
                                normalized_failure = None
                        if normalized_failure is not None and normalized_failure.get("kind") == "executor_timeout":
                            receipt["budget_exhausted"] = True
    except subprocess.TimeoutExpired:
        receipt["ok"] = False
        receipt["timed_out"] = True
        if (
            execution.mode == "turn"
            and stage == "execute"
            and pending.get("turn_instance_id")
            and not pending.get("resume_turn_key")
        ):
            try:
                from loopx.control_plane.runtime.document_io import (
                    atomic_write_private_json,
                )
                from loopx.control_plane.turn_driver.journal_store import (
                    find_loopx_turn_key_by_instance,
                )

                recovered_key = find_loopx_turn_key_by_instance(
                    Path(env["LOOPX_RUNTIME_ROOT"]),
                    goal_id=env["LOOPX_GOAL_ID"],
                    agent_id=env["LOOPX_AGENT_ID"],
                    turn_instance_id=str(pending["turn_instance_id"]),
                )
                if recovered_key:
                    pending["resume_turn_key"] = recovered_key
                    atomic_write_private_json(pending_path, pending)
            except Exception:
                pass
    except BaseException as exc:
        receipt["ok"] = False
        receipt.update(_error_tail(exc))
        raise
    finally:
        wake_context.close()
        try:
            if session_wake is not None and receipt.get("host_invoked") is True:
                session_wake.observe(stdout_path)
        except BaseException as exc:
            receipt.update(ok=False, **_error_tail(exc))
            raise
        finally:
            if env.get("LOOPX_CHECKPOINT_REQUEST"):
                from benchmark.runtime.checkpoint import capture_after_wake

                capture_after_wake(env, receipt)
            if (home / "sessions").is_dir():
                # One authoritative copy; resumed prefixes are never double counted.
                shutil.copytree(
                    home / "sessions", log_root.parent / "sessions", dirs_exist_ok=True
                )
            if (execution.mode == "heartbeat" and stage == "execute"
                    and not receipt["ok"] and not receipt.get("budget_exhausted")):
                try:
                    receipt["host_failure"] = heartbeat_host_failure(wake, receipt)
                except Exception as exc:
                    receipt["host_failure_record_error"] = (
                        f"{type(exc).__name__}: {str(exc)[:300]}"
                    )
            total_elapsed = max(0.0, time.monotonic() - wake_started)
            control_overhead_seconds = max(hook_prepare_seconds, total_elapsed - work_wall_seconds)
            receipt.update(
                summarize_control_telemetry(
                    hook_prepare_seconds=hook_prepare_seconds,
                    control_overhead_seconds=control_overhead_seconds,
                    work_wall_seconds=work_wall_seconds,
                )
            )
            (wake / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--codex-controller-worker-preview", metavar="SUBDIR",
        help="Forward the scoped preview to the product Turn on this execution wake.")
    args = parser.parse_args(argv)

    def cancelled(signum, frame):
        raise KeyboardInterrupt("worker cancelled")

    signal.signal(signal.SIGTERM, cancelled)
    if (os.name == "posix" and os.environ.get("LOOPX_CHECKPOINT_REQUEST")
            and os.environ.get("LOOPX_EXECUTION_MODE", "heartbeat") == "heartbeat"):
        # This entrypoint owns one disposable worker process. Its native Host
        # and tools inherit the soft limit; the parent launcher and hard limit
        # stay unchanged. Crash memory is not a resumable file participant.
        import resource

        _, hard = resource.getrlimit(resource.RLIMIT_CORE)
        resource.setrlimit(resource.RLIMIT_CORE, (0, hard))
    options = {}
    if args.codex_controller_worker_preview is not None:
        options["codex_controller_worker_preview"] = args.codex_controller_worker_preview
    receipt = run_once(dict(os.environ), **options)
    print(json.dumps(receipt))
    if receipt.get("native_goal_outcome") == "cancelled":
        return 130
    if ((receipt.get("budget_exhausted") or receipt.get("frozen_postcondition_paused"))
            and receipt["mode"] in {"heartbeat", "turn"}):
        from benchmark.runtime.scheduler import BUDGET_EXHAUSTED_EXIT_CODE

        return BUDGET_EXHAUSTED_EXIT_CODE
    return 124 if receipt["timed_out"] else (0 if receipt["ok"] else 1)


if __name__ == "__main__":
    raise SystemExit(main())
