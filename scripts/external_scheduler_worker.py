#!/usr/bin/env python3
"""Scheduler-hint-aware external worker for generic visible CLI loops.

This is a `shell_worker` connector (cron/launchd/service timer). It does NOT
replace the host TUI. On every tick it asks LoopX whether the registered agent
should run, projects a one-line public-safe status, and either:

  * observe-only (default): sleeps until the scheduler hint says to re-check;
  * with --wake-cmd: runs when the interaction contract requires an agent attempt
    (legacy packets without that contract use the strict should_run boolean).

The generic CLI scheduler hint carries only the *initial* interval plus a
progression ladder and an unchanged-poll limit. Unlike codex-app's stateful
host backoff, the local progression index is not persisted server-side, so this
worker tracks consecutive unchanged polls in a small state file and advances
through the ladder exactly as a visible TUI loop would.

No raw transcripts, task text, credentials, or local absolute project paths are
emitted. The status line is the liveness signal.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import math
import os
import shlex
import signal
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.extensions.process_runtime import (  # noqa: E402
    CappedProcessResult,
    run_capped_process,
)
from loopx.file_lock import try_exclusive_file_lock, write_json_atomic  # noqa: E402
from loopx.paths import global_registry_path  # noqa: E402
from loopx.control_plane.goals.goal_ref_validation import exact_goal_ref  # noqa: E402
from loopx.control_plane.quota.effective_action import EffectiveAction  # noqa: E402
from loopx.control_plane.quota.effect_program import SettlementIdentity  # noqa: E402
from loopx.control_plane.quota.settlement import read_heartbeat_settlement  # noqa: E402
from loopx.control_plane.todos.contract import (  # noqa: E402
    normalize_todo_claimed_by,
    normalize_todo_replan_obligation_id,
)
from loopx.control_plane.turn_driver.journal_store import (  # noqa: E402
    TURN_KEY_RE,
    load_turn_journal,
    turn_journal_path,
)
from loopx.control_plane.turn_driver.turn_journal_runtime import (  # noqa: E402
    interpret_turn_journal_projection,
)

SCHEDULER_DETAIL_KEY = "local_scheduler"
LOCAL_SCHEDULER_STOP_DIRECTIVE = "stop"
PROCESS_OUTPUT_LIMIT_BYTES = 1_000_000
HOST_LOCK_OPERATION = "external_worker_host"


@dataclass(frozen=True)
class TickDecision:
    should_run: bool
    action: str
    cadence_class: str
    reason: str
    interval_minutes: int
    progression: tuple[int, ...]
    unchanged_limit: int | None
    after_limit: str
    final_probe_enabled: bool
    final_probe_action: str
    reset_token: str
    terminal: bool
    recheck_after_seconds: int | None = None


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _extract_local_scheduler(payload: dict[str, Any]) -> dict[str, Any]:
    hint = _mapping(payload.get("scheduler_hint"))
    detail = _mapping(hint.get("cold_path_detail"))
    local = _mapping(detail.get(SCHEDULER_DETAIL_KEY))
    if local:
        return local
    # Without --include-detail scheduler only the hot-path limit strings are
    # present; fail closed instead of inventing a cadence.
    raise ValueError(
        "scheduler_hint.cold_path_detail.local_scheduler missing; "
        "run quota should-run with --include-detail scheduler"
    )


def _extract_reset_token(payload: dict[str, Any]) -> str:
    reset_policy = _mapping(_mapping(payload.get("scheduler_hint")).get("reset_policy"))
    return str(reset_policy.get("reset_token") or "").strip()


def _local_scheduler_directive(hint: dict[str, Any]) -> str:
    unchanged_poll = _mapping(hint.get("unchanged_poll"))
    return str(unchanged_poll.get(SCHEDULER_DETAIL_KEY) or "").strip()


def parse_tick(payload: dict[str, Any]) -> TickDecision:
    hint = _mapping(payload.get("scheduler_hint"))
    action = str(hint.get("action") or "").strip()
    cadence_class = str(hint.get("cadence_class") or "").strip()
    reason = str(hint.get("reason") or payload.get("state") or "").strip()
    if _local_scheduler_directive(hint) == LOCAL_SCHEDULER_STOP_DIRECTIVE:
        # Terminal packets intentionally omit cold-path cadence detail: no
        # further wake is legal, so an interval cannot affect the decision.
        # The producer-owned directive covers every stop action without a
        # second consumer-side action vocabulary.
        return TickDecision(
            should_run=False,
            action=action,
            cadence_class=cadence_class,
            reason=reason,
            interval_minutes=1,
            progression=(1,),
            unchanged_limit=None,
            after_limit="stop_tick_loop",
            final_probe_enabled=False,
            final_probe_action="",
            reset_token=_extract_reset_token(payload),
            terminal=True,
        )
    # The final interaction contract owns wake permission. Raw should_run is
    # advisory: it can remain true during quiet waits or false for required
    # repair. Consume the existing projection without reclassifying its mode.
    # A present but malformed contract must never fall back to legacy admission.
    # The terminal directive above still wins over malformed admission values.
    if payload.get("ok") is False:
        raise ValueError("quota decision failed; refusing model wake")
    if "interaction_contract" in payload:
        contract = _mapping(payload["interaction_contract"])
        should_run = _mapping(contract.get("agent_channel")).get("must_attempt")
        admission_field = "interaction_contract.agent_channel.must_attempt"
    else:
        should_run = payload.get("should_run")
        admission_field = "quota should_run"
    if not isinstance(should_run, bool):
        raise ValueError(f"{admission_field} must be a boolean; refusing model wake")
    local = _extract_local_scheduler(payload)

    recheck = local.get("recheck_after_seconds")
    if recheck is not None and (type(recheck) is not int or recheck <= 0):
        raise ValueError("local_scheduler.recheck_after_seconds must be a positive integer")

    progression_values = local.get("example_progression_minutes")
    progression: tuple[int, ...] = ()
    if isinstance(progression_values, (list, tuple)):
        progression = tuple(
            max(1, int(value)) for value in progression_values if str(value).strip()
        )
    initial = max(1, int(local.get("recommended_interval_minutes") or 1))
    if not progression:
        progression = (initial,)

    unchanged_limit_raw = local.get("unchanged_poll_limit")
    unchanged_limit = (
        int(unchanged_limit_raw)
        if unchanged_limit_raw is not None and str(unchanged_limit_raw).strip()
        else None
    )
    after_limit = str(local.get("after_limit") or "continue").strip() or "continue"
    final_probe = _mapping(local.get("final_quota_replan_check"))
    if (
        unchanged_limit is not None
        and after_limit == "stop_tick_loop"
        and (
            final_probe.get("enabled") is not True
            or final_probe.get("action") != "rerun_quota_should_run_once"
        )
    ):
        raise ValueError(
            "stop_tick_loop requires final_quota_replan_check "
            "action rerun_quota_should_run_once"
        )

    return TickDecision(
        should_run=should_run,
        action=action,
        cadence_class=cadence_class,
        reason=reason,
        interval_minutes=initial,
        progression=progression,
        unchanged_limit=unchanged_limit,
        after_limit=after_limit,
        final_probe_enabled=bool(final_probe.get("enabled")),
        final_probe_action=str(final_probe.get("action") or "").strip(),
        reset_token=_extract_reset_token(payload),
        terminal=False,
        recheck_after_seconds=recheck,
    )


def run_quota_should_run(
    command_prefix: Sequence[str],
    *,
    timeout_seconds: float,
) -> dict[str, Any]:
    completed = run_capped_process(
        list(command_prefix),
        stdin=b"",
        timeout_seconds=max(0.01, timeout_seconds),
        output_limit_bytes=PROCESS_OUTPUT_LIMIT_BYTES,
    )
    if completed.failure_kind is not None:
        raise RuntimeError(f"quota should-run failed: {completed.failure_kind}")
    if completed.returncode != 0:
        raise RuntimeError(f"quota should-run exited {completed.returncode}")
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"quota should-run returned invalid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("quota should-run returned a non-object payload")
    return payload


def _load_state(path: Path | None, *, strict: bool = False) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("worker state unreadable; recover the original state before waking") from exc
    if not isinstance(raw, dict):
        raise ValueError("worker state must be an object")
    count = raw.get("unchanged_count", 0)
    if type(count) is not int or count < 0:
        raise ValueError("worker unchanged_count must be a non-negative integer")
    attempts = raw.get("replan_attempts", [])
    if not isinstance(attempts, list):
        raise ValueError("worker replan_attempts must be a list")
    for attempt in attempts:
        if (not isinstance(attempt, dict) or not isinstance(attempt.get("status"), str)
                or attempt["status"] not in {"started", "returned", "unknown", "turn_retryable"}):
            raise ValueError("worker replan attempt is invalid; recover the original work")
        _attempt_scope(attempt)
        if not normalize_todo_replan_obligation_id(attempt.get("obligation_id")):
            raise ValueError("worker replan attempt is missing its original obligation")
        if attempt["status"] == "turn_retryable":
            turn_key = attempt.get("resume_turn_key")
            if not isinstance(turn_key, str) or not TURN_KEY_RE.fullmatch(turn_key):
                raise ValueError("worker retryable Turn replan attempt is missing resume_turn_key")
        if attempt.get("settlement_identity") is not None:
            _attempt_settlement_identity(attempt)
    return raw


def _default_state_path(args: argparse.Namespace) -> Path:
    configured_root = str(os.environ.get("XDG_STATE_HOME") or "").strip()
    state_root = (
        Path(configured_root).expanduser()
        if configured_root
        else Path.home() / ".local" / "state"
    )
    if not state_root.is_absolute():
        state_root = Path.home() / ".local" / "state"
    identity = json.dumps(
        {
            "registry": str(args.registry),
            "goal_id": str(args.goal_id),
            "agent_id": normalize_todo_claimed_by(args.agent_id) or str(args.agent_id),
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    filename = sha256(identity).hexdigest()[:24] + ".json"
    return state_root / "loopx" / "external-worker" / filename


def resolve_state_path(args: argparse.Namespace) -> Path:
    if args.state_file:
        return Path(args.state_file).expanduser()
    return _default_state_path(args)


def _save_state(path: Path | None, state: dict[str, Any], *, durable: bool = False) -> None:
    if path is None:
        return
    # Dispatch intent must survive a process crash. Reuse the atomic writer's
    # fsync and unique temporary file; a failed write cannot permit a wake.
    write_json_atomic(path, state, mode=0o600, directory_mode=0o700,
                      fsync_directory=True, indent=None, sort_keys=True)


def _attempt_scope(value: dict[str, Any]) -> dict[str, Any]:
    goal_id = value.get("goal_id")
    registry = value.get("registry")
    runtime_root = value.get("runtime_root")
    if (not isinstance(goal_id, str) or not goal_id.strip()
            or any(not isinstance(route, str) or not Path(route).is_absolute() for route in (registry, runtime_root))):
        raise ValueError("worker replan attempt is missing its original runtime, registry and Goal")
    goal_ref = None
    if value.get("goal_ref") is not None:
        ref = _mapping(value["goal_ref"])
        goal_ref = exact_goal_ref(str(ref.get("goal_id") or ""), str(ref.get("goal_instance_id") or ""))
        if goal_ref["goal_id"] != goal_id:
            raise ValueError("worker replan GoalRef does not match its original Goal")
    agent_id = value.get("agent_id")
    if not isinstance(agent_id, str) or not agent_id.strip():
        raise ValueError("worker replan attempt is missing its original agent")
    agent_id = normalize_todo_claimed_by(agent_id)
    if agent_id is None:
        raise ValueError("worker replan attempt has an invalid original agent")
    return {"registry": registry, "runtime_root": runtime_root,
            "goal_id": goal_id, "goal_ref": goal_ref, "agent_id": agent_id}


def _admission_scope(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    agent_id = _mapping(payload.get("agent_identity")).get("agent_id")
    expected_agent = normalize_todo_claimed_by(args.agent_id)
    if (not expected_agent or agent_id != expected_agent
            or payload.get("goal_id", args.goal_id) != args.goal_id):
        raise ValueError("worker scope does not match current admission")
    runtime_root = payload.get("runtime_root")
    if (not isinstance(runtime_root, str) or not Path(runtime_root).is_absolute()
            or (args.runtime_root and Path(args.runtime_root).expanduser().resolve() != Path(runtime_root).resolve())):
        raise ValueError("worker runtime does not match current admission")
    # Ordinary executable registries currently provide no exact GoalRef. Keep
    # their real alias scope; never invent a lifetime or reset it on log/id churn.
    return _attempt_scope({"registry": str(Path(args.registry).expanduser().resolve()),
                           "runtime_root": str(Path(runtime_root).resolve()),
                           "goal_id": args.goal_id, "goal_ref": payload.get("goal_ref"),
                           "agent_id": agent_id})


def _same_replan_scope(left: dict[str, Any], right: dict[str, Any]) -> bool:
    a, b = _attempt_scope(left), _attempt_scope(right)
    if any(a[key] != b[key] for key in ("registry", "runtime_root", "goal_id", "agent_id")):
        return False
    # Losing or gaining an exact identity is not proof that old work ended.
    # Only two different, positively known lifetimes can separate this route.
    return a["goal_ref"] is None or b["goal_ref"] is None or a["goal_ref"] == b["goal_ref"]


def _attempt_settlement_identity(attempt: dict[str, Any]) -> SettlementIdentity:
    try:
        identity = SettlementIdentity.from_runtime_payload(attempt["settlement_identity"])
    except (KeyError, RuntimeError) as exc:
        raise ValueError("worker original settlement identity is invalid") from exc
    if (identity.goal_id != attempt["goal_id"] or identity.agent_id != attempt["agent_id"]
            or identity.todo_id is not None or identity.replan_obligation_id != attempt["obligation_id"]):
        raise ValueError("worker original settlement identity does not match its replan")
    return identity


def _replan_attempt(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any] | None:
    if payload.get("effective_action") != EffectiveAction.AUTONOMOUS_REPLAN_REQUIRED.value:
        return None
    obligation = _mapping(payload.get("autonomous_replan_obligation"))
    # Original lifecycle settlement has its own journal and is not a new
    # research decision. Do not substitute this local retry brake for it.
    if obligation.get("resolution_mode") in {"todo_lifecycle_settlement", "receipt_bound_replan_settlement"}:
        return None
    obligation_id = normalize_todo_replan_obligation_id(obligation.get("obligation_id"))
    scope = _admission_scope(payload, args)
    if (obligation.get("required") is not True or not obligation_id
            or obligation.get("agent_id") not in {None, scope["agent_id"]}):
        raise ValueError("automatic replan requires its current Goal, agent and obligation identity")
    attempt = {**scope, "obligation_id": obligation_id}
    identity = _mapping(payload.get("heartbeat_receipt")).get("settlement_identity")
    if identity is not None:
        attempt["settlement_identity"] = identity
        _attempt_settlement_identity(attempt)
    return attempt


def _pending_replan_attempt(state: dict[str, Any], payload: dict[str, Any], args: argparse.Namespace) -> bool:
    """Unknown original effects cannot acquire another wake under a new id."""
    unresolved = [attempt for attempt in state.get("replan_attempts", [])
                  if attempt["status"] in {"started", "unknown", "turn_retryable"}]
    if not unresolved:
        return False
    # Absence of a fresh lifecycle is not evidence that the old one ended.
    scope = _admission_scope(payload, args)
    return any(_same_replan_scope(attempt, scope) for attempt in unresolved)


def _parse_turn_execution_resume_key(wake_result: CappedProcessResult) -> str | None:
    raw = getattr(wake_result, "stdout", b"")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return None
    try:
        parsed = json.loads(bytes(raw).decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    exec_payload = (
        parsed["turn_execution"]
        if isinstance(parsed.get("turn_execution"), dict)
        else parsed
    )
    if exec_payload.get("schema_version") != "loopx_turn_execution_v0":
        return None
    resume_key = exec_payload.get("resume_turn_key")
    receipt_key = _mapping(exec_payload.get("receipt")).get("turn_key")
    valid_resume = resume_key if isinstance(resume_key, str) and TURN_KEY_RE.fullmatch(resume_key) else None
    valid_receipt = receipt_key if isinstance(receipt_key, str) and TURN_KEY_RE.fullmatch(receipt_key) else None
    if valid_resume and valid_receipt and valid_resume != valid_receipt:
        return None
    return valid_resume or valid_receipt


_TURN_CONFLICTING_FLAGS = frozenset({
    "--resume-turn-key",
    "--resume-turn-instance-id",
    "--todo-id",
    "--turn-instance-id",
    "--resume-goal-id",
    "--resume-agent-id",
    "--resume-todo-id",
})


def _controlled_turn_recovery_command(wake_cmd: str, *, resume_turn_key: str) -> str | None:
    """Inject --resume-turn-key --retry-failed-turn only into simple turn run-once commands."""
    if not isinstance(wake_cmd, str) or not wake_cmd.strip() or not TURN_KEY_RE.fullmatch(resume_turn_key):
        return None
    if any(marker in wake_cmd for marker in ("\n", "\r", "`", "$(")):
        return None
    try:
        tokens = shlex.split(wake_cmd, posix=True)
        lexer = shlex.shlex(wake_cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        punct_tokens = list(lexer)
    except ValueError:
        return None
    if not tokens or punct_tokens != tokens:
        return None
    run_once_index = next(
        (idx for idx in range(len(tokens) - 1) if tokens[idx] == "turn" and tokens[idx + 1] == "run-once"),
        None,
    )
    if run_once_index is None:
        return None
    for token in tokens[run_once_index + 2 :]:
        flag = token.split("=", 1)[0]
        if flag in _TURN_CONFLICTING_FLAGS:
            return None
    recovery = list(tokens)
    recovery.extend(["--resume-turn-key", resume_turn_key])
    if "--retry-failed-turn" not in tokens:
        recovery.append("--retry-failed-turn")
    return shlex.join(recovery)


def _inspect_turn_replan_journal(
    *,
    runtime_root: str | Path,
    goal_id: str,
    agent_id: str,
    obligation_id: str,
    turn_key: str,
) -> str | None:
    if not TURN_KEY_RE.fullmatch(turn_key):
        return None
    try:
        journal = load_turn_journal(
            turn_journal_path(Path(runtime_root), goal_id=goal_id, turn_key=turn_key)
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    if not isinstance(journal, dict):
        return None
    if journal.get("goal_id") != goal_id or journal.get("turn_key") != turn_key:
        return None
    identity = _mapping(
        _mapping(_mapping(journal.get("plan")).get("transaction")).get("settlement_plan")
    ).get("identity")
    identity_map = _mapping(identity)
    if (
        identity_map.get("goal_id") != goal_id
        or identity_map.get("agent_id") != agent_id
        or identity_map.get("replan_obligation_id") != obligation_id
    ):
        return None
    try:
        inspection = interpret_turn_journal_projection(
            journal,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_key=turn_key,
            retry_failed=True,
            session_recovery_check=None,
        )
    except (OSError, RuntimeError, ValueError):
        return None
    if inspection.get("ok") is not True or inspection.get("journal_consistent") is not True:
        return None
    status = journal.get("status")
    if status == "committed":
        return "committed"
    failed_phase = _mapping(journal.get("receipt")).get("failed_phase")
    recovery_action = _mapping(inspection.get("recovery_decision")).get("action")
    if status == "failed" and failed_phase == "validation" and recovery_action == "continue":
        return "retryable"
    return None


def _turn_retry_replan(
    state: dict[str, Any], payload: dict[str, Any], args: argparse.Namespace,
) -> dict[str, Any] | None:
    """Reuse a journal-verified retryable Turn replan without bypassing holds."""
    current = _replan_attempt(payload, args)
    if current is None:
        return None
    pending = [
        attempt for attempt in state.get("replan_attempts", [])
        if attempt["status"] in {"started", "unknown", "turn_retryable"}
        and _same_replan_scope(attempt, current)
    ]
    if (
        len(pending) != 1
        or pending[0]["status"] != "turn_retryable"
        or pending[0]["obligation_id"] != current["obligation_id"]
        or _attempt_scope(pending[0]) != _attempt_scope(current)
    ):
        return None
    turn_key = pending[0].get("resume_turn_key")
    if not isinstance(turn_key, str) or _controlled_turn_recovery_command(args.wake_cmd, resume_turn_key=turn_key) is None:
        return None
    outcome = _inspect_turn_replan_journal(
        runtime_root=pending[0]["runtime_root"],
        goal_id=pending[0]["goal_id"],
        agent_id=pending[0]["agent_id"],
        obligation_id=pending[0]["obligation_id"],
        turn_key=turn_key,
    )
    return pending[0] if outcome == "retryable" else None


def _classify_wake_replan_attempt(
    attempt: dict[str, Any],
    wake_result: CappedProcessResult,
    *,
    expected_stop: bool,
    host_guard: bool,
    wake_cmd: str = "",
) -> dict[str, Any]:
    wake_rc = wake_result.returncode
    wake_failure_kind = wake_result.failure_kind
    expected_turn_key = attempt.get("resume_turn_key")
    if isinstance(expected_turn_key, str) and expected_turn_key:
        if wake_failure_kind is None:
            observed_key = _parse_turn_execution_resume_key(wake_result)
            if observed_key == expected_turn_key:
                outcome = _inspect_turn_replan_journal(
                    runtime_root=attempt["runtime_root"],
                    goal_id=attempt["goal_id"],
                    agent_id=attempt["agent_id"],
                    obligation_id=attempt["obligation_id"],
                    turn_key=expected_turn_key,
                )
                if wake_rc == 0 and outcome == "committed":
                    return {
                        "status": "returned",
                        "recovery": "turn_journal_committed",
                        "resume_turn_key": expected_turn_key,
                        "wake_rc": wake_rc,
                        "failure_kind": None,
                    }
                if (
                    wake_rc != 0
                    and not host_guard
                    and outcome == "retryable"
                    and _controlled_turn_recovery_command(wake_cmd, resume_turn_key=expected_turn_key) is not None
                ):
                    return {
                        "status": "turn_retryable",
                        "resume_turn_key": expected_turn_key,
                        "wake_rc": wake_rc,
                        "failure_kind": None,
                    }
        return {"status": "unknown", "resume_turn_key": expected_turn_key, "wake_rc": wake_rc, "failure_kind": wake_failure_kind}
    if wake_failure_kind is None and (wake_rc == 0 or expected_stop):
        return {"status": "returned", "wake_rc": wake_rc, "failure_kind": wake_failure_kind}
    if not host_guard and wake_failure_kind is None and wake_rc != 0:
        turn_key = _parse_turn_execution_resume_key(wake_result)
        if turn_key is not None:
            outcome = _inspect_turn_replan_journal(
                runtime_root=attempt["runtime_root"],
                goal_id=attempt["goal_id"],
                agent_id=attempt["agent_id"],
                obligation_id=attempt["obligation_id"],
                turn_key=turn_key,
            )
            if outcome == "committed":
                return {
                    "status": "returned",
                    "recovery": "turn_journal_committed",
                    "resume_turn_key": turn_key,
                    "wake_rc": wake_rc,
                    "failure_kind": None,
                }
            if outcome == "retryable" and _controlled_turn_recovery_command(wake_cmd, resume_turn_key=turn_key) is not None:
                return {
                    "status": "turn_retryable",
                    "resume_turn_key": turn_key,
                    "wake_rc": wake_rc,
                    "failure_kind": None,
                }
            return {"status": "unknown", "resume_turn_key": turn_key, "wake_rc": wake_rc, "failure_kind": None}
    return {"status": "unknown", "wake_rc": wake_rc, "failure_kind": wake_failure_kind}


def _host_retry_replan(state: dict[str, Any], payload: dict[str, Any],
                       args: argparse.Namespace, prior: dict[str, Any]) -> dict[str, Any] | None:
    """Reuse a dispatch-bound replan only after the Host retry gate admits it.

    A native session alone cannot associate a transport failure with an older
    semantic attempt. Legacy/unbound or ambiguous attempts retain their hold.
    This does not acknowledge the obligation or settle its original effects.
    """
    obligation = prior.get("replan_obligation_id")
    current = _replan_attempt(payload, args)
    if not obligation or current is None or current["obligation_id"] != obligation:
        return None
    pending = [attempt for attempt in state.get("replan_attempts", [])
               if attempt["status"] in {"started", "unknown"}
               and _same_replan_scope(attempt, current)]
    if (len(pending) != 1 or pending[0]["status"] != "unknown"
            or pending[0]["obligation_id"] != obligation
            or _attempt_scope(pending[0]) != _attempt_scope(current)):
        return None
    return pending[0]


def _read_resolved_replan_attempts(
    state: dict[str, Any], payload: dict[str, Any], args: argparse.Namespace,
    prior: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Only the original settlement owner can resolve a known lost response.

    An opaque unbound shell command has no such proof. Leave it visibly unknown
    instead of inferring a Turn from the latest row or dispatching a new command.
    Return only attempts verified by this read, not historical local markers.
    """
    retry_obligation = (prior or {}).get("replan_obligation_id")
    # Recheck a saved recovery marker after restart: local transport state is
    # not a substitute for the original canonical settlement proof.
    candidates = [attempt for attempt in state.get("replan_attempts", [])
                  if attempt.get("settlement_identity") and (
                      attempt["status"] in {"started", "unknown"}
                      or (retry_obligation == attempt["obligation_id"]
                          and attempt.get("recovery") == "original_settlement_verified"))]
    turn_candidates = [
        attempt for attempt in state.get("replan_attempts", [])
        if not attempt.get("settlement_identity")
        and attempt["status"] in {"started", "unknown", "turn_retryable"}
        and isinstance(attempt.get("resume_turn_key"), str)
    ]
    if not candidates and not turn_candidates:
        return []
    scope = _admission_scope(payload, args)
    resolved: list[dict[str, Any]] = []
    for attempt in candidates:
        if not _same_replan_scope(attempt, scope):
            continue
        original = _attempt_settlement_identity(attempt)
        try:
            readback = read_heartbeat_settlement(
                Path(attempt["runtime_root"]), goal_id=original.goal_id, agent_id=original.agent_id, todo_id=None,
                turn_instance_id=original.turn_instance_id, replan_obligation_id=original.replan_obligation_id,
                resolve_original_binding=True, registry_path=Path(attempt["registry"]), goal_ref=attempt.get("goal_ref"))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("original settlement readback unavailable; preserve the attempt and repair its source") from exc
        if (readback is not None and readback.identity.failure is None
                and readback.identity.value is not None and readback.identity.value.as_dict() == original.as_dict()
                and readback.replay_phase == "settled" and readback.settlement.failure is None
                and readback.settlement.value is not None):
            attempt.update(status="returned", recovery="original_settlement_verified")
            resolved.append(attempt)
    for attempt in turn_candidates:
        if not _same_replan_scope(attempt, scope):
            continue
        if _inspect_turn_replan_journal(
            runtime_root=attempt["runtime_root"],
            goal_id=attempt["goal_id"],
            agent_id=attempt["agent_id"],
            obligation_id=attempt["obligation_id"],
            turn_key=attempt["resume_turn_key"],
        ) == "committed":
            attempt.update(status="returned", recovery="turn_journal_committed")
            resolved.append(attempt)
    return resolved


