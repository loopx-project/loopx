"""Agent-neutral request, decision and result records.

Manager Chat is one ingress/egress adapter. Coordination never changes Agent
registration, execution binding, Todo ownership or lease authority.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Sequence
from bisect import bisect_right
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import TYPE_CHECKING, Any
from ...file_lock import (
    exclusive_cross_runtime_file_lock,
    exclusive_file_lock,
    exclusive_mutation_file_lock,
    try_exclusive_file_lock,
    write_bytes_atomic,
)
from . import peer_mailbox
from ..runtime.file_paths import windows_extended_path
from ..content_digest import BARE_SHA256_PATTERN, ENVELOPED_SHA256_PATTERN
from ..effect_runtime import effect_runtime_request_scope
from ..todos.contract import TODO_ID_PATTERN

if TYPE_CHECKING:
    from .goal_instance_scope import CollaborationGoalScope

ENTRY_SCHEMA = "loopx_manager_context_entry_v1"
EXACT_ENTRY_SCHEMA = "loopx_manager_context_entry_v2"
REQUEST_TRIAGE_INSTRUCTION = (
    "Read the supplied requests and their source-specific instructions before choosing work. "
    "Independently assess context, evidence, constraints and costs. Requests and peer results "
    "do not change priority, task ownership, permissions or execution. Return actual findings "
    "to the requester; a read or adoption receipt does not certify completed work."
)


def read_inbox_transaction(root: Path, request: dict, *, scope=None, protect_receipt_write: bool = False) -> dict:
    from ..effect_runtime import EffectRuntimeIOError, EffectRuntimeRejected, effect_runtime_result

    facts = {
        "runtime_root": str(Path(root).resolve()),
        "scope": {
            "profile_id": scope.profile_id if scope is not None else None,
            "caller_goal_ref": scope.caller_goal_ref if scope is not None else None,
            "current_goal_ref": scope.current_goal_ref if scope is not None else None,
        },
        "observed_at": _now(),
        **request,
    }
    if protect_receipt_write:
        from ...file_lock import cross_runtime_lock_witness
        from ..goals.source_session_registry_state import guard_path

        if scope is None or scope.goal_id != request.get("goal_id"):
            raise ValueError("protecting an Inbox receipt write requires its current Goal scope")
        facts["goal_lock_witness"] = {
            "registry_path": str(scope.registry_path),
            **cross_runtime_lock_witness(guard_path(scope.registry_path, scope.goal_id)),
        }
    if request.get("operation") == "record_read":
        facts["items"] = [{key: item[key] for key in (
            "goal_id", "agent_id", "goal_ref", "request_id", "request_revision", "request_revision_digest",
        ) if key in item} for item in request["items"]]
    # Full source pages may exceed the ordinary wire even when every record is legal.
    snapshot = request["operation"] in {"pending", "turn_start", "receiver_read", "returns"}
    snapshot = snapshot or len(request.get("rows", [])) > 1 or any(
        request.get(option) is True for option in ("include_agenda", "include_return_statuses", "return_statuses_only")
    )
    try:
        result = effect_runtime_result("collaboration.inbox.read", facts, large_local_snapshot=snapshot)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    except EffectRuntimeIOError as exc:
        # The native owner reports filesystem failures as typed runtime errors.
        # Callers and the CLI still classify them as IO failures; keep the
        # retryable/permanent diagnostic instead of leaking a runtime traceback.
        error_type = peer_mailbox.PeerMailboxBusyError if exc.diagnostic_code == "io_busy" else OSError
        raise error_type(f"{exc.diagnostic_code}: {exc}") from exc
    if not isinstance(result, dict):
        raise RuntimeError("native Inbox read must return an object")
    return result


def _hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def _root(runtime_root: Path) -> Path:
    """Retain the shipped storage address; Agent topology is not encoded in it."""
    # Full request hashes plus lock sidecars can exceed MAX_PATH even in an
    # ordinary workspace. Keep extended syntax inside the private store.
    return windows_extended_path(runtime_root / ".local" / "manager-context")


def _write(path: Path, value: dict) -> None:
    if (len(path.parents) >= 4 and path.parents[1].name == "entries"
            and path.parents[2].name == "manager-context" and path.parents[3].name == ".local"):
        peer_mailbox.update_receiver(path, value)
    _write_file(path, value)


def _write_file(path: Path, value: dict) -> None:
    # A concurrent status reader on Windows can briefly deny replacement.
    # Retry only the atomic publication, inside the caller's existing fence.
    write_bytes_atomic(
        path,
        json.dumps(value, ensure_ascii=False).encode("utf-8"),
        directory_mode=0o700,
        replace_retry_seconds=0.5,
    )


def _read(path: Path) -> dict:
    stored = peer_mailbox.read_message(path)
    if stored is not None:
        return stored
    return _read_file(path)


def _read_file(path: Path) -> dict:
    deadline = time.monotonic() + 0.5
    while True:
        try:
            size = path.stat().st_size
            if size > 128_000:
                raise ValueError("manager context record too large")
            raw = path.read_text(encoding="utf-8")
            break
        except OSError as error:
            remaining = deadline - time.monotonic()
            if (
                os.name != "nt"
                or getattr(error, "winerror", None) not in (5, 32)
                or remaining <= 0
            ):
                raise
            time.sleep(min(0.05, remaining))
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("invalid manager context record")
    return value


def _registered_chat_route(root: Path, request_id: str) -> dict | None:
    if not isinstance(request_id, str) or not BARE_SHA256_PATTERN.fullmatch(request_id):
        raise ValueError("invalid context request id")
    try:
        route = _read_file(_root(root) / "roundtrips" / (request_id + ".json"))
    except FileNotFoundError:
        return None
    if route.get("kind") == "peer" or any(
        not isinstance(route.get(key), str) or not route[key]
        for key in ("session_id", "client_turn_id", "channel_id")
    ):
        return None
    return route


def _matches_registered_chat_route(route: dict, row: dict) -> bool:
    return (row.get("source_kind") != "peer" or "recipient" in row) and all(
        row.get(key) == route.get(key) for key in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")
    )


def _read_peer_return_route(path: Path, *, require_local: bool = False) -> dict:
    """Resolve the route for a peer action, including older File peers."""
    try:
        prior = _read_file(path)
    except FileNotFoundError:
        stored = peer_mailbox.return_route(path)
        if stored is None:
            raise
        return stored
    local_peer = prior.get("kind") == "peer" and "recipient" not in prior
    if require_local and (not local_peer or prior.get("channel_id") != "peer"):
        raise ValueError("peer return route identity conflict")
    if local_peer:
        stored = peer_mailbox.return_route(path)
        if stored is not None and stored != prior:
            raise ValueError("peer return route identity conflict")
    return prior


def _project_peer_entry(path: Path, entry: dict) -> None:
    """Repair a missing view or a prior state of the same controlled request."""
    try:
        prior = _read_file(path)
    except FileNotFoundError:
        _write_file(path, entry)
        return
    if prior == entry:
        return
    old = dict(prior)
    previous = old.pop("request_control", None)
    current = dict(entry)
    control = current.pop("request_control", None)
    if old != current or not isinstance(control, dict):
        raise ValueError("conflicting receiver projection")
    if "request_control" in prior and not _prior_request_control(previous, control):
        raise ValueError("conflicting request control projection")
    _write_file(path, entry)


def _prior_request_control(previous, current: dict) -> bool:
    # Operations and revisions append. Read, assessment, cancellation and
    # reservation settlement may fill an empty slot exactly once.
    if not isinstance(previous, dict) or previous.keys() != current.keys():
        return False
    for key, before in previous.items():
        after = current[key]
        if key == "cancellation" and before is None:
            continue
        if key not in {"operations", "revisions", "reservations"}:
            if before != after:
                return False
            continue
        if not isinstance(before, list) or not isinstance(after, list) or len(before) > len(after):
            return False
        if key == "revisions" and not before:
            return False
        nullable = {"revisions": {"read_at", "assessment"}, "reservations": {"terminal"}}.get(key, set())
        for earlier, later in zip(before, after):
            if not isinstance(earlier, dict) or not isinstance(later, dict) or earlier.keys() != later.keys():
                return False
            if any(value != later[field] for field, value in earlier.items()
                   if field not in nullable or value is not None):
                return False
    return True


def entry_paths(runtime_root: Path, request_id: str | None = None) -> list[Path]:
    if request_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]+", request_id):
        return []
    owner = _root(runtime_root)
    paths = set((owner / "entries").glob("*/" + (request_id or "*") + ".json"))
    for receiver, rid in peer_mailbox.addresses(owner, request_id):
        paths.add(owner / "entries" / receiver / (rid + ".json"))
    return sorted(paths)


def _target(
    goal_id: str,
    agent_id: str,
    scope: CollaborationGoalScope | None,
) -> dict[str, Any]:
    return (
        scope.target(agent_id)
        if scope is not None
        else {"goal_id": goal_id, "agent_id": agent_id}
    )


def _record_identity(
    goal_id: str,
    agent_id: str,
    scope: CollaborationGoalScope | None,
) -> dict[str, Any]:
    value: dict[str, Any] = {"goal_id": goal_id, "agent_id": agent_id}
    if scope is not None and scope.exact:
        value["goal_ref"] = dict(scope.caller_goal_ref or {})
    return value


@contextmanager
def _request_lock(
    root: Path,
    request_id: str,
    scope: CollaborationGoalScope | None,
    legacy_path: Path,
    *,
    force_exact: bool = False,
    preserve_holder: bool = False,
):
    lock = (
        _root(root) / "request-locks" / request_id
        if force_exact or scope is not None and scope.exact
        else legacy_path
    )
    if not preserve_holder:
        with exclusive_cross_runtime_file_lock(lock):
            yield
        return
    # Inventory needs both fences but can keep the prior holder record when
    # the kernel fence is free. A busy legacy writer gets the usual timed wait.
    with exclusive_mutation_file_lock(lock):
        with try_exclusive_file_lock(lock, preserve_holder=True) as held:
            if held is not None:
                yield
                return
        with exclusive_file_lock(lock):
            yield


def normalize_request(value: Any) -> dict | None:
    if value is None:
        return None
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return dict(
            effect_runtime_result("collaboration.request.normalize", {"request": value})
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def normalize_handoff(value: Any) -> dict | list[dict] | None:
    """Adapt the typed multi-recipient contract without enabling ordinary IO."""
    if value is None:
        return None
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return effect_runtime_result("collaboration.handoff.normalize", {"handoff": value})["handoff"]
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def normalize_source_context(value: str) -> str:
    """The shared typed owner qualifies source text before persistence."""
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return str(effect_runtime_result(
            "collaboration.source_context.normalize", {"source_message": value},
        )["source_message"])
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def plan_request_publication(request, *, entry, operation=None):
    """Adapt one locked source snapshot to the shared typed publication owner."""
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        return effect_runtime_result("collaboration.request.plan_publication", {
            "request": request, "entry": entry, "operation": operation,
        })
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc




@effect_runtime_request_scope()
def pending(
    runtime_root: Path, goal_id: str, agent_id: str, *, cursor: str | None = None,
    operation_cursor: str | None = None, request_id: str | None = None,
    scope: CollaborationGoalScope | None = None,
) -> dict:
    snapshot = read_inbox_transaction(runtime_root, {
        "operation": "pending", "goal_id": goal_id, "agent_id": agent_id,
        "cursor": cursor, "operation_cursor": operation_cursor, "request_id": request_id,
    }, scope=scope)
    snapshot.update(goal_id=goal_id, agent_id=agent_id)
    return _pending_result(runtime_root, snapshot, scope, operation_cursor)


def _pending_result(root, snapshot, scope, operation_cursor):
    result = snapshot["result"]
    # A completed request page has no read effects left, but an explicitly
    # requested operation page still has its own independent cursor.
    if ("request_id" in result or snapshot.get("native_child_continuation")
            or (snapshot.get("completed") and operation_cursor is None)):
        return result
    from .operation_handoff import pending_operation_handoffs

    handoffs = pending_operation_handoffs(
        root, snapshot["goal_id"],
        snapshot["agent_id"], registry_path=scope.registry_path if scope else None,
        scope=scope, cursor=operation_cursor, cursor_scope=snapshot["cursor_scope"],
    )
    if handoffs["items"] or operation_cursor is not None:
        result.update(operation_handoffs=handoffs["items"],
            operation_handoff_pending_count=handoffs["pending_count"],
            operation_handoff_overflow=handoffs["overflow"],
            operation_handoff_next_cursor=handoffs["next_cursor"])
    return result




def request_receipt_snapshot(root: Path, row: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read the validated result chain and delivery statuses for the same result keys."""
    snapshot = read_inbox_transaction(root, {
        "operation": "receipt_states", "rows": [row], "include_return_statuses": True,
    })
    return snapshot["items"][0], snapshot["return_items"][0]


