"""Resolve a repeated CLI start from its original Host dispatch receipt."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..capabilities.context_strategy import resolve_context_strategy_config
from ..capabilities.turn_context import configured_post_settlement
from ..control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..control_plane.quota.error_codes import HeartbeatReceiptIdentityConflictError
from ..control_plane.quota.heartbeat_receipt import heartbeat_receipt_view
from ..control_plane.turn_driver.execution_readback import execution_payload
from ..control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from ..control_plane.turn_driver.post_settlement import needs_post_settlement_recovery, recover_post_settlement
from ..control_plane.turn_driver.recovery import assess_existing_turn_recovery, build_turn_recovery_audit
from ..file_lock import exclusive_file_lock


def cli_start_digest(args: argparse.Namespace) -> str:
    # Compare parsed input, never a mutable decision, Session or current lease.
    # Keep argv (including private validator/transport arguments) out of the journal.
    values = dict(vars(args))
    values["project"] = str(Path(args.project).expanduser().resolve())
    values["cwd"] = str(Path.cwd())
    values.pop("format", None)
    values.pop("subcommand_format", None)
    encoded = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode()).hexdigest()


def read_dispatched_cli_result(
    args: argparse.Namespace, *, digest: str, receipt: Mapping[str, Any] | None,
    registry_path: Path, runtime_root: Path, goal_ref: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if receipt is None:
        return None
    details = receipt.get("details") or {}
    key = details.get("host_dispatch_turn_key")
    if key is None:
        return None
    hint = "Use --resume-turn-instance-id to inspect or recover the original Turn."
    path = turn_journal_path(runtime_root, goal_id=args.goal_id, turn_key=key)
    with exclusive_file_lock(path):
        journal = load_turn_journal(path)
        if not journal:
            raise ValueError(f"Recorded Host dispatch journal is unavailable. {hint}")
        plan = journal.get("plan") or {}
        transaction = plan.get("transaction") or {}
        identity = (transaction.get("settlement_plan") or {}).get("identity") or {}
        original = heartbeat_receipt_view(receipt, turn_instance_id=args.turn_instance_id, status="replayed")
        if (plan.get("goal_ref") != goal_ref
                or transaction.get("turn_instance_id") != args.turn_instance_id
                or not identity or identity != original.get("settlement_identity")
                or identity.get("effect_id") != details.get("settlement_effect_id")):
            raise HeartbeatReceiptIdentityConflictError("Host dispatch journal and Turn receipt disagree")
        if not plan.get("cli_start_sha256"):
            raise ValueError(f"The original CLI start arguments were not recorded. {hint}")
        if plan["cli_start_sha256"] != digest:
            raise HeartbeatReceiptIdentityConflictError(
                f"This Turn instance already belongs to a different CLI invocation. {hint} Use a new ID for new work."
            )
        lifetime = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path, goal_id=args.goal_id, planned_goal_ref=goal_ref, agent_id=args.agent_id,
        )
        with lifetime.launch_lifetime(operation="turn_recovery_lifetime"):
            assessment = assess_existing_turn_recovery(
                journal, {}, goal_id=args.goal_id, agent_id=args.agent_id, turn_key=key,
                retry_failed=False, session_binding_resolver=None,
            )
            if assessment.decision.get("action") != "return_existing":
                raise ValueError(f"The original dispatch has no replayable terminal result. {hint}")
            effects = {
                "host_invoked": False, "state_written": False,
                "quota_spent": False, "scheduler_acknowledged": False,
            }
            payload = execution_payload(plan, journal, execute=True, replayed=True, effects=effects)
            payload["recovery"] = build_turn_recovery_audit(
                assessment.decision, journal, status="finished", host_invoked=False,
            )
        if needs_post_settlement_recovery(journal):
            strategy = resolve_context_strategy_config(
                cli_mode=args.context_strategy_mode, cli_json=args.context_strategy_json,
                registry_path=registry_path, goal_id=args.goal_id, decision=plan.get("work_contract"),
            )
            callback = configured_post_settlement(
                plan, registry_path=registry_path, goal_id=args.goal_id, agent_id=args.agent_id,
                runtime_root=runtime_root, project=Path(args.project).expanduser().resolve(),
                context_strategy_config=strategy,
            )
            payload.update(recover_post_settlement(plan=plan, post_settlement=callback, journal=journal))
        return payload


def receipt_log_revision(runtime_root: Path, goal_id: str) -> tuple[int, ...] | None:
    """Reuse the selection read only while its append/replace source is unchanged."""
    from ..rollout_event_log import rollout_event_log_path

    try:
        stat = rollout_event_log_path(runtime_root, goal_id).stat()
    except FileNotFoundError:
        return None
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns
