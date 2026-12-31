"""Locate the journal for an identical resubmission of a dispatched CLI Turn."""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..control_plane.turn_driver.recovery import CliStartReplay

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "HeartbeatReceiptIdentityConflictError": (
        "..control_plane.quota.error_codes",
        "HeartbeatReceiptIdentityConflictError",
    ),
    "find_heartbeat_receipt": ("..control_plane.quota.heartbeat_receipt", "find_heartbeat_receipt"),
    "heartbeat_receipt_view": ("..control_plane.quota.heartbeat_receipt", "heartbeat_receipt_view"),
    "CliStartReplay": ("..control_plane.turn_driver.recovery", "CliStartReplay"),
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


def read_cli_start_replay(
    args: argparse.Namespace, *, runtime_root: Path, goal_ref: Mapping[str, object] | None,
) -> tuple[str, CliStartReplay | None]:
    turn_id = _resolve("normalize_turn_instance_id")(args.turn_instance_id)
    if turn_id is None:
        raise ValueError("CLI start replay requires an explicit Turn instance id")
    args.turn_instance_id = turn_id
    arguments = {
        name: str(value) if isinstance(value, Path) else value
        for name, value in vars(args).items()
    }
    arguments.update(project=str(Path(args.project).expanduser().resolve()), cwd=str(Path.cwd()))
    arguments.pop("format", None)
    arguments.pop("subcommand_format", None)
    start_sha256 = hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    receipt = _resolve("find_heartbeat_receipt")(
        runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
        turn_instance_id=turn_id, goal_ref=goal_ref,
    )
    if receipt is None:
        return start_sha256, None
    details = receipt.get("details")
    if not isinstance(details, Mapping) or details.get("host_dispatch_turn_key") is None:
        return start_sha256, None
    turn_key = details["host_dispatch_turn_key"]
    identity = _resolve("heartbeat_receipt_view")(receipt, turn_instance_id=turn_id, status="replayed").get(
        "settlement_identity"
    )
    if (not isinstance(turn_key, str) or not isinstance(identity, Mapping)
            or not identity.get("effect_id") or identity["effect_id"] != details.get("settlement_effect_id")):
        raise _resolve("HeartbeatReceiptIdentityConflictError")(
            "Host dispatch receipt is missing its original settlement identity"
        )
    return start_sha256, _resolve("CliStartReplay")(turn_key=turn_key, identity=identity, start_sha256=start_sha256)
