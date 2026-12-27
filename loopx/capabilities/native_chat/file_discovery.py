"""File-backed Chat journal discovery, fingerprints, and bounded reply image facade."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from copy import deepcopy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from threading import Lock
from typing import Literal, Protocol, TypedDict, TypeVar, cast

from .file_discovery_backlog import (
    QuotaBacklogObservationCache as QuotaBacklogObservationCache,
    _DeferredBacklogRequest as _DeferredBacklogRequest,
    _RecoveryDiscoveryReads as _RecoveryDiscoveryReads,
    _iso_datetime as _iso_datetime,
    _same_store_method as _same_store_method,
    _set_bounded_cache as _set_bounded_cache,
    _summarize_turn_events as _summarize_turn_events,
    observe_quota_backlog_batch as observe_quota_backlog_batch,
    observed_turn_event_summary as observed_turn_event_summary,
    observed_turn_interrupt as observed_turn_interrupt,
)
from .file_discovery_media import (
    REPLY_IMAGE_NAME_PATTERN as REPLY_IMAGE_NAME_PATTERN,
    _REPLY_IMAGE_SIGNATURES as _REPLY_IMAGE_SIGNATURES,
    _REPLY_IMAGE_TYPES as _REPLY_IMAGE_TYPES,
    _check_reply_image as _check_reply_image,
    _preparation_image_identity as _preparation_image_identity,
    capture_reply_image_plan as capture_reply_image_plan,
    read_reply_image as read_reply_image,
    reply_image_attachment as reply_image_attachment,
    reply_image_directory as reply_image_directory,
    reply_image_workspace as reply_image_workspace,
    strip_turn_attachment_bytes as strip_turn_attachment_bytes,
)


def external_source_route_path(root: Path, binding_id: str, source_ref: str) -> Path:
    """Locate the original source's cross-process admission fence."""
    return root / "source-fences" / f"{binding_id}.{source_ref}.json"


def _ordinary_request_text_digest(row: Mapping[str, object]) -> str | None:
    """Match ordinary private text without retaining its body in discovery."""
    message = row.get("message")
    source = row.get("source")
    status = row.get("status")
    if (
        status not in ("accepted", "prepared")
        or row.get("command") is not None
        or row.get("capture_origin") is not None
        or row.get("agent_target") is not None
        or row.get("attachments") not in (None, [])
        or not isinstance(message, str)
        or not message
        or not row.get("session_id")
        or not isinstance(source, dict)
        or source.get("private_human_message") is not True
    ):
        return None
    return hashlib.sha256(message.encode("utf-8", errors="surrogatepass")).hexdigest()


_RECOVERY_JOURNAL_FIELDS: tuple[str, ...] = (
    "request_ref",
    "status",
    "delivery_verified",
    "commission_adoption_pending",
    "agent_target",
    "session_id",
    "turn_id",
    "binding_id",
    "source",
    "capture_origin",
    "native_mention",
    "created_at",
    "commission_resources",
)


def recovery_journal_fields(_path: Path, row: Mapping[str, object]) -> dict[str, object] | None:
    """Keep only bounded recovery/commission metadata in the long-lived file cache."""
    if not isinstance(row, dict) or "request_ref" not in row or "status" not in row:
        return None
    return {key: row[key] for key in _RECOVERY_JOURNAL_FIELDS if key in row}


def source_control_fields(path: Path, row: Mapping[str, object]) -> dict[str, object] | None:
    """Keep exact source controls and the metadata needed to prove admission."""
    fields = ("binding_id", "source", "command", "created_at")
    # A tolerant reader can return an incomplete journal after a transient
    # failure. Do not cache that read as an unchanged-file observation.
    if not all(key in row for key in fields):
        return None
    result: dict[str, object] = {key: row[key] for key in fields}
    digest = _ordinary_request_text_digest(row)
    if digest is None:
        return result
    same_request = row.get("request_ref") == path.stem
    if row["status"] == "accepted" and row.get("turn_id"):
        if same_request and row.get("delivery_verified") is True:
            result.update(delivered_turn_id=row["turn_id"], request_ref=path.stem)
    elif same_request and row["status"] == "prepared" and row.get("turn_id") is None:
        result.update(prepared_client_turn_id=f"external-{path.stem}", origin=row.get("origin", "lark"))
    else:
        return result
    result.update(text_sha256=digest, session_id=row["session_id"])
    return result


