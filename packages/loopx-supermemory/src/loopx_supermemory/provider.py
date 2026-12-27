"""One stdin JSON request, one stdout JSON response. Doctor has zero side effects."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from .config import load_profile
from .transport import RecallClient, SupermemoryClient

PROTOCOL = "turn_memory_provider_v1"
RECALL_DEADLINE_SECONDS = 4.2


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"missing string: {label}")
    return value


def _validate_identities(request: dict[str, Any]) -> None:
    for key in ("session_key", "event_id", "request_id"):
        raw = _require_str(request.get(key), key)
        if len(bytes.fromhex(raw)) != 32:
            raise ValueError(f"invalid 32-byte hex identity: {key}")


def run(
    request: dict[str, Any],
    *,
    directory: Path,
    client_override: RecallClient | None = None,
) -> dict[str, Any]:
    """Execute one validated turn_memory_provider_v1 request (Phase 1 recall-only)."""
    if request.get("schema_version") != PROTOCOL or request.get("operation") not in ("recall", "capture"):
        raise ValueError("invalid turn memory operation")
    operation = request["operation"]
    scope = request.get("scope")
    if not isinstance(scope, dict):
        raise ValueError("missing scope")
    profile = load_profile(
        directory,
        _require_str(scope.get("goal_id"), "scope.goal_id"),
        _require_str(scope.get("agent_id"), "scope.agent_id"),
        scope.get("goal_instance_id"),
    )
    _validate_identities(request)

    if operation == "capture":
        # Phase 1 enforces explicit recall-only mode without mutating external memory.
        return {
            "ok": True,
            "schema_version": PROTOCOL,
            "operation": "capture",
            "request_id": request["request_id"],
            "status": "recall_only_mode",
            "external_writes_performed": False,
        }

    content = request.get("content")
    if not isinstance(content, dict):
        raise ValueError("missing content")
    query = _require_str(content.get("query"), "content.query")
    client: RecallClient = client_override or SupermemoryClient(
        profile,
        deadline=time.monotonic() + RECALL_DEADLINE_SECONDS,
    )
    items = client.recall(query)
    # Exact 5-field turn_memory_provider_v1 recall response (no extra keys).
    return {
        "ok": True,
        "schema_version": PROTOCOL,
        "operation": "recall",
        "request_id": request["request_id"],
        "items": items,
    }


def doctor_report() -> dict[str, Any]:
    """Read-only health report with zero network calls or secret disclosure."""
    return {
        "ok": True,
        "extension": "loopx-supermemory",
        "protocol": PROTOCOL,
        "api_version": "v5",
        "mode": "recall_only",
        "namespace_isolation": "goal_id+goal_instance_id+agent_id",
        "network_checked": False,
    }


def main() -> int:
    if sys.argv[1:] == ["--doctor"]:
        print(json.dumps(doctor_report(), ensure_ascii=False))
        return 0
    try:
        raw = sys.stdin.buffer.read(262145)
        if len(raw) > 262144:
            raise ValueError("request too large")
        request = json.loads(raw)
        if not isinstance(request, dict):
            raise ValueError("request must be a JSON object")
        result = run(request, directory=Path(os.environ["LOOPX_EXTENSION_DATA"]))
    except Exception:  # Never leak request text, auth data, local paths or HTTP errors.
        print('{"ok":false}')
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
