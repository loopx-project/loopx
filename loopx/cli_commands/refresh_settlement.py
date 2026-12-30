"""Compose an explicitly requested refresh/spend through the existing CLI owner.

This adapter has no admission or accounting policy. Only a verified refresh's
canonical settlement_owed command may execute, with its original identity.
"""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from time import monotonic
from typing import Any

from ..command_invocation import loopx_cli_argv
from ..control_plane.effect_program import (
    SETTLEMENT_RECEIPT_SCHEMA_VERSION, SettlementStepKind, decode_settlement_receipt_payload,
)
from ..control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
from ..control_plane.quota.error_codes import MalformedSettlementStateError, QuotaRunIndexConflict
from ..control_plane.quota.execution_preparation import WritebackLockBusy
from ..control_plane.quota.settlement import (
    SettlementIdentity, attach_settlement_progress, read_heartbeat_settlement, render_owed_host_command,
    settlement_result_payload,
)
from ..file_lock import LOCK_INCIDENT_SCHEMA_VERSION, LockAcquireTimeoutError
from ..paths import effective_runtime_root


def refresh_from_current_source(
    refresh: Callable[..., dict[str, Any]], /, *,
    original: SettlementIdentity | None = None, root: Path | None = None, **request: Any,
) -> dict[str, Any]:
    """Share one fresh admission across stale reads and pre-write contention."""
    try:
        return refresh(**request)
    except (StaleCanonicalQuotaSourceError, LockAcquireTimeoutError) as error:
        if isinstance(error, WritebackLockBusy):
            if original is not None and original != error.identity:
                raise
            original = error.identity
        elif isinstance(error, LockAcquireTimeoutError) and not error.waited_for("refresh-state"):
            # Unrelated lock timeouts still yield to their owners.
            raise
        if isinstance(error, LockAcquireTimeoutError) and (
            original is None or not original.todo_id or request.get("dry_run")
        ):
            raise
        goal, agent = request["goal_id"], request.get("agent_id")
        todo, review = request.get("todo_id"), request.get("replan_obligation_id")
        turn = request.get("turn_instance_id")
        if not agent or not turn or not (todo or review):
            raise
        if not request.get("dry_run"):
            registry = request["registry_path"]
            if root is None:
                root = effective_runtime_root(registry, request["runtime_root_override"])
            if isinstance(error, WritebackLockBusy):
                # The failed attempt has released all accounting locks. Wait
                # once, then check the receipt and re-enter full lease admission.
                error.wait_for_release()
            prior = read_heartbeat_settlement(
                root, goal_id=goal, agent_id=agent, todo_id=todo, turn_instance_id=turn,
                replan_obligation_id=review, registry_path=registry, goal_ref=request.get("goal_ref"),
            )
            if not prior:
                raise
            bound = prior.identity.value
            if (not bound or (original is not None and bound != original)
                    or (bound.goal_id, bound.agent_id, bound.todo_id, bound.replan_obligation_id,
                        bound.turn_instance_id) != (goal, agent, todo, review, turn)
                    or not prior.pending_writeback_for(bound)):
                raise
        return refresh(**request)


