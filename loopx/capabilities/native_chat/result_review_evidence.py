"""Canonical result-review facts; eligibility remains in the typed Core owner."""
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime
import json
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from ...chat.store import ChatSessionStore


def format_link_metadata_review(handoffs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Reclassify plain HTTPS references as original context, never as file inputs."""
    from ...chat import normalize_agent_response
    from ...control_plane.collaboration.inbox import normalize_handoff

    if not handoffs:
        return None
    validation_handoffs = []
    try:
        for handoff in handoffs:
            brief = json.loads(handoff["brief"])
            inputs = brief.get("inputs") if isinstance(brief, dict) else None
            if not isinstance(inputs, list) or not inputs:
                return None
            validation_inputs = []
            for index, item in enumerate(inputs):
                if (not isinstance(item, dict) or set(item) != {"ref", "description"}
                        or not isinstance(item["ref"], str)
                        or any(c.isspace() or ord(c) < 32 or c in "\x7f?#" for c in item["ref"])):
                    return None
                link = urlsplit(item["ref"])
                if (link.scheme != "https" or not link.hostname or link.username is not None
                        or link.password is not None):
                    return None
                # Substitute only the URL for validation; no placeholder is delivered.
                validation_inputs.append({**item, "ref": f"reference-{index}"})
            validation_handoffs.append({**handoff, "brief": {**brief, "inputs": validation_inputs}})
        normalized = normalize_handoff(validation_handoffs)
        if not isinstance(normalized, list) or len(normalized) != len(handoffs):
            return None
        # Keep the complete original brief verbatim, including every URL.
        return normalize_agent_response({"context_handoff": [
            {**item, "brief": {**item["brief"], "context": original["brief"], "inputs": []}}
            for item, original in zip(normalized, handoffs)
        ]})
    except (KeyError, TypeError, ValueError):
        return None  # Other malformed shapes retain the existing format review.


def related_review_basis(value: dict[str, Any]) -> dict[str, Any]:
    """Host event-cache revisions are not result evidence or JS-safe integers.

    Preserve every semantic field, including response, source, state and
    budget; exclude only ChatSessionStore's derived filesystem cache stamp
    at its two known Turn locations, including persisted older reservations.
    """
    basis = deepcopy(value)
    basis["turn"].pop("event_compaction_revision", None)
    basis["request"]["context_recovery"]["original_turn"].pop("event_compaction_revision", None)
    return basis


def delivered_reply_matcher(
    store: "ChatSessionStore", session: dict[str, Any], original: dict[str, Any],
) -> Callable[[str, str], bool]:
    """Compare the admitted request, excluding only verified thread excerpts."""
    from ...extensions.managed_delivery import native_reply_context

    message = original["message"]
    context = native_reply_context(store, session, original, message)

    def matches(turn_id: str, request_ref: str) -> bool:
        later = store.load_turn(session["session_id"], turn_id)
        if (not later or later.get("session_id") != session["session_id"] or later.get("turn_id") != turn_id
                or later.get("client_turn_id") != f"external-{request_ref}"
                or later.get("origin") != original.get("origin") or later.get("status") != "completed"
                or later.get("attachments") or later.get("external_agent_target") or later.get("collaboration_request")):
            return False
        response = later.get("response") or {}
        answer = response.get("message")
        if not isinstance(answer, str) or not answer.strip() or response.get("gate") or response.get("unfinished_work"):
            return False
        if context is None:
            return later.get("message") == message
        return context.same_request(native_reply_context(store, session, later, later.get("message") or ""))

    return matches


def collect_related_result_review(core: Any, row: dict[str, Any], original: dict[str, Any], *,
                           discovery_reads: Any | None = None) -> dict[str, Any] | None:
    """Collect same-question evidence, never equate distinct source identities.

    Core qualifies the complete correlation. Discovery shares only a local
    history index; admission and dispatch read the actual records afresh.
    """
    store = core.controller.store
    messages = (discovery_reads.matching_user_messages(row["session_id"], row["message"])
        if discovery_reads is not None else [item for item in store.messages(row["session_id"], strict=True)
            if item.get("role") == "user" and item.get("text") == row["message"]])
    pinned = ((row.get("context_recovery") or {}).get("related_result_review") or {}).get("request", {}).get("request_ref")
    for message in sorted(messages, key=lambda item: item["created_at"], reverse=True):
        if (message.get("turn_id") == original["turn_id"]
                or datetime.fromisoformat(message["created_at"]) <= datetime.fromisoformat(original["completed_at"])):
            continue
        reviewed = store.load_turn(row["session_id"], message.get("turn_id", ""))
        if not reviewed or reviewed.get("status") != "completed":
            continue
        reservation = core.recovery_context({"session_id": row["session_id"]}, reviewed)
        if not reservation or not reservation.get("unfinished_work") or reservation.get("legacy_result_review"):
            continue
        if pinned is not None and reservation["request_ref"] != pinned:
            continue
        sibling = core.read_request(reservation["request_ref"])
        if (sibling["request_ref"] == row["request_ref"] or sibling.get("message") != row["message"]
                or sibling.get("binding_id") != row["binding_id"] or sibling.get("source") != row["source"]
                or sibling.get("turn_id") != reviewed["turn_id"] or not sibling.get("delivery_verified")):
            continue
        events = store.events_after(row["session_id"], reviewed["turn_id"], None)
        events += store.events_after(row["session_id"], reservation["failed_turn_id"], None)
        return related_review_basis({"request": {key: sibling.get(key) for key in ("request_ref", "binding_id", "source", "session_id",
                    "message", "origin", "command", "status", "turn_id", "delivery_verified", "context_recovery")},
            "turn": reviewed, "steering_observed": any(event.get("kind") == "turn.steered" for event in events)})
    return None
