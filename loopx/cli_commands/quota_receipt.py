"""Read the original persisted guard without collecting live quota or writing."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping
import hashlib
import importlib
import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..control_plane.quota.settlement import QuotaSettlementReadback

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "find_heartbeat_receipt": ("..control_plane.quota.heartbeat_receipt", "find_heartbeat_receipt"),
    "heartbeat_receipt_view": ("..control_plane.quota.heartbeat_receipt", "heartbeat_receipt_view"),
    "QuotaSettlementReadback": ("..control_plane.quota.settlement", "QuotaSettlementReadback"),
    "read_heartbeat_settlement": ("..control_plane.quota.settlement", "read_heartbeat_settlement"),
    "load_registry": ("..history", "load_registry"),
    "resolve_runtime_root": ("..paths", "resolve_runtime_root"),
    "validate_goal_id_path_segment": ("..paths", "validate_goal_id_path_segment"),
    "find_registry_goal": ("..registry", "find_registry_goal"),
    "rollout_event_log_path": ("..rollout_event_log", "rollout_event_log_path"),
    "normalize_turn_instance_id": ("..turn_identity", "normalize_turn_instance_id"),
}


def _resolve(name: str) -> object:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> object:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


QUOTA_RECEIPT_READBACK_SCHEMA = "quota_receipt_readback_v0"


def _clean_text_list(value: object, *, limit: int) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        trimmed = item.strip()
        if not trimmed or trimmed in seen:
            continue
        seen.add(trimmed)
        out.append(trimmed[:512])
        if len(out) >= limit:
            break
    return out


def _verified_settlement_projection(
    settlement: QuotaSettlementReadback | None, *, runtime_root: Path, goal_id: str, turn_id: str,
) -> dict[str, object]:
    from ..control_plane.effect_program import ReceiptBoundReplayPhase, SettlementFailureKind

    def unverified(reason: str) -> dict[str, object]:
        return {
            "settlement_verified": False,
            "settlement_conflict_reason": reason,
            "completion_receipt": None,
        }

    if settlement is None:
        return unverified("settlement_readback_unavailable")
    failure = settlement.identity.failure
    if failure and failure.kind is SettlementFailureKind.IDENTITY_MISMATCH:
        return unverified("todo_id_mismatch")
    if settlement.successor_replan_pending or settlement.replan_execution_pending:
        return unverified("replan_conflict")
    if (settlement.progress or {}).get("checkpoint_recovery_required") is True:
        return unverified("checkpoint_recovery_required")
    completion_ev = settlement.completion_event
    if completion_ev is None:
        return unverified("missing_completion_event")
    # A settled no-spend Turn is not a paid Todo completion. Raw events alone
    # cannot override a failed accounting check in the Core readback.
    if (
        settlement.replay_phase is not ReceiptBoundReplayPhase.SETTLED
        or settlement.settlement.failure is not None
        or settlement.spend.failure is not None
    ):
        return unverified("unsettled_turn")
    identity = settlement.identity.value
    if not identity or not identity.todo_id or completion_ev.get("todo_id") != identity.todo_id:
        return unverified("todo_id_mismatch")
    receipt_id = str(completion_ev.get("event_id") or "").strip() or turn_id
    log_path = _resolve("rollout_event_log_path")(runtime_root, goal_id)
    if not log_path.is_file():
        return unverified("missing_source_ref")
    with log_path.open("rb") as source:
        source_sha = hashlib.file_digest(source, "sha256").hexdigest()
    raw_details = completion_ev.get("details")
    details: Mapping[str, object] = raw_details if isinstance(raw_details, Mapping) else {}
    failure_facts = _clean_text_list(details.get("failure_facts"), limit=32)
    open_obligations = _clean_text_list(details.get("open_obligations"), limit=64)
    completion_digest = hashlib.sha256(
        json.dumps(dict(completion_ev), sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        "settlement_verified": True,
        "settlement_conflict_reason": None,
        "completion_receipt": {
            "todo_id": identity.todo_id,
            "completion_receipt_id": receipt_id,
            "exit_code": 0,
            "sha256": completion_digest,
            "failure_facts": failure_facts,
            "open_obligations": open_obligations,
            "source_ref": {"path": str(log_path), "sha256": source_sha},
        },
    }


def read_quota_receipt(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    goal_ref_resolver: Callable[[], Mapping[str, object] | None],
) -> dict[str, object]:
    payload: dict[str, object] = {"ok": False, "schema_version": QUOTA_RECEIPT_READBACK_SCHEMA}
    try:
        if not (args.goal_id and args.agent_id and args.turn_instance_id):
            raise ValueError("quota receipt requires --goal-id, --agent-id and --turn-instance-id")
        goal_id = _resolve("validate_goal_id_path_segment")(args.goal_id)
        turn_id = _resolve("normalize_turn_instance_id")(args.turn_instance_id)
        assert turn_id is not None
        registry = _resolve("load_registry")(registry_path)
        if _resolve("find_registry_goal")(registry, goal_id) is None:
            raise ValueError("quota receipt requires a registered Goal")
        runtime_root = _resolve("resolve_runtime_root")(registry, runtime_root_arg, registry_path=registry_path)
        goal_ref = goal_ref_resolver()
        include_settlement = getattr(args, "include_settlement", False)
        settlement: QuotaSettlementReadback | None = None
        if include_settlement:
            settlement = _resolve("read_heartbeat_settlement")(
                runtime_root, goal_id=goal_id, agent_id=args.agent_id,
                todo_id=getattr(args, "todo_id", None), turn_instance_id=turn_id,
                infer_turn_instance_id=False, resolve_original_binding=True,
                registry_path=registry_path, goal_ref=goal_ref,
            )
        # Use the same snapshot for both projections. A rejected binding can
        # still display the original guard, but cannot verify a completion.
        event = settlement.heartbeat_receipt if settlement is not None else None
        if event is None:
            event = _resolve("find_heartbeat_receipt")(
                runtime_root, goal_id=goal_id, agent_id=args.agent_id,
                turn_instance_id=turn_id, goal_ref=goal_ref,
            )
        receipt_view = (
            _resolve("heartbeat_receipt_view")(event, turn_instance_id=turn_id, status="committed")
            if event is not None else None
        )
        payload.update(
            ok=True, goal_id=goal_id, agent_id=args.agent_id, turn_instance_id=turn_id,
            heartbeat_receipt=receipt_view,
        )
        if include_settlement:
            payload.update(_verified_settlement_projection(
                settlement, runtime_root=runtime_root, goal_id=goal_id, turn_id=turn_id,
            ))
    except (OSError, RuntimeError, ValueError) as exc:
        payload.update(ok=False, error=str(exc))
    return payload


def render_quota_receipt(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2)