def _observe_worker_replan(
    payload: dict[str, Any], args: argparse.Namespace,
    attempt: dict[str, Any] | None, status: str | None,
) -> None:
    """Publish the driver's observation through its existing poll receipt.

    This is readback only. Admission and original-result recovery never read
    this receipt, and failure to publish cannot erase the durable attempt.
    """
    from loopx.agent_registry import load_goal_from_registry
    from loopx.control_plane.goals.path_resolution import resolve_goal_local_path
    from loopx.control_plane.quota.host_poll_receipts import record_host_poll_receipt

    try:
        registry = Path(args.registry).expanduser().resolve()
        goal = load_goal_from_registry(registry, args.goal_id)
        if goal is None:
            return
        state_path = resolve_goal_local_path(goal.get("state_file"), goal, fallback_base=registry.parent)
        observation = None
        if attempt is not None:
            identity = _mapping(attempt.get("settlement_identity"))
            observation = {
                "status": status, "obligation_id": attempt["obligation_id"],
                "turn_instance_id": identity.get("turn_instance_id"),
                "runtime_root": attempt["runtime_root"],
                "registry_goal_digest": attempt.get("registry_goal_digest"),
            }
            if "source_goal_observation_digest" in attempt:
                observation["source_goal_observation_digest"] = attempt["source_goal_observation_digest"]
            else:
                # Older attempts bound only the selected registry view. Add
                # source association only while that original view still
                # matches; never rebind an old outcome to changed work.
                current = _worker_goal_observation_digests(args)
                if current.get("registry_goal_digest") and current["registry_goal_digest"] == attempt.get("registry_goal_digest"):
                    observation["source_goal_observation_digest"] = current["source_goal_observation_digest"]
        record_host_poll_receipt(goal, state_path, agent_id=normalize_todo_claimed_by(args.agent_id),
                                 decision=payload, worker_observation=observation)
    except (OSError, RuntimeError, TypeError, ValueError):
        _log("status=worker_observation_unavailable next=inspect_original_worker_state")