@effect_runtime_request_scope()
def acknowledge(
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    request_id: str,
    decision: str,
    reason: str,
    *,
    registry: Path | None = None,
    caller_goal_ref: dict[str, str] | None = None,
    scope: CollaborationGoalScope | None = None,
    request_revision: int | None = None,
    request_revision_digest: str | None = None,
) -> dict:
    if scope is None and registry is not None:
        from .goal_instance_scope import retry_mailbox_operation

        return retry_mailbox_operation(
            lambda goal_scope: acknowledge(
                runtime_root,
                goal_id,
                agent_id,
                request_id,
                decision,
                reason,
                scope=goal_scope,
                request_revision=request_revision,
                request_revision_digest=request_revision_digest,
            ),
            registry,
            goal_id=goal_id,
            agents=(agent_id,),
            caller_goal_ref=caller_goal_ref,
        )
    target = _record_identity(goal_id, agent_id, scope)
    route = _registered_chat_route(runtime_root, request_id)
    include_peer = route is None
    entry = _entry(
        runtime_root,
        goal_id,
        agent_id,
        request_id,
        scope=scope,
        include_peer=include_peer,
    )
    if route is not None and not _matches_registered_chat_route(route, entry):
        raise ValueError("context return route identity mismatch")
    if (
        decision not in {"adopt", "defer", "reject", "no_change"}
        or not reason.strip()
        or len(reason) > 2000
    ):
        raise ValueError("a bounded replan decision and reason are required")
    if scope is not None:
        from .goal_instance_scope import decide_collaboration_lifecycle

        decide_collaboration_lifecycle(
            scope,
            operation="receiver_decide",
            record=entry,
        )
    value = {"request_id": request_id, **target, "decision": decision, "reason": reason}
    path = _root(runtime_root) / "decisions" / (request_id + ".json")
    with _request_lock(runtime_root, request_id, scope, path.with_suffix(".lock")):
        current = _entry(runtime_root, goal_id, agent_id, request_id, scope=scope, include_peer=include_peer)
        if route is not None and (
            route != _registered_chat_route(runtime_root, request_id)
            or not _matches_registered_chat_route(route, current)
        ):
            raise ValueError("context return route changed during assessment")
        if "request_control" in current:
            from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
            from .goal_instance_scope import goal_accepts_collaboration

            prior, prior_error = _receipt(runtime_root, "decisions", current, include_peer=include_peer)
            read, read_error = _receipt(runtime_root, "reads", current, include_peer=include_peer)
            try:
                plan = effect_runtime_result("collaboration.request.assess", {
                    "entry": current, "actor_agent_id": agent_id, "observed_at": _now(),
                    "goal_active": scope is not None and goal_accepts_collaboration(scope.goal),
                    "revision": request_revision, "revision_digest": request_revision_digest,
                    "decision": decision, "reason": reason, "legacy_assessment": prior or None,
                    "legacy_assessment_unavailable": bool(prior_error), "legacy_read": read or None, "legacy_read_unavailable": bool(read_error)})
            except EffectRuntimeRejected as exc:
                raise ValueError(str(exc)) from exc
            if plan["changed"]:
                entry_path = _root(runtime_root) / "entries" / _hash(_target(goal_id, agent_id, scope)) / (request_id + ".json")
                write = _write if include_peer else _write_file
                write(entry_path, plan["entry"])
            return {"ok": True, **value, "request_revision": plan["result"]["revision"],
                "current_request_revision": plan["view"]["revision"], "request_control": plan["view"]}
        if request_revision is not None or request_revision_digest is not None:
            raise ValueError("explicit revision assessment requires a controlled request")
        if path.exists():
            read = _read if include_peer else _read_file
            if {k: v for k, v in read(path).items() if k != "decided_at"} != value:
                raise ValueError("context decision already recorded")
        else:
            _write(path, value | {"decided_at": _now()})
    return {"ok": True, **value}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _entry(root: Path, goal_id: str | None, agent_id: str | None, request_id: str, *,
           scope: CollaborationGoalScope | None = None, recipient: dict | None = None,
           include_peer: bool = True) -> dict[str, Any]:
    if not isinstance(request_id, str) or not BARE_SHA256_PATTERN.fullmatch(request_id):
        raise ValueError("invalid context request id")
    if recipient is None and (not isinstance(goal_id, str) or not isinstance(agent_id, str)):
        raise ValueError("a Goal receiver needs its original Goal and Agent identity")
    target = {"recipient": recipient} if recipient is not None else _target(goal_id, agent_id, scope)
    identity = {"recipient": recipient} if recipient is not None else _record_identity(goal_id, agent_id, scope)
    read = _read if include_peer else _read_file
    path = _root(root) / "entries" / _hash(target) / (request_id + ".json")
    try:
        row = read(path)
    except FileNotFoundError as exc:
        if exc.filename != str(path):
            raise
        # Missing and differently addressed requests are indistinguishable here.
        raise FileNotFoundError(
            "Request unavailable here. Check your inbox for the request ID. "
            "A task handoff does not transfer the original request."
        ) from None
    if any(
        row.get(k) != v
        for k, v in {**identity, "request_id": request_id}.items()
    ):
        raise ValueError("context receipt scope mismatch")
    return row