def later_equivalent_source_input(
    row: Mapping[str, object],
    read_controls: Callable[[], Sequence[Mapping[str, object]]],
    read_turn_for_client: Callable[[str, str], Mapping[str, object] | None],
    *,
    delivered_match: Callable[[str, str], bool] | None = None,
) -> bool | None:
    """Match the same source and session, optionally requiring a verified answer."""
    if row.get("status") != "accepted" or not row.get("turn_id"):
        return None
    digest = _ordinary_request_text_digest(row)
    if digest is None:
        return None
    created: datetime = _iso_datetime(row["created_at"])
    for item in read_controls():
        if (
            not item.get("text_sha256")
            or (delivered_match is None and item["text_sha256"] != digest)
            or item["binding_id"] != row["binding_id"]
            or item["source"] != row["source"]
            or item["session_id"] != row["session_id"]
            or _iso_datetime(item["created_at"]) <= created
        ):
            continue
        if delivered_match is not None:
            # A later admission alone is not evidence that an answer reached the user.
            turn_id, request_ref = item.get("delivered_turn_id"), item.get("request_ref")
            if isinstance(turn_id, str) and isinstance(request_ref, str) and delivered_match(turn_id, request_ref):
                return True
            continue
        client_turn_id = item.get("prepared_client_turn_id")
        if client_turn_id is None:
            return True
        if not isinstance(client_turn_id, str) or not isinstance(item["session_id"], str):
            continue
        # Core owns the durable queue receipt even if the outer journal has
        # not finished its write. Never treat preparation alone as admission.
        turn = read_turn_for_client(item["session_id"], client_turn_id)
        if (
            turn is not None
            and turn.get("origin") == item["origin"]
            and turn.get("_queue_original_message", turn.get("message")) == row["message"]
            and turn.get("attachments") in (None, [])
            and turn.get("external_agent_target") is None
            and turn.get("collaboration_request") is None
        ):
            return True
    return False


_MISSING_FILE_FP: tuple[int, ...] = (-1,)


def file_change_fingerprint(path: Path) -> tuple[int, ...] | None:
    """A local mutation token, or no reuse when the platform lacks one."""
    # Windows stat ctime can be creation time, not a mutation stamp. Keep
    # the original fresh reader there rather than trusting an mtime match.
    if sys.platform == "win32":
        return None
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size


def optional_file_fingerprint(path: Path) -> tuple[int, ...] | None:
    """Return a file fingerprint or a sentinel when absent; None when unavailable."""
    try:
        return file_change_fingerprint(path)
    except FileNotFoundError:
        return None if sys.platform == "win32" else _MISSING_FILE_FP
    except OSError:
        return None


_RowDictT = TypeVar("_RowDictT", bound=dict[str, object])


def _clone_cached_view(view: _RowDictT) -> _RowDictT:
    if all(isinstance(value, (str, int, float, bool, type(None))) for value in view.values()):
        return cast(_RowDictT, dict(view))
    return deepcopy(view)


def iter_directory_entries(
    directory: Path,
    *,
    match: Callable[[str], bool],
) -> tuple[list[Path], dict[Path, tuple[int, ...]]]:
    """Enumerate matching directory entries with optional POSIX stat fingerprints."""
    paths: list[Path] = []
    fingerprints: dict[Path, tuple[int, ...]] = {}
    use_fingerprint = sys.platform != "win32"
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if not match(entry.name):
                    continue
                path = Path(entry.path)
                paths.append(path)
                if use_fingerprint:
                    try:
                        stat = entry.stat(follow_symlinks=True)
                    except OSError:
                        continue
                    fingerprints[path] = (
                        stat.st_dev,
                        stat.st_ino,
                        stat.st_mtime_ns,
                        stat.st_ctime_ns,
                        stat.st_size,
                    )
    except (FileNotFoundError, NotADirectoryError):
        return [], {}
    return paths, fingerprints