def _worker_goal_observation_digests(args: argparse.Namespace) -> dict[str, str | None]:
    """Capture an observation witness before dispatch, never an admission."""
    from loopx.agent_registry import load_goal_from_registry
    from loopx.history import goal_registry_digest, host_worker_goal_observation_digest

    result: dict[str, str | None] = {"registry_goal_digest": None, "source_goal_observation_digest": None}
    try:
        registry = Path(args.registry).expanduser().resolve()
        goal = load_goal_from_registry(registry, args.goal_id)
        if goal is not None:
            result.update(registry_goal_digest=goal_registry_digest(goal),
                          source_goal_observation_digest=host_worker_goal_observation_digest(goal, registry_path=registry))
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return result


def _host_pending_path(state_path: Path) -> Path:
    return state_path.with_name(f"{state_path.name}.host-attempt")


def _decode_host_pending(raw: str | bytes, *, exact: bool = False) -> bool | None:
    """Read the Boolean witness; archived evidence requires its exact shape."""
    try:
        value = json.loads(raw)
    except (UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict) or (exact and set(value) != {"pending"}):
        return None
    pending = value.get("pending")
    return pending if isinstance(pending, bool) else None


def _host_pending(state_path: Path) -> bool | None:
    """Independent local IO witness: absent/resolved, pending, or unreadable."""
    path = _host_pending_path(state_path)
    if path.is_symlink():
        return None
    try:
        return _decode_host_pending(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, UnicodeError):
        return None