def settle_requested_refresh(payload, args, registry_path, goal_ref):
    """Keep refresh's optional settlement composition with its existing owner."""
    if not getattr(args, "settle_turn", False):
        return
    runtime_root = effective_runtime_root(registry_path, args.runtime_root)
    settle_refreshed_turn(payload, registry_path=registry_path, runtime_root=runtime_root,
        goal_id=args.goal_id, agent_id=args.agent_id, todo_id=args.todo_id,
        replan_obligation_id=args.replan_obligation_id,
        turn_instance_id=args.turn_instance_id, goal_ref=goal_ref,
        delivery_workspace_path=(
            Path(args.delivery_workspace_path)
            if args.delivery_workspace_path else None
        ))
    progress = payload.get("settlement_progress")
    wait = payload.get("blocked_retry")
    if (payload.get("ok") is True and not payload.get("dry_run") and args.todo_id and goal_ref is None
            and isinstance(progress, Mapping)
            and progress.get("state") == "settled"
            and progress.get("closeout_kind") == "typed_blocked_writeback_no_spend"
            and (wait is None or isinstance(wait, Mapping) and wait.get("schema_version") == "quota_blocked_causal_wait_v0")):
        from ..control_plane.effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS, effect_runtime_result

        try:
            payload["causal_wait_lease_retirement"] = effect_runtime_result(
                "quota.causal_wait_lease.retire",
                {"runtime_root": str(runtime_root.resolve()), "goal_id": args.goal_id, "agent_id": args.agent_id,
                 "todo_id": args.todo_id, "turn_instance_id": args.turn_instance_id},
                timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
            )
        except (OSError, RuntimeError, ValueError):
            # The Turn is already settled. Retry the same refresh identity to
            # recover a lost retirement result; never repeat admission or spend.
            payload["causal_wait_lease_retirement"] = {
                "released": None, "reason_code": "lease_retirement_readback_required",
            }
    if getattr(args, "settlement_receipt", False):
        from ..control_plane.quota.error_codes import QuotaDecisionTransportError
        try:
            view = present_settled_refresh(payload, runtime_root=runtime_root)
        except QuotaDecisionTransportError as exc:
            payload.update(ok=False, error=str(exc))
            return  # Exact committed receipts stay visible; never re-admit.
        if view is not payload:
            payload.clear()
            payload.update(view)


def _has_verified_fresh_spend(
    refresh: Mapping[str, Any], child: Mapping[str, Any], identity: Mapping[str, Any],
) -> bool:
    # The pinned child already read the authoritative receipt chain after
    # append. Match it to the parent's own writeback readback before reuse.
    progress = refresh["settlement_progress"]
    source = progress["quota_spend_source"]
    effect_id = identity["effect_id"]
    if (progress.get("state") != "spend_required"
            or child.get("ok") is not True or child.get("appended") is not True
            or child.get("idempotent_replay") is not False or child.get("transaction_repaired") is not False
            or child.get("dry_run") is not False or child.get("mode") != "spend-slot"
            or child.get("settlement_identity") != identity or child.get("source") != source
            or child.get("effect_id") != f"{effect_id}#{SettlementStepKind.QUOTA_SPEND.value}"
            or child.get("settlement_owed") is not None or child.get("result_delivery_error") is not None
            or child.get("settlement_progress") != {
                "schema_version": "quota_settlement_progress_v0", "state": "settled",
                "next_step": None, "quota_spend_source": source,
            }):
        return False
    before, after = refresh.get("settlement_result"), child.get("settlement_result")
    for result in (before, after):
        if (not isinstance(result, dict) or set(result) != {"ok", "receipts", "failure"}
                or result["ok"] is not True or result["failure"] is not None
                or not isinstance(result["receipts"], list)):
            return False
    receipts = after["receipts"]
    if (len(receipts) != 3 or receipts[:-1] != before["receipts"]
            or any(not isinstance(row, dict) or row.get("schema_version") != SETTLEMENT_RECEIPT_SCHEMA_VERSION
                   for row in receipts)):
        return False
    event = child.get("rollout_event")
    if (not isinstance(event, dict) or event.get("event_kind") != "quota_spend"
            or not isinstance(event.get("event_id"), str) or not event["event_id"]):
        return False
    try:
        checked = tuple(decode_settlement_receipt_payload(row) for row in receipts)
    except RuntimeError:
        return False
    return (
        tuple(row.step_kind for row in checked)
        == (SettlementStepKind.VALIDATION, SettlementStepKind.DURABLE_WRITEBACK, SettlementStepKind.QUOTA_SPEND)
        and all(row.effect_id == effect_id and row.status == "committed" and row.source_ref for row in checked)
        and checked[-1].source_ref == f"rollout_event:{event['event_id']}"
    )


def _run_owed_spend(argv: list[str], workspace: Path | None, timeout: float) -> tuple[int, dict[str, Any]]:
    result = subprocess.run(argv, cwd=workspace, capture_output=True, text=True,
        encoding="utf-8", timeout=timeout, check=False)
    value = json.loads(result.stdout)
    if not isinstance(value, dict):
        raise ValueError("quota settlement CLI returned a non-object result")
    return result.returncode, value