class FileChatDiscovery:
    """Keep only caller-selected metadata while the complete file is unchanged.

    Native Chat uses this for terminal-Turn discovery and source-control fields.
    Selected Turns/requests and every admission still use their original fresh
    readers. No body, grant, queue decision or provider effect is retained here.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._directories: dict[Path, dict[Path, tuple[tuple[int, ...], dict[str, object]]]] = {}

    def rows_with_fingerprints(
        self,
        directory: Path,
        paths: Iterable[Path],
        *,
        read: Callable[[Path], _RowDictT],
        project: Callable[[Path, _RowDictT], _RowDictT | None],
        known_fingerprints: Mapping[Path, tuple[int, ...]] | None = None,
        copy_cached: bool = True,
        mirror_to: FileChatDiscovery | None = None,
    ) -> Iterator[tuple[Path, _RowDictT, tuple[int, ...] | None]]:
        seen: set[Path] = set()
        with self._lock:
            cached_snapshot = dict(self._directories.setdefault(directory, {}))
        updates: dict[Path, tuple[tuple[int, ...], dict[str, object]]] = {}
        mirrored: dict[Path, tuple[tuple[int, ...], dict[str, object]]] = {}
        removals: set[Path] = set()
        should_mirror = mirror_to is not None and mirror_to is not self
        exhausted = False
        try:
            for path in paths:
                seen.add(path)
                before = known_fingerprints.get(path) if known_fingerprints is not None else None
                if before is None:
                    try:
                        before = file_change_fingerprint(path)
                    except OSError:
                        before = None
                saved = cached_snapshot.get(path)
                if before is None or saved is None or saved[0] != before:
                    if saved is not None:
                        removals.add(path)
                    saved = None
                if saved is not None:
                    cached_view = cast(_RowDictT, saved[1])
                    if should_mirror and before is not None:
                        mirrored[path] = before, saved[1]
                    yield path, (_clone_cached_view(cached_view) if copy_cached else cached_view), before
                    continue
                # Preserve the owning reader's missing/unreadable/strict behavior.
                value = read(path)
                view = project(path, value)
                if before is not None and view is not None:
                    try:
                        unchanged = file_change_fingerprint(path) == before
                    except OSError:
                        unchanged = False
                    if unchanged:
                        updates[path] = before, _clone_cached_view(view)
                        removals.discard(path)
                yield path, (value if view is None else view), before
            exhausted = True
        finally:
            if removals or updates or exhausted:
                with self._lock:
                    entries = self._directories.setdefault(directory, {})
                    for path in removals:
                        entries.pop(path, None)
                    for path, record in updates.items():
                        entries[path] = record
                    if exhausted:
                        for path in entries.keys() - seen:
                            del entries[path]
            if should_mirror and (removals or updates or mirrored or exhausted):
                assert mirror_to is not None
                with mirror_to._lock:
                    mirror_entries = mirror_to._directories.setdefault(directory, {})
                    for path in removals:
                        mirror_entries.pop(path, None)
                    for path, record in mirrored.items():
                        mirror_entries[path] = record[0], _clone_cached_view(record[1])
                    for path, record in updates.items():
                        mirror_entries[path] = record[0], _clone_cached_view(record[1])
                    if exhausted:
                        for path in mirror_entries.keys() - seen:
                            del mirror_entries[path]

    def rows(
        self,
        directory: Path,
        paths: Iterable[Path],
        *,
        read: Callable[[Path], _RowDictT],
        project: Callable[[Path, _RowDictT], _RowDictT | None],
        copy_cached: bool = True,
    ) -> Iterator[tuple[Path, _RowDictT]]:
        for path, view, _ in self.rows_with_fingerprints(
            directory, paths, read=read, project=project, copy_cached=copy_cached,
        ):
            yield path, view


def _project_source_request_digest(_path: Path, item: Mapping[str, object]) -> dict[str, object]:
    canonical = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return {
        "request_ref": item.get("request_ref"),
        "binding_id": item.get("binding_id"),
        "source": item.get("source"),
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def _project_user_message_hint(message: Mapping[str, object]) -> dict[str, object]:
    return {
        key: message[key]
        for key in ("role", "turn_id", "text", "origin", "created_at")
        if key in message
    }


def _project_selection_target(_path: Path, row: Mapping[str, object]) -> dict[str, object]:
    """Retain only agent-selection metadata so unchanged ordinary requests are not reparsed."""
    if not row.get("selection_recorded"):
        return {}
    source = row.get("source")
    source_ref = source.get("source_ref") if isinstance(source, Mapping) else None
    return {
        "binding_id": row.get("binding_id"),
        "source_ref": source_ref,
        "selection_recorded": True,
        "selection_order": row.get("selection_order", 0),
        "selection_target": row.get("selection_target"),
    }


class _SelectionRow(TypedDict):
    binding_id: object
    source_ref: object
    selection_recorded: Literal[True]
    selection_order: int
    selection_target: dict[str, object] | None


class _SelectionDiscoveryOwnerProtocol(Protocol):
    root: Path

    def pending(self) -> Sequence[Mapping[str, object]]: ...
    def _request_paths(self) -> Iterable[Path]: ...


class _RootStoreProtocol(Protocol):
    root: Path


class _ProjectContextsProtocol(Protocol):
    conversation_bindings: object


class _ExternalConversationControllerProtocol(Protocol):
    store: _RootStoreProtocol
    project_contexts: _ProjectContextsProtocol


class _ExternalConversationsInstanceProtocol(Protocol):
    controller: object
    root: Path
    bindings: object


_ExtConvT = TypeVar("_ExtConvT", bound=_ExternalConversationsInstanceProtocol)


def _selection_order_value(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _to_selection_row(item: Mapping[str, object], *, source_ref: object) -> _SelectionRow:
    target = item.get("selection_target")
    return {
        "binding_id": item.get("binding_id"),
        "source_ref": source_ref,
        "selection_recorded": True,
        "selection_order": _selection_order_value(item.get("selection_order", 0)),
        "selection_target": cast(dict[str, object], target) if isinstance(target, dict) else None,
    }


def selection_rows_from_discovery(
    owner: _SelectionDiscoveryOwnerProtocol,
    *,
    default_pending: object,
    read_json: Callable[[Path], dict[str, object]],
) -> list[_SelectionRow]:
    """Read agent-selection rows via FileChatDiscovery while honoring monkeypatched pending()."""
    if getattr(type(owner), "pending", None) is not default_pending:
        rows: list[_SelectionRow] = []
        for item in owner.pending():
            if not item.get("selection_recorded"):
                continue
            source = item.get("source")
            source_ref = source.get("source_ref") if isinstance(source, Mapping) else None
            rows.append(_to_selection_row(item, source_ref=source_ref))
        return rows
    discovery = getattr(owner, "_selection_discovery", None)
    if not isinstance(discovery, FileChatDiscovery):
        discovery = FileChatDiscovery()
        setattr(owner, "_selection_discovery", discovery)
    return [
        _to_selection_row(item, source_ref=item.get("source_ref"))
        for _, item in discovery.rows(
            owner.root, owner._request_paths(), read=read_json, project=_project_selection_target,
        )
        if item.get("selection_recorded")
    ]


def latest_selection_target_from_discovery(
    owner: _SelectionDiscoveryOwnerProtocol,
    binding_id: str,
    source_ref: str,
    *,
    default_pending: object,
    read_json: Callable[[Path], dict[str, object]],
) -> dict[str, object] | None:
    choices = [
        item for item in selection_rows_from_discovery(owner, default_pending=default_pending, read_json=read_json)
        if item["binding_id"] == binding_id and item["source_ref"] == source_ref
    ]
    return max(choices, key=lambda item: item["selection_order"])["selection_target"] if choices else None


def cached_external_conversations(
    cls: Callable[[_ExternalConversationControllerProtocol], _ExtConvT],
    controller: _ExternalConversationControllerProtocol,
) -> _ExtConvT:
    """Reuse one controller-scoped discovery cache across Turn reads without mutating stubs."""
    expected_root = controller.store.root / "external-requests"
    expected_bindings = controller.project_contexts.conversation_bindings
    cached = getattr(controller, "_cached_external_conversations", None)
    if (
        cached is not None
        and type(cached) is cls
        and getattr(cached, "controller", None) is controller
        and getattr(cached, "root", None) == expected_root
        and getattr(cached, "bindings", None) is expected_bindings
    ):
        return cast(_ExtConvT, cached)
    instance = cls(controller)
    try:
        setattr(controller, "_cached_external_conversations", instance)
    except (AttributeError, TypeError):
        pass
    return instance


def resolve_fresh_steward_flexible_allocation(
    controller: object,
    binding: Mapping[str, object],
    source: Mapping[str, object],
) -> tuple[str, dict[str, object] | None]:
    """Select the flexible primary endpoint before opening a brand-new owner Steward Session."""
    fallback = str(binding["executor_endpoint_id"])
    if (
        binding.get("context_kind") != "steward"
        or binding.get("audience", "owner") == "group"
        or source.get("private_human_message") is not True
        or fallback not in {"antigravity", "codex"}
    ):
        return fallback, None
    from ...chat.manager import (
        manager_executor_allocation,
        operator_credential_resolution,
        steward_machine_defaults,
    )

    defaults = steward_machine_defaults(controller)
    primary = str((defaults or {}).get("executor_endpoint") or "")
    eligible = (defaults or {}).get("eligible_endpoints")
    if (
        not defaults
        or defaults.get("status") != "ready"
        or defaults.get("source") != "machine_configuration"
        or defaults.get("selection_policy") != "flexible"
        or primary not in {"antigravity", "codex"}
        or not isinstance(eligible, list)
        or set(eligible) != {"antigravity", "codex"}
    ):
        return fallback, None
    allocation = manager_executor_allocation(
        controller,
        machine_defaults=defaults,
        environ=operator_credential_resolution(controller)["environ"],
    )
    if (
        allocation.get("available") is True
        and allocation.get("selection_policy") == "flexible"
        and allocation.get("allocation_reason") == "flexible_primary_available"
        and allocation.get("executor_endpoint_source") == "flexible_pool"
        and allocation.get("configured_endpoint") == primary
        and allocation.get("executor_endpoint") == primary
    ):
        return primary, {str(key): value for key, value in allocation.items()}
    return fallback, None


def steward_session_retains_flexible_channel(session: Mapping[str, object] | None) -> bool:
    """Return True when a steward Session retains flexible-pool or pre-allocation topic continuity."""
    if not isinstance(session, Mapping):
        return False
    allocation = session.get("manager_executor_allocation")
    if isinstance(allocation, Mapping):
        return allocation.get("selection_policy") == "flexible"
    if allocation is not None:
        return False
    saved = session.get("steward_context")
    return isinstance(saved, Mapping) and bool(saved.get("topic_ref"))
