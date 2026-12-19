"""IO admission to the existing same-Session queue; Core owns source authority."""
import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...control_plane.collaboration import conversation_scope
from . import project_context as project_context_policy

if TYPE_CHECKING:
    from ...chat_runtime import ChatRuntimeController


def unbound_input_source_denial(session: dict[str, Any]) -> str | None:
    """Identify Sessions whose input must pass through their original source."""
    if session.get("steward_context") is not None:
        return "bound steward Chat requires its external source admission"
    context = session.get("project_context") or {}
    if context.get("audience") in {"bound_owner", "bound_group"}:
        return "bound project steering requires its external source admission"
    return None


def enqueue_turn(controller: Any, *, session_id: str, client_turn_id: str, message: str,
                 attachments: list[dict[str, Any]] | None, work_dir: Path | None, objective: str,
                 origin: str, external_agent_target: dict[str, Any] | None,
                 validate_session: Callable[[Mapping[str, object]], None] | None = None) -> tuple[dict[str, Any], bool]:
    session = controller.store.load_session(session_id)
    if session is None or session.get("status") == "closed":
        raise KeyError("chat session was not found")
    from ...chat.attachments import require_text_document_route
    from ...chat_store import CHAT_SESSION_MODE_ATTACHED

    require_text_document_route(session, attachments, origin=origin)
    bound = session.get("steward_context") or session.get("project_context") or {}
    if bound.get("audience") in {"bound_owner", "bound_group"}:
        if external_agent_target is not None:
            raise ValueError("Agent target requires its original attached Session")
        if origin != "web" and work_dir is None:
            raise ValueError("the conversation's runtime context is required")
        return _enqueue_bound(controller, session, client_turn_id, message, attachments, origin)
    if work_dir is None:
        raise ValueError("the conversation's runtime context is required")
    if session.get("steward_context") is not None:
        if origin not in {"lark", "external"}:
            raise ValueError("bound steward Chat requires its external source admission")
        controller.project_contexts.session_context(session)
    if session.get("project_context") is not None:
        if conversation_scope(session, origin=origin)["kind"] != "project_workspace":
            raise ValueError("project grant does not authorize this external audience or source")
        context = controller.project_contexts.session_context(session)
        project_context_policy.validate_project_executor_scope(str(session["agent_id"]), session["project_context"], controller.capabilities)
        work_dir, objective = context["project"], context["objective"]
    if session.get("session_mode") == CHAT_SESSION_MODE_ATTACHED:
        if attachments:
            raise ValueError("attached host session queue does not yet accept attachments")
        from ...attached_session import enqueue_attached_agent_turn

        turn, created = enqueue_attached_agent_turn(
            store=controller.store,
            registry_path=controller.registry_path,
            session_id=session_id,
            client_turn_id=client_turn_id,
            message=message,
            origin=origin,
            external_agent_target=external_agent_target,
        )
    else:
        if external_agent_target is not None:
            raise ValueError("Agent target requires its original attached Session")
        turn, created = controller.store.create_queued_turn(
            session_id,
            client_turn_id=client_turn_id,
            message=message,
            attachments=attachments,
            origin=origin,
            validate_session=validate_session,
        )
        controller.resume_session_queue(
            session_id=session_id,
            work_dir=work_dir,
            objective=objective,
        )
    return turn, created


