"""Bounded readback of a verified Codex checkpoint fork in a current Goal."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any

from ..control_plane.content_digest import BARE_SHA256_PATTERN
from ..control_plane.goals.first_party_host_admission import FirstPartyHostGoalAdmission
from ..control_plane.runtime.file_paths import open_binary_read_sharing_delete
from ..control_plane.turn_driver.codex_sessions import select_codex_cli_session
from ..control_plane.turn_driver.session_recovery import native_session_digest
from ..file_lock import write_json_atomic
from ..runtime import validate_goal_id_path_segment


_MAX_WITNESS_BYTES = 4096
_DIGEST_FIELDS = ("checkpoint_sha256", "history_sha256", "session_sha256")
_LOG = logging.getLogger(__name__)


def _path(runtime_root: Path, goal_id: str) -> Path:
    return runtime_root / "goals" / validate_goal_id_path_segment(goal_id) / "turn-sessions" / "checkpoint_fork.json"


def _digest(value: object) -> bool:
    return isinstance(value, str) and BARE_SHA256_PATTERN.fullmatch(value) is not None


def record_verified_checkpoint_fork(
    runtime_root: Path, *, lineage: Mapping[str, str], goal_ref: Mapping[str, Any] | None,
    checkpoint_sha256: str, host_readback: Mapping[str, Any],
) -> None:
    """Project an already admitted session binding while its registry fence is held."""
    session_id = host_readback.get("session_id")
    history_sha256 = host_readback.get("visible_history_sha256")
    if (
        host_readback.get("history_verified") is not True or not _digest(history_sha256)
        or not _digest(checkpoint_sha256) or not isinstance(session_id, str) or not session_id
    ):
        return
    witness = {
        "goal_id": lineage["goal_id"],
        "agent_id": lineage["agent_id"],
        "goal_ref": goal_ref,
        "checkpoint_sha256": checkpoint_sha256,
        "history_sha256": history_sha256,
        "session_sha256": native_session_digest(session_id),
    }
    try:
        write_json_atomic(_path(runtime_root, lineage["goal_id"]), witness, mode=0o600)
    except (OSError, ValueError):
        _LOG.warning("Could not project verified checkpoint fork")


def read_verified_checkpoint_fork(
    runtime_root: Path, *, registry_path: Path, goal_id: str,
) -> dict[str, str] | None:
    """Recheck one projected witness against its exact, currently admitted binding."""
    try:
        with open_binary_read_sharing_delete(_path(runtime_root, goal_id)) as stream:
            raw = stream.read(_MAX_WITNESS_BYTES + 1)
        if len(raw) > _MAX_WITNESS_BYTES:
            return None
        witness = json.loads(raw)
        if (
            not isinstance(witness, dict) or witness.get("goal_id") != goal_id
            or set(witness) != {"goal_id", "agent_id", "goal_ref", *_DIGEST_FIELDS}
            or any(not _digest(witness.get(field)) for field in _DIGEST_FIELDS)
        ):
            return None
        agent_id = witness.get("agent_id")
        goal_ref = witness.get("goal_ref")
        if not isinstance(agent_id, str) or not agent_id or (goal_ref is not None and not isinstance(goal_ref, dict)):
            return None
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path, goal_id=goal_id, planned_goal_ref=goal_ref,
            agent_id=agent_id, capture_launch_authority=False,
        )
        binding = select_codex_cli_session(
            runtime_root, lineage={"goal_id": goal_id, "agent_id": agent_id}, session_scope="agent",
            goal_admission=admission, read_only=True,
        )
        if (
            binding is None or binding.get("goal_ref") != goal_ref
            or binding.get("checkpoint_artifact_sha256") != witness["checkpoint_sha256"]
            or binding.get("checkpoint_fork_history_sha256") != witness["history_sha256"]
            or native_session_digest(binding["session_id"]) != witness["session_sha256"]
        ):
            return None
        receipt_bytes = json.dumps(witness, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return {
            "goal_id": goal_id,
            "receipt_sha256": sha256(receipt_bytes).hexdigest(),
            "checkpoint_sha256": witness["checkpoint_sha256"],
            "history_sha256": witness["history_sha256"],
        }
    except (OSError, RuntimeError, ValueError):
        return None
