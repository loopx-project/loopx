"""Project authenticated LoopX card decisions into one source-bound capture.

The Chat action store remains the durable receipt owner.  This adapter emits a
minimal public-safe source for benchmark-toolkit; it never copies operation
payloads, card contents, principals, transcripts, or host-native traces.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from ...control_plane.runtime.document_io import atomic_write_state_text
from ...control_plane.runtime.file_paths import windows_extended_path
from ...extensions.chat_receipts import CardDecision, read_card_decisions
from .benchmark_regular_file_io import read_regular_text


_CHANNELS = (
    "loopx_operation_confirmation",
    "loopx_team_plan_review",
)
_OMITTED = (
    "active_attention_time",
    "dashboard_and_private_chat_actions_without_authenticated_callbacks",
    "pending_and_expired_requests",
    "runtime_native_approvals",
)


def _instant(value: object, *, field: str) -> datetime:
    token = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(token.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(timezone.utc)


def _capture_instant(value: object, *, field: str) -> tuple[datetime, str]:
    token = str(value or "").strip()
    if not token.endswith("Z"):
        raise ValueError(f"{field} must be a UTC timestamp ending in Z")
    parsed = _instant(token, field=field)
    return parsed, _canonical(parsed)


def _canonical(value: datetime) -> str:
    timespec = "seconds" if value.microsecond == 0 else "milliseconds"
    return value.isoformat(timespec=timespec).replace("+00:00", "Z")


def _object(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _receipt(decision: CardDecision, goal_id: str) -> dict[str, str]:
    operation = decision.action_kind == "operation.execute"
    return {
        "schema_version": "loopx_human_attention_receipt_v1",
        "receipt_id": "loopx-card-" + decision.identity_digest[:32],
        "proposal_id": decision.proposal_id,
        "goal_id": goal_id,
        "action_kind": decision.action_kind,
        "source_channel": _CHANNELS[0] if operation else _CHANNELS[1],
        "actor_class": decision.actor_class,
        "verification_kind": decision.verification_kind,
        "decision_outcome": decision.decision,
        "authority_effect": "granted" if decision.decision == "confirm" else "denied",
        "delivered_at": _canonical(decision.delivered_at),
        "confirmed_at": _canonical(decision.confirmed_at),
        "attention_kind": "approval" if operation else "review",
    }


def _publish(path: Path, text: str) -> None:
    target = windows_extended_path(path)
    if target.is_symlink():
        raise ValueError("LoopX attention artifact path cannot be a symlink")
    try:
        existing = read_regular_text(target, encoding="utf-8", reject_hardlinks=False)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ValueError("LoopX attention artifact conflicts with existing bytes") from exc
    else:
        if existing != text:
            raise ValueError("LoopX attention artifact conflicts with existing bytes")
        return
    try:
        atomic_write_state_text(target, text, create_only=True)
    except FileExistsError:
        if target.is_symlink():
            raise ValueError("LoopX attention artifact path cannot be a symlink")
        try:
            existing = read_regular_text(target, encoding="utf-8", reject_hardlinks=False)
        except OSError as exc:
            raise ValueError("LoopX attention artifact conflicts with existing bytes") from exc
        if existing != text:
            raise ValueError("LoopX attention artifact conflicts with existing bytes")


def prepare_verified_loopx_human_attention(
    *,
    runtime_root: Path,
    input_value: Mapping[str, Any],
    source_root: Path,
    start: str,
    end: str,
) -> tuple[dict[str, Any], dict[str, str]]:
    """Compose input and artifacts without mutating the source root."""

    input_data = deepcopy(dict(input_value))
    scope = _object(input_data.get("scope"))
    sources = input_data.get("sources")
    if scope is None or not isinstance(sources, list):
        raise ValueError("Trajectory input requires scope and sources")
    if input_data.get("human_attention_source_id") is not None:
        raise ValueError("Trajectory input already binds a human attention capture")
    goal_id = str(scope.get("goal_id") or "")
    if not goal_id:
        raise ValueError("Trajectory input requires a Goal scope")
    start_at, canonical_start = _capture_instant(start, field="LoopX attention start")
    end_at, canonical_end = _capture_instant(end, field="LoopX attention end")
    if end_at < start_at:
        raise ValueError("LoopX attention end must not precede start")
    decisions = read_card_decisions(runtime_root, goal_id=goal_id, start=start_at, end=end_at)
    projected = [_receipt(decision, goal_id) for decision in decisions]
    projected.sort(key=lambda row: (row["confirmed_at"], row["receipt_id"]))
    if len(projected) > 10_000:
        raise ValueError("LoopX attention capture exceeds 10000 decisions")

    header = {
        "schema_version": "loopx_human_attention_receipts_v1",
        "scope": dict(scope),
        "start": canonical_start,
        "end": canonical_end,
        "complete": False,
        "channels": list(_CHANNELS),
        "omitted": list(_OMITTED),
    }
    receipt_text = "\n".join(
        json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        for row in [header, *projected]
    )
    receipt_digest = hashlib.sha256(receipt_text.encode("utf-8")).hexdigest()
    receipt_id = "loopx-human-attention-receipts-" + receipt_digest[:16]
    receipt_artifact = f"{receipt_id}.jsonl"

    events = []
    for line_number, row in enumerate(projected, 2):
        delivered_at = _instant(row["delivered_at"], field="delivery.delivered_at")
        confirmed_at = _instant(row["confirmed_at"], field="confirmation.confirmed_at")
        request = (
            {"start": row["delivered_at"], "end": row["confirmed_at"]}
            if start_at <= delivered_at <= confirmed_at <= end_at
            else None
        )
        events.append(
            {
                "event_id": row["receipt_id"],
                "episode_id": None,
                "kind": row["attention_kind"],
                "necessity": "unknown",
                "occurred_at": row["confirmed_at"],
                "active": None,
                "request": request,
                "citation": {
                    "source_id": receipt_id,
                    "first_line": line_number,
                    "last_line": line_number,
                },
            }
        )
    capture = {
        "schema_version": "trajectory_human_attention_v1",
        "scope": dict(scope),
        "start": canonical_start,
        "end": canonical_end,
        "complete": False,
        "events": events,
    }
    capture_text = json.dumps(
        capture, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    capture_digest = hashlib.sha256(capture_text.encode("utf-8")).hexdigest()
    capture_id = "loopx-human-attention-capture-" + capture_digest[:16]
    capture_artifact = f"{capture_id}.json"

    existing_ids = {
        str(source.get("id") or "")
        for source in sources
        if isinstance(source, Mapping)
    }
    if existing_ids.intersection({receipt_id, capture_id}):
        raise ValueError("Generated LoopX attention source ID already exists")
    additions = [
        {
            "id": receipt_id,
            "artifact": receipt_artifact,
            "artifact_sha256": receipt_digest,
            "first_line": 1,
            "text": receipt_text,
        },
        {
            "id": capture_id,
            "artifact": capture_artifact,
            "artifact_sha256": capture_digest,
            "first_line": 1,
            "text": capture_text,
        },
    ]
    input_data["sources"] = [*sources, *additions]
    input_data["human_attention_source_id"] = capture_id
    return input_data, {
        receipt_artifact: receipt_text,
        capture_artifact: capture_text,
    }


def publish_verified_loopx_human_attention(
    *,
    source_root: Path,
    artifacts: Mapping[str, str],
) -> None:
    """Publish already-composed artifacts with digest-idempotent create-only IO."""

    root = windows_extended_path(source_root).resolve(strict=True)
    for artifact, text in artifacts.items():
        relative = PurePosixPath(artifact)
        if (
            relative.is_absolute()
            or ".." in relative.parts
            or "\\" in artifact
            or len(relative.parts) != 1
        ):
            raise ValueError("LoopX attention artifact path must be a source filename")
        _publish(root / artifact, text)