@contextmanager
def bound_steward_web_steering_context(controller: "ChatRuntimeController",
                                       session_id: str) -> Iterator[dict[str, Any] | None]:
    """Authorize steering from the loopback App across the binding fence."""
    session = controller.store.load_session(session_id)
    if session is None or (session.get("steward_context") or {}).get("audience") != "bound_owner":
        yield None
        return
    saved = session["steward_context"]
    contexts = controller.project_contexts
    bindings = contexts.conversation_bindings
    if bindings is None or controller.registry_path is None:
        raise ValueError("bound steward authority is unavailable")

    from ...chat.manager_context import manager_authorization_scope_id_for_registry

    # Reuse the local Web source grant. Keep its binding fence through the
    # exact-Turn receipt and native delivery, including concurrent revocation.
    with bindings.input_context(saved, origin="web", session=session, store=controller.store) as selected:
        fresh = controller.store.load_session(session_id)
        if fresh is None or fresh.get("status") == "closed":
            raise KeyError("chat session was not found")
        if any(fresh.get(key) != session.get(key) for key in
               ("steward_context", "project_context", "channel_id", "goal_id", "agent_id", "executor_endpoint_id")):
            raise ValueError("bound Session changed before input admission")
        contexts.runtime_context(fresh, selected)
        scope = manager_authorization_scope_id_for_registry(controller.registry_path,
            selected["context"]["goal_ids"], runtime_root=controller.coordination_runtime_root,
            channel_id=fresh["channel_id"])
        if scope is None or scope != fresh.get("manager_authorization_scope_id"):
            raise ValueError("bound steward authorization changed before steering")
        yield fresh


def steer_admitted_web_turn(controller: "ChatRuntimeController", session: dict[str, Any], *,
                             expected_turn_id: str, client_ingress_id: str, message: str,
                             queued_turn_id: str | None = None) -> tuple[dict[str, Any], bool]:
    session_id = session["session_id"]
    with controller.store.steering_delivery_lock(session_id, client_ingress_id):
        return controller._steer_active_turn(session=session, session_id=session_id, expected_turn_id=expected_turn_id,
            client_ingress_id=client_ingress_id, message=message, _queued_turn_id=queued_turn_id, origin="web")


def steer_web_turn(controller: "ChatRuntimeController", *, session_id: str, expected_turn_id: str,
                   client_ingress_id: str, message: str,
                   attachments: list[dict[str, Any]] | None = None) -> tuple[dict[str, Any], bool]:
    if attachments:
        # The unbound admission path rejects bound sources. Never forward their images.
        return controller.steer_active_turn(session_id=session_id, expected_turn_id=expected_turn_id,
            client_ingress_id=client_ingress_id, message=message, origin="web", attachments=attachments)
    with bound_steward_web_steering_context(controller, session_id) as session:
        if session is None:
            return controller.steer_active_turn(session_id=session_id, expected_turn_id=expected_turn_id,
                                                client_ingress_id=client_ingress_id, message=message)
        return steer_admitted_web_turn(controller, session, expected_turn_id=expected_turn_id,
                                       client_ingress_id=client_ingress_id, message=message)


def steer_queued_web_turn(controller: "ChatRuntimeController", *, session_id: str, queued_turn_id: str,
                          expected_turn_id: str, client_ingress_id: str) -> dict[str, Any]:
    with bound_steward_web_steering_context(controller, session_id) as session:
        if session is None:
            return controller.steer_queued_turn(session_id=session_id, queued_turn_id=queued_turn_id,
                expected_turn_id=expected_turn_id, client_ingress_id=client_ingress_id, local_web=True)
        return steer_queued_turn(controller, session_id=session_id, queued_turn_id=queued_turn_id,
            expected_turn_id=expected_turn_id, client_ingress_id=client_ingress_id, admitted_steward=session)


