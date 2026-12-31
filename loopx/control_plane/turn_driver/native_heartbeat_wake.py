"""Codex App heartbeat presentation receipts in the native session journal."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import os
from pathlib import Path
from typing import Any, BinaryIO
import uuid


_WAKE_WRITER_VERSIONS = ("0.162.0-alpha.2", "0.171.0-alpha.13.2")
_TURN_END_EVENTS = ("task_complete", "task_completed", "turn_aborted")
_WAKE_PROOF_BYTES = 128 * 1024
_MAX_WAKE_OBSERVATION_BYTES = 128 * 1024


def observed_wake_turn(
    stream: BinaryIO, records_start: int, end: int, event: Mapping[str, object], *, moved: bool,
) -> bool:
    """Reject late hooks and require root Turn evidence for a workspace move."""
    from .codex_context_history import _mapping_field, _records

    turn, workdir = event.get("turn_id"), event.get("cwd")
    if not isinstance(turn, str) or not turn or not isinstance(workdir, str) or not workdir:
        return False
    start = max(records_start, end - _WAKE_PROOF_BYTES)
    if start > records_start:
        stream.seek(start - 1)
        if stream.read(1) != b"\n":
            if not stream.readline(end - start).endswith(b"\n"):
                return False
            start = stream.tell()
    # With the original cwd, older transcripts need not contain a Turn start.
    # An explicit boundary in the window still rules out a late hook.
    turn_open = matching_workdir = not moved
    for _, record in _records(stream, start, end):
        kind = record.get("type")
        payload = _mapping_field(record, "payload")
        if kind == "event_msg" and payload.get("type") == "task_started":
            turn_open = payload.get("turn_id") == turn and (not moved or payload.get("root_turn_id") == turn)
            matching_workdir = not moved
        elif kind == "event_msg" and payload.get("type") in _TURN_END_EVENTS:
            turn_open = False
        elif moved and turn_open and kind == "turn_context":
            if (payload.get("turn_id") != turn or payload.get("root_turn_id") != turn
                    or payload.get("cwd") != workdir or payload.get("model") != event.get("model")):
                return False
            matching_workdir = True
    return turn_open and matching_workdir


def wake_output_anchor(
    event: Mapping[str, Any] | None, state: Mapping[str, Any],
) -> dict[str, Any] | None:
    from .codex_context_history import _snapshot

    workspace, epoch = state.get("cwd"), state.get("context_epoch")
    if (not event or not event.get("turn_id") or event.get("session_id") != state.get("session_id")
            or not isinstance(workspace, str) or not Path(workspace).is_absolute()
            or event.get("cwd") != workspace or not isinstance(epoch, str) or not epoch):
        return None
    try:
        with _snapshot(event, additional_writer_versions=_WAKE_WRITER_VERSIONS,
                       allow_wake_workdir=True) as (facts, _):
            return {**facts, "turn_id": event["turn_id"], "workspace": workspace, "context_epoch": epoch}
    except (AttributeError, ValueError, OSError, TypeError):
        return None


def _presented(state: dict[str, Any], anchor: dict[str, Any]) -> bool:
    """Qualify a model-facing response item; an inner shell hook alone is insufficient."""
    from .codex_context import _context_pages
    from .codex_context_history import _records, _snapshot

    workspace = state["cwd"]
    scoped = "workspace" in anchor or "context_epoch" in anchor
    if scoped and (anchor.get("workspace") != workspace or anchor.get("context_epoch") != state.get("context_epoch")):
        return False
    event = {**anchor, "transcript_path": anchor["path"], "session_id": state["session_id"], "cwd": workspace}
    offset = int(anchor["observed_bytes"])
    if offset <= 0:
        return False
    with _snapshot(event, additional_writer_versions=_WAKE_WRITER_VERSIONS,
                   allow_wake_workdir=True, wake_scope_end=offset) as (facts, stream):
        if any(facts[key] != anchor[key] for key in ("device", "inode", "metadata_sha256")):
            return False
        observed_bytes = facts["observed_bytes"]
        if not isinstance(observed_bytes, int):
            return False
        # Bound the part inspected, rather than rejecting exact output at the
        # cursor because other tools appended more history after it.
        end = min(observed_bytes, offset + _MAX_WAKE_OBSERVATION_BYTES)
        for _, record in _records(stream, offset, end):
            payload = record.get("payload")
            if not isinstance(payload, dict):
                return False
            # A late tool result can follow the end of this Turn before the next starts.
            if record.get("type") == "event_msg" and payload.get("type") in ("task_started", *_TURN_END_EVENTS):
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
                for packet in _context_pages(text):
                    if packet.get("schema_version") == "heartbeat_agent_input_v1" and verified_wake_receipt(state, packet):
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
                try:
                    verified = isinstance(anchor, dict) and _presented(state, anchor)
                except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError):
                    # A missing or cut record cannot prove delivery. Keep the
                    # nonce so this full output can supply a new native anchor.
                    verified = False
                if verified:
                    wake["presentation_verified"] = True
                    _save(root, state)
                    return True, wake["nonce"]
                return False, wake["nonce"]
            nonce = uuid.uuid4().hex
            state["heartbeat_wake"] = {"identity": identity, "nonce": nonce}
            _save(root, state)
            return False, nonce
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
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