def _save_host_pending(state_path: Path, pending: bool) -> None:
    _save_state(_host_pending_path(state_path), {"pending": pending}, durable=True)


def _legacy_host_lock(state_path: Path) -> bool:
    from loopx.file_lock import lock_holder_liveness

    # Capture only compatibility metadata before our mutex replaces it. PID
    # liveness never grants dispatch; read primary state under the current lock.
    _, holder = lock_holder_liveness(state_path)
    return holder.get("operation") == HOST_LOCK_OPERATION


def select_interval(
    decision: TickDecision,
    *,
    unchanged_count: int,
) -> tuple[int, str]:
    if decision.should_run:
        return decision.interval_minutes, "active"
    index = min(max(0, unchanged_count), len(decision.progression) - 1)
    return decision.progression[index], f"unchanged#{index + 1}"


def _log(line: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} {line}", flush=True)


def _disable_core_dumps() -> None:
    """Keep crashed child runtimes from spilling multi-GB core files into /tmp."""
    if os.name != "posix":
        return
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_CORE)
    if soft != 0:
        resource.setrlimit(resource.RLIMIT_CORE, (0, hard))


def _wake_stderr_tail(result: CappedProcessResult, *, limit: int = 400) -> str:
    raw = getattr(result, "stderr", b"")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return ""
    collapsed = " ".join(bytes(raw).decode("utf-8", errors="replace").split())
    return collapsed[-limit:] if collapsed else ""