def steer_queued_turn(
    controller: "ChatRuntimeController", *, session_id: str, queued_turn_id: str, expected_turn_id: str,
    client_ingress_id: str, admitted_steward: dict[str, Any] | None = None, local_web: bool = False,
) -> dict[str, Any]:
    from ...chat.attachments import steering_images, supports_steering_images
    from ...control_plane.chat_turn_acceptance import plan_queued_chat_steering

    ingress_id = "queue-steer-" + hashlib.sha256(
        json.dumps([session_id, queued_turn_id, client_ingress_id]).encode()
    ).hexdigest()[:40]
    with controller.store.queue_steering_lock(session_id, queued_turn_id):
        session = controller.store.load_session(session_id)
        turn = controller.store.load_turn(session_id, queued_turn_id)
        if session is None or turn is None:
            raise KeyError("chat turn was not found")
        if admitted_steward is not None and any(session.get(key) != admitted_steward.get(key) for key in (
            "steward_context", "project_context", "channel_id", "goal_id", "agent_id",
            "executor_endpoint_id", "manager_authorization_scope_id",
        )):
            raise ValueError("bound Session changed before queue steering")
        active = controller.store.load_turn(session_id, str(session.get("active_turn_id") or "")) if session.get("active_turn_id") else None

        images, fingerprints = [], []
        if local_web and turn.get("attachments") and supports_steering_images(session):
            try:
                images, fingerprints = steering_images(turn["attachments"])
            except ValueError:
                pass  # Non-image or invalid attachments stay in the queue.

        def plan(phase):
            return plan_queued_chat_steering(session, turn, active,
                controller.store.steering_receipt(session_id, ingress_id),
                ingress_id=ingress_id, operation_id=client_ingress_id, target=expected_turn_id, phase=phase,
                web_origin_only=admitted_steward is not None, image_fingerprints=fingerprints)

        decision = plan("prepare")
        if decision["action"] in {"dispatch", "unresolved"}:
            if decision["action"] == "dispatch":
                turn = controller.store.write_queue_steering(session_id, turn, decision)
            try:
                if admitted_steward is not None:
                    steer_admitted_web_turn(controller, session, expected_turn_id=expected_turn_id,
                        client_ingress_id=ingress_id, message=turn["message"], queued_turn_id=queued_turn_id)
                else:
                    controller.steer_active_turn(session_id=session_id, expected_turn_id=expected_turn_id,
                        client_ingress_id=ingress_id, message=turn["message"], _queued_turn_id=queued_turn_id,
                        **({"origin": "web", "attachments": images} if images else {}))
            except Exception:
                # The durable ingress, including absence before any send,
                # owns the outcome. Exception wording cannot release work.
                pass
            decision = plan("settle")
        controller.store.write_queue_steering(session_id, turn, decision)
        if decision["action"] != "complete":
            raise RuntimeError(decision["error_code"])
        return {"session_id": session_id, "queued_turn_id": queued_turn_id,
            "turn_id": expected_turn_id, "client_ingress_id": client_ingress_id,
            "status": "delivered"}

def deliver_native_mention(
    controller, *, session_id: str, ingress_id: str, target_turn_id: str | None,
    binding_matches: bool, text_only: bool, may_deliver_new: bool,
    steering_text: str, queued_text: str, origin: str,
    live_steering_supported: bool = True,
    queue_attachments_supported: bool = True,
) -> dict[str, Any]:
    """Project Chat receipts through the shared mention ingress rule."""
    from ...control_plane.chat_turn_acceptance import plan_native_mention_ingress

    def plan():
        receipt = controller.store.steering_receipt(session_id, ingress_id) if binding_matches else None
        queued_turn_exists = (
            binding_matches and receipt is None
            and controller.store.turn_for_client(session_id, ingress_id) is not None
        )
        message = queued_text if (receipt or {}).get("mode") == "session_queue" else steering_text
        return plan_native_mention_ingress(
            mentioned=True, binding_matches=binding_matches, text_only=text_only, may_deliver_new=may_deliver_new,
            live_steering_supported=live_steering_supported,
            queue_attachments_supported=queue_attachments_supported,
            target_turn_id=target_turn_id, queued_turn_exists=queued_turn_exists,
            receipt=({key: receipt.get(key) for key in ("mode", "status", "expected_turn_id", "active_turn_id", "error_code")}
                     if receipt is not None else None),
            receipt_message_matches=receipt is not None and receipt.get("message") == message,
        )

    try:
        decision = plan()
        if decision["action"] == "enqueue":
            # Reserve the delivery mode before creating a FIFO Turn. Replays
            # use this mode even if a different Turn is now running.
            controller.store.create_ingress_receipt(
                session_id, client_ingress_id=ingress_id, mode="session_queue", message=queued_text,
            )
        elif decision["action"] in {"steer", "unresolved"}:
            receipt = controller.store.steering_receipt(session_id, ingress_id)
            if decision["action"] == "unresolved" and receipt is None:
                return decision
            try:
                controller.steer_active_turn(
                    session_id=session_id, client_ingress_id=ingress_id, message=steering_text,
                    expected_turn_id=decision.get("target_turn_id") or (receipt or {}).get("expected_turn_id"), origin=origin,
                )
            except Exception:
                # The native response can be lost after sending. The existing
                # receipt, rather than the exception, decides whether it landed.
                pass
            decision = plan()
            if decision["action"] == "steer":
                return {"action": "unresolved"}
        return decision
    except (OSError, ValueError):
        return {"action": "unresolved"}