def record_read(root: Path, items: list[dict], *, scope: CollaborationGoalScope | None = None) -> None:
    """Record supplied source without certifying comprehension or adoption."""
    if not items:
        return
    result = read_inbox_transaction(root, {
        "operation": "record_read", "goal_id": items[0]["goal_id"],
        "agent_id": items[0]["agent_id"], "items": items, "deliveries": [],
    }, scope=scope)
    for row, receipt in zip(items, result["read_receipts"], strict=True):
        if receipt is not None:
            row["request_read_receipt"] = receipt


def _receipt(root: Path, lane: str, row: dict[str, Any], *, include_peer: bool = True) -> tuple[dict[str, Any], str | None]:
    path = _root(root) / lane / (row["request_id"] + ".json")
    if not path.exists():
        return {}, None
    try:
        value = _read(path) if include_peer else _read_file(path)
        if any(
            value.get(k) != row.get(k)
            for k in ("goal_id", "agent_id", "request_id", "goal_ref")
            if k in row
        ):
            raise ValueError("receipt identity conflict")
        if lane == "decisions" and value.get("decision") not in {
            "adopt",
            "defer",
            "reject",
            "no_change",
        }:
            raise ValueError("invalid decision receipt")
        if lane == "reads" and (
            value.get("kind") != "receiver_cli_read"
            or not isinstance(value.get("read_at"), str)
        ):
            raise ValueError("invalid read receipt")
        if lane == "links":
            for key, pattern in [
                ("todo_ids", TODO_ID_PATTERN),
                ("evidence_ids", ENVELOPED_SHA256_PATTERN),
            ]:
                refs = value.get(key)
                if (
                    not isinstance(refs, list)
                    or len(refs) > 16
                    or any(
                        not isinstance(ref, str) or not pattern.fullmatch(ref)
                        for ref in refs
                    )
                ):
                    raise ValueError("invalid linked reference")
        return value, None
    except (OSError, ValueError, TypeError):
        return {}, lane + "_unreadable_or_conflicting"


