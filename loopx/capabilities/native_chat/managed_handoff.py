"""Change a local managed executor without replacing its registered conversation."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, ExitStack, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...attached_session import managed_session_goal_commit
from ...chat.oar_chat_adapter import OarChatAdapter
from ...chat.endpoint_catalog import MANAGED_OAR_RUNTIME_BY_AGENT_ID
from ...chat.session_open import SessionLaunch, admitted_executor, require_regular_session_paths
from ...chat.store import CHAT_SESSION_MODE_MANAGED, ChatSessionStore, _opaque_id, utc_now
from . import managed_subscription
from .codex_adapter import CodexAppServerAdapter
from .machine_defaults import codex_profile_home, load_codex_chat_defaults
from ...hosts.errors import CodexChatAgentError
from .managed_worktree import observed_worktree
from .model_settings import normalize_agent_model_id, normalize_agent_reasoning_effort, normalize_session_model_settings
from .steward_managed_mode import registered_managed_session_identity
from .turn_release import guard_control, guard_submission


class ManagedHandoffConflict(ValueError):
    """The selected source can no longer be safely transferred."""


def _launch(controller: Any, selection: dict[str, Any]) -> SessionLaunch:
    executor = selection["executor"]
    choices = [row for row in controller.capabilities() if row["agent_id"] == executor]
    item = choices[0] if len(choices) == 1 else {}
    if not all(item.get(k) is True for k in ("managed_handoff_supported", "managed_session_supported", "tool_calls")):
        raise CodexChatAgentError("The selected executor is unavailable.", error_code="provider_unavailable", gate=None)
    unrestricted = admitted_executor(executor, item, managed=True)
    if (selection["if_permission_mode"] not in item.get("managed_handoff_permissions", ())
            or unrestricted is not (executor != "codex")
            or selection["confirm_unrestricted"] is not (selection["if_permission_mode"] == "unrestricted_explicit")):
        raise ManagedHandoffConflict("The receiver access has changed.")
    home, defaults = controller.codex_home, {}
    if item.get("managed_subscription_supported") is True:
        defaults = load_codex_chat_defaults(controller.store.root.parent)
        home = codex_profile_home(home, defaults)
    elif "subscription_slot" in selection:
        raise ValueError("This executor does not support a subscription selection.")
    return SessionLaunch(controller, item, home, defaults, selection.get("subscription_slot"),
                         selection["agent_model_id"], selection["agent_reasoning_effort"], unrestricted)


def _confirm(launch: SessionLaunch, target: Any, checkout: Path) -> None:
    # Adapters attest the native side of the same launch. A shadow endpoint
    # or a mismatched working directory cannot receive this conversation.
    if launch.unrestricted:
        spec = MANAGED_OAR_RUNTIME_BY_AGENT_ID[launch.endpoint["agent_id"]]
        bound = (isinstance(target, OarChatAdapter) and target.work_dir == checkout
                 and target.permission_mode == "unrestricted_explicit" and target.runtime_id == spec["runtime_id"])
    else:
        bound = (isinstance(target, CodexAppServerAdapter) and target.session.work_dir == checkout
                 and target.session._managed_goal_read_default and target.session.sandbox == "read-only"
                 and not target.uses_oar_backend)
    if not bound or not target.healthcheck():
        raise CodexChatAgentError("The executor did not confirm its workspace and access.",
                                  error_code="provider_unavailable", gate=None)


def _admit(controller: Any, row: dict[str, Any], selection: dict[str, Any]) -> Path:
    try:
        require_regular_session_paths(controller.store, selection["session_id"])
        capacity_at = None if "reconnect_after_turn_id" in selection else datetime.now(timezone.utc).isoformat()
        if (controller.closed.is_set() or row.get("session_id") != selection["session_id"]
                or not row.get("managed_agent_id") or not row.get("managed_workspace_path")
                or controller.store.queued_turns(selection["session_id"], strict=True, include_reserved=True,
                                                 capacity_at=capacity_at)):
            raise ValueError("the session is unavailable")
        if "reconnect_after_turn_id" in selection and "reconnect_evidence" not in selection:
            selection["reconnect_evidence"] = _reconnect_evidence(
                controller.store, selection["session_id"], selection["reconnect_after_turn_id"],
            )
        identity = registered_managed_session_identity(
            registry_path=controller.registry_path, goal_id=row["goal_id"], agent_id=row["managed_agent_id"],
            workspace=Path(row["managed_workspace_path"]), session=row, handoff=selection,
        )
        worktree = observed_worktree(controller.store, row)
        if ("reconnect_after_turn_id" in selection
                and identity.get("reconnect_after_turn_id") != selection["reconnect_after_turn_id"]):
            raise ValueError("the reconnect proof was not admitted")
        if identity.get("executor") != selection["executor"]:
            raise ValueError("the receiving endpoint changed")
        workspace = Path(row["managed_workspace_path"])
        if not workspace.is_absolute() or not workspace.is_dir() or workspace.resolve() != workspace:
            raise ValueError("the registered workspace is unavailable")
        return worktree or workspace
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise ManagedHandoffConflict("Refresh the idle member and its registered checkout before handoff.") from exc


def _reconnect_evidence(store: ChatSessionStore, sid: str, turn_id: str) -> dict[str, Any]:
    # Forward only the stored identity, outcome and transcript boundary. Never accept these from HTTP.
    turn = store.load_turn(sid, _opaque_id(turn_id, field="turn_id")) or {}
    messages = store.messages(sid, strict=True)
    return {
        **{key: turn.get(key) for key in ("session_id", "turn_id", "client_turn_id", "status", "origin",
                                         "completed_at", "error_code", "delta_count")},
        "same_request": len(messages) >= 2 and isinstance(turn.get("message"), str)
                        and messages[-2].get("text") == turn["message"],
        "has_response": turn.get("response") is not None,
        "tail": [{"role": m.get("role"), "turn_id": m.get("turn_id")} for m in messages[-2:]],
        "turn_messages": sum(m.get("turn_id") == turn_id for m in messages),
    }


def _attach_reconnected_receiver(
    controller: Any, source: dict[str, Any], selection: dict[str, Any], target: OarChatAdapter,
) -> None:
    # No session writes, ledger rotation, implicit queue replay or new thread.
    store, sid = controller.store, source["session_id"]
    with store._locked_session_path(sid, "reconnect_managed_handoff"):
        if store.load_session(sid) != source or store.queued_turns(sid, strict=True, include_reserved=True):
            raise ManagedHandoffConflict("The receiver changed during reconnection.")
        if _reconnect_evidence(store, sid, selection["reconnect_after_turn_id"]) != selection["reconnect_evidence"]:
            raise ManagedHandoffConflict("The handoff proof changed during reconnection.")
        with controller.lock:
            if sid in controller.adapters or controller.closed.is_set():
                raise ManagedHandoffConflict("The transport changed during reconnection.")
            controller.adapters[sid] = target


@guard_submission
@guard_control
def handoff_managed_executor(
    controller: Any, *, session_id: str, body: dict[str, Any], objective: str,
) -> dict[str, Any]:
    """Preflight outside storage locks. Commit only if both identities still match."""
    fields = {"goal_id", "goal_instance_id", "managed_agent_id", "if_session_updated_at",
              "from_executor", "executor", "agent_model_id", "agent_reasoning_effort", "confirm_unrestricted",
              "if_permission_mode"}
    # A permission-only request has no model, subscription or replacement thread.
    permission_fields = (fields - {"agent_model_id", "agent_reasoning_effort"}) | {"permission_only"}
    permission_only = isinstance(body, dict) and set(body) == permission_fields and body["permission_only"] is True
    reconnect_fields = fields | {"reconnect_after_turn_id"}
    reconnect = isinstance(body, dict) and set(body) in (reconnect_fields, reconnect_fields | {"failed_read_client_turn_id"})
    if permission_only:
        selection = {**body, "session_id": session_id}
    elif (not isinstance(body, dict) or (not reconnect and set(body) not in (fields, fields | {"subscription_slot"}))
            or not isinstance(body["agent_model_id"], str) or not isinstance(body["executor"], str)
            or not isinstance(body["from_executor"], str) or (not reconnect and body["from_executor"] == body["executor"])
            or type(body["confirm_unrestricted"]) is not bool or not isinstance(body["if_permission_mode"], str)
            or ("subscription_slot" in body and not managed_subscription.valid_slot(body["subscription_slot"]))):
        raise ValueError("Select the original member and a different managed executor.")
    else:
        model = normalize_agent_model_id(body["agent_model_id"])
        effort = body["agent_reasoning_effort"]
        if effort is not None:
            effort = normalize_agent_reasoning_effort(effort)
        selection = {**body, "session_id": session_id, "agent_model_id": model, "agent_reasoning_effort": effort}
    store: ChatSessionStore = controller.store
    with controller._session_adapter_lock(session_id):
        source = store.load_session(session_id)
        if source is None:
            raise KeyError("chat session was not found")
        checkout = _admit(controller, source, selection)
        commit = managed_session_goal_commit(store=store, registry_path=controller.registry_path, session_id=session_id)
        if permission_only:
            with commit():
                if checkout != _admit(controller, source, selection):
                    raise ManagedHandoffConflict("The managed checkout changed.")
                try:
                    return store.handoff_managed_session(
                        source, {"managed_permission_mode": selection["if_permission_mode"]}, before_publish=lambda: None,
                    )
                except RuntimeError as exc:
                    raise ManagedHandoffConflict("The managed session changed.") from exc
        if reconnect:
            with controller.lock:
                if session_id in controller.adapters:
                    raise ManagedHandoffConflict("The receiver already has a transport.")
        launch = _launch(controller, selection)
        target = launch.open(controller, work_dir=checkout, goal_id=source["goal_id"], objective=objective,
                             project_coordination=True, check_preparation=True, managed_read_default=True,
                             **({"resume_thread_id": source["upstream_thread_id"]} if reconnect else {}))
        published = None
        try:
            _confirm(launch, target, checkout)
            binding = launch.binding(controller, target)
            if reconnect:
                if (not isinstance(target, OarChatAdapter) or target.confirmed_native_id != source["upstream_thread_id"]
                        or any(source.get(key) != value for key, value in binding.items())):
                    raise ManagedHandoffConflict("The receiver did not confirm the original binding.")
                with commit():
                    if checkout != _admit(controller, source, selection):
                        raise ManagedHandoffConflict("The managed checkout changed.")
                    _attach_reconnected_receiver(controller, source, selection, target)
                    published = source
                return source
            if selection["executor"] == "codex":
                binding["managed_permission_mode"] = selection["if_permission_mode"]
            cutover = _prepare_core_executor_cutover(
                controller, source=source, receiver={**source, **binding},
                from_executor=selection["from_executor"], to_executor=selection["executor"],
            )
            with commit():
                if checkout != _admit(controller, source, selection):
                    raise ManagedHandoffConflict("The managed checkout changed.")
                # Wait for the session lock and recheck the checkout before
                # fencing the ledger. Do not retire a cutover on a failed publish.
                with ExitStack() as publication:
                    try:
                        published = store.handoff_managed_session(
                            source, binding, before_publish=lambda: publication.enter_context(cutover),
                        )
                    except (ValueError, RuntimeError) as exc:
                        raise ManagedHandoffConflict("The member changed during handoff. Refresh its status.") from exc
        finally:
            if published is None:
                with suppress(Exception):
                    target.close_session()
            elif not reconnect:
                # Even a ledger IO failure cannot undo durable session publication.
                with controller.lock:
                    previous = controller.adapters.pop(session_id, None)
                    controller.adapters[session_id] = target
                if previous is not None:
                    with suppress(Exception):
                        previous.close_session()
        return published


def replacement_session(store: Any, row: dict[str, Any], binding: dict[str, Any]) -> dict[str, Any]:
    """Keep all conversation state. Only the verified executor binding is replaced."""
    if set(binding) == {"managed_permission_mode"}:
        from .machine_defaults import MANAGED_CODEX_MODES
        if (row.get("session_mode") != CHAT_SESSION_MODE_MANAGED or not row.get("managed_agent_id")
                or row.get("agent_id") != "codex" or binding["managed_permission_mode"] not in MANAGED_CODEX_MODES):
            raise ValueError("Invalid managed permission change.")
        return {**row, **binding, "updated_at": utc_now()}
    thread = _opaque_id(binding["upstream_thread_id"], field="upstream_thread_id")
    history = row.get("upstream_context_history") or []
    if (row.get("session_mode") != CHAT_SESSION_MODE_MANAGED or not row.get("managed_agent_id")
            or row["agent_id"] == binding["agent_id"] or row["upstream_thread_id"] == thread
            or any(entry["thread_id"] == thread for entry in history)):
        raise ValueError("expected a new thread for the same managed member")
    # A default model can be unknown. Preserve the actual executor and
    # cutover even then, including moves between endpoints on one host.
    now = utc_now()
    previous = {"thread_id": _opaque_id(row["upstream_thread_id"], field="upstream_thread_id"),
                "manager_context_version": row.get("manager_context_version"), "handoff_at": now,
                "agent_id": row["agent_id"], "agent_model_id": row.get("agent_model_id")}
    settings = normalize_session_model_settings(
        model=binding["agent_model_id"], effort=binding.get("agent_reasoning_effort"),
        tier=binding.get("agent_service_tier"), requested_model=binding["requested_agent_model_id"],
        requested_effort=binding["requested_agent_reasoning_effort"],
    )
    updated = {**row, **binding, **settings, "upstream_context_history": [*history, previous],
               "last_error_code": None, "last_activity_at": now, "updated_at": now}
    # A new executor/thread starts with no observed context usage. The previous
    # reading (often a 92% ring from the retired model/window) must not leak onto
    # the replacement session before the new executor reports its own.
    updated.pop("latest_context_usage", None)
    if binding["agent_id"] != "codex":
        updated.pop("managed_permission_mode", None)
    for key in ("managed_subscription", "codex_chat_configuration"):
        if updated.get(key) is None:
            updated.pop(key, None)
    if row.get("managed_worktree"):
        updated.setdefault("managed_worktree_home", str(Path(row.get("codex_home") or store.root).resolve()))
        observed_worktree(store, updated)
    return updated


def _session_has_prior_native_work(store: Any, session: Mapping[str, Any]) -> bool:
    sid = session.get("session_id")
    if not isinstance(sid, str) or not sid:
        return False
    seen: set[str] = set()
    try:
        rows = store.messages(sid)
    except (OSError, ValueError):
        return False
    for row in reversed(rows):
        tid = row.get("turn_id") if isinstance(row, Mapping) else None
        if not isinstance(tid, str) or not tid or tid in seen:
            continue
        if len(seen) >= 32:
            break
        seen.add(tid)
        turn = store.load_turn(sid, tid)
        native = (turn.get("response") or {}).get("native_loopx") if isinstance(turn, Mapping) and turn.get("origin") == "native_loopx" and isinstance(turn.get("response"), Mapping) else None
        if isinstance(native, Mapping) and (
            native.get("ok") is True
            or (native.get("result_kind") in {"host_failure", "validation_failed", "writeback_failed"}
                and isinstance(req := turn.get("loopx_request"), Mapping) and req.get("todo_id") is not None)
        ):
            return True
    return False


def _prepare_core_executor_cutover(
    controller: Any, *, source: Mapping[str, Any], receiver: Mapping[str, Any],
    from_executor: str, to_executor: str,
) -> AbstractContextManager[Any]:
    from ...control_plane.turn_driver.session_recovery import prepare_executor_cutover
    from .steward_commands import native_goal_source
    from .steward_managed_mode import managed_session_host_for_session

    goal_id, agent_id, sid = str(receiver.get("goal_id") or ""), str(receiver.get("managed_agent_id") or ""), str(receiver.get("session_id") or "")
    if not (goal_id and agent_id and sid):
        raise ManagedHandoffConflict("Missing managed executor identity or runtime.")
    try:
        _, runtime_root = native_goal_source(controller, goal_id)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        runtime_root = getattr(controller, "coordination_runtime_root", None) or getattr(getattr(controller, "store", None), "root", Path(".")).parent
    if not isinstance(runtime_root, Path):
        raise ManagedHandoffConflict("Missing managed executor identity or runtime.")
    transcript = controller.store._session_dir(sid) / "messages.jsonl"
    return prepare_executor_cutover(
        runtime_root, goal_id=goal_id, agent_id=agent_id, from_executor=from_executor, to_executor=to_executor,
        host=managed_session_host_for_session(receiver), native_session_id=str(receiver.get("upstream_thread_id") or "") or None,
        prior_transcript_path=transcript if transcript.is_file() and not transcript.is_symlink() else None,
        has_prior_work=_session_has_prior_native_work(controller.store, source),
    )


def previous_context(
    store: Any, session: dict[str, Any], adapter: Any, message: str, *,
    lane: str = "chat", runtime_root: Path | None = None,
) -> str:
    """Delegate post-handoff orientation to Core `turn_driver`, retaining interactive chat lane separation."""
    from ...control_plane.turn_driver.session_recovery import render_executor_handoff_orientation

    thread = getattr(adapter, "upstream_thread_id", None)
    if not session.get("managed_agent_id") or not isinstance(thread, str) or not thread or session.get("upstream_thread_id") != thread:
        return message
    gen, received = (thread, getattr(adapter, "context_generation", None)), getattr(adapter, "_handoff_received_lanes", None)
    if (isinstance(received, dict) and received.get(lane) == gen) or (lane == "chat" and getattr(adapter, "_handoff_received", None) == gen):
        return message
    sid = session["session_id"]
    require_regular_session_paths(store, sid)
    path = store._session_dir(sid) / "messages.jsonl"
    orientation = render_executor_handoff_orientation(
        runtime_root if isinstance(runtime_root, Path) else store.root.parent,
        goal_id=str(session.get("goal_id") or ""), agent_id=str(session.get("managed_agent_id") or ""),
        transcript_fallback_path=path if not path.is_symlink() and path.is_file() else None,
        legacy_history=bool(session.get("upstream_context_history")),
    )
    return f"{orientation}\n\n{message}" if orientation else message


def delivered_context(adapter: Any, *, lane: str = "chat") -> None:
    gen = (adapter.upstream_thread_id, getattr(adapter, "context_generation", None))
    received = getattr(adapter, "_handoff_received_lanes", None)
    if not isinstance(received, dict):
        received = adapter._handoff_received_lanes = {}
    received[lane] = gen
    if lane == "native_loopx":
        received["chat"] = gen
    adapter._handoff_received = gen
