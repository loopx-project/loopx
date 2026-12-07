"""Locate the journal for an identical resubmission of a dispatched CLI Turn."""
from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

from ..control_plane.quota.error_codes import HeartbeatReceiptIdentityConflictError
from ..control_plane.quota.heartbeat_receipt import find_heartbeat_receipt, heartbeat_receipt_view
from ..control_plane.turn_driver.recovery import CliStartReplay
from ..turn_identity import normalize_turn_instance_id


def read_cli_start_replay(
    args: argparse.Namespace, *, runtime_root: Path, goal_ref: Mapping[str, object] | None,
) -> tuple[str, CliStartReplay | None]:
    turn_id = normalize_turn_instance_id(args.turn_instance_id)
    if turn_id is None:
        raise ValueError("CLI start replay requires an explicit Turn instance id")
    args.turn_instance_id = turn_id
    arguments = dict(vars(args))
    if isinstance(write_directory := arguments.get("codex_write_dir"), Path):
        arguments["codex_write_dir"] = str(write_directory)
    arguments.update(project=str(Path(args.project).expanduser().resolve()), cwd=str(Path.cwd()))
    arguments.pop("format", None)
    arguments.pop("subcommand_format", None)
    start_sha256 = hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    receipt = find_heartbeat_receipt(
        runtime_root, goal_id=args.goal_id, agent_id=args.agent_id,
        turn_instance_id=turn_id, goal_ref=goal_ref,
    )
    if receipt is None:
        return start_sha256, None
    details = receipt.get("details")
    if not isinstance(details, Mapping) or details.get("host_dispatch_turn_key") is None:
        return start_sha256, None
    turn_key = details["host_dispatch_turn_key"]
    identity = heartbeat_receipt_view(receipt, turn_instance_id=turn_id, status="replayed").get("settlement_identity")
    if (not isinstance(turn_key, str) or not isinstance(identity, Mapping)
            or not identity.get("effect_id") or identity["effect_id"] != details.get("settlement_effect_id")):
        raise HeartbeatReceiptIdentityConflictError("Host dispatch receipt is missing its original settlement identity")
    return start_sha256, CliStartReplay(turn_key=turn_key, identity=identity, start_sha256=start_sha256)