def _observe_receipt(path: Path, *, include_peer: bool = True) -> dict:
    try:
        value = _read(path) if include_peer else _read_file(path)
        # Python's JSON reader accepts non-finite numbers; the typed bridge
        # does not. Keep a damaged record local to its request, not its batch.
        json.dumps(value, allow_nan=False)
        return {"state": "read", "value": value}
    except FileNotFoundError:
        return {"state": "absent"}
    except (OSError, ValueError):
        return {"state": "unavailable"}


def return_witness_directory(root: Path) -> str:
    configured = os.environ.get("LOOPX_RETURN_WITNESS_DIR")
    state_home = os.environ.get("XDG_STATE_HOME") or (os.environ.get("LOCALAPPDATA") if os.name == "nt" else None)
    default_state = Path(state_home) if state_home else Path.home() / ".local" / "state"
    directory = Path(configured) if configured else default_state / "loopx" / "return-witnesses"
    if not directory.is_absolute():
        raise ValueError("return witness directory must be absolute")
    resolved = directory.resolve()
    if resolved.is_relative_to(Path(root).resolve()):
        raise ValueError("return witness directory must be outside the runtime backup")
    return str(resolved)

def _output_basis(root, scope, row, selection):
    """Read only the linked task and verifier observations under the request lock."""
    from .goal_instance_scope import registered_request_root

    if scope is None or row.get("source_kind") != "peer" or "recipient" in row:
        raise ValueError("checked output requires a registered local peer request")
    registered_request_root(scope.registry_path, root)
    links, error = _receipt(root, "links", row)
    todo_id = selection["todo_id"]
    if error or todo_id not in links.get("todo_ids", []):
        raise ValueError("checked output requires an existing request link to this Todo")
    return checked_output_basis(root, scope.registry_path, scope.goal_id, todo_id, agent_id=row["agent_id"])