def record_steering_delivery(
    store, *, session_id: str, turn_id: str, ingress_id: str,
    message: str, queued_turn_id: str | None, origin: str | None,
    landed: str | None = None, delivery_mode: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> None:
    """Persist transcript evidence before settling the native ingress receipt."""
    payload: dict[str, Any] = {"client_ingress_id": ingress_id}
    if origin is not None:
        payload["origin"] = origin
    if landed is not None:
        payload["landed"] = landed
    if delivery_mode is not None:
        payload["delivery_mode"] = delivery_mode
    if queued_turn_id is None:
        message_id = "steer-" + hashlib.sha256(ingress_id.encode()).hexdigest()
        if attachments:
            payload["message_id"] = message_id
        store.append_message(session_id, role="user", text=message, turn_id=turn_id, origin=origin,
                             message_id=message_id, attachments=attachments)
    else:
        payload["queued_turn_id"] = queued_turn_id
    if not any(event.get("kind") == "turn.steered" and event.get("payload") == payload
               for event in store.events_after(session_id, turn_id, None)):
        store.append_event(session_id, turn_id, kind="turn.steered", payload=payload)
    store.update_ingress_receipt(
        session_id, ingress_id, status="delivered", active_turn_id=turn_id, error_code=None,
    )


def _steering_client_message_id(session_id: str, client_ingress_id: str) -> str:
    return "loopx-steer-" + hashlib.sha256(
        json.dumps([session_id, client_ingress_id]).encode()
    ).hexdigest()


def send_native_steering(controller, adapter, *, session_id: str, active_turn_id: str,
                         upstream_turn_id: str, client_ingress_id: str, message: str,
                         queued_turn_id: str | None, origin: str | None,
                         attachments: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Persist native identity before IO and settle its original receipt afterward."""
    from .antigravity_adapter import AntigravityAdapter
    from ...chat.oar_chat_adapter import OarChatAdapter

    native: dict[str, Any] = {
        "local_turn_id": active_turn_id, "thread_id": adapter.upstream_thread_id,
        "turn_id": upstream_turn_id,
        "client_message_id": _steering_client_message_id(session_id, client_ingress_id),
        "queued_turn_id": queued_turn_id, "origin": origin,
    }
    if isinstance(adapter, OarChatAdapter):
        native.update(
            {
                "adapter_kind": "oar_runtime",
                "session_id": session_id,
                "client_ingress_id": client_ingress_id,
            }
        )
    elif isinstance(adapter, AntigravityAdapter):
        native.update(
            {
                "adapter_kind": "antigravity_ls",
                "start_step_index": adapter.active_start_step_index,
            }
        )
    controller.store.update_ingress_receipt(session_id, client_ingress_id, native_steering=native)
    try:
        delivery = adapter.steer_turn(message, upstream_turn_id, native["client_message_id"],
                                      **({"attachments": attachments} if attachments else {}))
    except Exception:
        controller.store.update_ingress_receipt(session_id, client_ingress_id,
            status="failed", error_code="live_steering_rejected")
        raise
    landed: str | None = None
    delivery_mode: str | None = None
    if isinstance(delivery, dict) and delivery.get("landed") in {"steered", "queued"}:
        landed = str(delivery["landed"])
        expected_mode = "mid_turn_steer" if landed == "steered" else "queued_next_turn"
        raw_mode = delivery.get("delivery_mode")
        delivery_mode = expected_mode if raw_mode in (None, expected_mode) else str(raw_mode)
        controller.store.update_ingress_receipt(
            session_id,
            client_ingress_id,
            native_steering={**native, "landed": landed, "delivery_mode": delivery_mode},
        )
    record_steering_delivery(controller.store, session_id=session_id, turn_id=active_turn_id,
        ingress_id=client_ingress_id, message=message, queued_turn_id=queued_turn_id, origin=origin,
        landed=landed, delivery_mode=delivery_mode, attachments=attachments)
    turn = controller.store.load_turn(session_id, active_turn_id)
    if turn is None:
        raise RuntimeError("live_steering_turn_missing")
    return turn


def _steering_evidence(row: dict[str, Any]) -> dict[str, Any]:
    """Project only native identity and input evidence. Keep image bytes out of the control plane."""
    from ...chat.attachments import steering_image_digest

    item = row.get("item")
    if not isinstance(item, dict):
        raise ValueError("invalid native steering item")
    evidence = {"type": item.get("type"), "clientId": item.get("clientId")}
    if item.get("type") == "userMessage" and isinstance(item.get("content"), list):
        content = []
        for part in item["content"]:
            if not isinstance(part, dict):
                raise ValueError("invalid native steering content")
            if part.get("type") == "image" and isinstance(part.get("url"), str):
                content.append({"type": "image", "sha256": steering_image_digest(part["url"])})
            else:
                content.append({"type": part.get("type"), "text": part.get("text")})
        evidence["content"] = content
    return {"turnId": row.get("turnId"), "item": evidence}


def _count_prior_delivered_same_text_steers(
    store: Any, *, session_id: str, local_turn_id: str, expected_text: str, exclude_ingress_id: str,
) -> int:
    """Count already-delivered live_steering receipts on `local_turn_id` with identical trimmed text."""
    ingress_dir_fn = getattr(store, "_ingress_dir", None)
    if not callable(ingress_dir_fn):
        return 0
    ingress_dir = ingress_dir_fn(session_id)
    if not isinstance(ingress_dir, Path) or not ingress_dir.is_dir():
        return 0
    target = expected_text.strip()
    count = 0
    for entry in ingress_dir.glob("*.json"):
        try:
            row = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if (
            isinstance(row, dict)
            and row.get("client_ingress_id") != exclude_ingress_id
            and row.get("mode") == "live_steering"
            and row.get("status") == "delivered"
            and row.get("active_turn_id") == local_turn_id
            and str(row.get("message") or "").strip() == target
        ):
            count += 1
    return count


def reconcile_steering_delivery(controller, session, receipt, *, attachments=None) -> dict[str, Any] | None:
    """Read native evidence for the saved operation without sending its input."""
    from .antigravity_adapter import AntigravityAdapter
    from .codex_adapter import CodexAppServerAdapter
    from ...chat.oar_chat_adapter import OarChatAdapter
    from ...chat_store import CHAT_SESSION_MODE_MANAGED
    from ...control_plane.effect_runtime import effect_runtime_request_scope, effect_runtime_result

    capture = receipt.get("native_steering")
    if not isinstance(capture, dict) or not isinstance(capture.get("local_turn_id"), str):
        return None
    session_id = session["session_id"]
    turn = controller.store.load_turn(session_id, capture["local_turn_id"])
    adapter = controller.adapters.get(session_id)
    live_codex = isinstance(adapter, CodexAppServerAdapter) and adapter.healthcheck()
    live_oar = isinstance(adapter, OarChatAdapter) and adapter.healthcheck()
    live_antigravity = isinstance(adapter, AntigravityAdapter) and adapter.healthcheck()
    session_thread_id = session.get("upstream_thread_id")
    ingress_id = str(receipt.get("client_ingress_id") or "")
    facts = {
        "receipt": receipt,
        "session_id": session_id,
        "session_adapter_kind": session.get("adapter_kind"),
        "expected_client_message_id": (
            _steering_client_message_id(session_id, ingress_id) if ingress_id else ""
        ),
        "session_thread_id": session_thread_id,
        "adapter_thread_id": (
            adapter.upstream_thread_id
            if (live_codex or live_oar or live_antigravity)
            else session_thread_id
        ),
        "turn": {key: (turn or {}).get(key) for key in ("turn_id", "upstream_turn_id")},
    }
    if session.get("adapter_kind") == "antigravity_ls":
        facts["prior_delivered_same_text_count"] = _count_prior_delivered_same_text_steers(
            controller.store,
            session_id=session_id,
            local_turn_id=capture["local_turn_id"],
            expected_text=str(receipt.get("message") or ""),
            exclude_ingress_id=ingress_id,
        )
    landed: str | None = None
    delivery_mode: str | None = None
    try:
        with effect_runtime_request_scope():
            decision = effect_runtime_result("chat.queue.steering_readback", facts)
            if decision["action"] == "confirmed":
                fresh = controller.store.load_session(session_id)
                if (
                    fresh is None
                    or fresh.get("status") == "closed"
                    or any(
                        fresh.get(key) != session.get(key)
                        for key in (
                            "session_mode",
                            "agent_id",
                            "adapter_kind",
                            "upstream_thread_id",
                            "channel_id",
                            "goal_id",
                            "steward_context",
                            "project_context",
                            "manager_authorization_scope_id",
                        )
                    )
                ):
                    return None
                landed = (
                    str(decision["landed"])
                    if isinstance(decision.get("landed"), str)
                    else None
                )
                delivery_mode = (
                    str(decision["delivery_mode"])
                    if isinstance(decision.get("delivery_mode"), str)
                    else None
                )
            elif decision["action"] == "read":
                if live_codex:
                    facts["items"] = adapter.steering_delivery_readback(decision["turn_id"])
                elif session.get("adapter_kind") == "antigravity_ls":
                    start_idx = decision.get("start_step_index")
                    if not isinstance(start_idx, int) or isinstance(start_idx, bool) or start_idx < 0:
                        return None
                    if live_antigravity:
                        raw_items = adapter.steering_delivery_readback(
                            decision["turn_id"], start_step_index=start_idx,
                        )
                    else:
                        if not isinstance(session_thread_id, str) or not session_thread_id:
                            return None
                        raw_items = AntigravityAdapter.persisted_steering_delivery_readback(
                            cascade_id=session_thread_id,
                            turn_id=decision["turn_id"],
                            start_step_index=start_idx,
                        )
                    fresh = controller.store.load_session(session_id)
                    if (
                        fresh is None
                        or fresh.get("status") == "closed"
                        or any(
                            fresh.get(key) != session.get(key)
                            for key in (
                                "session_mode",
                                "agent_id",
                                "adapter_kind",
                                "upstream_thread_id",
                                "channel_id",
                                "goal_id",
                                "steward_context",
                                "project_context",
                                "manager_authorization_scope_id",
                            )
                        )
                    ):
                        return None
                    facts["items"] = raw_items
                else:
                    # The original managed host store remains authoritative after restart.
                    if (session.get("session_mode") != CHAT_SESSION_MODE_MANAGED or session.get("agent_id") != "codex"
                            or session.get("project_context") is not None or not session.get("codex_home")):
                        return None
                    from .codex_context import checked_session_home

                    home = checked_session_home(controller.codex_home, session)
                    if str(home) != session["codex_home"]:
                        return None
                    facts["items"] = CodexAppServerAdapter.persisted_steering_delivery_readback(
                        codex_bin=controller.codex_bin, codex_home=home,
                        thread_id=session_thread_id, turn_id=decision["turn_id"],
                    )
                    fresh = controller.store.load_session(session_id)
                    if (fresh is None or fresh.get("status") == "closed"
                            or any(fresh.get(key) != session.get(key) for key in (
                                "session_mode", "agent_id", "codex_home", "upstream_thread_id",
                                "channel_id", "goal_id", "steward_context", "project_context", "manager_authorization_scope_id",
                            ))):
                        return None
                facts["items"] = [_steering_evidence(row) for row in facts["items"]]
                facts["inventory_complete"] = True
                if effect_runtime_result("chat.queue.steering_readback", facts)["action"] != "confirmed":
                    return None
            else:
                return None
    except (OSError, RuntimeError, ValueError, KeyError):
        return None
    record_steering_delivery(controller.store, session_id=session["session_id"],
        turn_id=turn["turn_id"], ingress_id=receipt["client_ingress_id"], message=receipt["message"],
        queued_turn_id=capture.get("queued_turn_id"), origin=capture.get("origin"),
        landed=landed, delivery_mode=delivery_mode, attachments=attachments)
    return turn


def enqueue_report_feedback(controller: "ChatRuntimeController", *, session_id: str, binding_id: str,
                            goal_id: str, client_turn_id: str, message: str) -> tuple[dict[str, Any], bool]:
    """Admit report feedback through the currently selected private Steward."""
    session = controller.store.load_session(session_id)
    if session is None or session.get("status") == "closed" or not isinstance(session.get("steward_context"), dict):
        raise ValueError("the report feedback conversation is unavailable")
    return _enqueue_bound(controller, session, client_turn_id, message, None, "web",
                          report_feedback=(goal_id, binding_id))


def _enqueue_bound(controller: Any, session: dict[str, Any], client_turn_id: str, message: str,
                   attachments: list[dict[str, Any]] | None, origin: str, *,
                   report_feedback: tuple[str, str] | None = None) -> tuple[dict[str, Any], bool]:
    contexts = controller.project_contexts
    bindings = contexts.conversation_bindings
    if bindings is None:
        raise ValueError("bound conversation authority is unavailable")
    saved = session.get("steward_context") or session["project_context"]
    with bindings.input_context(saved, origin=origin, session=session, store=controller.store) as selected:
        fresh = controller.store.load_session(session["session_id"])
        if fresh is None or fresh.get("status") == "closed":
            raise KeyError("chat session was not found")
        for key in ("project_context", "steward_context", "channel_id", "goal_id", "agent_id"):
            if fresh.get(key) != session.get(key):
                raise ValueError("bound Session changed before input admission")
        if report_feedback is not None:
            goal_id, binding_id = report_feedback
            context_scope = selected["context"]
            if (saved.get("binding_id") != binding_id or bindings.read().get("app_steward_binding_id") != binding_id
                    or context_scope.get("audience") != "bound_owner" or goal_id not in context_scope.get("goal_ids", [])):
                raise ValueError("the report feedback authorization changed")
        context = contexts.runtime_context(fresh, selected)
        if fresh.get("project_context") is not None:
            project_context_policy.validate_project_executor_scope(str(fresh["agent_id"]),
                fresh["project_context"], controller.capabilities)
        elif origin == "web":
            bindings._ensure_delivery_scope(selected)  # input_context retains the binding fence
            _record_local_ingress(controller.coordination_runtime_root, fresh, client_turn_id, message)
        turn, created = controller.store.create_queued_turn(session["session_id"],
            client_turn_id=client_turn_id, message=message, attachments=attachments, origin=origin)
    # Dispatch after releasing the publication fence. The worker independently
    # rechecks current scope before effects, including revocation after enqueue.
    controller.resume_session_queue(session_id=session["session_id"],
        work_dir=context["project"], objective=context["objective"])
    return turn, created


def _record_local_ingress(runtime_root: Path, session: dict[str, Any],
                          client_turn_id: str, message: str) -> None:
    from ..manager_context import register_ingress
    from ...control_plane.collaboration.inbox import _hash, normalize_source_context

    try:
        normalize_source_context(message)
    except ValueError:
        # Chat keeps the full input. Oversized Inbox context is not an implicit
        # truncation or handoff grant, matching the existing provider boundary.
        return
    register_ingress(runtime_root, session_id=session["session_id"], client_turn_id=client_turn_id,
        channel=session["channel_id"], sender_id=session["steward_context"]["operator_ref"],
        message=message, source_id="web:" + _hash([session["session_id"], client_turn_id]), origin="web")