def _shell_argv(command: str) -> list[str]:
    if os.name == "nt":  # pragma: no cover - exercised on Windows hosts.
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    return ["/bin/sh", "-c", command]


def _run_wake(command: str, *, timeout_seconds: float | None,
              environment: dict[str, str] | None = None) -> CappedProcessResult:
    return run_capped_process(
        _shell_argv(command),
        stdin=b"",
        timeout_seconds=None if timeout_seconds is None else max(0.01, timeout_seconds),
        output_limit_bytes=PROCESS_OUTPUT_LIMIT_BYTES,
        termination_grace_seconds=10,
        env=environment,
    )


def _host_scope(args: argparse.Namespace) -> str:
    """Private transport scope; Todo/reset-token changes cannot reset a failure."""
    source = [str(Path(args.registry).expanduser().resolve()), args.runtime_root,
              args.goal_id, args.agent_id, args.wake_cmd, getattr(args, "wake_stop_exit_code", None),
              *[os.environ.get(k, "") for k in ("CODEX_HOME", "MODEL_NAME",
                  "LOOPX_CODEX_HOME", "CODEX_BIN", "LOOPX_PROJECT", "CODEX_WIRE_API",
                  "LOOPX_ITERATION_CONTEXT", "LOOPX_CODEX_SANDBOX", "LOOPX_EXECUTION_MODE",
                  "REASONING_EFFORT", "OPENAI_BASE_URL", "LOOPX_EXPECTED_COMMIT",
                  "LOOPX_EXPECTED_RUNNER_COMMIT")]]
    return sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()


def _host_attempt(state: dict[str, Any], scope: str) -> dict[str, Any]:
    """Validate local IO state; retry kinds/limits stay with the Host owner."""
    from loopx.control_plane.turn_driver.host_failure import normalize_host_failure_record
    from loopx.control_plane.turn_driver.codex_sessions import _valid_session_id

    if "host_attempt" not in state:
        return {}
    prior = state["host_attempt"]
    if not isinstance(prior, dict) or prior.get("scope") != scope:
        raise ValueError("Host attempt scope is unresolved")
    count = prior.get("attempt")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("Host attempt count is invalid")
    if prior.get("status") == "started":
        return prior
    if prior.get("status") == "stopped":
        code = prior.get("stop_exit_code")
        if isinstance(code, bool) or not isinstance(code, int):
            raise ValueError("Host stop result is invalid")
        return prior
    if prior.get("status") != "failed":
        raise ValueError("Host attempt status is invalid")
    failure = normalize_host_failure_record(prior.get("host_failure"))
    due = prior.get("not_before")
    if (failure["attempt"] != count or isinstance(due, bool)
            or not isinstance(due, (int, float)) or not math.isfinite(due) or due < 0):
        raise ValueError("Host attempt result is invalid")
    if prior.get("session_id") is not None and _valid_session_id(prior["session_id"]) != prior["session_id"]:
        raise ValueError("Host attempt session is invalid")
    return prior


def _host_result(result: CappedProcessResult, attempt: dict[str, Any], now: float) -> dict[str, Any] | None:
    """Decode native IO; the typed owner qualifies success and same-session failure."""
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.turn_driver.codex_sessions import _valid_session_id
    from loopx.control_plane.turn_driver.host_failure import (
        normalize_host_failure_record,
    )

    try:
        receipt = json.loads(result.stdout)
        if not isinstance(receipt, dict):
            raise ValueError("not an object")
    except (ValueError, UnicodeError):
        receipt = {}
    session = _mapping(receipt.get("session"))
    candidate = session.get("session_id")
    session_id = (_valid_session_id(candidate)
                  if session.get("binding_scope") == "agent" and isinstance(candidate, str) else None)
    if session_id != candidate:
        session_id = None
    # Native record decoding retains the existing Mapping API and error
    # ordering. No provider prose or unbounded receipt fields cross the RPC.
    try:
        native_failure = normalize_host_failure_record(receipt.get("host_failure"))
    except (ValueError, TypeError):
        native_failure = None
    count = attempt["attempt"]
    observed = effect_runtime_result("host_failure.observe", {
        "session_id": session_id, "prior_session_id": attempt.get("session_id") or None,
        "ok": receipt.get("ok") if type(receipt.get("ok")) is bool else None,
        "timed_out": bool(receipt.get("timed_out")), "error_kind": bool(receipt.get("error_kind")),
        "has_host_failure": "host_failure" in receipt, "native_failure": native_failure,
        "transport_ok": result.failure_kind is None, "exit_zero": result.returncode == 0,
        "attempt_text": format(Decimal(int(count)), "f") if isinstance(count, int) and not isinstance(count, bool) else None,
    })
    if not isinstance(observed, dict) or "failure" not in observed:
        raise RuntimeError("Native Host observation is unavailable")
    failure = observed["failure"]
    if failure is None:
        return None
    failure["attempt"] = count
    return {**attempt, "status": "failed", "host_failure": failure,
            "session_id": observed["session_id"],
            "not_before": now + failure.get("retry", {}).get("backoff_seconds", 0)}