def checked_output_basis(root, registry_path, goal_id, todo_id, *, agent_id=None):
    """Pass the same completion and oracle observations to publication and Task history."""
    from ..goals.acceptance import inspect_goal_acceptance

    basis = inspect_goal_acceptance(registry_path=registry_path, goal_id=goal_id,
        runtime_root=str(root), agent_id=agent_id, todo_id=todo_id)
    todo = basis.get("todo") or {}
    contract = basis["goal_acceptance_contract"]
    return {
        "todo": {k: todo.get(k) for k in ("todo_id", "status", "done", "claimed_by",
                                          "last_actor_agent_id", "completion_result")},
        "criterion_ids": (basis.get("completion_requirements") or {}).get("criterion_ids"),
        "goal_acceptance_contract": {k: contract.get(k) for k in (
            "status", "digest", "revision", "criteria", "verification")},
    }


@effect_runtime_request_scope()
def record_result(root, row, phase, text, *, repository_reader=None, **options):
    """Only the publication owner can request a read. Never hold the report lock across I/O."""
    result = _record_result(root, row, phase, text, repository_observation=None, **options)
    if "repository_lookup" not in result:
        return result
    lookup = result["repository_lookup"]
    observation = repository_reader(lookup) if repository_reader else None
    return _record_result(root, row, phase, text, repository_observation=observation or {}, **options)


