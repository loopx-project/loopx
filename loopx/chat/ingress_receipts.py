"""Thin Python dispatcher over the TypeScript ingress-receipt store owner."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import cast

from .ingress_common import (
    IngressStoreHostProtocol, LockFileFn, as_dict, chat_store_transact,
    read_chat_json as read_chat_json,
)


def strict_ingress_receipt(
    host: IngressStoreHostProtocol, session_id: str, ingress_id: str,
) -> dict[str, object] | None:
    """Absent is ``None``; any other unreadable receipt fails closed."""
    receipt = chat_store_transact(
        host.root.parent, "receipt.strict", {"session_id": session_id, "client_ingress_id": ingress_id},
    ).get("receipt")
    return as_dict(receipt) if isinstance(receipt, Mapping) else None


def steering_delivery_lock(
    host: IngressStoreHostProtocol, session_id: str, ingress_id: str, *, lock_fn: LockFileFn,
) -> AbstractContextManager[Path]:
    """Serialize one native send and its later readback across controllers."""
    return lock_fn(
        host._ingress_path(session_id, ingress_id).with_suffix(".delivery"),
        agent_id="loopx-chat", operation="chat_steering_delivery",
    )


def create_ingress_receipt(
    host: IngressStoreHostProtocol, session_id: str, *, client_ingress_id: str, mode: str, message: str,
    expected_turn_id: str | None = None, image_fingerprints: list[dict[str, str]] | None = None,
    lock_fn: LockFileFn,
) -> tuple[dict[str, object], bool]:
    """Reserve one idempotent external ingress before provider delivery."""
    del lock_fn
    resp = chat_store_transact(
        host.root.parent, "receipt.create",
        {
            "session_id": session_id, "client_ingress_id": client_ingress_id, "mode": mode,
            "message": str(message), "expected_turn_id": expected_turn_id,
            "image_fingerprints": image_fingerprints,
        },
    )
    return as_dict(resp.get("receipt")), bool(resp.get("created"))


def update_ingress_receipt(
    host: IngressStoreHostProtocol, session_id: str, client_ingress_id: str,
    lock_fn: LockFileFn, /, **changes: object,
) -> dict[str, object]:
    """Update allowed fields on an existing Chat ingress receipt via TypeScript."""
    del lock_fn
    change_dict = dict(changes)
    return as_dict(chat_store_transact(
        host.root.parent, "receipt.update",
        {"session_id": session_id, "client_ingress_id": client_ingress_id, "changes": change_dict},
        number_source=change_dict,
    ).get("receipt"))


def loopx_ingress(host: IngressStoreHostProtocol, session_id: str) -> list[dict[str, object]]:
    """Read the existing ingress ledger via TypeScript."""
    rows = chat_store_transact(host.root.parent, "receipt.loopx", {"session_id": session_id}).get("rows")
    return cast(list[dict[str, object]], rows) if isinstance(rows, list) else []


def has_delivered_live_steer(host: IngressStoreHostProtocol, session_id: str, turn_id: str) -> bool:
    """Return True when the canonical ingress ledger records a confirmed mid-turn steer."""
    return bool(chat_store_transact(
        host.root.parent, "receipt.has_delivered_live_steer", {"session_id": session_id, "turn_id": turn_id},
    ).get("delivered"))
