"""Private experimental supervisor log, independent of Todo state authority.

Python owns locked JSONL publication using the existing durable file primitives.
TypeScript owns append identity and sequence admission. Only proposals and host
receipts are records here; there is no replay into Goal state or Markdown.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..runtime.document_io import atomic_write_state_text, verify_state_text_durable

EVENT_CONTRACT = json.loads(
    (Path(__file__).parent.parent / "supervisor_event_contract.json").read_text(encoding="utf-8")
)
SUPERVISOR_PROPOSED = EVENT_CONTRACT["proposal"]


class SupervisorEventError(ValueError):
    """Invalid supervisor log; never treat unreadable history as empty."""


class SupervisorEventConflictError(SupervisorEventError):
    """An existing identity names different semantic content."""


class SupervisorEventCommitUnknownError(SupervisorEventError):
    """Publication may have landed; inspect before repeating business work."""


def _validate_event(event: Any, *, stored: bool) -> dict[str, Any]:
    if not isinstance(event, dict) or event.get("schema_version") != EVENT_CONTRACT["schema"]:
        raise SupervisorEventError("unsupported experimental supervisor log schema")
    if event.get("event_type") not in {SUPERVISOR_PROPOSED, EVENT_CONTRACT["receipt"]}:
        raise SupervisorEventError("supervisor log accepts only proposals and receipts")
    if event.get("privacy") != EVENT_CONTRACT["privacy"]:
        raise SupervisorEventError("supervisor log must remain local_private")
    for field in ("event_id", "goal_id", "recorded_at"):
        if not isinstance(event.get(field), str) or not event[field].strip():
            raise SupervisorEventError(f"supervisor event requires {field}")
    for field in ("refs", "payload"):
        if not isinstance(event.get(field), dict):
            raise SupervisorEventError(f"supervisor event {field} must be an object")
    if stored:
        seq = event.get("append_sequence")
        if type(seq) is not int or not 0 < seq <= 2**53 - 1:
            raise SupervisorEventError("supervisor sequence must be a positive safe integer")
    return dict(event)


@dataclass
class SupervisorEventStore:
    path: Path

    def load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        events: list[dict[str, Any]] = []
        ids: set[str] = set()
        for line_number, line in enumerate(self.path.read_text(encoding="utf-8").split("\n"), 1):
            if not line.strip():
                continue
            try:
                event = _validate_event(json.loads(line), stored=True)
            except (ValueError, TypeError) as exc:
                raise SupervisorEventError(f"invalid supervisor log row {line_number}: {exc}") from exc
            if event["event_id"] in ids or event["append_sequence"] != len(events) + 1:
                raise SupervisorEventError("supervisor log identities/sequences are inconsistent")
            if events and event["goal_id"] != events[0]["goal_id"]:
                raise SupervisorEventError("supervisor log mixes Goals")
            ids.add(event["event_id"])
            events.append(event)
        return events

    def publish_locked(self, event: dict[str, Any], *, replay: bool,
        events: list[dict[str, Any]],
    ) -> None:
        """Publish the admitted event or verify durability after a lost reply."""
        requested = _validate_event(event, stored=True)
        if not replay and requested["append_sequence"] != len(events) + 1:
            raise SupervisorEventError("supervisor append sequence mismatch")
        try:
            if replay:
                verify_state_text_durable(self.path, self.path.read_bytes().decode("utf-8"))
                return
            text = "".join(json.dumps(item, sort_keys=True, ensure_ascii=False) + "\n"
                for item in [*events, requested])
            atomic_write_state_text(self.path, text)
        except OSError as error:
            raise SupervisorEventCommitUnknownError(
                "supervisor publication uncertain; inspect the original decision/receipt before retrying"
            ) from error