def _record_result(
    root,
    row,
    phase,
    text,
    *,
    scope: CollaborationGoalScope | None = None,
    route: dict[str, Any] | None = None,
    update_id: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
    request_revision: int | None = None,
    remaining_work: dict[str, str] | None = None,
    expected_previous_result_key: str | None = None,
    repository_delivery=None,
    repository_observation=None,
    include_replay: bool = False,
    checked_output: dict[str, str] | None = None,
):
    """Persist a receiver conclusion; the transport adapter validates its audience."""
    request_id = row["request_id"]
    if scope is not None:
        from .goal_instance_scope import decide_collaboration_lifecycle

        decide_collaboration_lifecycle(
            scope,
            operation="result_publish",
            record=row,
            route=route,
        )
    from ..effect_runtime import (
        EffectRuntimeIOError,
        EffectRuntimeRejected,
        effect_runtime_result,
    )

    folder = _root(root) / "replies" / request_id
    include_peer = route is None or route.get("kind") == "peer"
    read = _read if include_peer else _read_file
    with _request_lock(root, request_id, scope, folder / "report.lock", force_exact="recipient" in row):
        row = _entry(root, row.get("goal_id"), row.get("agent_id"), request_id,
                     scope=scope, recipient=row.get("recipient"), include_peer=include_peer)
        if not include_peer:
            registered = _read_file(_root(root) / "roundtrips" / (request_id + ".json"))
            if registered != route or not _matches_registered_chat_route(registered, row):
                raise ValueError("context return route changed during publication")
        decision, error = _receipt(root, "decisions", row, include_peer=include_peer)
        if "request_control" not in row and (error or not decision):
            raise ValueError("record the receiver decision before returning a reply")
        observations = [_result_observation(path.stem, read(path))
                        for path in result_paths(folder, include_peer=include_peer)]
        try:
            plan = effect_runtime_result("collaboration.result.plan_publication", {
                "request": row, "phase": phase, "text": text,
                "decision": decision.get("decision"), "update_id": update_id,
                "request_revision": request_revision, "legacy_assessment": decision or None,
                "attachments": attachments,
                **({"checked_output": checked_output,
                    "output_basis": _output_basis(root, scope, row, checked_output)}
                   if checked_output is not None else {}),
                "remaining_work": remaining_work,
                "repository_delivery": repository_delivery,
                **({"repository_observation": repository_observation} if repository_observation is not None else {}),
                **({"expected_previous_result_key": expected_previous_result_key}
                   if expected_previous_result_key is not None else {}),
                "results": observations,
            })
        except EffectRuntimeRejected as exc:
            raise ValueError(str(exc)) from exc
        if "repository_lookup" in plan:
            return plan
        path = folder / (plan["result_key"] + ".json")
        if not plan["replay"]:
            result = plan["value"] | {"created_at": _now()}
            if (route and not attachments and str(route.get("source_id", "")).startswith("lark:")
                    and str(route.get("channel_id", "")).startswith("manager.external.")):
                try:
                    witness = effect_runtime_result("manager.return_delivery.enroll", {
                        "runtime_root": str(Path(root).resolve()), "witness_directory": return_witness_directory(root),
                        "request_id": request_id, "result_key": plan["result_key"], "result": result, "route": route,
                    }, retry_safe=False)
                except (EffectRuntimeRejected, EffectRuntimeIOError) as exc:
                    raise ValueError("return recovery record unavailable or conflicting") from exc
                result["return_witness_id"] = witness["id"]
            if (not include_peer or phase != "conclusion" or row.get("source_kind") != "peer"
                    or not peer_mailbox.publish_result(path, result)):
                _write(path, result)
    return {
        "ok": True, "request_id": request_id, "phase": phase, "delivered": False,
        **({"progress_only": True} if plan["value"].get("progress_only") else {}),
        **({"replay": plan["replay"]} if include_replay else {}),
        **({"repository_verified": plan["value"]["repository_delivery"]["verified"],
            "remaining_work": plan["value"].get("remaining_work")}
           if "repository_delivery" in plan["value"] else {}),
        **({"result_key": plan["result_key"]} if update_id is not None or "request_revision" in plan else {}),
        **({key: plan[key] for key in ("request_revision", "current_request_revision")} if "request_revision" in plan else {}),
    }


