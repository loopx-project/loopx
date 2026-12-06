"""Read an eligible Ark result from the operator-owned receipt store."""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loopx.extensions.turn_host import build_result, parse_model_json

from .config import Config, config_digest, digest, require_request
from .receipt import CleanupStatus, Receipt, Stage, ToolStage

_MAX_RECEIPT_BYTES = 1_048_576
_MAX_CANDIDATE_BYTES = 256_000
MAX_LOOKUP_REQUEST_BYTES = 256_000
_TURN_KEY = re.compile(r"sha256:[0-9a-f]{64}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _refused(reason: str) -> dict[str, Any]:
    return {"ok": False, "reason": reason}


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(_token: str) -> None:
    raise ValueError("non-finite JSON constant")


def _decode_object(raw: bytes) -> dict[str, Any]:
    data = json.loads(
        raw.decode("utf-8"), object_pairs_hook=_json_object, parse_constant=_reject_constant,
    )
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    return data


def decode_lookup_request(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_LOOKUP_REQUEST_BYTES:
        raise ValueError("lookup request exceeds byte limit")
    return _decode_object(raw)


def _open_regular_receipt(path: Path) -> int:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    descriptor = os.open(path, flags)
    try:
        opened = os.fstat(descriptor)
        entry = path.lstat()
        if (
            not stat.S_ISREG(opened.st_mode) or stat.S_ISLNK(entry.st_mode)
            or not stat.S_ISREG(entry.st_mode)
            or (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino)
        ):
            raise ValueError("receipt must be a regular, non-symlink file")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _read_snapshot(path: Path) -> dict[str, Any]:
    with os.fdopen(_open_regular_receipt(path), "rb") as source:
        raw = source.read(_MAX_RECEIPT_BYTES + 1)
    if len(raw) > _MAX_RECEIPT_BYTES:
        raise ValueError("receipt exceeds size limit")
    data = _decode_object(raw)
    if data.get("schema_version") != "loopx_ark_turn_receipt_v0":
        raise ValueError("invalid receipt schema")
    return data


def _has_digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _validate_candidate(
    request: Mapping[str, Any], turn_key: str, candidate: object, terminal_text: object,
) -> None:
    if not isinstance(candidate, dict) or not isinstance(terminal_text, str):
        raise ValueError("missing terminal candidate")
    encoded = json.dumps(candidate, allow_nan=False, ensure_ascii=False, sort_keys=True)
    if len(encoded.encode("utf-8")) > _MAX_CANDIDATE_BYTES:
        raise ValueError("candidate exceeds size limit")
    model_result = parse_model_json(terminal_text)
    if not isinstance(model_result, dict):
        raise ValueError("terminal result is not an object")
    rebuilt = build_result(request, model_result, host_name="Ark Managed Agent")
    if encoded != json.dumps(rebuilt, allow_nan=False, ensure_ascii=False, sort_keys=True):
        raise ValueError("candidate does not match the stored terminal result")

    kind = candidate.get("result_kind")
    if (
        candidate.get("schema_version") != "loopx_turn_result_v0"
        or candidate.get("turn_key") != turn_key
        or candidate.get("completed_phases") != ["host_execute", "typed_result"]
        or not isinstance(kind, str) or not kind.strip()
    ):
        raise ValueError("invalid candidate envelope")


def lookup_result(config: Config, turn_key: str, request: Mapping[str, Any]) -> dict[str, Any]:
    """Return a private Host candidate, subject to the caller's independent validation.

    The caller supplies the original request from its own dispatch record. This
    function never creates a receipt or claims a Turn.
    """
    if not isinstance(turn_key, str) or _TURN_KEY.fullmatch(turn_key) is None:
        return _refused("host_receipt_invalid_request")
    try:
        identity = require_request(request)
        expected_config = config_digest(config)
        expected_binding = digest([request, expected_config], allow_nan=False)
    except (TypeError, ValueError, AttributeError, RecursionError):
        return _refused("host_receipt_invalid_request")
    if turn_key != identity["KEY"]:
        return _refused("host_receipt_binding_mismatch")

    try:
        data = _read_snapshot(Receipt(config.state_dir, turn_key).path)
    except FileNotFoundError:
        return _refused("host_receipt_missing")
    except (OSError, ValueError, RecursionError):
        return _refused("host_receipt_invalid")

    try:
        stage = Stage(data.get("stage"))
        if not _has_digest(data.get("binding")):
            raise ValueError("invalid receipt binding")
        if data["binding"] != expected_binding:
            return _refused("host_receipt_binding_mismatch")
        # Receipt.load persists the prepared snapshot before run records the
        # separate provider-config digest. The binding already includes it.
        if stage == Stage.PREPARED and "provider_config_digest" not in data:
            return _refused("host_receipt_not_finished")
        if not _has_digest(data.get("provider_config_digest")):
            raise ValueError("invalid receipt provider config digest")
        if data["provider_config_digest"] != expected_config:
            return _refused("host_receipt_binding_mismatch")
        tools = data.get("tools")
        cleanup = data.get("cleanup", {})
        if not isinstance(tools, dict) or not isinstance(cleanup, dict):
            raise ValueError("invalid receipt state")
        if (tools and not config.tool_names) or len(tools) > config.max_tool_calls or any(not key for key in tools):
            raise ValueError("invalid tool call inventory")
        if any(not isinstance(tool, dict) or not _has_digest(tool.get("input_digest")) for tool in tools.values()):
            raise ValueError("invalid receipt tool binding")
        tool_stages = {ToolStage(tool.get("stage")) for tool in tools.values()}
        cleanup_statuses = {CleanupStatus(status) for status in cleanup.values()}
        if set(cleanup) - {"session", "agent", "unknown_creation"}:
            raise ValueError("invalid receipt cleanup target")
        if tool_stages - {ToolStage.SENT}:
            return _refused("host_receipt_tool_effect_unknown")
        if stage != Stage.FINISHED or data.get("error") is not None:
            return _refused("host_receipt_not_finished")
        for field in ("agent_id", "session_id", "input_cursor"):
            if not isinstance(data.get(field), str) or not data[field]:
                raise ValueError("missing original dispatch evidence")
        if (
            "unknown_creation" in cleanup or cleanup_statuses != {CleanupStatus.ABSENT}
            or set(cleanup) != {"session", "agent"}
        ):
            return _refused("host_receipt_cleanup_unconfirmed")
        candidate = data.get("candidate")
        _validate_candidate(request, turn_key, candidate, data.get("terminal_text"))
    except (ValueError, TypeError, RecursionError):
        return _refused("host_receipt_invalid")
    return {"ok": True, "candidate": candidate}
