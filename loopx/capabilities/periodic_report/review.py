"""Report bytes live here; canonical User Todos alone own human review state.

The explicit producer freezes one normalized report and asks for review. Reading
it never acknowledges, accepts, executes a model, or advances a delivery cursor.
"""
from __future__ import annotations

import errno
import hashlib
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from ...chat.store import ChatSessionStore
    from ..native_chat.conversation_bindings import ChatConversationBindings

from ...control_plane.content_digest import BARE_SHA256_PATTERN
from ...control_plane.effect_runtime import effect_runtime_result
from ...control_plane.todos.list_readback import list_goal_todos
from ...control_plane.todos.mutation_api import add_goal_todo
from ...file_lock import exclusive_file_lock
from ...registry import atomic_write_json
from .bindings import build_periodic_report_generation_bundle
from .periodic_report_regular_file_io import read_regular_bytes, read_regular_json

MAX_BUNDLE_BYTES = 2 * 1024 * 1024


def _encoded(bundle: dict[str, Any]) -> bytes:
    return json.dumps(bundle, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _path(root: Path, goal_id: str, digest: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", goal_id) or not BARE_SHA256_PATTERN.fullmatch(digest):
        raise ValueError("Invalid report review identity")
    return root / "goals" / goal_id / "periodic_reports" / "review-bundles" / (digest + ".json")


def _validate(bundle: dict[str, Any], *, new: bool = False) -> dict[str, Any]:
    checked = build_periodic_report_generation_bundle(document=bundle["document"], artifacts=bundle["artifacts"])
    if checked != bundle or len(_encoded(bundle)) > MAX_BUNDLE_BYTES:
        raise ValueError("Report bundle is invalid or exceeds its reading bound")
    if new:
        # Only LoopX's shipped escaped report renderers enter this reader.
        # Arbitrary supplied HTML cannot impersonate a built-in artifact by
        # hashing it, while pre-upgrade frozen bundles keep their bounded
        # shipped summary and presentation rules.
        from .private_generation import validate_shipped_report_bundle

        validate_shipped_report_bundle(checked)
    return checked


def _review_facts(todos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    fields = ("goal_id", "todo_id", "role", "task_class", "action_kind", "capability_binding_ref", "status",
              "created_by", "bound_agent", "created_at", "updated_at", "completed_at", "superseded_by")
    return [{**{key: todo.get(key) for key in fields},
             "text": str(todo.get("title") or todo.get("text") or "")[:200]} for todo in todos]


def _validate_managed_feedback_session(*, registry_path: Path, goal_id: str, agent_id: str,
                                       session_id: str, store: ChatSessionStore) -> None:
    from ..native_chat.steward_managed_mode import registered_managed_session_identity

    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise ValueError("Select one original managed report Session")
    session = store.load_session(session_id)
    if (not session or session.get("status") == "closed" or session.get("goal_id") != goal_id
            or session.get("managed_agent_id") != agent_id):
        raise ValueError("Report feedback must return to its original Goal and Agent Session")
    registered_managed_session_identity(
        registry_path=registry_path, goal_id=goal_id, agent_id=agent_id, session=session,
    )


def resolve_default_report_feedback_route(goal_id: str, bindings: ChatConversationBindings | None,
                                          *, for_submission: bool = False) -> dict[str, str] | None:
    from ...chat.store import ChatSessionBusyError

    if bindings is None:
        return None
    try:
        steward = bindings.app_steward_session()
        if steward is None or goal_id not in (bindings.steward_scope(steward) or ()):
            return None
        context = steward.get("steward_context")
        if not isinstance(context, dict) or not isinstance(context.get("binding_id"), str):
            return None
        return {"kind": "bound", "session_id": str(steward["session_id"]), "binding_id": context["binding_id"]}
    except ChatSessionBusyError:
        if for_submission:
            raise
        return None
    except (ValueError, OSError, RuntimeError):
        return None


def project_report_feedback_route(*, registry_path: Path, goal_id: str, agent_id: str,
                                  source_session_id: str | None,
                                  session_store: ChatSessionStore | None,
                                  bindings: ChatConversationBindings | None,
                                  for_submission: bool = False) -> dict[str, dict[str, str] | None]:
    """Project the authorized destination, explicit unavailability, or a manual draft."""
    from ...agent_registry import load_goal_from_registry
    from .goal_configuration import configuration_summary, managed_session_report_destination

    goal = load_goal_from_registry(registry_path, goal_id)
    if goal is None:
        return {"feedback_route": None}
    configured = configuration_summary(goal) or {}
    if source_session_id is None and not configured.get("route_ref"):
        route = resolve_default_report_feedback_route(goal_id, bindings, for_submission=for_submission)
        # The existing Dashboard contract uses absence for a user-selected draft.
        return {"feedback_route": route} if route is not None else {}
    try:
        # An explicit but unavailable route never changes the audience.
        session_id = source_session_id or managed_session_report_destination(configured)
        if session_id is None or session_store is None:
            return {"feedback_route": None}
        _validate_managed_feedback_session(registry_path=registry_path, goal_id=goal_id, agent_id=agent_id,
                                           session_id=session_id, store=session_store)
        return {"feedback_route": {"kind": "managed", "session_id": session_id}}
    except (ValueError, OSError, RuntimeError):
        # A missing grant affects feedback only. Keep the verified material readable.
        return {"feedback_route": None}


def _review_window_ref(window: dict[str, Any]) -> dict[str, str]:
    from .cadence_journal import validate_cadence_window

    checked = validate_cadence_window(window)
    return {"window_id": checked["window_id"], "subscription_revision": checked["subscription_revision"]}


def request_report_review(*, registry_path: Path, runtime_root: Path, goal_id: str,
                          agent_id: str, bundle: dict[str, Any], execute: bool = False,
                          session_id: str | None = None, session_store: ChatSessionStore | None = None,
                          cadence_window: dict[str, Any] | None = None) -> dict[str, Any]:
    from ...agent_registry import registered_agent_ids_from_registry
    if agent_id not in registered_agent_ids_from_registry(registry_path, goal_id):
        raise ValueError("Report producer must be registered for the original Goal")
    from ...control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    source = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id)
    if session_id is not None:
        from ...chat.store import ChatSessionStore

        _validate_managed_feedback_session(registry_path=registry_path, goal_id=goal_id, agent_id=agent_id,
                                           session_id=session_id,
                                           store=session_store or ChatSessionStore(runtime_root, startup_maintenance=False))
    bundle = _validate(bundle)
    material = {"bundle": bundle, "source_session_id": session_id}
    review_title = bundle["document"]["title"]
    if cadence_window is not None:
        if cadence_window.get("goal_id") != goal_id or cadence_window.get("agent_id") != agent_id:
            raise ValueError("Scheduled Steward review requires the original Goal and reporter")
        if session_id is None:
            material["cadence_window"] = _review_window_ref(cadence_window)
        due = datetime.fromisoformat(cadence_window["due_at"]).astimezone(ZoneInfo(cadence_window["schedule"]["timezone"]))
        # A recurring report may use the same title while earlier reviews are
        # still open. The local deadline distinguishes their User Todos. A
        # session-bound review keeps its original material binding so an
        # interrupted publication still reconciles with the same edition.
        review_title = f"{review_title} · {due:%Y-%m-%d %H:%M %z}"
    if len(_encoded(material)) > MAX_BUNDLE_BYTES:
        raise ValueError("Report material exceeds its reading bound")
    digest = hashlib.sha256(_encoded(material)).hexdigest()
    plan = effect_runtime_result("presentation.report_review.plan", {
        "goal_id": goal_id, "agent_id": agent_id, "bundle_sha256": digest, "title": review_title,
        "todos": _review_facts(source["todos"])}, large_local_snapshot=True)
    # A canonical binding already owns these exact bytes. Recovery can restore
    # them after an interrupted write without reinterpreting an older renderer
    # or reopening a human decision. First requests require shipped built-in
    # renderers.
    if not plan.get("existing_todo_id"):
        _validate(bundle, new=True)
    if execute:
        path = _path(runtime_root, goal_id, digest)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write_json(path, material)
    # The normal writer verifies the registered producer, ownership and current
    # Goal. Its stable operation recovers an unknown create without reopening
    # an already accepted review. A new edition has a different binding.
    result = {"ok": True, "todo_id": plan["existing_todo_id"]} if plan.get("existing_todo_id") else add_goal_todo(registry_path=registry_path, runtime_root_arg=str(runtime_root),
        goal_id=goal_id, agent_id=agent_id, role=plan["role"], text=plan["text"], priority=plan["priority"],
        task_class=plan["task_class"], action_kind=plan["action_kind"],
        capability_binding_ref=plan["capability_binding_ref"], bound_agent=plan["bound_agent"],
        operation_id=plan["operation_id"], dry_run=not execute)
    if result.get("ok") is not True:
        raise ValueError("The canonical report review request was not accepted")
    return {"ok": True, "goal_id": goal_id, "agent_id": agent_id,
        "todo_id": result.get("todo_id"), "bundle_sha256": digest,
        "generation_id": bundle["generation_receipt"]["generation_id"], "dry_run": not execute,
        "review_decision_recorded": False, "model_invoked": False, "external_writes_performed": False}


def report_review_inventory(*, registry_path: Path, runtime_root: Path, goal_id: str, query: str = "") -> list[dict[str, Any]]:
    from ...control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    source = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id)
    return effect_runtime_result("presentation.report_review.project", {"goal_id": goal_id, "todos": _review_facts(source["todos"]), "query": query},
                                 large_local_snapshot=True)["items"]


def read_report_review(*, registry_path: Path, runtime_root: Path, goal_id: str, todo_id: str,
                       session_store: ChatSessionStore | None = None,
                       bindings: ChatConversationBindings | None = None,
                       for_submission: bool = False) -> dict[str, Any]:
    source = list_goal_todos(registry_path=registry_path, runtime_root_arg=str(runtime_root), goal_id=goal_id, todo_id=todo_id)
    todo = source.get("todo")
    rows = effect_runtime_result("presentation.report_review.project", {"goal_id": goal_id, "todos": [todo]})["items"]
    if len(rows) != 1:
        raise ValueError("This Todo does not own a report review")
    row = rows[0]
    path = _path(runtime_root, goal_id, row["bundle_sha256"])
    try:
        data = read_regular_bytes(path, max_bytes=MAX_BUNDLE_BYTES)
    except OSError as exc:
        if exc.errno == errno.EFBIG:
            raise ValueError("Report bundle exceeds its reading bound") from exc
        if exc.errno == errno.EINVAL:
            raise ValueError("Report bundle must be a regular file") from exc
        raise
    material = json.loads(data)
    if hashlib.sha256(_encoded(material)).hexdigest() != row["bundle_sha256"]:
        raise ValueError("Report edition changed; original review cannot be reused")
    bundle = _validate(material["bundle"])
    session_id = material["source_session_id"]
    if session_id is not None and not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise ValueError("Invalid original report Session")
    owner = row.get("bound_agent") or row.get("created_by")
    feedback_route: dict[str, dict[str, str] | None] = {"feedback_route": None}
    if isinstance(owner, str) and owner and (session_store is not None or bindings is not None):
        feedback_route = project_report_feedback_route(registry_path=registry_path, goal_id=goal_id, agent_id=owner,
            source_session_id=session_id, session_store=session_store, bindings=bindings,
            for_submission=for_submission)
    return {"ok": True, "goal_id": goal_id, "review": row, "todo": todo,
        "source_session_id": session_id, **feedback_route,
        **({"cadence_window": material["cadence_window"]} if "cadence_window" in material else {}),
        "document": bundle["document"], "artifacts": bundle["artifacts"],
        "generation_id": bundle["generation_receipt"]["generation_id"]}


def request_steward_delivery(*, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str,
                             todo_id: str, bundle_sha256: str, chat_url: str,
                             cadence_window: dict[str, Any] | None = None) -> dict[str, Any]:
    from ...control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
    from ...control_plane.collaboration.peers import request_local_chat_collaboration

    with collaboration_goal_scope(registry_path, goal_id=goal_id, agents=(agent_id,), require_active=True) as scope:
        requester = {"goal_ref": scope.current_goal_ref or {"goal_id": goal_id}, "agent_id": agent_id}
    parameters: dict[str, Any] = {"todo_id": todo_id, "bundle_sha256": bundle_sha256}
    if cadence_window is not None:
        parameters["cadence_window"] = _review_window_ref(cadence_window)
    return request_local_chat_collaboration(runtime_root, operation="deliver_report_review", chat_url=chat_url,
                                            parameters=parameters, requester=requester)


def deliver_report_review(*, registry_path: Path, runtime_root: Path, requester: dict[str, Any],
                          todo_id: str, bundle_sha256: str, session_store: ChatSessionStore,
                          bindings: ChatConversationBindings,
                          cadence_window: dict[str, str] | None = None) -> dict[str, Any]:
    """Publish a frozen edition once in the authorized native Steward conversation."""
    from ...control_plane.collaboration.goal_instance_scope import collaboration_goal_scope

    goal_ref, agent_id = requester.get("goal_ref"), requester.get("agent_id")
    if not isinstance(goal_ref, dict) or not isinstance(agent_id, str):
        raise ValueError("Report delivery requires its registered producer and Goal lifetime")
    goal_id = str(goal_ref.get("goal_id") or "")
    with collaboration_goal_scope(registry_path, goal_id=goal_id, agents=(agent_id,),
                                  caller_goal_ref=goal_ref, require_active=True, lock_registry=True) as scope:
        # Legacy report authority is the current canonical Todo and immutable
        # edition, while registries with exact lifetimes must match that lifetime.
        if goal_ref != (scope.current_goal_ref or {"goal_id": goal_id}):
            raise ValueError("The original report Goal lifetime changed")
        result = read_report_review(registry_path=registry_path, runtime_root=runtime_root,
                                    goal_id=goal_id, todo_id=todo_id, session_store=session_store, bindings=bindings)
        row = result["review"]
        if (row["bundle_sha256"] != bundle_sha256 or row["bound_agent"] != agent_id
                or row["created_by"] != agent_id):
            raise ValueError("The report edition or its producer changed")
        if cadence_window != result.get("cadence_window"):
            raise ValueError("The original scheduled review window changed")
        if cadence_window is not None:
            from .cadence_journal import read_cadence_journal
            from .goal_configuration import uses_default_review_destination
            from .machine_defaults import resolve_active_goal_periodic_report_subscription

            subscription = resolve_active_goal_periodic_report_subscription(scope.goal)
            journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
            if (subscription is None or not uses_default_review_destination(subscription)
                    or subscription["effective_revision"] != cadence_window.get("subscription_revision")
                    or journal is None or journal["window"]["agent_id"] != agent_id
                    or _review_window_ref(journal["window"]) != cadence_window
                    or journal.get("retirement") is not None or journal.get("task_completion") is not None):
                raise ValueError("The scheduled Steward review authorization changed")
        route = result.get("feedback_route")
        if route is None:
            raise ValueError("An authorized report conversation is unavailable")
        if route["kind"] == "managed":
            if cadence_window is not None:
                raise ValueError("The scheduled review requires the authorized private Steward")
            return {"ok": True, "status": "original_managed_session", "delivered": False}
        markdown = next((item["content"] for item in result["artifacts"] if item["renderer_id"] == "markdown_v0"), None)
        if not isinstance(markdown, str):
            raise ValueError("The report has no readable text edition")
        return _publish_steward_review(runtime_root=runtime_root, goal_ref=goal_ref, row=row, markdown=markdown,
                                       route=route, store=session_store, bindings=bindings)


def _publish_steward_review(*, runtime_root: Path, goal_ref: dict[str, str], row: dict[str, Any],
                            markdown: str, route: dict[str, str], store: ChatSessionStore,
                            bindings: ChatConversationBindings) -> dict[str, Any]:
    # The receipt pins the destination before append. On an ambiguous retry,
    # the same native message ID recovers the write without changing audience.
    goal_id = goal_ref["goal_id"]
    session_id = route["session_id"]
    identity = {"goal_ref": goal_ref, "todo_id": row["todo_id"], "bundle_sha256": row["bundle_sha256"], "route": route}
    message_id = "report-review." + hashlib.sha256(_encoded(identity)).hexdigest()
    receipt = _path(runtime_root, goal_id, row["bundle_sha256"]).with_suffix(".steward.json")
    session = store.load_session(session_id)
    if not session or not isinstance(session.get("steward_context"), dict):
        raise ValueError("The authorized Steward conversation is unavailable")
    with exclusive_file_lock(receipt, operation="publish_steward_report_review"):
        try:
            prior = read_regular_json(receipt)
        except FileNotFoundError:
            prior = None
        if prior is not None and prior.get("identity") != identity:
            raise ValueError("A previous report delivery is bound to another authorization")
        with bindings.input_context(session["steward_context"], origin="web", session=session, store=store) as resolved:
            context = resolved["context"]
            if (bindings.read().get("app_steward_binding_id") != route["binding_id"]
                    or context.get("audience") != "bound_owner" or goal_id not in context.get("goal_ids", [])):
                raise ValueError("The original Steward report authorization changed")
            with store.read_session_fenced(session_id) as current:
                if current is None or current.get("status") == "closed":
                    raise ValueError("The authorized Steward conversation is unavailable")
                delivered_at = prior.get("delivered_at") if prior else None
                if not prior or prior.get("delivered") is not True:
                    archives = store._session_dir(session_id) / "archives"
                    archive_version = archives.stat().st_mtime_ns if archives.exists() else None
                    if prior is not None and prior.get("archive_version") != archive_version:
                        # A report moved out of the live journal after an unknown
                        # append cannot safely be recreated in the current history.
                        raise ValueError("The report delivery needs its original archive readback")
                    if prior is None:
                        atomic_write_json(receipt, {"identity": identity, "archive_version": archive_version, "delivered": False})
                    message = store.append_message(
                        session_id, role="agent", text=markdown, origin="periodic_report", message_id=message_id,
                    )
                    if message.get("message_id") != message_id or message.get("text") != markdown:
                        raise ValueError("The Steward report message could not be verified")
                    delivered_at = message.get("created_at")
                    if not isinstance(delivered_at, str) or not delivered_at:
                        raise ValueError("The Steward report delivery time could not be verified")
                    atomic_write_json(receipt, {"identity": identity, "archive_version": archive_version,
                                                "delivered": True, "delivered_at": delivered_at})
    return {"ok": True, "status": "delivered_to_steward", "delivered": True, "message_id": message_id,
            **({"delivered_at": delivered_at} if delivered_at is not None else {})}
