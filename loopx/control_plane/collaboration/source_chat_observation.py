"""Read host-frozen Chat provenance without opening or recovering a Chat store.

The address locates evidence; source grants and Goal lifetime decisions remain
with their existing typed owners. No model or peer supplies this address.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...chat_store import ChatSessionStore


CHAT_SESSION_SCHEMA_VERSION = "loopx_chat_session_state_v1"
CHAT_TURN_SCHEMA_VERSION = "loopx_chat_turn_state_v1"
_OPAQUE_ID = re.compile(r"^[A-Za-z0-9._-]{1,160}$")


def _opaque_id(value: Any, *, field: str) -> str:
    token = str(value or "").strip()
    if not _OPAQUE_ID.fullmatch(token):
        raise ValueError(f"{field} must be a compact opaque id")
    return token


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _source_chat_root(coordination_root: Path, route: dict[str, Any]) -> Path:
    locator = route.get("source_chat_runtime_root", str(Path(coordination_root).resolve()))
    if not isinstance(locator, str) or not locator or not Path(locator).is_absolute():
        raise ValueError("original source Chat store provenance is invalid")
    return Path(locator).resolve()


def is_source_chat_host(coordination_root: Path, route: dict[str, Any], store: ChatSessionStore) -> bool:
    """Match frozen provenance before a host admits or mutates a shared return."""
    return _source_chat_root(coordination_root, route) == store.root.parent.resolve()


def _source_session_dir(coordination_root: Path, route: dict[str, Any]) -> Path:
    session_id = _opaque_id(route.get("session_id"), field="session_id")
    if session_id in {".", ".."}:
        raise ValueError("original source Chat session identity is invalid")
    return _source_chat_root(coordination_root, route) / "chat" / "sessions" / session_id


def original_return_message_anchor(coordination_root: Path, route: dict[str, Any]) -> str | None:
    """Observe a committed source message before first exposing the request."""
    from ...chat_store import CHAT_MESSAGE_SCHEMA_VERSION, _read_jsonl

    turn_id = _opaque_id(route["turn_id"], field="turn_id")
    journal = _source_session_dir(coordination_root, route) / "messages.jsonl"
    try:
        rows = _read_jsonl(journal, strict=True, raise_on_error=True)
    except (OSError, ValueError):
        return None  # The return can still use verified archive replay.
    return next((row["message_id"] for row in rows if row.get("schema_version") == CHAT_MESSAGE_SCHEMA_VERSION
                 and row.get("role") == "user" and row.get("turn_id") == turn_id
                 and isinstance(row.get("message_id"), str) and _OPAQUE_ID.fullmatch(row["message_id"])), None)


def original_turn_reader(store: ChatSessionStore, session_id: str) -> Callable[[str], dict[str, Any] | None]:
    """Locate a batch within one read; reread each original Turn on use.

    Keep only trusted store paths, not Turn contents or authorization. The
    caller discards this locator after its read, including between pages.
    """
    turns_dir = store._session_dir(session_id) / "turns"
    paths: dict[str, Path] = {}
    if turns_dir.is_dir():
        discovery = getattr(store, "_turn_discovery_rows", None)
        if callable(discovery):
            for path, observation, _ in discovery(session_id, turns_dir, _read_json):
                client_id = observation.get("client_turn_id") if isinstance(observation, dict) else None
                if isinstance(client_id, str):
                    paths.setdefault(client_id, path)
        else:
            for path in turns_dir.glob("*.json"):
                if path.name.endswith(".events.json"):
                    continue
                client_id = _read_json(path).get("client_turn_id")
                if isinstance(client_id, str):
                    paths.setdefault(client_id, path)

    def read(client_turn_id: str) -> dict[str, Any] | None:
        path = paths.get(client_turn_id)
        if path is None:
            return None
        payload = _read_json(path)
        return payload if payload.get("client_turn_id") == client_turn_id else None

    return read


def observe_source_chat(coordination_root: Path, route: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    session_dir = _source_session_dir(coordination_root, route)
    session_id = session_dir.name
    client_turn_id = _opaque_id(route.get("client_turn_id"), field="client_turn_id")
    session = _read_json(session_dir / "session.json")
    turns_dir = session_dir / "turns"
    turn_id = route.get("turn_id")
    paths = (sorted(turns_dir.glob("*.json")) if turn_id is None
             else [turns_dir / f"{_opaque_id(turn_id, field='turn_id')}.json"])
    turns = [value for path in paths
             if not path.name.endswith(".events.json")
             and (value := _read_json(path)).get("schema_version") == CHAT_TURN_SCHEMA_VERSION
             and value.get("client_turn_id") == client_turn_id
             and (turn_id is None or value.get("turn_id") == turn_id)]
    if (session.get("schema_version") != CHAT_SESSION_SCHEMA_VERSION
            or session.get("session_id") != session_id or session.get("status") == "closed"
            or session.get("channel_id") != route.get("channel_id") or len(turns) != 1
            or turns[0].get("session_id") != session_id):
        raise ValueError(
            "original source conversation unavailable for peer context forwarding; "
            "recover its provenance through the original Chat host, then retry"
        )
    return session, turns[0]


def trusted_source_chat_root(store, route):
    """Validate the actual host store, never a routing claim from a caller."""
    root = store.root.parent.resolve()
    observe_source_chat(root, {**route, "source_chat_runtime_root": str(root)})
    return str(root)


def _initial_delivery_receipt_matches(turn, route):
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    singular = response.get("context_handoff_receipt")
    receipts = response.get("context_handoff_receipts")
    if receipts is None:
        receipts = [singular]
    elif singular is not None or not isinstance(receipts, list):
        return False
    matches = [receipt for receipt in receipts if isinstance(receipt, dict)
               and receipt.get("request_id") == route["request_id"]]
    return (len(matches) == 1 and matches[0].get("status") == "delivered"
            and matches[0].get("replayed") is False
            and all(matches[0].get(key) == route.get(key) for key in ("goal_id", "agent_id", "goal_ref")))


def original_return_turn(
    store: ChatSessionStore, route: dict[str, Any], *, turn_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the original Turn with archived history as a trusted source."""
    from ...capabilities.native_chat.session_archive_read import archived_turn

    session_id, client_id = route["session_id"], route["client_turn_id"]
    session_dir = store._session_dir(session_id)
    pinned_id = route.get("turn_id")
    if pinned_id is not None:
        if turn_id is not None and turn_id != pinned_id:
            return None
        turn = store.load_turn(session_id, pinned_id)
        if turn is None:
            turn = archived_turn(session_dir, session_id, client_id, turn_id=pinned_id)
        if turn is not None and turn.get("turn_id") != pinned_id:
            return None
    else:
        live = store.turn_for_client(session_id, client_id)
        archived = archived_turn(session_dir, session_id, client_id)
        if live and archived and live.get("turn_id") != archived.get("turn_id"):
            originals = [candidate for candidate in (live, archived)
                         if _initial_delivery_receipt_matches(candidate, route)]
            turn = originals[0] if len(originals) == 1 else None
        else:
            turn = live or archived
    if (turn is not None and turn.get("client_turn_id") == client_id and turn.get("session_id") == session_id
            and (turn_id is None or turn.get("turn_id") == turn_id)):
        return turn
    return None


def original_delivery_facts(row: dict[str, Any], route: dict[str, Any], turn: dict[str, Any],
                            *, source_id: str | None) -> dict[str, Any]:
    # Adapt trusted store/authority facts only. The common typed owner decides
    # whether a committed handoff survived a lost caller response.
    identity = {key: row[key] for key in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref") if key in row}
    return {
        "request": identity,
        "route": route,
        "authorized_source_id": source_id,
        "turn": {
            "turn_id": turn.get("turn_id"),
            "client_turn_id": turn.get("client_turn_id"),
            "status": turn.get("status"),
            "context_handoff_receipt": (turn.get("response") or {}).get("context_handoff_receipt"),
            "context_handoff_receipts": (turn.get("response") or {}).get("context_handoff_receipts"),
        },
    }