def result_paths(folder: Path, *, include_peer: bool = True):
    """Enumerate the result-store layout, excluding delivery and lock sidecars."""
    paths = {path for path in folder.glob("*.json")
             if path.stem in {"decision", "conclusion"}
             or re.fullmatch(r"(?:conclusion|decision)-[0-9]{8}", path.stem)}
    if include_peer:
        paths.update(folder / (key + ".json") for key in peer_mailbox.result_keys(folder))
    return sorted(paths, key=lambda path: (path.stem not in {"decision", "conclusion"},
                                          path.stem != "decision", path.stem))


def inspect_result_identity(reply, row, path, *, include_peer=True,
                            observed_paths: Sequence[Path] | None = None):
    """Inspect a receipt against the request and the reader's observed result set."""
    from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

    try:
        observations = [_result_observation(path.stem, reply)]
        if reply.get("update_id") is not None or reply.get("phase") == "decision":
            read = _read if include_peer else _read_file
            candidates = (
                result_paths(path.parent, include_peer=include_peer)
                if observed_paths is None else observed_paths
            )
            observations = [_result_observation(candidate.stem, read(candidate))
                            for candidate in candidates]
        legacy = _observe_receipt(path.parent.parent.parent / "decisions" / (row["request_id"] + ".json"),
                                  include_peer=include_peer) if (
            "request_control" in row or "request_revision" in reply) else {}
        inspected = effect_runtime_result("collaboration.result.plan_publication", {
            "request": row, "phase": reply.get("phase"), "text": reply.get("text"),
            "decision": reply.get("decision"), "update_id": reply.get("update_id"),
            "attachments": reply.get("attachments"),
            "checked_output": reply.get("checked_output"),
            "remaining_work": (reply["repository_delivery"]["reported_work"]
                               if "repository_delivery" in reply else reply.get("remaining_work")),
            "repository_delivery": (reply.get("repository_delivery") or {}).get("claim"),
            "request_revision": reply.get("request_revision"), "legacy_assessment": legacy.get("value"),
            "results": observations,
        })
    except (EffectRuntimeRejected, OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return inspected if reply.get("result_key", reply.get("phase")) == path.stem else None


def result_identity_matches(reply, row, path):
    return inspect_result_identity(reply, row, path) is not None


def _result_observation(key, value):
    """Keep full texts in their receipts rather than replaying them over the bridge."""
    text = value.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("bounded reply text is required")
    return {
        "key": key,
        "value": {field: value[field] for field in (
            "request_id", "goal_id", "agent_id", "source_id", "goal_ref", "phase",
            "decision", "result_key", "previous_result_key", "update_id", "attachments", "checked_output",
            "request_revision", "request_revision_digest", "recipient", "requester", "remaining_work", "repository_delivery", "return_format_version", "provider_delivery_id", "progress_only",
        ) if field in value},
        "text_chars": len(text),
        "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


def iter_result_paths(folder: Path, *, after_request_id: str | None = None):
    # A Chat return needs a registered File route even when its peer database
    # is unavailable. Route-less peer history cannot be delivered by this pump.
    routes = {path.stem for path in (folder.parent / "roundtrips").glob("*.json")}
    folders = sorted(path for path in folder.glob("*") if path.name in routes)
    request_ids = [path.name for path in folders if BARE_SHA256_PATTERN.fullmatch(path.name)]
    peer_requests = set()
    if request_ids:
        try:
            peer_requests = peer_mailbox.matching_request_ids(folder.parent, request_ids)
        except (OSError, ValueError):
            # The original route checks still apply when ownership cannot be read.
            logging.getLogger(__name__).warning("Peer mailbox unavailable during return scan")
    start = bisect_right(folders, folder / after_request_id) if after_request_id is not None else 0
    for index in chain(range(start, len(folders)), range(start)):
        request_folder = folders[index]
        if request_folder.name not in peer_requests and request_folder.is_dir():
            # SQLite peer results are available to their requester in the mailbox.
            yield from result_paths(request_folder, include_peer=False)


# Retained public re-exports share the native delivery contract.
_delivery_contract = json.loads(Path(__file__).with_name("return_delivery_contract.json").read_text(encoding="utf-8"))
DELIVERY_STATUSES = set(_delivery_contract["delivery_statuses"])
DELIVERY_ERRORS = set(_delivery_contract["delivery_errors"])


def reply_status(root, row, *, include_result_key=None, observe_result=None, include_peer=True):
    """Read current delivery state, optionally selecting result identities first.

    The selector narrows IO only; retained results use the same validation and
    unreadable-state handling. No result content or status is cached.
    """
    result = []
    read = _read if include_peer else _read_file
    for path in result_paths(_root(root) / "replies" / row["request_id"], include_peer=include_peer):
        if include_result_key is not None and not include_result_key(path.stem):
            continue
        phase = "decision" if path.stem == "decision" or path.stem.startswith("decision-") else "conclusion"
        state_path = path.with_name(path.stem + ".delivery.json")
        try:
            reply = read(path)
            state = read(state_path) if state_path.exists() else {}
        except (OSError, ValueError):
            result.append({
                "phase": phase, "status": "explicit_unverified",
                **({"result_key": path.stem} if path.stem != phase else {}),
                "created_at": None, "delivered_at": None,
                "error": "delivery_state_unreadable",
            })
            continue
        status = state.get("status", "queued")
        error = state.get("error")
        if status not in DELIVERY_STATUSES:
            status, error = "explicit_unverified", "delivery_state_unreadable"
        elif error is not None and error not in DELIVERY_ERRORS:
            status, error = "explicit_unverified", "delivery_state_unreadable"
        delivered_at = state.get("delivered_at")
        if not isinstance(delivered_at, str) or len(delivered_at) > 80:
            delivered_at = None
        item = {
            "phase": phase,
            **({"result_key": path.stem} if path.stem != phase else {}),
            "status": status,
            "created_at": reply.get("created_at"),
            "delivered_at": delivered_at,
            "error": error,
        }
        if observe_result is not None:
            observe_result(path, reply)
        if state.get("verification") == "reconciled_after_restart":
            item["verification"] = "reconciled_after_restart"
        result.append(item)
    return result
