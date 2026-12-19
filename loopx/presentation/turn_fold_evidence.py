"""Presentation index and bounded readback of committed Turn context folds."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..authority import validate_public_safe_text
from ..control_plane.content_digest import BARE_SHA256_PATTERN
from ..control_plane.runtime.file_paths import open_binary_read_sharing_delete
from ..file_lock import write_json_atomic


TURN_KEY_RE = re.compile(r"^sha256:(?P<digest>[0-9a-f]{64})$")
_FOLD_APPLICATION_FIELDS = frozenset({
    "goal_id", "agent_id", "todo_id", "turn_instance_id", "turn_key",
    "folded_todo_id", "folded_turn_instance_id", "receipt_sha256",
})
_FOLD_APPLICATION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@+-]{0,159}")
_RECENT_FOLDS_BYTES = 16 * 1024
_RECENT_FOLDS_LIMIT = 8
logger = logging.getLogger(__name__)


def journal_settlement_identity(journal: Mapping[str, Any]) -> Mapping[str, Any] | None:
    stored_plan = journal.get("plan")
    if not isinstance(stored_plan, Mapping):
        return None
    transaction = stored_plan.get("transaction")
    if not isinstance(transaction, Mapping):
        return None
    settlement_plan = transaction.get("settlement_plan")
    if not isinstance(settlement_plan, Mapping):
        return None
    identity = settlement_plan.get("identity")
    return identity if isinstance(identity, Mapping) else None


def fold_application_for_host_request(
    journal: Mapping[str, Any],
    dispatched_request: Mapping[str, Any],
) -> dict[str, str] | None:
    """Select the compact lineage of a prepared fold in the finalized request."""
    fold = dispatched_request.get("semantic_unit_fold")
    if (
        not isinstance(fold, Mapping)
        or fold.get("operator") != "FoldToReceipt"
        or fold.get("status") != "committed"
        or fold.get("preserves_raw_state") is not False
        or not isinstance(fold.get("replacement_text"), str)
        or not fold["replacement_text"]
    ):
        return None
    prepared = journal.get("semantic_unit_fold")
    if not isinstance(prepared, Mapping) or prepared.get("operator") != "FoldToReceipt" or any(
        prepared.get(field) != fold.get(field)
        for field in ("receipt_sha256", "todo_id", "turn_instance_id")
    ):
        return None
    identity = journal_settlement_identity(journal)
    turn_key = journal.get("turn_key")
    if (
        identity is None
        or turn_key != dispatched_request.get("turn_key")
        or identity.get("goal_id") != journal.get("goal_id")
        or identity.get("todo_id") == fold.get("todo_id")
    ):
        return None
    return _public_fold_application({
        "goal_id": journal.get("goal_id"),
        "agent_id": identity.get("agent_id"),
        "todo_id": identity.get("todo_id"),
        "turn_instance_id": identity.get("turn_instance_id"),
        "turn_key": turn_key,
        "folded_todo_id": fold.get("todo_id"),
        "folded_turn_instance_id": fold.get("turn_instance_id"),
        "receipt_sha256": fold.get("receipt_sha256"),
    }, goal_id=journal.get("goal_id"))


def prepare_host_fold_observer(
    journal: dict[str, Any],
    request: Mapping[str, Any],
    finalize_request: Any,
) -> tuple[list[dict[str, str] | None], Any]:
    journal.pop("semantic_unit_fold_application", None)
    box: list[dict[str, str] | None] = [
        fold_application_for_host_request(journal, request) if finalize_request is None else None
    ]
    if finalize_request is None:
        return box, None

    def observe(source: Mapping[str, Any]) -> Mapping[str, Any]:
        dispatched = finalize_request(source)
        box[0] = fold_application_for_host_request(journal, dispatched)
        return dispatched

    return box, observe


def _public_fold_application(value: Any, *, goal_id: object) -> dict[str, str] | None:
    if (
        not isinstance(value, Mapping)
        or set(value) != _FOLD_APPLICATION_FIELDS
        or value["goal_id"] != goal_id
        or any(not isinstance(item, str) or not _FOLD_APPLICATION_ID.fullmatch(item)
               for item in value.values())
        or not TURN_KEY_RE.fullmatch(value["turn_key"])
        or not BARE_SHA256_PATTERN.fullmatch(value["receipt_sha256"])
    ):
        return None
    try:
        for key, item in value.items():
            validate_public_safe_text(str(key), item)
    except ValueError:
        return None
    return dict(value)


def project_turn_fold_application(journal: Mapping[str, Any]) -> dict[str, str] | None:
    if "typed_result" not in (journal.get("completed_phases") or ()):
        return None
    value = _public_fold_application(
        journal.get("semantic_unit_fold_application"), goal_id=journal.get("goal_id"),
    )
    identity = journal_settlement_identity(journal)
    if (
        value is None or identity is None
        or value["turn_key"] != journal.get("turn_key")
        or value["folded_todo_id"] == value["todo_id"]
        or any(value[field] != identity.get(field) for field in (
            "goal_id", "agent_id", "todo_id", "turn_instance_id",
        ))
    ):
        return None
    return value


def _read_fold_application_index(path: Path, goal_id: str) -> list[dict[str, str]]:
    try:
        with open_binary_read_sharing_delete(path) as stream:
            data = stream.read(_RECENT_FOLDS_BYTES + 1)
    except FileNotFoundError:
        return []
    if len(data) > _RECENT_FOLDS_BYTES:
        raise ValueError("Fold application index exceeds its read budget")
    payload = json.loads(data)
    if not isinstance(payload, dict) or payload.get("goal_id") != goal_id:
        raise ValueError("Fold application index belongs to another Goal")
    rows = payload.get("applications")
    if not isinstance(rows, list) or len(rows) > _RECENT_FOLDS_LIMIT:
        raise ValueError("Fold application index has invalid coverage")
    result = []
    for row in rows:
        application = _public_fold_application(row, goal_id=goal_id)
        if application is None:
            raise ValueError("Fold application index has invalid lineage")
        result.append(application)
    return result


def read_recent_turn_fold_applications(
    runtime_root: Path, *, goal_id: str,
) -> list[dict[str, str]] | None:
    path = runtime_root / "goals" / goal_id / "turns" / "recent_fold_applications.json"
    try:
        return _read_fold_application_index(path, goal_id)
    except (OSError, ValueError):
        return None


def read_indexed_turn_fold_application(
    runtime_root: Path, *, goal_id: str, turn_key: str,
) -> dict[str, str] | None:
    """Recheck a selected index entry against its one canonical Turn."""
    from ..control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

    indexed = next((
        item for item in read_recent_turn_fold_applications(runtime_root, goal_id=goal_id) or ()
        if item["turn_key"] == turn_key
    ), None)
    if indexed is None:
        return None
    journal = load_turn_journal(turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key))
    if journal is None or journal.get("status") != "committed":
        return None
    actual = project_turn_fold_application(journal)
    return actual if actual == indexed else None


def index_committed_fold_application(
    path: Path, journal: Mapping[str, Any], *, goal_route: tuple[Path, str] | None,
) -> None:
    if journal.get("status") != "committed":
        return
    application = project_turn_fold_application(journal)
    if application is None:
        return
    index = path.with_name("recent_fold_applications.json")
    goal_id = application["goal_id"]
    if goal_route is None or goal_route[1] != goal_id:
        return
    try:
        previous = _read_fold_application_index(index, goal_id)
        if any(item["turn_key"] == application["turn_key"] for item in previous):
            return
        write_json_atomic(
            index, {"goal_id": goal_id, "applications": [application, *previous][:_RECENT_FOLDS_LIMIT]},
            mode=0o600, fsync_directory=True, separators=(",", ":"),
        )
    except (OSError, ValueError):
        logger.warning("Turn committed but the fold application index could not be refreshed")