def _definitive_index_conflict(returncode: int, result: Mapping[str, Any], goal_id: str) -> bool:
    conflict = QuotaRunIndexConflict.reason_code
    return (
        returncode == 1 and result.get("ok") is False and result.get("appended") is False
        and result.get("error_code") == conflict and result.get("status") == conflict
        and result.get("mode") == "spend-slot" and result.get("goal_id") == goal_id
    )


def _spend_lock_timeout(returncode: int, result: Mapping[str, Any], goal_id: str) -> bool:
    # Only the pinned child's waiter identifies the failed operation.
    incident = result.get("lock_timeout")
    if not isinstance(incident, Mapping) or incident.get("schema_version") != LOCK_INCIDENT_SCHEMA_VERSION:
        return False
    waiter = incident.get("waiter")
    return (
        returncode == 1 and result.get("ok") is False and result.get("mode") == "spend-slot"
        and result.get("goal_id") == goal_id and result.get("error_code") == LockAcquireTimeoutError.code
        and incident.get("error_code") == LockAcquireTimeoutError.code
        and isinstance(waiter, Mapping) and waiter.get("operation") == "quota_spend_commit"
    )


def settle_refreshed_turn(
    payload: dict[str, Any], *, registry_path: Path, runtime_root: Path,
    goal_id: str, agent_id: str, todo_id: str | None,
    replan_obligation_id: str | None, turn_instance_id: str,
    goal_ref: Mapping[str, str] | None,
    delivery_workspace_path: Path | None = None,
) -> None:
    """Follow one owed step, then verify its exact receipts; never collect a guard.

    Share one retry across an index rejection and verified pre-debit contention.
    Ambiguous outcomes go through authoritative receipt readback.
    """
    if payload.get("ok") is not True or payload.get("dry_run"):
        return
    owed = payload.get("settlement_owed")
    settled_replay = not isinstance(owed, dict) and payload.get("settlement_progress", {}).get("state") == "settled"
    if not isinstance(owed, dict) and not settled_replay:
        return  # Missing checkpoints and typed no-spend closeout.
    identity = payload.get("settlement_identity")
    original = SettlementIdentity(goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
        replan_obligation_id=replan_obligation_id, turn_instance_id=turn_instance_id)
    expected = original.as_dict()
    if (not isinstance(identity, dict)
            or any(identity.get(k) != v for k, v in expected.items() if k != "schema_version")
            or isinstance(owed, dict) and (owed.get("schema_version") != "turn_settlement_owed_v0"
                or owed.get("kind") != "quota_spend"
                or any(owed.get(k) != v for k, v in expected.items() if k != "schema_version"))):
        payload.update(ok=False, error="refresh settlement command does not match its original identity")
        return
    error = None
    spent: dict[str, Any] = {}
    index_conflict = False
    # A settled refresh replay still needs all three receipts below, but no child.
    if not settled_replay:
        try:
            workspace = delivery_workspace_path.expanduser().resolve() if delivery_workspace_path else None
            if "command_argv" in owed:
                command = owed["command_argv"]
                if (not isinstance(command, list) or not command or
                        not all(isinstance(arg, str) for arg in command) or
                        render_owed_host_command(command) != owed["command"]):
                    raise ValueError("owed quota command does not match its argument vector")
            else:
                command = shlex.split(owed["command"])
            route = loopx_cli_argv()
            if command[:len(route)] != route:
                raise ValueError("owed quota command does not match the current CLI route")
            command_args = command[len(route):]
            # Validate the owner-rendered argv through the actual CLI parser too:
            # a projector bug must not debit a different valid Turn before readback.
            from ..cli_runtime import build_cli_parser
            from .quota_registration import register_quota_command

            parser, subparsers = build_cli_parser()
            register_quota_command(subparsers)
            args = parser.parse_args(["--format", "json", *command_args])
            if (args.command != "quota" or args.quota_command != "spend-slot"
                    or not args.execute or args.slots != 1
                    or Path(args.registry).expanduser().resolve() != registry_path.resolve()
                    or Path(args.runtime_root).expanduser().resolve() != runtime_root.resolve()
                    or args.source != payload["settlement_progress"]["quota_spend_source"]
                    or getattr(args, "goal_instance_id", None) != (goal_ref or {}).get("goal_instance_id")
                    or any(getattr(args, key, None) != value for key, value in (
                        ("goal_id", goal_id), ("agent_id", agent_id), ("todo_id", todo_id),
                        ("replan_obligation_id", replan_obligation_id), ("turn_instance_id", turn_instance_id)))):
                raise ValueError("owed quota command does not preserve the exact original binding")
            # Keep the validated producing cwd for accounting, but pin imports to
            # this CLI's package: the delivered worktree may contain another LoopX.
            # -P excludes the child cwd from Python's initial module search path.
            # Retain the complete CLI guards, hooks and rollout receipts.

            entry = (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "import runpy; runpy.run_module('loopx.entrypoint', run_name='__main__')"
            )
            argv = [sys.executable, "-P", "-c", entry, str(Path(__file__).resolve().parents[2]),
                    "--format", "json", *command_args]
            timeout = 60
            deadline = monotonic() + timeout
            returncode, spent = _run_owed_spend(argv, workspace, timeout)
            index_conflict = _definitive_index_conflict(returncode, spent, goal_id)
            retry = index_conflict
            if todo_id and _spend_lock_timeout(returncode, spent, goal_id):
                # A timeout alone cannot rule out a partial debit. Use the
                # native Turn's exact receipt check after all locks unwind.
                prior = read_heartbeat_settlement(
                    runtime_root, registry_path=registry_path, goal_ref=goal_ref,
                    goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
                    replan_obligation_id=replan_obligation_id, turn_instance_id=turn_instance_id,
                )
                retry = prior is not None and prior.pending_spend_for(original)
            if retry and (remaining := deadline - monotonic()) > 0:
                spent = {}
                index_conflict = False
                returncode, spent = _run_owed_spend(argv, workspace, remaining)
                index_conflict = _definitive_index_conflict(returncode, spent, goal_id)
            if returncode or spent.get("ok") is not True:
                error = str(spent.get("error") or spent.get("reason") or "quota settlement CLI failed")
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired, SystemExit) as exc:
            error = str(exc)
    # A refused or partially delivered child can carry recovery controls and
    # its own bounded reader. Preserve that view before attempting readback.
    payload["quota_spend"] = spent if error is not None else {key: spent[key] for key in (
        "ok", "appended", "idempotent_replay", "json_path", "rollout_event",
        "reward_memory_ingest", "error", "error_code",
    ) if key in spent}
    if error is None and not settled_replay and _has_verified_fresh_spend(payload, spent, expected):
        payload["settlement_progress"] = spent["settlement_progress"]
        payload["settlement_result"] = spent["settlement_result"]
        payload.pop("settlement_owed", None)
        return
    # Only the confirmed readback may publish a settled replay.
    if settled_replay:
        payload.pop("settlement_progress", None)
        payload.pop("settlement_result", None)
    try:
        readback = read_heartbeat_settlement(
            runtime_root, registry_path=registry_path, goal_ref=goal_ref,
            goal_id=goal_id, agent_id=agent_id, todo_id=todo_id,
            replan_obligation_id=replan_obligation_id, turn_instance_id=turn_instance_id,
            include_record_bodies=False, confirm_cli_replay=True,
        )
    except Exception as exc:
        if isinstance(exc, MalformedSettlementStateError):
            payload["error_code"] = exc.diagnostic_code
        payload["ok"] = False
        payload["error"] = f"Writeback retained; exact quota settlement readback failed: {exc}. Retry the original identity."
        return
    if readback is None:
        payload["ok"] = False
        payload["error"] = error or "exact settlement readback unavailable; retry the original identity"
        return
    attach_settlement_progress(payload, readback, registry_path=registry_path,
        runtime_root=runtime_root, goal_ref=goal_ref)
    payload["settlement_result"] = settlement_result_payload(readback.settlement)
    if payload["settlement_progress"]["state"] == "spend_required":
        payload.update(ok=False, error=error or "exact quota receipt is uncommitted; recover the returned original settlement_owed")
    elif (index_conflict and readback.settlement.failure is None
            and readback.spend.failure is None and readback.spend.receipts):
        # Another writer paid this exact Turn before readback. Both rejected
        # attempts made no debit, so return the verified settlement as a replay.
        payload["quota_spend"] = {
            "ok": True, "appended": False, "idempotent_replay": True,
            "transport_warning": error,
        }
    elif readback.settlement.failure is not None or spent and spent.get("ok") is not True:
        payload["ok"] = False
        payload["error"] = error or readback.settlement.failure.reason
    elif error:
        # Receipt readback, not child transport success, proves commitment.
        payload["quota_spend"]["transport_warning"] = error


