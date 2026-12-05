"""Codex App heartbeat presentation receipts in the native session journal."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
from typing import Any
import uuid


def _wake_observation(
    packet: Mapping[str, Any], *, directory: str | None, context_root: str | None,
    generation: str | None,
) -> tuple[bool, str | None]:
    """Bind the unabridged cold body to a successful native tool observation.

    The receipt covers presentation only. Rendering never acknowledges reading,
    admits a Turn, or creates a missing host journal.
    """
    from .codex_context import _locked, _save, _state, codex_context_directory

    try:
        location = codex_context_directory(directory=directory, root=context_root)
        if not location:
            return False, None
        with _locked(location) as root:
            state = _state(root)
            session = os.environ.get("CODEX_THREAD_ID")
            if not session or not state.get("context_epoch") or not (
                state.get("session_id") == session
                and state.get("cwd") == str(Path.cwd())
            ):
                return False, None
            identity = {
                "goal_id": packet["goal_id"], "agent_id": packet["agent_id"],
                "epoch": state["context_epoch"], "generation": generation,
                "sha256": hashlib.sha256(packet["task_body"].encode()).hexdigest(),
            }
            wake = state.get("heartbeat_wake")
            if isinstance(wake, dict) and wake.get("identity") == identity:
                return wake.get("observed") is True, wake["nonce"]
            nonce = uuid.uuid4().hex
            state["heartbeat_wake"] = {"identity": identity, "nonce": nonce, "observed": False}
            _save(root, state)
            return False, nonce
    except (KeyError, OSError, TypeError, ValueError):
        return False, None


def project_observed_app_wake(
    packet: dict[str, Any], payload: dict[str, Any], *, registry: Path, runtime_root: str | None,
    directory: str | None, context_root: str | None, generation: str | None,
) -> None:
    from ..heartbeat.budget import build_interface_budget
    from ..heartbeat.task_body import render_observed_app_wake

    observed, nonce = _wake_observation(
        packet, directory=directory, context_root=context_root, generation=generation,
    )
    if observed:
        body = render_observed_app_wake(payload)
        budget = build_interface_budget(task_body=body, goal_id=payload["goal_id"],
            active_state=str(payload["active_state"]), registry_path=str(registry.resolve()),
            runtime_root=runtime_root, thin=True)
        packet["task_body"] = body
        packet["interface_budget"] = {key: budget[key] for key in packet["interface_budget"]}
    elif nonce:
        packet["wake_nonce"] = nonce


def verified_wake_receipt(state: Mapping[str, Any], packet: Mapping[str, Any]) -> dict[str, str] | None:
    wake = state.get("heartbeat_wake")
    if not isinstance(wake, dict) or not isinstance(identity := wake.get("identity"), dict):
        return None
    body, nonce = packet.get("task_body"), wake.get("nonce")
    if (not isinstance(nonce, str) or packet.get("wake_nonce") != nonce or not isinstance(body, str)
            or packet.get("goal_id") != identity.get("goal_id")
            or packet.get("agent_id") != identity.get("agent_id")
            or identity.get("epoch") != state.get("context_epoch")
            or hashlib.sha256(body.encode()).hexdigest() != identity.get("sha256")):
        return None
    return {"schema_version": "heartbeat_agent_input_v1", "wake_nonce": nonce}
