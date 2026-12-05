"""Codex App heartbeat presentation receipts in the native session journal."""
from __future__ import annotations

from collections.abc import Mapping
from functools import partial
import hashlib
import json
import os
from pathlib import Path
from typing import Any, BinaryIO
import uuid


_WAKE_WRITER_VERSIONS = ("0.162.0-alpha.2", "0.171.0-alpha.13.2")
_WAKE_TRANSCRIPT_WINDOW = 128 * 1024


def _matches_turn_workspace(
    stream: BinaryIO, metadata_end: int, size: int, *, event: Mapping[str, Any],
    anchor_end: int | None = None,
) -> bool:
    """Qualify a new workspace from native records for the exact hook turn."""
    from .codex_context_history_replay import _mapping_field, _records, _turn_boundary

    turn_id, cwd = event.get("turn_id"), event.get("cwd")
    end = size if anchor_end is None else anchor_end
    if not turn_id or not cwd or not metadata_end <= end <= size:
        return False
    start = max(metadata_end, end - _WAKE_TRANSCRIPT_WINDOW)
    if start > metadata_end:
        stream.seek(start - 1)
        if stream.read(1) != b"\n":
            stream.readline(end - start)
            start = stream.tell()

    active_turn = False
    seen_workspace = False
    for _, record in _records(stream, start, end):
        kind = record.get("type")
        if kind not in ("event_msg", "turn_context"):
            continue
        payload = _mapping_field(record, "payload")
        if _turn_boundary(record):
            active_turn = payload.get("turn_id") == turn_id
            seen_workspace = False
        elif active_turn and kind == "turn_context" and payload.get("turn_id") == turn_id:
            if payload.get("cwd") != cwd:
                return False
            seen_workspace = True
        elif active_turn and kind == "event_msg" and payload.get("turn_id") == turn_id:
            if payload.get("type") in ("task_complete", "turn_aborted"):
                active_turn = False
    return active_turn and seen_workspace


def wake_output_anchor(event: Mapping[str, Any] | None) -> dict[str, Any] | None:
    from .codex_context_history import _snapshot

    if not event or not event.get("turn_id"):
        return None
    try:
        with _snapshot(event, additional_writer_versions=_WAKE_WRITER_VERSIONS,
                       verify_workspace=partial(_matches_turn_workspace, event=event)) as (facts, _):
            return {**facts, "turn_id": event["turn_id"]}
    except (AttributeError, ValueError, OSError, TypeError, RecursionError):
        return None


def _presented(state: dict[str, Any], anchor: dict[str, Any]) -> bool:
    """Qualify a model-facing response item; an inner shell hook alone is insufficient."""
    from .codex_context_history_replay import _records
    from .codex_context_history import _snapshot

    event = {**anchor, "transcript_path": anchor["path"],
             "session_id": state["session_id"], "cwd": state["cwd"]}
    offset = int(anchor["observed_bytes"])
    eligible_sizes = range(offset, offset + _WAKE_TRANSCRIPT_WINDOW + 1)
    # A path observation can reject an oversized tail. Only the verified
    # descriptor below can establish presentation, including after a size race.
    if Path(anchor["path"]).lstat().st_size not in eligible_sizes:
        return False
    with _snapshot(event, additional_writer_versions=_WAKE_WRITER_VERSIONS,
                   verify_workspace=partial(_matches_turn_workspace, event=event, anchor_end=offset)) as (facts, stream):
        if any(facts[key] != anchor[key] for key in ("device", "inode", "metadata_sha256")):
            return False
        size = int(facts["observed_bytes"])
        if size not in eligible_sizes:
            return False
        for _, record in _records(stream, offset, size):
            payload = record.get("payload")
            if not isinstance(payload, dict):
                return False
            if record.get("type") == "event_msg" and payload.get("type") == "task_started":
                break
            if record.get("type") != "response_item" or payload.get("type") not in (
                "function_call_output", "custom_tool_call_output",
            ):
                continue
            output = payload.get("output")
            if isinstance(output, str):
                texts = [output]
            elif isinstance(output, list):
                texts = [item["text"] for item in output if isinstance(item, dict)
                         and item.get("type") == "input_text" and isinstance(item.get("text"), str)]
            else:
                continue
            for text in texts:
                for line in text.splitlines():
                    if not line.startswith("{"):
                        continue
                    try:
                        packet = json.loads(line)
                    except ValueError:
                        continue
                    if (isinstance(packet, dict) and packet.get("schema_version") == "heartbeat_agent_input_v1"
                            and packet.get("ok") is True and verified_wake_receipt(state, packet)):
                        return True
    return False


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
                if wake.get("presentation_verified") is True:
                    return True, wake["nonce"]
                anchor = wake.get("output_anchor")
                if isinstance(anchor, dict) and _presented(state, anchor):
                    wake["presentation_verified"] = True
                    _save(root, state)
                    return True, wake["nonce"]
                return False, wake["nonce"]
            nonce = uuid.uuid4().hex
            state["heartbeat_wake"] = {"identity": identity, "nonce": nonce}
            _save(root, state)
            return False, nonce
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError):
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
