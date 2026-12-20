"""One stdin JSON request, one stdout JSON response. Doctor has no side effects."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
from typing import Any

from .config import load_profile
from .runtime import capture
from .transport import Client

_PROTOCOL = "turn_memory_provider_v1"
RECALL_DEADLINE_SECONDS = 4.2
CAPTURE_DEADLINE_SECONDS = 4.5


def _string(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("missing string")
    return value


def run(request: dict[str, Any], *, directory: Path) -> dict[str, Any]:
    if request.get("schema_version") != _PROTOCOL or request.get("operation") not in ("recall", "capture"):
        raise ValueError("invalid turn memory operation")
    operation = request["operation"]
    scope = request["scope"]
    profile = load_profile(
        directory, _string(scope["goal_id"]), _string(scope["agent_id"]), scope["goal_instance_id"],
    )
    for key in ("session_key", "event_id", "request_id"):
        if len(bytes.fromhex(_string(request[key]))) != 32:
            raise ValueError("invalid identity")
    content = request["content"]
    client = Client(
        profile,
        deadline=time.monotonic()
        + (RECALL_DEADLINE_SECONDS if operation == "recall" else CAPTURE_DEADLINE_SECONDS),
    )
    if operation == "recall":
        client.check_scope()
        result = {"items": client.recall(_string(content["query"]))}
    else:
        if not isinstance(content["compacted"], bool) or content["source"] not in (
            "managed_turn", "quota", "direct_chat", "lark_mention",
        ):
            raise ValueError("invalid capture")
        _string(content["inbound"])
        _string(content["outbound"])
        result = capture(directory, client, request)
    return {"ok": True, "schema_version": _PROTOCOL, "operation": operation,
            "request_id": request["request_id"], **result}


def main() -> int:
    if sys.argv[1:] == ["--doctor"]:
        print(json.dumps({"ok": True, "protocol": _PROTOCOL, "network_checked": False}))
        return 0
    try:
        request = json.loads(sys.stdin.buffer.read(262145))
        result = run(request, directory=Path(os.environ["LOOPX_EXTENSION_DATA"]))
    except Exception:  # Never include request text, auth data, local paths or HTTP errors.
        print('{"ok":false}')
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
