"""Change a local managed executor without replacing its registered conversation."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, ExitStack, suppress
from datetime import datetime, timezone
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .turn_release import guard_control, guard_submission

if TYPE_CHECKING:
    from ...chat.oar_chat_adapter import OarChatAdapter
    from ...chat.session_open import SessionLaunch
    from ...chat.store import ChatSessionStore

_LAZY_IMPORTS: dict[str, tuple[str, str | None]] = {
    "managed_session_goal_commit": ("loopx.attached_session", "managed_session_goal_commit"),
    "OarChatAdapter": ("loopx.chat.oar_chat_adapter", "OarChatAdapter"),
    "MANAGED_OAR_RUNTIME_BY_AGENT_ID": ("loopx.chat.endpoint_catalog", "MANAGED_OAR_RUNTIME_BY_AGENT_ID"),
    "SessionLaunch": ("loopx.chat.session_open", "SessionLaunch"),
    "admitted_executor": ("loopx.chat.session_open", "admitted_executor"),
    "require_regular_session_paths": ("loopx.chat.session_open", "require_regular_session_paths"),
    "CHAT_SESSION_MODE_MANAGED": ("loopx.chat.store", "CHAT_SESSION_MODE_MANAGED"),
    "ChatSessionStore": ("loopx.chat.store", "ChatSessionStore"),
    "_opaque_id": ("loopx.chat.store", "_opaque_id"),
    "utc_now": ("loopx.chat.store", "utc_now"),
    "managed_subscription": ("loopx.capabilities.native_chat.managed_subscription", None),
    "CodexAppServerAdapter": ("loopx.capabilities.native_chat.codex_adapter", "CodexAppServerAdapter"),
    "codex_profile_home": ("loopx.capabilities.native_chat.machine_defaults", "codex_profile_home"),
    "load_codex_chat_defaults": ("loopx.capabilities.native_chat.machine_defaults", "load_codex_chat_defaults"),
    "CodexChatAgentError": ("loopx.hosts.errors", "CodexChatAgentError"),
    "observed_worktree": ("loopx.capabilities.native_chat.managed_worktree", "observed_worktree"),
    "normalize_agent_model_id": ("loopx.capabilities.native_chat.model_settings", "normalize_agent_model_id"),
    "normalize_agent_reasoning_effort": ("loopx.capabilities.native_chat.model_settings", "normalize_agent_reasoning_effort"),
    "normalize_session_model_settings": ("loopx.capabilities.native_chat.model_settings", "normalize_session_model_settings"),
    "registered_managed_session_identity": ("loopx.capabilities.native_chat.steward_managed_mode", "registered_managed_session_identity"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(module_name)
    return module if attr_name is None else getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class ManagedHandoffConflict(ValueError):
    """The selected source can no longer be safely transferred."""


def _launch(controller: Any, selection: dict[str, Any]) -> SessionLaunch:
    error_cls = _resolve("CodexChatAgentError")
    admitted = _resolve("admitted_executor")
    session_launch_cls = _resolve("SessionLaunch")
    executor = selection["executor"]
    choices = [row for row in controller.capabilities() if row["agent_id"] == executor]
    item = choices[0] if len(choices) == 1 else {}
    if not all(item.get(k) is True for k in ("managed_handoff_supported", "managed_session_supported", "tool_calls")):
        raise error_cls("The selected executor is unavailable.", error_code="provider_unavailable", gate=None)
    unrestricted = admitted(executor, item, managed=True)
    if (selection["if_permission_mode"] not in item.get("managed_handoff_permissions", ())
            or unrestricted is not (executor != "codex")
            or selection["confirm_unrestricted"] is not (selection["if_permission_mode"] == "unrestricted_explicit")):
        raise ManagedHandoffConflict("The receiver access has changed.")
    home, defaults = controller.codex_home, {}
    if item.get("managed_subscription_supported") is True:
        defaults = _resolve("load_codex_chat_defaults")(controller.store.root.parent)
        home = _resolve("codex_profile_home")(home, defaults)
    elif "subscription_slot" in selection:
        raise ValueError("This executor does not support a subscription selection.")
    return session_launch_cls(controller, item, home, defaults, selection.get("subscription_slot"),
                              selection["agent_model_id"], selection["agent_reasoning_effort"], unrestricted)


def _confirm(launch: SessionLaunch, target: Any, checkout: Path) -> None:
    # Adapters attest the native side of the same launch. A shadow endpoint
    # or a mismatched working directory cannot receive this conversation.
    if launch.unrestricted:
        spec = _resolve("MANAGED_OAR_RUNTIME_BY_AGENT_ID")[launch.endpoint["agent_id"]]
        bound = (isinstance(target, _resolve("OarChatAdapter")) and target.work_dir == checkout
                 and target.permission_mode == "unrestricted_explicit" and target.runtime_id == spec["runtime_id"])
    else:
        bound = (isinstance(target, _resolve("CodexAppServerAdapter")) and target.session.work_dir == checkout
                 and target.session._managed_goal_read_default and target.session.sandbox == "read-only"
                 and not target.uses_oar_backend)
    if not bound or not target.healthcheck():
        raise _resolve("CodexChatAgentError")("The executor did not confirm its workspace and access.",
                                              error_code="provider_unavailable", gate=None)


def _admit(controller: Any, row: dict[str, Any], selection: dict[str, Any]) -> Path:
    try:
        _resolve("require_regular_session_paths")(controller.store, selection["session_id"])
        capacity_at = None if "reconnect_after_turn_id" in selection else datetime.now(timezone.utc).isoformat()
        if (controller.closed.is_set() or row.get("session_id") != selection["session_id"]
                or not row.get("managed_agent_id") or not row.get("managed_workspace_path")
                # Permission edits launch nothing. The locked handoff check owns
                # their strict queue admission; transfers also need preflight.
                or (not selection.get("permission_only") and controller.store.queued_turns(
                    selection["session_id"], strict=True, include_reserved=True, capacity_at=capacity_at))):
            raise ValueError("the session is unavailable")
        if "reconnect_after_turn_id" in selection and "reconnect_evidence" not in selection:
            selection["reconnect_evidence"] = _reconnect_evidence(
                controller.store, selection["session_id"], selection["reconnect_after_turn_id"],
            )
        identity = _resolve("registered_managed_session_identity")(
            registry_path=controller.registry_path, goal_id=row["goal_id"], agent_id=row["managed_agent_id"],
            workspace=Path(row["managed_workspace_path"]), session=row, handoff=selection,
        )
        worktree = _resolve("observed_worktree")(controller.store, row)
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
    turn = store.load_turn(sid, _resolve("_opaque_id")(turn_id, field="turn_id")) or {}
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


def recover_context_overflow(
    controller: Any, session: Mapping[str, Any], actor: Mapping[str, Any], history: list[dict[str, Any]],
) -> bool:
    """Change only the native thread. Core must review the handoff before any new work."""
    from .managed_retry import _journal_observation, completed_native_execution, replan_operation, task_stop_observation
    from .steward_monitor_turns import ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX

    thread = session.get("upstream_thread_id")
    if (not history or not thread or session.get("agent_id") != "codex" or not session.get("agent_model_id")
            or session.get("adapter_kind") != "codex_app_server" or session.get("active_turn_id")
            or session.get("status") != "ready" or session.get("continue_goal") is not True):
        return False
    latest = completed_native_execution(history[0]) or {}
    if latest.get("result_kind") != "host_failure":
        return False
    request = history[0]["loopx_request"]
    # A legacy worker needs both original and retry. A review has a
    # separate obligation and journal. Both need native overflow evidence.
    legacy = latest.get("error_code") is None
    todo = request.get("todo_id")
    pair = legacy and bool(todo)
    if pair:
        previous = history[1]["loopx_request"].get("turn_instance_id") if len(history) > 1 else None
        if not previous or request.get("turn_instance_id") != f"{previous}{ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX}":
            return False
    elif not legacy and latest.get("error_code") != "context_window_exceeded":
        return False
    # A fresh receiver that also overflows must not rotate again without work.
    if not any(row.get("_managed_source_thread_id") == thread and row["loopx_request"].get("actor") == actor
               and (prior := completed_native_execution(row)) and prior.get("status") == "committed"
               and prior.get("result_kind") in {"validated_progress", "validated_completion"}
               and prior.get("replayed") is False for row in history[1:]):
        return False

    from ...control_plane.turn_driver.loop_controller import ScheduledTurnCheck, overflow_handoff_eligible
    from ...control_plane.turn_driver.session_recovery import executor_rotation_allowed
    from .codex_adapter import CodexAppServerAdapter
    from .managed_progress import same_managed_session

    try:
        turns = history[:2] if pair else history[:1]
        for turn in turns:
            run = completed_native_execution(turn) or {}
            req = turn["loopx_request"]
            if (not same_managed_session(turn, controller.store, session=session)
                    or turn.get("_managed_source_thread_id") != thread or req.get("actor") != actor
                    or req.get("work_kind") != "native_turn" or "registered_watch" in req
                    or req.get("todo_id") != todo
                    or run.get("error_code") != latest.get("error_code")):
                return False
            if todo:
                proof = task_stop_observation(controller, session, actor, turn, run)
            else:
                proof = _journal_observation(controller, actor, turn, run, review=True)
                if not proof or req["turn_instance_id"] != "managed-session." + replan_operation(proof["obligation"]):
                    return False
            if not proof or proof.get("goal_instance_id") != actor.get("goal_instance_id"):
                return False
            if not overflow_handoff_eligible(
                ScheduledTurnCheck(run, stop_observation=proof), actor, todo, legacy=legacy,
            ):
                return False
        root = _handoff_root(controller, actor["goal_id"])
        if not executor_rotation_allowed(root, goal_id=actor["goal_id"], agent_id=actor["agent_id"],
                                         thread_id=thread, require_settled=True):
            return False
        if not CodexAppServerAdapter.confirmed_context_overflow(
            codex_bin=controller.codex_bin, codex_home=Path(session["codex_home"]), thread_id=thread,
            turn_ids=[turn["upstream_turn_id"] for turn in turns],
        ):
            return False
        mode = session["managed_permission_mode"]
        body = dict(goal_id=actor["goal_id"], goal_instance_id=session.get("goal_instance_id"),
                    managed_agent_id=actor["agent_id"], if_session_updated_at=session["updated_at"],
                    from_executor="codex", executor="codex", if_permission_mode=mode,
                    confirm_unrestricted=mode == "unrestricted_explicit", agent_model_id=session["agent_model_id"],
                    agent_reasoning_effort=session.get("agent_reasoning_effort"))
        if session.get("managed_subscription"):
            body["subscription_slot"] = session["managed_subscription"]["slot"]
        handoff_managed_executor(controller, session_id=actor["session_id"], body=body,
                                 objective=session.get("objective") or "", recovery_source=session)
        return True
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return False


@guard_submission
@guard_control
def handoff_managed_executor(
    controller: Any, *, session_id: str, body: dict[str, Any], objective: str,
    recovery_source: Mapping[str, Any] | None = None,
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
            or not isinstance(body["from_executor"], str)
            or type(body["confirm_unrestricted"]) is not bool or not isinstance(body["if_permission_mode"], str)
            or ("subscription_slot" in body and not _resolve("managed_subscription").valid_slot(body["subscription_slot"]))):
        raise ValueError("Select the original member and a managed executor.")
    else:
        model = _resolve("normalize_agent_model_id")(body["agent_model_id"])
        effort = body["agent_reasoning_effort"]
        if effort is not None:
            effort = _resolve("normalize_agent_reasoning_effort")(effort)
        selection = {**body, "session_id": session_id, "agent_model_id": model, "agent_reasoning_effort": effort}
    store: ChatSessionStore = controller.store
    with controller._session_adapter_lock(session_id):
        source = store.load_session(session_id)
        if source is None:
            raise KeyError("chat session was not found")
        if recovery_source is not None:
            if recovery_source != source:
                raise ManagedHandoffConflict("The overflowed conversation changed.")
            # Background terminals belong to the live adapter, not the persisted reader.
            with controller.lock:
                current = controller.adapters.get(session_id)
            if current is not None and (
                not isinstance(current, _resolve("CodexAppServerAdapter"))
                or current.upstream_thread_id != source["upstream_thread_id"] or not current.answer_review_replaceable()
            ):
                raise ManagedHandoffConflict("The overflowed executor is still busy.")
        checkout = _admit(controller, source, selection)
        commit = _resolve("managed_session_goal_commit")(store=store, registry_path=controller.registry_path, session_id=session_id)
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
                if (not isinstance(target, _resolve("OarChatAdapter")) or target.confirmed_native_id != source["upstream_thread_id"]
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
            if recovery_source is not None:
                # Pin the observed model for launch without turning inherited defaults into user choices.
                for key in ("requested_agent_model_id", "requested_agent_reasoning_effort"):
                    if source.get(key) is None:
                        binding[key] = None
                if any(source.get(k) != v for k, v in binding.items() if k != "upstream_thread_id"):
                    raise ManagedHandoffConflict("Recovery must preserve the managed executor settings.")
            cutover = prepare_core_executor_cutover(
                controller, source=source, receiver={**source, **binding},
                from_executor=selection["from_executor"], to_executor=selection["executor"],
                auto_rotation=recovery_source is not None, explicit_replan=recovery_source is not None,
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
    managed_mode = _resolve("CHAT_SESSION_MODE_MANAGED")
    opaque_id = _resolve("_opaque_id")
    now_fn = _resolve("utc_now")
    if set(binding) == {"managed_permission_mode"}:
        from .machine_defaults import MANAGED_CODEX_MODES
        if (row.get("session_mode") != managed_mode or not row.get("managed_agent_id")
                or row.get("status") != "ready"
                or row.get("agent_id") != "codex" or binding["managed_permission_mode"] not in MANAGED_CODEX_MODES):
            raise ValueError("Invalid managed permission change.")
        return {**row, **binding, "updated_at": now_fn()}
    thread = opaque_id(binding["upstream_thread_id"], field="upstream_thread_id")
    history = row.get("upstream_context_history") or []
    if (row.get("session_mode") != managed_mode or not row.get("managed_agent_id")
            or row["upstream_thread_id"] == thread
            or any(entry["thread_id"] == thread for entry in history)):
        raise ValueError("expected a new thread for the same managed member")
    # A default model can be unknown. Preserve the actual executor and
    # cutover even then, including moves between endpoints on one host.
    now = now_fn()
    previous = {"thread_id": opaque_id(row["upstream_thread_id"], field="upstream_thread_id"),
                "manager_context_version": row.get("manager_context_version"), "handoff_at": now,
                "agent_id": row["agent_id"], "agent_model_id": row.get("agent_model_id")}
    settings = _resolve("normalize_session_model_settings")(
        model=binding["agent_model_id"], effort=binding.get("agent_reasoning_effort"),
        tier=binding.get("agent_service_tier"), requested_model=binding["requested_agent_model_id"],
        requested_effort=binding["requested_agent_reasoning_effort"],
    )
    updated = {**row, **binding, **settings, "status": "ready", "upstream_context_history": [*history, previous],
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
        _resolve("observed_worktree")(store, updated)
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


def _handoff_root(controller: Any, goal_id: str) -> Path:
    from .project_context import native_goal_source

    try:
        _, runtime_root = native_goal_source(controller, goal_id)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        runtime_root = getattr(controller, "coordination_runtime_root", None) or getattr(getattr(controller, "store", None), "root", Path(".")).parent
    if not isinstance(runtime_root, Path):
        raise ManagedHandoffConflict("Missing managed executor identity or runtime.")
    return runtime_root


def prepare_core_executor_cutover(
    controller: Any, *, source: Mapping[str, Any], receiver: Mapping[str, Any],
    from_executor: str, to_executor: str, auto_rotation: bool = False, recover_empty: bool = False,
    explicit_replan: bool = False,
) -> AbstractContextManager[Any]:
    from ...control_plane.turn_driver.session_recovery import prepare_executor_cutover
    from .steward_managed_mode import managed_session_host_for_session

    goal_id, agent_id, sid = str(receiver.get("goal_id") or ""), str(receiver.get("managed_agent_id") or ""), str(receiver.get("session_id") or "")
    if not (goal_id and agent_id and sid):
        raise ManagedHandoffConflict("Missing managed executor identity or runtime.")
    if auto_rotation and not source.get("upstream_thread_id"):
        raise ManagedHandoffConflict("Missing source thread for automatic rotation.")
    transcript = controller.store._session_dir(sid) / "messages.jsonl"
    return prepare_executor_cutover(
        _handoff_root(controller, goal_id), goal_id=goal_id, agent_id=agent_id, from_executor=from_executor, to_executor=to_executor,
        host=managed_session_host_for_session(receiver), native_session_id=str(receiver.get("upstream_thread_id") or "") or None,
        prior_transcript_path=transcript if transcript.is_file() and not transcript.is_symlink() else None,
        has_prior_work=_session_has_prior_native_work(controller.store, source),
        auto_rotation=auto_rotation, recover_empty=recover_empty, explicit_replan=explicit_replan,
        rotation_source=source.get("upstream_thread_id") if auto_rotation else None,
    )


def previous_context(
    controller: Any, session: dict[str, Any], adapter: Any, message: str, *,
    lane: str = "chat", runtime_root: Path | None = None,
) -> str:
    """Delegate post-handoff orientation to Core `turn_driver`, retaining interactive chat lane separation."""
    from ...control_plane.turn_driver.session_recovery import render_executor_handoff_orientation

    thread = getattr(adapter, "upstream_thread_id", None)
    if not session.get("managed_agent_id") or not isinstance(thread, str) or not thread or session.get("upstream_thread_id") != thread:
        return message
    gen, received = (thread, getattr(adapter, "context_generation", None)), getattr(adapter, "_handoff_received_lanes", None)
    if isinstance(received, dict) and received.get(lane) == gen:
        return message
    store, sid = controller.store, session["session_id"]
    _resolve("require_regular_session_paths")(store, sid)
    path = store._session_dir(sid) / "messages.jsonl"
    goal_id = str(session.get("goal_id") or "")
    orientation = render_executor_handoff_orientation(
        runtime_root or _handoff_root(controller, goal_id),
        goal_id=goal_id, agent_id=session["managed_agent_id"], transcript_fallback_path=path,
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