def build_should_run_command(args: argparse.Namespace) -> list[str]:
    command = [
        args.cli_bin,
        "--format",
        "json",
        "--registry",
        str(args.registry),
    ]
    if args.runtime_root:
        command.extend(["--runtime-root", str(args.runtime_root)])
    command.extend(
        [
            "quota",
            "should-run",
            "--goal-id",
            args.goal_id,
            "--agent-id",
            args.agent_id,
            "--runtime-profile",
            args.runtime_profile,
            "--scheduler-observation",
        ]
    )
    return command


def _scheduler_contract_identity(
    payload: dict[str, Any],
    decision: TickDecision,
) -> tuple[Any, ...]:
    selected = _mapping(payload.get("selected_todo"))
    return (
        decision.should_run,
        decision.action,
        decision.cadence_class,
        decision.reset_token,
        str(payload.get("effective_action") or "").strip(),
        str(selected.get("todo_id") or "").strip(),
    )


def run_worker(
    args: argparse.Namespace,
    *,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.time,
) -> int:
    opted_in = bool(getattr(args, "wake_host_failure", False))
    state_path = resolve_state_path(args).resolve()
    pending = _host_pending(state_path)
    # Read the predecessor's marker before our mutex replaces its metadata.
    # An explicit resolved witness supersedes that older compatibility evidence.
    # The marker never grants dispatch; inspect actual state under the lock.
    legacy_lock = (
        _legacy_host_lock(state_path)
        if not opted_in and pending is False and not _host_pending_path(state_path).exists()
        else False
    )
    guarded = opted_in or pending is not False or legacy_lock
    try:
        state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # All workers retain main's single-consumer mutex. The provider guard
        # composes with it instead of nesting a second lock on the same path.
        with try_exclusive_file_lock(state_path, agent_id=normalize_todo_claimed_by(args.agent_id),
                                     operation=HOST_LOCK_OPERATION if guarded or legacy_lock
                                     else "external_scheduler_worker") as held:
            if held is None:
                if guarded or legacy_lock:
                    _log("status=host_failure_hold kind=unknown reason=worker_already_running")
                    return 2
                _log("status=already_running next=observe_current_worker")
                return 0
            pending = _host_pending(state_path)
            host_guard = opted_in or pending is not False
            legacy_unreadable = False
            if legacy_lock and pending is False and not _host_pending_path(state_path).exists():
                try:
                    legacy_unreadable = not state_path.exists()
                    _load_state(state_path)
                except (OSError, ValueError):
                    legacy_unreadable = True
                host_guard = host_guard or legacy_unreadable
            if not host_guard:
                host_guard = "host_attempt" in _load_state(state_path)
            return _run_worker_locked(args, state_path=state_path, sleep=sleep, clock=clock,
                                      host_guard=host_guard, unresolved_state=legacy_unreadable)
    except (OSError, ValueError) as exc:
        reason = "worker state I/O failed; preserve original work" if isinstance(exc, OSError) else str(exc)
        _log(f"status=state_error error={shlex.quote(reason)}")
        return 2