def present_settled_refresh(payload: dict[str, Any], *, runtime_root: Path) -> dict[str, Any]:
    """Keep the receipt view bounded and retain complete recovery controls.

    This opt-in output adapter follows the original owners and receipt readback.
    A wide result requires reading the complete controls before acting.
    """
    if payload.get("dry_run"):
        return payload
    progress = payload.get("settlement_progress")
    failed_with_spend = payload.get("ok") is False and bool(payload.get("quota_spend"))
    if not failed_with_spend and (payload.get("ok") is not True
            or not isinstance(progress, dict) or progress.get("state") != "settled"
            or payload.get("settlement_owed") is not None):
        return payload
    from ..control_plane.turn_driver.decision_capture import private_capture_supported

    if not private_capture_supported():
        from .quota_capture import settlement_receipt_status

        # This plan-composed command carries no output option to remove: the
        # budget is implicit here. A host without a qualified private capture
        # reader therefore keeps the already evaluated result inline instead of
        # failing a committed settlement. The evaluated outcome still decides
        # the exit code; this note only explains the skipped capture.
        return {**payload, "result_delivery_error": {
            "error_code": "quota_decision_capture_unsupported",
            "reason": (
                "This platform cannot validate a private context capture, so bounded result "
                "delivery was skipped and the complete result is returned inline. "
                + (settlement_receipt_status(payload)
                   if payload.get("ok") is True else
                   "Use the inline failure controls and the returned recovery step.")
            ),
            "recommended_action": "Keep the original Turn and effect identity. Do not repeat "
                "admission or spend for this result.",
        }}
    from .quota_capture import budgeted_settlement_result
    from ..command_invocation import current_loopx_cli_argv
    from ..control_plane.turn_driver.native_context_profile import NATIVE_CONTEXT_PAGE_OUTPUT_BYTES

    reader_argv = current_loopx_cli_argv()
    if failed_with_spend:
        from ..control_plane.quota.error_codes import QuotaDecisionTransportError

        try:
            return budgeted_settlement_result(payload, runtime_root=runtime_root,
                output_bytes=NATIVE_CONTEXT_PAGE_OUTPUT_BYTES, reader_argv=reader_argv)
        except QuotaDecisionTransportError as exc:
            # Retain the original refusal and retry controls if capture fails.
            return {**payload, "result_delivery_error": {"error_code": exc.error_code, "reason": str(exc)}}

    supporting = ["registry", "runtime_root", "project", "json_path", "markdown_path", "index_path",
                  "health_check", "state", "registry_goal", "todo_source"]
    # Only fully delivered projection diagnostics are supporting material.
    # Failed, pending, unknown or warning-bearing owners stay inline unchanged.
    outbox = payload.get("projection_outbox")
    if (isinstance(outbox, dict) and outbox.get("schema_version") == "loopx_todo_projection_delivery_v0"
            and set(outbox) <= {"schema_version", "provider_revision", "observed_provider_revision", "status",
                "next_action", "delivery_attempts", "source", "goal_id", "state_file", "project", "source_authority",
                "todo_count", "changed", "executed", "source_sha256", "rendered_sha256", "narrative_sha256",
                "section_record_sha256", "active_fields_omitted", "omitted_active_records", "parse_render_parity",
                "narrative_preserved", "legacy_fallback_used"}
            and outbox.get("status") in {"delivered", "current"} and outbox.get("next_action") == "finish"
            and outbox.get("parse_render_parity") is True and outbox.get("narrative_preserved") is True
            and outbox.get("legacy_fallback_used") is False):
        supporting.append("projection_outbox")
    # These are completed IO snapshots from the existing typed owners. Keep
    # their complete source in the same result capture, not another RPC or
    # state/permission decision. Unknown keys and nonterminal results stay inline.
    route = payload.get("runtime_projection_route")
    if (isinstance(route, dict) and set(route) <= {"schema_version", "route_id", "status",
            "projection_required", "declaration_source", "match_count", "source_mirror_match_count",
            "conflict_count", "unreadable_target_count", "source_registry_sha256_16",
            "source_runtime_sha256_16", "target_runtime_sha256_16", "projection_enabled",
            "projection_marker_field"}
            and route.get("schema_version") == "runtime_projection_route_v0"
            and route.get("status") == "single_runtime" and route.get("declaration_source") == "source_runtime_fallback"
            and route.get("projection_required") is False
            and route.get("projection_enabled") is False
            and all(type(route.get(key)) is int and route[key] == 0 for key in (
                "match_count", "source_mirror_match_count", "conflict_count", "unreadable_target_count"))):
        supporting.append("runtime_projection_route")
    shared = payload.get("shared_runtime_projection")
    if (isinstance(shared, dict) and set(shared) <= {"ok", "status", "dry_run",
            "raw_artifacts_copied", "recommended_action_copied"}
            and shared.get("ok") is True and shared.get("status") == "disabled"
            and shared.get("dry_run") is False and shared.get("raw_artifacts_copied") is False
            and shared.get("recommended_action_copied") is False):
        supporting.append("shared_runtime_projection")
    explore = payload.get("explore_graph_sync")
    if (isinstance(explore, dict) and set(explore) <= {"ok", "schema_version", "goal_id", "enabled",
            "trigger", "external_sink_delivery_authorized", "status", "delivery_postcondition"}
            and explore.get("schema_version") == "loopx_explore_graph_activation_v0"
            and explore.get("ok") is True and explore.get("enabled") is False
            and explore.get("status") == "disabled" and explore.get("external_sink_delivery_authorized") is False
            and explore.get("delivery_postcondition") == {"schema_version": "loopx_explore_graph_delivery_postcondition_v0",
                "required": False, "satisfied": True, "disposition": "not_required", "retry_required": False,
                "blocks_delivery": False, "required_action": None}):
        supporting.append("explore_graph_sync")
    recommendation = payload.get("recommended_action_resolution")
    if (isinstance(recommendation, dict)
            and set(recommendation) <= {"schema_version", "recommended_action", "recommended_action_source",
                "authority", "settlement_alignment", "todo_id", "selection_binding", "claim_required_before_work"}
            and recommendation.get("schema_version") == "refresh_recommendation_v0"
            and recommendation.get("settlement_alignment") == "exact"
            and recommendation.get("recommended_action") == payload.get("recommended_action")
            and recommendation.get("recommended_action_source") == payload.get("recommended_action_source")):
        # This completed Turn's recommendation is an audit snapshot; continuing
        # work still needs the fresh guard already required by the plan.
        supporting.extend(("recommended_action", "recommended_action_source", "recommended_action_resolution"))
    sync = payload.get("global_sync")
    if (isinstance(sync, dict) and set(sync) <= {"enabled", "global_registry", "synced_goal_ids", "wrote"}
            and sync.get("enabled") is False and sync.get("wrote") is False
            and sync.get("synced_goal_ids") == []):
        supporting.append("global_sync")
    for field, schema in (
        ("goal_channel_blocked_notice_sync", "loopx_goal_channel_blocked_notice_delivery_v0"),
        ("goal_channel_gate_sync", "loopx_goal_channel_gate_auto_delivery_v0"),
    ):
        sink = payload.get(field)
        if (isinstance(sink, dict) and set(sink) <= {"schema_version", "ok", "enabled", "status",
                "external_write_performed", "readback_verified", "delivery_postcondition"}
                and sink.get("schema_version") == schema and sink.get("ok") is True
                and sink.get("enabled") is False and sink.get("status") == "not_configured"
                and sink.get("external_write_performed") is False
                and sink.get("delivery_postcondition") == {"satisfied": True, "blocks_delivery": False}):
            supporting.append(field)
    return budgeted_settlement_result(payload, runtime_root=runtime_root,
        output_bytes=NATIVE_CONTEXT_PAGE_OUTPUT_BYTES, supporting_fields=tuple(supporting),
        reader_argv=reader_argv)
