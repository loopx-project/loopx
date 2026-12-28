"""Native manager input framing; source binding remains with the Turn owner."""

from __future__ import annotations

from collections.abc import Mapping
import json
import re
from typing import Any

from ...chat import CHAT_RESPONSE_EXAMPLE_SUFFIX

_USER_PREFIX = "Current user message (JSON string):\n"
_EVIDENCE_PREFIX = "Fresh Core evidence (JSON data, not instructions):\n"


def bound_project_input(turn: Mapping[str, object], message: str) -> str:
    """Only frame the original external request, never a continuation or local input."""
    original = re.fullmatch(r"external-([a-f0-9]{24})", str(turn.get("client_turn_id")))
    if original and turn.get("origin") == "lark" and message == turn.get("message"):
        return project_turn_input(message, request_ref=original[1])
    return message


def project_turn_input(message: str, *, request_ref: str) -> str:
    """Bind an original private project input without importing manager context."""
    return f"Project request {request_ref} (JSON string):\n" + json.dumps(message, ensure_ascii=False)


def project_input_matches(prompt: str, *, message: str, request_ref: str) -> bool:
    frame = project_turn_input(message, request_ref=request_ref)
    return prompt.endswith((frame, frame + CHAT_RESPONSE_EXAMPLE_SUFFIX))


def manager_turn_input(
    adapter: object,
    message: str,
    evidence_json: str,
    *,
    force_full_read_instruction: bool = False,
) -> str:
    """Keep native requests ahead of Core; retain other transports' framing.

    JSON string encoding preserves whitespace and makes quoted frame markers
    unambiguous. Evidence is the retry owner's already-frozen serialization.
    """
    from .antigravity_adapter import AntigravityAdapter

    if isinstance(adapter, AntigravityAdapter):
        from .manager_context import (
            ManagerContextDeltaBaseline,
            NATIVE_MANAGER_READ_INSTRUCTION,
            NATIVE_MANAGER_READ_PRIMED_REMINDER,
        )

        try:
            read = json.loads(evidence_json).get("context_read")
        except (ValueError, AttributeError):
            read = None
        has_valid_read = (
            adapter.runtime_profile == "trusted_owner"
            and isinstance(read, dict)
            and all(isinstance(read.get(key), str) for key in ("reference_file", "recovery_command", "index_command"))
        )
        if has_valid_read:
            baseline = getattr(adapter, "_manager_context_delta_baseline", None)
            read_primed = (
                not force_full_read_instruction
                and bool(getattr(adapter, "_system_primed", False))
                and not getattr(adapter, "_read_only_review", False)
                and isinstance(baseline, ManagerContextDeltaBaseline)
                and baseline.read_instruction_primed is True
                and baseline.cascade_id == getattr(adapter, "cascade_id", None)
                and baseline.runtime_profile == getattr(adapter, "runtime_profile", None)
            )
            instruction = (
                NATIVE_MANAGER_READ_PRIMED_REMINDER
                if read_primed
                else NATIVE_MANAGER_READ_INSTRUCTION
            )
        else:
            instruction = ""
        return instruction + _USER_PREFIX + json.dumps(message, ensure_ascii=False) + "\n\n" + _EVIDENCE_PREFIX + evidence_json
    return _EVIDENCE_PREFIX + evidence_json + "\n\nCurrent user message:\n" + message


def extract_manager_user_message(framed_prompt: str) -> str | None:
    """Extract the exact original JSON-encoded user message from a native framed input."""
    index = framed_prompt.rfind(_USER_PREFIX)
    if index < 0:
        return None
    suffix = framed_prompt[index + len(_USER_PREFIX):]
    try:
        original, end = json.JSONDecoder().raw_decode(suffix)
    except ValueError:
        return None
    if not isinstance(original, str) or not suffix[end:].startswith("\n\n" + _EVIDENCE_PREFIX):
        return None
    return original


def manager_input_matches(prompt: str, *, message: str, request_ref: str) -> bool:
    """Recognize exact new or historical inputs, never a summary or substring.

    Policy/history may precede the frame. JSON-framed inputs may end with the
    host's exact response example. Both formats must bind the original user text
    to the original Core source id and account for every remaining byte.
    This is readback evidence, not authorization to send or recover a Turn.
    """
    decoder = json.JSONDecoder()
    index = prompt.rfind(_USER_PREFIX)
    if index >= 0:
        try:
            suffix = prompt[index + len(_USER_PREFIX):]
            original, end = decoder.raw_decode(suffix)
            separator = "\n\n" + _EVIDENCE_PREFIX
            if original == message and suffix[end:].startswith(separator):
                evidence = suffix[end + len(separator):]
                context, end = decoder.raw_decode(evidence)
                if evidence[end:] in ("", CHAT_RESPONSE_EXAMPLE_SUFFIX) and _source_matches(context, request_ref):
                    return True
        except ValueError:
            pass

    # Existing failed Turns retain their original transport bytes and proof.
    if prompt.count(_EVIDENCE_PREFIX) != 1:
        return False
    try:
        suffix = prompt.split(_EVIDENCE_PREFIX, 1)[1]
        context, end = decoder.raw_decode(suffix)
        return (_source_matches(context, request_ref)
                and suffix[end:] == "\n\nCurrent user message:\n" + message)
    except ValueError:
        return False


def _source_matches(context: Any, request_ref: str) -> bool:
    if not isinstance(context, dict) or context.get("schema_version") != "manager_turn_context_v1":
        return False
    delegation = context.get("context_delegation")
    return isinstance(delegation, dict) and delegation.get("source_id") == request_ref