def _run_worker_locked(
    args: argparse.Namespace,
    *,
    state_path: Path,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    host_guard: bool,
    unresolved_state: bool = False,
) -> int:
    should_run_command = build_should_run_command(args)
    once = bool(args.once)
    scope = _host_scope(args) if host_guard else ""

    while True:
        state_unreadable = False
        pending = _host_pending(state_path) if host_guard else False
        try:
            if unresolved_state:
                raise ValueError("legacy Host state is unreadable")
            state = _load_state(state_path, strict=host_guard)
            previous_token = str(state.get("reset_token") or "")
            unchanged_count = int(state.get("unchanged_count") or 0)
            prior = _host_attempt(state, scope) if host_guard else {}
            # A validated original worker-stop permits readback, never dispatch,
            # even when the secondary witness is unreadable.
            if ((pending is None and prior.get("status") != "stopped")
                    or (pending is True and not prior)):
                raise ValueError("original Host attempt is unresolved")
        except (ValueError, TypeError, OverflowError):
            if not host_guard:
                raise
            # Unknown local evidence forbids dispatch, not Core observation.
            state, previous_token, unchanged_count, prior = {}, "", 0, {}
            state_unreadable = True

        if host_guard and pending is False and (prior or state_unreadable):
            # Retain an older valid attempt, or an opted-in unreadable state,
            # before a later flag-off restart can lose that evidence.
            try:
                _save_host_pending(state_path, True)
            except OSError:
                state_unreadable = True

        def save(fields: dict[str, Any]) -> None:
            _save_state(state_path, {**state, **fields}, durable=host_guard)

        try:
            payload = run_quota_should_run(
                should_run_command,
                timeout_seconds=float(getattr(args, "quota_timeout_seconds", 30.0)),
            )
            decision = parse_tick(payload)
        except (RuntimeError, ValueError) as exc:
            _log(f"status=tick_error error={shlex.quote(str(exc))}")
            if once:
                return 2
            sleep(max(5, args.error_backoff_seconds))
            continue

        retry_after_error = False
        wake_completed = False
        while True:
            if decision.reset_token and decision.reset_token != previous_token:
                unchanged_count = 0

            interval_minutes, phase = select_interval(
                decision, unchanged_count=unchanged_count
            )
            interval_seconds = interval_minutes * 60
            if not decision.should_run and decision.recheck_after_seconds is not None:
                interval_seconds = min(interval_seconds, decision.recheck_after_seconds)

            effective_action = str(payload.get("effective_action") or "").strip()
            selected = _mapping(payload.get("selected_todo"))
            selected_id = str(selected.get("todo_id") or "").strip()

            if decision.terminal:
                _log(
                    "status=terminal "
                    f"action={decision.action} class={decision.cadence_class} "
                    f"reason={shlex.quote(decision.reason)}"
                )
                if not state_unreadable:
                    save({"reset_token": decision.reset_token, "unchanged_count": 0})
                return 0

            if state_unreadable:
                _log("status=host_failure_hold kind=unknown reason=state_unreadable "
                     "goal_complete=false new_wake=false")
                return 2

            if prior.get("status") == "stopped":
                _log(f"status=wake_requested_stop wake_rc={prior['stop_exit_code']} "
                     "replayed=true goal_complete=false new_wake=false")
                return 0

            if decision.should_run:
                wake_status = "would_wake"
                wake_rc = None
                wake_failure_kind = None
                wake_failed = False
                wake_stderr_tail = ""
                if args.wake_cmd:
                    environment = None
                    if host_guard:
                        from loopx.control_plane.turn_driver.host_failure import host_failure_retry_available

                        if prior and (not getattr(args, "wake_host_failure", False)
                                      or prior["status"] == "started" or not prior.get("session_id")
                                      or not host_failure_retry_available(prior["host_failure"])):
                            kind = _mapping(prior.get("host_failure")).get("kind", "unknown")
                            _log(f"status=host_failure_hold kind={kind} attempt={prior['attempt']} "
                                 "next=original_host_recovery goal_complete=false new_wake=false")
                            return 2
                        delay = max(0, prior.get("not_before", 0) - clock())
                        if delay:
                            _log(f"status=host_failure_backoff seconds={delay:.3f} new_wake=false")
                            if once:
                                return 2
                            sleep(min(delay, 60.0))
                            retry_after_error = True
                            break
                    resolved_replans = _read_resolved_replan_attempts(state, payload, args, prior)
                    if resolved_replans:
                        _save_state(state_path, state)
                    host_retry_replan = _host_retry_replan(state, payload, args, prior) if host_guard and prior else None
                    turn_retry_replan = _turn_retry_replan(state, payload, args) if not host_guard else None
                    retry_replan = host_retry_replan or turn_retry_replan
                    if prior.get("replan_obligation_id") and retry_replan is None:
                        scope_now = _admission_scope(payload, args)
                        bound = [attempt for attempt in state.get("replan_attempts", [])
                                 if attempt["obligation_id"] == prior["replan_obligation_id"]
                                 and _attempt_scope(attempt) == scope_now]
                        if len(bound) != 1 or not any(attempt is bound[0] for attempt in resolved_replans):
                            _log("status=host_failure_hold reason=original_replan_not_retryable "
                                 "next=original_host_recovery goal_complete=false new_wake=false")
                            return 2
                    if _pending_replan_attempt(state, payload, args) and retry_replan is None:
                        replan_scope = _admission_scope(payload, args)
                        original = next(previous for previous in state["replan_attempts"]
                                        if previous["status"] in {"started", "unknown", "turn_retryable"}
                                        and _same_replan_scope(previous, replan_scope))
                        _observe_worker_replan(payload, args, original, "replan_outcome_unknown")
                        _log("status=replan_outcome_unknown next=use_original_host_recovery "
                             "goal_complete=false new_wake=false")
                        return 2
                    wake_cmd = args.wake_cmd
                    if turn_retry_replan is not None:
                        controlled = _controlled_turn_recovery_command(
                            args.wake_cmd,
                            resume_turn_key=str(turn_retry_replan["resume_turn_key"]),
                        )
                        if controlled is None:
                            raise ValueError("controlled Turn recovery command unavailable")
                        wake_cmd = controlled
                    attempt = retry_replan if retry_replan is not None else _replan_attempt(payload, args)
                    if attempt is not None:
                        attempts = state.setdefault("replan_attempts", [])
                        original = next((previous for previous in attempts
                                         if _same_replan_scope(previous, attempt)
                                         and previous["obligation_id"] == attempt["obligation_id"]), None)
                        if original is not None and original is not retry_replan:
                            _observe_worker_replan(payload, args, original, "replan_paused")
                            _log("status=replan_paused reason=unresolved_original_obligation "
                                 f"obligation={attempt['obligation_id']} "
                                 "next=inspect_original_work_or_supply_concrete_direction "
                                 "goal_complete=false new_wake=false")
                            return 0
                        attempt["status"] = "started"
                        if retry_replan is None:
                            attempt.update(_worker_goal_observation_digests(args))
                            attempts.append(attempt)
                        _save_state(state_path, {**state, "reset_token": decision.reset_token,
                                                "unchanged_count": unchanged_count})
                    _observe_worker_replan(payload, args, None, None)
                    if host_guard:
                        # Persist intent separately before either the main
                        # state write or the Host invocation can be interrupted.
                        _save_host_pending(state_path, True)
                        state["host_attempt"] = {"scope": scope, "status": "started",
                            "attempt_id": uuid.uuid4().hex,
                            "attempt": prior.get("attempt", state.get("recovered_attempt_count", 0)) + 1,
                            "session_id": prior.get("session_id") or state.get("recovered_session_id"),
                            **({"replan_obligation_id": attempt["obligation_id"]}
                               if attempt is not None else {})}
                        save({})
                        environment = {**os.environ,
                            "LOOPX_HOST_ATTEMPT_ID": state["host_attempt"]["attempt_id"],
                            "LOOPX_HOST_RETRY_SESSION_ID": state["host_attempt"]["session_id"] or ""}
                        # The explicit continuation phase may carry one frozen
                        # content handoff. It grants no work/ownership authority.
                        # Keep it for uncertain retries; stop presenting it only
                        # after the same native Host returns a successful receipt.
                        for key in ("LOOPX_RECOVERY_HANDOFF", "LOOPX_RECOVERY_HANDOFF_SHA256"):
                            environment.pop(key, None)
                        handoff = state.get("recovery_handoff")
                        if handoff is not None and not state.get("recovery_handoff_delivered"):
                            environment.update(LOOPX_RECOVERY_HANDOFF=handoff["path"],
                                               LOOPX_RECOVERY_HANDOFF_SHA256=handoff["sha256"])
                    wake_result = _run_wake(
                        wake_cmd,
                        timeout_seconds=getattr(args, "wake_timeout_seconds", None),
                        **({"environment": environment} if host_guard else {}),
                    )
                    wake_rc = wake_result.returncode
                    wake_failure_kind = wake_result.failure_kind
                    stop_code = getattr(args, "wake_stop_exit_code", None)
                    expected_stop = (stop_code is not None and wake_failure_kind is None
                                     and wake_rc == stop_code)
                    if attempt is not None:
                        # This records process transport only. It is neither a
                        # semantic ACK nor a completion/spend receipt.
                        attempt.update(
                            _classify_wake_replan_attempt(
                                attempt,
                                wake_result,
                                expected_stop=expected_stop,
                                host_guard=host_guard,
                                wake_cmd=args.wake_cmd,
                            )
                        )
                        _save_state(state_path, state)
                        if attempt["status"] == "unknown":
                            _observe_worker_replan(payload, args, attempt, "replan_outcome_unknown")
                        if (turn_retry_replan is not None and attempt["status"] == "unknown"
                                and not expected_stop):
                            _log("status=replan_outcome_unknown next=use_original_host_recovery "
                                 "goal_complete=false new_wake=false")
                            save({
                                "reset_token": decision.reset_token,
                                "unchanged_count": unchanged_count,
                                "last_wake_rc": wake_rc,
                                "last_wake_status": "wake_failed",
                                "last_wake_failure_kind": "turn_replan_uncommitted",
                            })
                            return 2
                    if (stop_code is not None and wake_failure_kind is None
                            and wake_rc == stop_code):
                        _log(f"status=wake_requested_stop wake_rc={wake_rc}")
                        if host_guard:
                            state["host_attempt"].update(status="stopped", stop_exit_code=wake_rc)
                        save({
                            "reset_token": decision.reset_token, "unchanged_count": 0,
                            **({"last_wake_rc": wake_rc, "last_wake_status": "wake_requested_stop"}
                               if host_guard else {}),
                        })
                        return 0
                    wake_failed = wake_failure_kind is not None or wake_rc != 0
                    if host_guard:
                        failure = _host_result(wake_result, state["host_attempt"], clock())
                        if failure is None:
                            state.pop("host_attempt", None)
                            if handoff is not None and not state.get("recovery_handoff_delivered"):
                                receipt = json.loads(wake_result.stdout)
                                if receipt.get("recovery_handoff_sha256") != handoff["sha256"]:
                                    raise ValueError("Native Host did not confirm the recovery handoff input")
                                state["recovery_handoff_delivered"] = True
                        else:
                            state["host_attempt"] = failure
                            wake_failed = True
                        state.update(last_wake_rc=wake_rc,
                                     last_wake_status="wake_failed" if wake_failed else "wake_ok",
                                     last_wake_failure_kind=wake_failure_kind)
                        save({})
                        if failure is None:
                            # Only confirmed success, after its main-state
                            # commit, resolves the independent witness.
                            _save_host_pending(state_path, False)
                    wake_status = "wake_failed" if wake_failed else "wake_ok"
                    if wake_failed:
                        wake_stderr_tail = _wake_stderr_tail(wake_result)
                _log(
                    f"status=should_run {wake_status} "
                    f"action={decision.action} class={decision.cadence_class} "
                    f"effective_action={effective_action or '-'} "
                    f"todo={selected_id or '-'} "
                    f"reason={shlex.quote(decision.reason)}"
                    + (f" wake_rc={wake_rc}" if wake_rc is not None else "")
                    + (f" stderr_tail={shlex.quote(wake_stderr_tail)}" if wake_stderr_tail else "")
                )
                if wake_failed:
                    save({
                            "reset_token": decision.reset_token,
                            "unchanged_count": unchanged_count,
                            "last_wake_rc": wake_rc,
                            "last_wake_status": "wake_failed",
                            "last_wake_failure_kind": wake_failure_kind,
                        })
                    if once:
                        return (
                            int(wake_rc)
                            if wake_failure_kind is None and wake_rc
                            else 2
                        )
                    if host_guard:
                        retry_after_error = True
                        break
                    _log(
                        "status=wake_failed_backoff "
                        f"backoff_seconds={max(5, int(args.error_backoff_seconds))}"
                    )
                    sleep(max(5, args.error_backoff_seconds))
                    retry_after_error = True
                else:
                    unchanged_count = 0
                    wake_completed = bool(args.wake_cmd)
                break

            _log(
                "status=waiting "
                f"phase={phase} class={decision.cadence_class} "
                f"effective_action={effective_action or '-'} "
                f"next_check_minutes={interval_seconds / 60:g} "
                f"unchanged_count={unchanged_count}"
                + (
                    f" unchanged_limit={decision.unchanged_limit}"
                    if decision.unchanged_limit is not None
                    else ""
                )
                + f" reason={shlex.quote(decision.reason)}"
            )
            unchanged_count += 1
            at_limit = (
                decision.unchanged_limit is not None
                and unchanged_count >= decision.unchanged_limit
            )
            if not (at_limit and decision.after_limit == "stop_tick_loop"):
                break

            if (
                decision.final_probe_enabled
                and decision.final_probe_action == "rerun_quota_should_run_once"
            ):
                try:
                    final_payload = run_quota_should_run(
                        should_run_command,
                        timeout_seconds=float(
                            getattr(args, "quota_timeout_seconds", 30.0)
                        ),
                    )
                    final_decision = parse_tick(final_payload)
                except (RuntimeError, ValueError) as exc:
                    _log(f"status=tick_error error={shlex.quote(str(exc))}")
                    if once:
                        return 2
                    sleep(max(5, args.error_backoff_seconds))
                    retry_after_error = True
                    break
                changed = _scheduler_contract_identity(
                    final_payload, final_decision
                ) != _scheduler_contract_identity(payload, decision)
                _log(
                    "status=final_quota_replan_probe "
                    f"changed={str(changed).lower()} "
                    f"action={final_decision.action or '-'} "
                    f"should_run={str(final_decision.should_run).lower()}"
                )
                if changed:
                    previous_token = decision.reset_token
                    payload = final_payload
                    decision = final_decision
                    continue

            save({
                    "reset_token": decision.reset_token,
                    "unchanged_count": unchanged_count,
                })
            _log(
                "status=stop_after_unchanged_limit "
                f"unchanged_limit={decision.unchanged_limit} "
                "next=explicit_resume_or_fresh_evidence"
            )
            return 0

        if retry_after_error:
            continue

        save({
                "reset_token": decision.reset_token,
                "unchanged_count": unchanged_count,
            })

        if once:
            return 0
        # A completed synchronous wake is an event to recheck admission now,
        # not a reason to add an idle polling interval. The fresh quota decision
        # still owns continuation; waiting/observe-only ticks retain their
        # cadence and failures use the independent backoff path above.
        if not wake_completed:
            sleep(interval_seconds)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scheduler-hint-aware external shell_worker for generic CLI loops.",
    )
    parser.add_argument("--cli-bin", default="loopx", help="LoopX CLI binary.")
    parser.add_argument(
        "--registry",
        help="Path to the LoopX registry; defaults to the selected current or legacy route.",
    )
    parser.add_argument("--runtime-root", help="Override registry common_runtime_root.")
    parser.add_argument(
        "--runtime-profile",
        default="generic_cli",
        help="Quota runtime profile that emits the local_scheduler hint "
        "(generic_cli for generic visible CLI loops such as TraeX/OpenCode).",
    )
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument(
        "--state-file",
        help="Where to persist the unchanged-poll progression index "
        "(defaults to a private hashed file under XDG_STATE_HOME or ~/.local/state).",
    )
    parser.add_argument(
        "--wake-cmd",
        help="Optional shell command to run when should_run is true. "
        "Without it the worker is observe-only.",
    )
    parser.add_argument(
        "--wake-host-failure", action="store_true",
        help="Opt in to the configured Host JSON receipt (ok, session, host_failure). "
             "Persist bounded same-session retries; unknown/hard failures require original Host recovery. "
             "No model/account switching or Goal settlement is performed.",
    )
    parser.add_argument(
        "--wake-stop-exit-code",
        type=int,
        help="Opt-in nonzero wake exit code that ends this worker normally. "
        "Does not complete a Todo or spend quota; transport failures still fail.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single tick and exit instead of sleeping and looping.",
    )
    parser.add_argument(
        "--error-backoff-seconds",
        type=float,
        default=60.0,
        help="Sleep between failed quota should-run invocations when looping.",
    )
    parser.add_argument(
        "--quota-timeout-seconds",
        type=float,
        default=30.0,
        help="Maximum duration of one quota should-run probe.",
    )
    parser.add_argument(
        "--wake-timeout-seconds",
        type=float,
        default=None,
        help="Optional wake execution deadline; default waits for completion or cancellation.",
    )
    args = parser.parse_args(argv)
    if args.wake_stop_exit_code is not None and not 1 <= args.wake_stop_exit_code <= 255:
        parser.error("--wake-stop-exit-code must be between 1 and 255")
    if args.registry is None:
        try:
            args.registry = str(global_registry_path())
        except ValueError as exc:
            parser.error(str(exc))
    _disable_core_dumps()
    return run_worker(args)


if __name__ == "__main__":
    def cancelled(signum, frame):
        raise KeyboardInterrupt("scheduler cancelled")

    signal.signal(signal.SIGTERM, cancelled)
    raise SystemExit(main())
