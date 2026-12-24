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
import re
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
from loopx.control_plane.quota.effect_program import SettlementIdentity, settlement_result_payload  # noqa: E402
from loopx.control_plane.quota.settlement import read_heartbeat_settlement  # noqa: E402
from loopx.control_plane.todos.contract import (  # noqa: E402
    normalize_todo_claimed_by,
    normalize_todo_replan_obligation_id,
)

SCHEDULER_DETAIL_KEY = "local_scheduler"
LOCAL_SCHEDULER_STOP_DIRECTIVE = "stop"
PROCESS_OUTPUT_LIMIT_BYTES = 1_000_000
HOST_LOCK_OPERATION = "external_worker_host"
MAX_REPLAN_VALIDATION_RETRIES = 2
_ENVELOPED_TURN_KEY_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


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
                or attempt["status"] not in {"started", "returned", "unknown"}):
            raise ValueError("worker replan attempt is invalid; recover the original work")
        _attempt_scope(attempt)
        if not normalize_todo_replan_obligation_id(attempt.get("obligation_id")):
            raise ValueError("worker replan attempt is missing its original obligation")
        if attempt.get("settlement_identity") is not None:
            _attempt_settlement_identity(attempt)
        if "validation_retries" in attempt:
            retries = attempt["validation_retries"]
            if type(retries) is not int or retries < 0 or retries > MAX_REPLAN_VALIDATION_RETRIES:
                raise ValueError("worker replan validation retry count is invalid")
        if "not_before" in attempt and attempt["not_before"] is not None:
            due = attempt["not_before"]
            if (
                isinstance(due, bool)
                or not isinstance(due, (int, float))
                or not math.isfinite(due)
                or due < 0
            ):
                raise ValueError("worker replan retry deadline is invalid")
        for key_field in ("turn_key", "resume_turn_key"):
            if attempt.get(key_field) is not None:
                key_value = attempt[key_field]
                if not isinstance(key_value, str) or not _ENVELOPED_TURN_KEY_RE.fullmatch(key_value):
                    raise ValueError("worker replan Turn key is invalid")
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
    if any(a[key] != b[key] for key in ("runtime_root", "goal_id", "agent_id")):
        return False
    # Losing or gaining an exact identity is not proof that old work ended.
    # Only two different, positively known lifetimes can separate this route.
    if a["goal_ref"] is not None and b["goal_ref"] is not None and a["goal_ref"] != b["goal_ref"]:
        return False
    if a["registry"] == b["registry"]:
        return True

    from loopx.control_plane.runtime.runtime_projection_route import resolve_goal_source_runtime_route

    # Compare the registered source without changing either recorded route.
    # Inability to verify two names for the same runtime does not end old work.
    try:
        original_route = resolve_goal_source_runtime_route(
            registry_path=Path(a["registry"]), goal_id=a["goal_id"],
        )
        current_route = resolve_goal_source_runtime_route(
            registry_path=Path(b["registry"]), goal_id=b["goal_id"],
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError("worker replan source is unavailable; preserve the original attempt") from exc
    if (
        original_route["source_runtime_root"] != a["runtime_root"]
        or current_route["source_runtime_root"] != b["runtime_root"]
        or original_route["source_registry"] != current_route["source_registry"]
    ):
        raise ValueError("worker replan routes do not verify the same Goal source; preserve the original attempt")
    return True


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


def _pending_replan_attempt(
    state: dict[str, Any], payload: dict[str, Any], args: argparse.Namespace,
) -> dict[str, Any] | None:
    """Unknown original effects cannot acquire another wake under a new id."""
    unresolved = [attempt for attempt in state.get("replan_attempts", [])
                  if attempt["status"] in {"started", "unknown"}]
    if not unresolved:
        return None
    # Absence of a fresh lifecycle is not evidence that the old one ended.
    scope = _admission_scope(payload, args)
    return next((attempt for attempt in unresolved if _same_replan_scope(attempt, scope)), None)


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
    pending: list[dict[str, Any]] = [
        attempt for attempt in state.get("replan_attempts", [])
        if isinstance(attempt, dict)
        and attempt["status"] in {"started", "unknown"}
        and _same_replan_scope(attempt, current)
    ]
    if (len(pending) != 1 or pending[0]["status"] != "unknown"
            or pending[0]["obligation_id"] != obligation
            or _attempt_scope(pending[0]) != _attempt_scope(current)):
        return None
    return pending[0]


def _qualified_retryable_turn_host_failure(raw_failure: Any) -> dict[str, Any] | None:
    """Validate a Turn host_failure record via the TS owner and require remaining retry budget."""
    if not isinstance(raw_failure, dict):
        return None
    from loopx.control_plane.turn_driver.host_failure import normalize_host_failure_record

    try:
        normalized = normalize_host_failure_record(raw_failure)
    except (RuntimeError, TypeError, ValueError):
        return None
    if normalized.get("retryable") is not True:
        return None
    retry = _mapping(normalized.get("retry"))
    try:
        attempt_num = int(normalized["attempt"])
        max_attempts = int(retry["max_attempts"])
        backoff_seconds = int(retry["backoff_seconds"])
    except (KeyError, TypeError, ValueError):
        return None
    if attempt_num < 1 or attempt_num >= max_attempts or backoff_seconds < 1:
        return None
    return {
        "attempt": attempt_num,
        "max_attempts": max_attempts,
        "backoff_seconds": backoff_seconds,
    }


def _turn_work_host_failure_backoff(result: CappedProcessResult) -> int | None:
    """Reuse TS host_failure and quota.cooldown backoff for uncommitted mode=turn work failures."""
    if result.failure_kind is not None or result.returncode != 1:
        return None
    try:
        payload = json.loads(result.stdout)
    except (UnicodeError, ValueError):
        return None
    if (not isinstance(payload, dict)
            or payload.get("mode") != "turn"
            or payload.get("timed_out") is not False
            or payload.get("budget_exhausted") is True
            or payload.get("pending_turn_retired_reason")
            or payload.get("frozen_postcondition_paused")
            or payload.get("frozen_predispatch_paused")
            or not isinstance(payload.get("turn_execution"), dict)):
        return None
    turn_exec = payload["turn_execution"]
    effects = _mapping(turn_exec.get("effects"))
    spend_count = turn_exec.get("quota_slot_spend_count")
    if (turn_exec.get("schema_version") != "loopx_turn_execution_v0"
            or turn_exec.get("ok") is not False
            or turn_exec.get("status") != "failed"
            or turn_exec.get("result_kind") != "host_failure"
            or turn_exec.get("reason") == "codex_cli_stop_unconfirmed"
            or type(spend_count) is not int or spend_count != 0
            or effects.get("state_written") is not False
            or effects.get("quota_spent") is not False
            or effects.get("scheduler_acknowledged") is not False):
        return None
    raw_failure = turn_exec.get("host_failure")
    qualified_host = _qualified_retryable_turn_host_failure(raw_failure)
    if qualified_host is not None:
        return int(qualified_host["backoff_seconds"])
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.turn_driver.host_failure import normalize_host_failure_record

    normalized: dict[str, Any] | None = None
    if isinstance(raw_failure, dict):
        try:
            normalized = normalize_host_failure_record(raw_failure)
        except (RuntimeError, TypeError, ValueError):
            normalized = None
    is_quota = (
        (normalized is not None and normalized.get("kind") == "quota_exhausted")
        or (turn_exec.get("error_code") == "quota_exhausted" and normalized is None)
    )
    if not is_quota:
        return None
    attempt_num = int(normalized["attempt"]) if normalized is not None else 1
    params: dict[str, Any] = {"quota_attempt": max(1, attempt_num)}
    reset_seconds = turn_exec.get("quota_reset_seconds")
    if isinstance(reset_seconds, int) and not isinstance(reset_seconds, bool) and reset_seconds > 0:
        params["quota_reset_seconds"] = reset_seconds
    try:
        cooldown = effect_runtime_result("quota.cooldown", params)
    except RuntimeError:
        return None
    return int(cooldown) if isinstance(cooldown, int) and not isinstance(cooldown, bool) and cooldown > 0 else None


def _turn_work_cooldown_identity(payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """Identify the ordinary mode=turn work unit so persisted cooldown stays scoped to that work."""
    selected = _mapping(payload.get("selected_todo"))
    agent_identity = _mapping(payload.get("agent_identity"))
    agent_id = normalize_todo_claimed_by(
        str(agent_identity.get("agent_id") or getattr(args, "agent_id", "") or "")
    )
    raw_runtime = payload.get("runtime_root") or getattr(args, "runtime_root", "") or ""
    runtime_root = str(Path(raw_runtime).expanduser().resolve()) if raw_runtime else ""
    return {
        "registry": str(Path(args.registry).expanduser().resolve()),
        "runtime_root": runtime_root,
        "goal_id": str(payload.get("goal_id") or getattr(args, "goal_id", "") or ""),
        "goal_ref": payload.get("goal_ref"),
        "agent_id": agent_id,
        "effective_action": str(payload.get("effective_action") or "").strip(),
        "todo_id": str(selected.get("todo_id") or "").strip(),
        "wake_cmd": str(getattr(args, "wake_cmd", "") or ""),
    }


def _uncommitted_replan_resumable_turn(
    result: CappedProcessResult, attempt: dict[str, Any],
) -> tuple[str, int | None] | None:
    """Qualify a wrapped mode=turn uncommitted validation or retryable host failure carrying resume_turn_key."""
    if result.failure_kind is not None or result.returncode != 1:
        return None
    try:
        payload = json.loads(result.stdout)
    except (UnicodeError, ValueError):
        return None
    if (not isinstance(payload, dict)
            or payload.get("mode") != "turn"
            or payload.get("timed_out") is not False
            or payload.get("budget_exhausted") is True
            or payload.get("pending_turn_retired_reason")
            or payload.get("frozen_postcondition_paused")
            or payload.get("frozen_predispatch_paused")
            or not isinstance(payload.get("turn_execution"), dict)):
        return None
    turn_exec = payload["turn_execution"]
    effects = _mapping(turn_exec.get("effects"))
    spend_count = turn_exec.get("quota_slot_spend_count")
    resume_key = turn_exec.get("resume_turn_key")
    result_kind = turn_exec.get("result_kind")
    if (turn_exec.get("schema_version") != "loopx_turn_execution_v0"
            or turn_exec.get("ok") is not False
            or turn_exec.get("status") != "failed"
            or type(spend_count) is not int or spend_count != 0
            or effects.get("state_written") is not False
            or effects.get("quota_spent") is not False
            or effects.get("scheduler_acknowledged") is not False
            or not isinstance(resume_key, str)
            or not _ENVELOPED_TURN_KEY_RE.fullmatch(resume_key)):
        return None
    if attempt.get("turn_key") is not None and resume_key != attempt["turn_key"]:
        return None
    receipt = _mapping(turn_exec.get("receipt"))
    lineage = _mapping(receipt.get("lineage"))
    if (receipt.get("ok") is not True
            or receipt.get("schema_version") != "loopx_turn_receipt_validation_v0"
            or receipt.get("turn_key") != resume_key
            or receipt.get("status") != "failed"
            or dict(_mapping(receipt.get("commit_eligibility"))) != {
                "writeback": False, "quota_spend": False, "scheduler_ack": False,
            }
            or lineage.get("goal_id") != attempt["goal_id"]
            or normalize_todo_claimed_by(str(lineage.get("agent_id") or "")) != attempt["agent_id"]
            or str(lineage.get("todo_id") or "") != ""
            or lineage.get("replan_obligation_id") != attempt["obligation_id"]):
        return None
    retry_backoff: int | None = None
    if result_kind == "validation_failed":
        if (turn_exec.get("validation_stage") not in {"host_result_contract", "task_postcondition"}
                or receipt.get("result_kind") != "validation_failed"
                or receipt.get("failed_phase") != "validation"):
            return None
    elif result_kind == "host_failure":
        if (turn_exec.get("reason") == "codex_cli_stop_unconfirmed"
                or receipt.get("result_kind") != "host_failure"
                or receipt.get("failed_phase") != "host_execute"
                or receipt.get("completed_phases") != []):
            return None
        qualified_host = _qualified_retryable_turn_host_failure(turn_exec.get("host_failure"))
        if qualified_host is None:
            return None
        retry_backoff = qualified_host["backoff_seconds"]
    else:
        return None
    try:
        pending_turn = json.loads(
            (Path(attempt["runtime_root"]) / "benchmark-pending-turn.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    if not isinstance(pending_turn, dict) or pending_turn.get("resume_turn_key") != resume_key:
        return None
    return resume_key, retry_backoff


def _uncommitted_replan_validation_turn(
    result: CappedProcessResult, attempt: dict[str, Any],
) -> str | None:
    """Compatibility wrapper returning the qualified resume_turn_key when present."""
    qualified = _uncommitted_replan_resumable_turn(result, attempt)
    return qualified[0] if qualified is not None else None


def _turn_validation_retry_replan(
    state: dict[str, Any], payload: dict[str, Any], args: argparse.Namespace,
) -> dict[str, Any] | None:
    """Admit a bounded Turn-journal retry for an uncommitted replan validation or retryable host failure."""
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

    current = _replan_attempt(payload, args)
    if current is None:
        return None
    pending: list[dict[str, Any]] = [
        attempt for attempt in state.get("replan_attempts", [])
        if isinstance(attempt, dict)
        and attempt["status"] in {"started", "unknown"}
        and _same_replan_scope(attempt, current)
    ]
    if (len(pending) != 1 or pending[0]["status"] != "unknown"
            or pending[0]["obligation_id"] != current["obligation_id"]
            or _attempt_scope(pending[0]) != _attempt_scope(current)):
        return None
    candidate = pending[0]
    resume_key = candidate.get("resume_turn_key")
    retries = candidate.get("validation_retries")
    if (not isinstance(resume_key, str) or not _ENVELOPED_TURN_KEY_RE.fullmatch(resume_key)
            or candidate.get("turn_key") != resume_key
            or type(retries) is not int or retries < 1 or retries > MAX_REPLAN_VALIDATION_RETRIES):
        return None
    runtime_root = Path(candidate["runtime_root"])
    try:
        pending_turn = json.loads((runtime_root / "benchmark-pending-turn.json").read_text(encoding="utf-8"))
        if not isinstance(pending_turn, dict) or pending_turn.get("resume_turn_key") != resume_key:
            return None
        journal = load_turn_journal(
            turn_journal_path(runtime_root, goal_id=candidate["goal_id"], turn_key=resume_key)
        )
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    if not isinstance(journal, dict):
        return None
    receipt = _mapping(journal.get("receipt"))
    lineage = _mapping(receipt.get("lineage"))
    if (journal.get("status") != "failed"
            or receipt.get("turn_key") != resume_key
            or receipt.get("status") != "failed"
            or dict(_mapping(receipt.get("commit_eligibility"))) != {
                "writeback": False, "quota_spend": False, "scheduler_ack": False,
            }
            or lineage.get("goal_id") != candidate["goal_id"]
            or normalize_todo_claimed_by(str(lineage.get("agent_id") or "")) != candidate["agent_id"]
            or str(lineage.get("todo_id") or "") != ""
            or lineage.get("replan_obligation_id") != candidate["obligation_id"]):
        return None
    journal_result_kind = journal.get("result_kind")
    if journal_result_kind == "validation_failed":
        if (journal.get("completed_phases") != ["host_execute", "typed_result"]
                or receipt.get("result_kind") not in (None, "validation_failed")
                or receipt.get("failed_phase") != "validation"):
            return None
    elif journal_result_kind == "host_failure":
        if (journal.get("completed_phases") != []
                or receipt.get("result_kind") != "host_failure"
                or receipt.get("failed_phase") != "host_execute"):
            return None
        qualified_host = _qualified_retryable_turn_host_failure(journal.get("host_failure"))
        if qualified_host is None:
            return None
        journal_attempt = journal.get("host_attempt_count")
        if journal_attempt is not None and journal_attempt != qualified_host["attempt"]:
            return None
    else:
        return None
    return candidate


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
    if not candidates:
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
                resolve_original_binding=True, include_record_bodies=False,
                registry_path=Path(attempt["registry"]), goal_ref=attempt.get("goal_ref"))
        except (OSError, RuntimeError, ValueError) as exc:
            raise ValueError("original settlement readback unavailable; preserve the attempt and repair its source") from exc
        if (readback is not None and readback.identity.failure is None
                and readback.identity.value is not None and readback.identity.value.as_dict() == original.as_dict()
                and readback.replay_phase == "settled" and readback.settlement.failure is None
                and settlement_result_payload(readback.settlement).get("ok") is True):
            attempt.update(status="returned", recovery="original_settlement_verified")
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


def _host_result(result: CappedProcessResult, attempt: dict[str, Any], now: float, *,
                 handoff_sha256: str | None = None) -> dict[str, Any] | None:
    """Decode native IO for the typed owner to qualify against the original attempt."""
    from loopx.control_plane.effect_runtime import EffectRuntimeInternalError, effect_runtime_result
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
    expected_attempt_id = attempt["attempt_id"]
    receipt_attempt_id = receipt.get("host_attempt_id")
    if not isinstance(receipt_attempt_id, str) or len(receipt_attempt_id) != len(expected_attempt_id):
        receipt_attempt_id = None
    ok = receipt.get("ok")
    if ok is True and handoff_sha256 is not None and receipt.get("recovery_handoff_sha256") != handoff_sha256:
        _log("status=recovery_handoff_unconfirmed next=original_host_recovery")
        ok = None
    prior_session_id = attempt.get("session_id") or None
    attempt_text = format(Decimal(count), "f") if type(count) is int else None
    observed = effect_runtime_result("host_failure.observe", {
        "expected_attempt_id": expected_attempt_id, "receipt_attempt_id": receipt_attempt_id,
        "session_id": session_id, "prior_session_id": prior_session_id,
        "ok": ok if type(ok) is bool else None,
        "timed_out": bool(receipt.get("timed_out")), "error_kind": bool(receipt.get("error_kind")),
        "has_host_failure": "host_failure" in receipt, "native_failure": native_failure,
        "transport_ok": result.failure_kind is None, "exit_zero": result.returncode == 0,
        "attempt_text": attempt_text,
    })
    same_attempt = receipt_attempt_id == expected_attempt_id
    expected_session_id = prior_session_id or (session_id if same_attempt else None)
    try:
        if not isinstance(observed, dict) or observed["session_id"] != expected_session_id:
            raise ValueError("Host observation has no matching session")
        failure = observed["failure"]
        if failure is None:
            if not same_attempt or not session_id or observed["session_id"] != session_id or ok is not True:
                raise ValueError("Host observation does not confirm the original receipt")
            return None
        if not isinstance(failure, dict):
            raise ValueError("Host observation failure is not a record")
        wire_attempt = failure.get("attempt")
        if type(wire_attempt) not in (int, str) or wire_attempt not in (count, attempt_text):
            raise ValueError("Host observation failure has the wrong attempt")
        # The typed owner emits exact integers beyond JavaScript's safe range as strings.
        failure = normalize_host_failure_record({**failure, "attempt": count})
    except (KeyError, TypeError, ValueError) as exc:
        raise EffectRuntimeInternalError(
            "Native Host observation is unavailable", diagnostic_code="invalid_host_observation_result",
        ) from exc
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
        final_probe_taken = False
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
                work_identity: dict[str, Any] | None = None
                turn_host_retry_backoff: int | None = None
                if args.wake_cmd:
                    environment = None
                    handoff = None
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
                    retry_replan = (
                        _host_retry_replan(state, payload, args, prior)
                        if host_guard and prior
                        else _turn_validation_retry_replan(state, payload, args)
                        if not host_guard
                        else None
                    )
                    if prior.get("replan_obligation_id") and retry_replan is None:
                        scope_now = _admission_scope(payload, args)
                        bound = [attempt for attempt in state.get("replan_attempts", [])
                                 if attempt["obligation_id"] == prior["replan_obligation_id"]
                                 and _attempt_scope(attempt) == scope_now]
                        if len(bound) != 1 or not any(attempt is bound[0] for attempt in resolved_replans):
                            _log("status=host_failure_hold reason=original_replan_not_retryable "
                                 "next=original_host_recovery goal_complete=false new_wake=false")
                            return 2
                    original = _pending_replan_attempt(state, payload, args) if retry_replan is None else None
                    if original is not None:
                        _observe_worker_replan(payload, args, original, "replan_outcome_unknown")
                        _log("status=replan_outcome_unknown next=use_original_host_recovery "
                             "goal_complete=false new_wake=false")
                        return 2
                    if not host_guard and retry_replan is not None:
                        replan_delay = max(
                            0.0, float(retry_replan.get("not_before") or 0.0) - clock()
                        )
                        if replan_delay > 0:
                            _log(
                                f"status=host_failure_backoff seconds={replan_delay:.3f} new_wake=false"
                            )
                            if once:
                                return 2
                            sleep(min(replan_delay, 60.0))
                            retry_after_error = True
                            break
                    attempt = retry_replan if retry_replan is not None else _replan_attempt(payload, args)
                    work_identity = (
                        _turn_work_cooldown_identity(payload, args)
                        if not host_guard and attempt is None
                        else None
                    )
                    if work_identity is not None:
                        persisted_backoff = _mapping(state.get("turn_work_backoff"))
                        if persisted_backoff.get("work_identity") == work_identity:
                            try:
                                work_delay = max(
                                    0.0,
                                    float(persisted_backoff.get("not_before") or 0.0) - clock(),
                                )
                            except (TypeError, ValueError):
                                work_delay = 0.0
                            if work_delay > 0:
                                _log(
                                    f"status=host_failure_backoff seconds={work_delay:.3f} new_wake=false"
                                )
                                if once:
                                    return 2
                                sleep(min(work_delay, 60.0))
                                retry_after_error = True
                                break
                            state.pop("turn_work_backoff", None)
                    if attempt is not None:
                        attempts = state.setdefault("replan_attempts", [])
                        original = next((previous for previous in attempts
                                         if previous["obligation_id"] == attempt["obligation_id"]
                                         and _same_replan_scope(previous, attempt)), None)
                        if original is not None and original is not retry_replan:
                            _observe_worker_replan(payload, args, original, "replan_paused")
                            _log("status=replan_paused reason=unresolved_original_obligation "
                                 f"obligation={attempt['obligation_id']} "
                                 "next=inspect_original_work_or_supply_concrete_direction "
                                 "goal_complete=false new_wake=false")
                            return 0
                        attempt["status"] = "started"
                        attempt.pop("resume_turn_key", None)
                        attempt.pop("not_before", None)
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
                        if not state.get("recovery_handoff_delivered"):
                            handoff = state.get("recovery_handoff")
                        if handoff is not None:
                            environment.update(LOOPX_RECOVERY_HANDOFF=handoff["path"],
                                               LOOPX_RECOVERY_HANDOFF_SHA256=handoff["sha256"])
                    wake_result = _run_wake(
                        args.wake_cmd,
                        timeout_seconds=getattr(args, "wake_timeout_seconds", None),
                        **({"environment": environment} if host_guard else {}),
                    )
                    wake_rc = wake_result.returncode
                    wake_failure_kind = wake_result.failure_kind
                    stop_code = getattr(args, "wake_stop_exit_code", None)
                    expected_stop = (stop_code is not None and wake_failure_kind is None
                                     and wake_rc == stop_code)
                    failure = None
                    observation_unavailable = False
                    if host_guard and not expected_stop:
                        from loopx.control_plane.effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError

                        try:
                            failure = _host_result(
                                wake_result, state["host_attempt"], clock(),
                                handoff_sha256=handoff["sha256"] if handoff is not None else None,
                            )
                        except (EffectRuntimeRemoteError, EffectRuntimeStartupError):
                            observation_unavailable = True
                    wake_failed = (wake_failure_kind is not None or wake_rc != 0
                                   or failure is not None or observation_unavailable)
                    turn_host_retry_backoff: int | None = None
                    if attempt is not None:
                        # The transport observation follows the guarded Host check.
                        # Acknowledgement and spend still belong to original settlement.
                        resumable_info = (
                            _uncommitted_replan_resumable_turn(wake_result, attempt)
                            if not host_guard and not expected_stop and wake_failed
                            else None
                        )
                        resumable = resumable_info[0] if resumable_info is not None else None
                        prior_retries = int(attempt.get("validation_retries") or 0)
                        if resumable is not None and prior_retries < MAX_REPLAN_VALIDATION_RETRIES:
                            turn_host_retry_backoff = resumable_info[1] if resumable_info is not None else None
                            if turn_host_retry_backoff is not None:
                                effective_host_backoff = max(
                                    5,
                                    int(args.error_backoff_seconds),
                                    int(turn_host_retry_backoff),
                                )
                                attempt["not_before"] = clock() + effective_host_backoff
                            else:
                                attempt.pop("not_before", None)
                            attempt.update(
                                status="unknown",
                                wake_rc=wake_rc,
                                failure_kind=wake_failure_kind,
                                turn_key=resumable,
                                resume_turn_key=resumable,
                                validation_retries=prior_retries + 1,
                            )
                            _save_state(state_path, state)
                        else:
                            attempt.pop("resume_turn_key", None)
                            attempt.pop("not_before", None)
                            attempt.update(status="returned" if expected_stop or not wake_failed else "unknown",
                                           wake_rc=wake_rc, failure_kind=wake_failure_kind)
                            _save_state(state_path, state)
                            if attempt["status"] == "unknown":
                                _observe_worker_replan(payload, args, attempt, "replan_outcome_unknown")
                    elif not host_guard and not expected_stop and wake_failed:
                        turn_host_retry_backoff = _turn_work_host_failure_backoff(wake_result)
                    if observation_unavailable:
                        # Keep the original started Host and its pending witness for reconciliation.
                        _log("status=host_failure_hold kind=unknown reason=host_observation_unavailable "
                             "next=original_host_recovery goal_complete=false new_wake=false")
                        return 2
                    if expected_stop:
                        _log(f"status=wake_requested_stop wake_rc={wake_rc}")
                        if host_guard:
                            state["host_attempt"].update(status="stopped", stop_exit_code=wake_rc)
                        else:
                            state.pop("turn_work_backoff", None)
                        save({
                            "reset_token": decision.reset_token, "unchanged_count": 0,
                            **({"last_wake_rc": wake_rc, "last_wake_status": "wake_requested_stop"}
                               if host_guard else {}),
                        })
                        return 0
                    if host_guard:
                        if failure is None:
                            state.pop("host_attempt", None)
                            if handoff is not None:
                                state["recovery_handoff_delivered"] = True
                        else:
                            state["host_attempt"] = failure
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
                    effective_backoff: int | None = None
                    if not host_guard:
                        effective_backoff = max(
                            5,
                            int(args.error_backoff_seconds),
                            int(turn_host_retry_backoff or 0),
                        )
                        if work_identity is not None and turn_host_retry_backoff is not None:
                            state["turn_work_backoff"] = {
                                "work_identity": work_identity,
                                "not_before": clock() + effective_backoff,
                            }
                        else:
                            state.pop("turn_work_backoff", None)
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
                    assert effective_backoff is not None
                    _log(
                        "status=wake_failed_backoff "
                        f"backoff_seconds={effective_backoff}"
                    )
                    sleep(
                        min(float(effective_backoff), 60.0)
                        if work_identity is not None and turn_host_retry_backoff is not None
                        else effective_backoff
                    )
                    retry_after_error = True
                else:
                    if not host_guard and state.pop("turn_work_backoff", None) is not None:
                        save({
                            "reset_token": decision.reset_token,
                            "unchanged_count": 0,
                        })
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
            if final_probe_taken or not (at_limit and decision.after_limit == "stop_tick_loop"):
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
                    # A new contract can share the same reset token. Apply it
                    # immediately, but never chain final probes in one tick.
                    unchanged_count = 0
                    final_probe_taken = True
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
