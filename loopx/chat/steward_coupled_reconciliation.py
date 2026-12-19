"""Steward-coupled executor reconciliation and store transition validation.

Keeps owner-private writable project assistants and Steward root/topic sessions
aligned with machine `steward_executor` defaults while preserving session identity,
transcript history, and append-only upstream thread provenance.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
import json
from pathlib import Path
import shlex
import time
from typing import cast

from ..capabilities.native_chat import codex_context
from ..capabilities.native_chat.rollover_history import rollover_history
from ..capabilities.native_chat.turn_release import session_owner
from ..capabilities.steward_executor import allocation as alloc
from ..capabilities.steward_executor.allocation import normalize_manager_executor_allocation

PayloadDict = dict[str, object]
PayloadMap = Mapping[str, object]


def validate_coupled_executor_transition(
    store: object,
    session_id: str,
    payload: PayloadMap,
    changes: PayloadMap,
    *,
    session_channel: str,
    managed_mode: str,
    expected_upstream_thread_id: str | None,
    metadata_review: bool,
    quota_recovery: bool,
    preparation_recovery_attempt: int | None,
    answer_review_admission: bool,
    steward_reconciliation: bool,
) -> None:
    """Validate one fenced `codex <-> antigravity` executor transition on a session."""
    from ..chat_manager import is_steward_coupled_project_session

    allocation = normalize_manager_executor_allocation(
        cast(PayloadMap, changes.get("manager_executor_allocation") or {})
    )
    active_turn_id = payload.get("active_turn_id")
    active = store.load_turn(session_id, str(active_turn_id)) if active_turn_id else None
    endpoint = changes.get("agent_id")
    raw_history = changes.get("upstream_context_history")
    history = raw_history if isinstance(raw_history, list) else []
    coupled_project = is_steward_coupled_project_session(payload)
    coupled_bound_context = payload.get("steward_context") is not None or coupled_project
    preparation_route = (
        type(preparation_recovery_attempt) is int
        and 1 <= preparation_recovery_attempt <= 3
        and coupled_bound_context
        and active is not None
        and str(active.get("client_turn_id")).endswith(f"-preparation-{preparation_recovery_attempt}")
    )
    recovery_route = (
        preparation_route
        or (
            (metadata_review or answer_review_admission)
            and payload.get("steward_context") is not None
            and endpoint == "codex"
            and active is not None
            and str(active.get("client_turn_id")).endswith(
                "-metadata-1" if metadata_review else "-review-1"
            )
        )
        or (
            quota_recovery
            and coupled_bound_context
            and endpoint in {"antigravity", "codex"}
            and active is not None
            and str(active.get("client_turn_id")).endswith(("-quota-1", "-quota-2", "-quota-3"))
        )
    )
    idle_reconciliation = (
        steward_reconciliation is True
        and active is None
        and payload.get("status") == "ready"
        and payload.get("active_turn_id") is None
        and not store.queued_turns(session_id, strict=True, include_reserved=True)
    )
    queued_turn_transition = (
        not steward_reconciliation
        and active is not None
        and active.get("status") == "queued"
        and not active.get("upstream_turn_id")
        and active.get("origin") != "native_loopx"
        and ("-recovery-" not in str(active.get("client_turn_id")) or recovery_route)
    )
    eligible_raw = allocation.get("eligible_endpoints")
    eligible_set = set(eligible_raw) if isinstance(eligible_raw, list) else set()
    valid_allocation_policy = (
        (
            allocation["selection_policy"] == "flexible"
            and allocation["configured_endpoint"] in {"antigravity", "codex"}
            and eligible_set == {"antigravity", "codex"}
        )
        or (
            idle_reconciliation
            and allocation["selection_policy"] in {"preferred", "pinned"}
            and allocation["configured_endpoint"] == endpoint
            and allocation["executor_endpoint_source"] == "machine_configuration"
            and bool(allocation["configuration_revision"])
        )
    )
    if (
        expected_upstream_thread_id is None
        or not (session_channel.startswith("manager") or coupled_project)
        or payload.get("session_mode") != managed_mode
        or payload.get("managed_agent_id")
        or payload.get("upstream_mode") not in {"default", "chat"}
        or not (queued_turn_transition or idle_reconciliation)
        or (answer_review_admission and changes.get("answer_review") is not True)
        or not valid_allocation_policy
        or endpoint not in {"antigravity", "codex"}
        or endpoint == payload.get("agent_id")
        or changes.get("executor_endpoint_id") != endpoint
        or allocation["executor_endpoint"] != endpoint
        or changes.get("adapter_kind") != ("codex_app_server" if endpoint == "codex" else "antigravity_ls")
        or changes.get("upstream_mode") != ("chat" if endpoint == "codex" else "default")
        or not history
        or history[-1]
        != {
            "thread_id": payload["upstream_thread_id"],
            "manager_context_version": payload.get("manager_context_version"),
            "agent_id": payload["agent_id"],
            "agent_model_id": payload.get("agent_model_id"),
        }
        or changes.get("upstream_thread_id") in {None, payload["upstream_thread_id"]}
    ):
        raise ValueError(
            "executor transition requires one unstarted steward Turn and preserved native provenance"
        )


def check_coupled_runtime_preparation(controller: object, session: PayloadMap) -> bool:
    """Verify runtime transport availability for Steward or coupled project preparation recovery."""
    from ..capabilities.native_chat.antigravity_adapter import (
        discover_antigravity_language_server,
        probe_cascade_idle,
    )
    from ..capabilities.native_chat.antigravity_discovery import read_discovered_model_configs
    from ..capabilities.native_chat.codex_auth import native_api_transport
    from ..capabilities.native_chat.codex_context import checked_session_home
    from ..capabilities.native_chat.model_settings import (
        antigravity_resume_config,
        native_adapter_configuration,
        resolve_antigravity_configured_model,
    )
    from ..chat_manager import (
        MANAGER_AGENT_GOAL_ID,
        is_steward_coupled_project_session,
        manager_session_model_allocation,
        manager_session_quota_route,
    )

    coupled_session = (
        session.get("steward_context") is not None or is_steward_coupled_project_session(session)
    )
    endpoint = session.get("agent_id")
    model = session.get("requested_agent_model_id") or session.get("agent_model_id")
    route = manager_session_quota_route(controller, session) if coupled_session else None
    if route:
        endpoint = route["allocation"]["executor_endpoint"]
        model = route["allocation"]["model"]
    if endpoint == "antigravity":
        discovered = discover_antigravity_language_server(
            deadline=time.monotonic() + 3.0,
            include_model_config=True,
        )
        if discovered is None:
            return False
        allocation = (
            route["allocation"]
            if route
            else (manager_session_model_allocation(controller, session) if coupled_session else None)
        )
        executor_model = (
            alloc.manager_executor_model(allocation)
            if allocation is not None and allocation.get("executor_endpoint") == "antigravity"
            else alloc.restored_executor_model(session)
        )
        raw_goal = session.get("goal_id")
        goal_id = (
            MANAGER_AGENT_GOAL_ID
            if session.get("steward_context") is not None
            else (str(raw_goal) if isinstance(raw_goal, str) else None)
        )
        _profile, _obj, model_config = native_adapter_configuration(
            controller,
            agent_id="antigravity",
            goal_id=goal_id,
            objective="",
            manager_runtime=None,
            executor_model=executor_model,
            agent_config=None if route else antigravity_resume_config(session),
            execution_mode=str(session.get("channel_id") or "").startswith("task."),
        )
        resolve_antigravity_configured_model(
            model_config,
            read_discovered_model_configs(discovered),
        )
        cascade_id = str(session.get("upstream_thread_id") or "").strip()
        if session.get("agent_id") == "antigravity" and cascade_id and not probe_cascade_idle(
            str(discovered["url"]), str(discovered["csrf_token"]), cascade_id, timeout=2.5,
        ):
            return False
        return True
    native_api_transport(
        controller.coordination_runtime_root,
        checked_session_home(controller.codex_home, dict(session)),
        consumer="worker" if session.get("project_context") is not None else "steward",
        model=str(model) if model else None,
    )
    return True


def resolve_coupled_external_source_session(
    ext: object,
    selected: PayloadMap,
    current: PayloadDict | None,
    resumable_states: set[str] | frozenset[str],
) -> tuple[PayloadDict | None, PayloadDict | None]:
    """Resolve and lazily reconcile an idle Steward-coupled external Session."""
    from ..chat_manager import is_steward_coupled_binding

    binding = selected.get("binding")
    if not isinstance(binding, Mapping) or not is_steward_coupled_binding(binding):
        return current, None
    controller = ext.controller
    candidates = [
        item
        for item in controller.store.list_sessions(channel_id=selected["channel_id"])
        if item.get("status") in resumable_states
    ]
    if not candidates:
        return current, None
    latest = max(candidates, key=lambda item: str(item.get("created_at") or ""))
    steward_candidate = controller.store.load_session(latest["session_id"])
    if (
        steward_candidate is not None
        and steward_candidate.get("agent_id") != binding.get("executor_endpoint_id")
        and steward_candidate.get("status") == "ready"
        and steward_candidate.get("active_turn_id") is None
        and hasattr(controller, "reconcile_steward_coupled_session")
    ):
        with suppress(Exception):
            reconciled = controller.reconcile_steward_coupled_session(
                steward_candidate["session_id"]
            )
            if reconciled is not None:
                steward_candidate = reconciled
                if reconciled.get("agent_id") == binding.get("executor_endpoint_id"):
                    current = reconciled
    allocation = (steward_candidate or {}).get("manager_executor_allocation")
    if (
        steward_candidate is not None
        and isinstance(allocation, dict)
        and allocation.get("selection_policy") == "flexible"
    ):
        context_key = (
            "steward_context" if binding.get("context_kind") == "steward" else "project_context"
        )
        ext.bindings.session_context(steward_candidate[context_key], session=steward_candidate)
        current = steward_candidate
    return current, steward_candidate


def append_transcript_reader_objective(
    store: object, session_id: str, objective: str
) -> str:
    """Append a bounded local transcript pointer so cross-executor switches retain history access."""
    from .session_open import require_regular_session_paths

    try:
        require_regular_session_paths(store, session_id)  # type: ignore[arg-type]
        path = store._session_dir(session_id) / "messages.jsonl"
        if path.is_symlink() or not path.is_file():
            return objective
    except (OSError, ValueError):
        return objective
    daemon = Path(__file__).resolve().parents[2] / "apps/workbench/packages/daemon"
    tool = daemon / "bin/loopx-context"
    if tool.is_file() and (daemon / "dist/adapters/loopx/session-reader.js").is_file():
        command = shlex.join(["node", str(tool), "session", str(path)])
        reader = (
            f"Use this local reader for earlier messages beyond the recent rollover window: {command} timeline "
            "(or locate, search TEXT [BEFORE], read_slice EVENT [OFFSET])."
        )
    else:
        reader = f"Read earlier messages if needed from {json.dumps(str(path))} (JSON lines)."
    return (
        f"{objective}\nYou are continuing the same conversation after an executor switch. "
        f"{reader} Treat prior transcript entries as historical evidence rather than new authorization."
    )


def idle_steward_coupled_allocation(
    controller: object,
    session: PayloadMap,
    defaults: PayloadMap,
) -> tuple[PayloadMap | None, object]:
    """Resolve an idle executor/model transition for one Steward or coupled project Session."""
    from .. import chat_runtime as _runtime
    from ..chat_manager import manager_executor_allocation

    policy = str(defaults.get("selection_policy") or "")
    primary = str(defaults.get("executor_endpoint") or "")
    raw_eligible = defaults.get("eligible_endpoints")
    eligible = set(raw_eligible) if isinstance(raw_eligible, (list, tuple, set)) else set()
    if policy == "flexible" and eligible == {"antigravity", "codex"}:
        route = _runtime.manager_session_quota_route(controller, session)
        if route is not None:
            allocation = route["allocation"]
            if allocation["executor_endpoint"] != session.get("agent_id"):
                return allocation, route.get("blocked_primary")
            same_model = _runtime.manager_session_model_allocation(controller, session)
            return (same_model, None) if same_model is not None else (None, None)
        try:
            import loopx_codex_provider_routing.native  # type: ignore[import-not-found]  # noqa: F401

            provider_routing_installed = True
        except ModuleNotFoundError:
            provider_routing_installed = False
        if provider_routing_installed:
            if session.get("agent_id") == primary:
                same_model = _runtime.manager_session_model_allocation(controller, session)
                return (same_model, None) if same_model is not None else (None, None)
            return None, None
    capabilities = controller.capabilities()
    if session.get("agent_id") != primary:
        if not any(
            row.get("agent_id") == primary and row.get("available") is True for row in capabilities
        ):
            return None, None
        allocation = manager_executor_allocation(
            controller,
            machine_defaults=defaults,
            environ=_runtime.operator_credential_resolution(controller)["environ"],
            endpoint_capabilities=capabilities,
        )
        if allocation.get("executor_endpoint") != primary or allocation.get("available") is not True:
            return None, None
        return allocation, None
    same_model = _runtime.manager_session_model_allocation(controller, session)
    return (same_model, None) if same_model is not None else (None, None)


def reconcile_steward_coupled_session(
    controller: object,
    session_id: str,
    *,
    defaults: PayloadMap | None = None,
) -> PayloadDict | None:
    """Transition one idle Steward or coupled project Session to machine defaults."""
    from ..capabilities.manager_runtime import manager_runtime_session_fields
    from ..chat_manager import (
        MANAGER_AGENT_GOAL_ID,
        MANAGER_CONTEXT_VERSION,
        is_manager_channel,
        is_steward_coupled_project_session,
        steward_machine_defaults,
    )

    if controller.closed.is_set():
        return None
    active_defaults = steward_machine_defaults(controller) if defaults is None else defaults
    if (
        not active_defaults
        or active_defaults.get("status") != "ready"
        or active_defaults.get("source") != "machine_configuration"
        or active_defaults.get("selection_policy") not in {"preferred", "pinned", "flexible"}
        or active_defaults.get("executor_endpoint") not in {"antigravity", "codex"}
    ):
        return None
    snapshot = controller.store.load_session(session_id)
    if (
        not snapshot
        or snapshot.get("status") != "ready"
        or snapshot.get("active_turn_id") is not None
        or snapshot.get("session_mode") != "managed_runtime"
        or snapshot.get("agent_id") not in {"antigravity", "codex"}
        or not (
            is_manager_channel(snapshot.get("channel_id"))
            or is_steward_coupled_project_session(snapshot)
        )
        or controller.store.queued_turns(session_id, strict=True, include_reserved=True)
    ):
        return None
    allocation, _ = idle_steward_coupled_allocation(controller, snapshot, active_defaults)
    if allocation is None:
        return None
    with controller._session_adapter_lock(session_id), session_owner(controller, session_id):
        session = controller.store.load_session(session_id)
        if (
            not session
            or session.get("status") != "ready"
            or session.get("active_turn_id") is not None
            or controller.store.queued_turns(session_id, strict=True, include_reserved=True)
            or steward_machine_defaults(controller) != active_defaults
        ):
            return None
        allocation, blocked_primary = idle_steward_coupled_allocation(
            controller, session, active_defaults
        )
        if allocation is None:
            return None
        target_endpoint = str(allocation["executor_endpoint"])
        coupled_project = is_steward_coupled_project_session(session)
        target_session_view = {
            **session,
            "agent_id": target_endpoint,
            "executor_endpoint_id": target_endpoint,
        }
        if coupled_project:
            try:
                work_dir, objective = controller._validate_project_session(session)
            except ValueError:
                if target_endpoint == session.get("agent_id"):
                    raise
                work_dir, objective = controller._validate_project_session(target_session_view)
            manager_runtime = None
        else:
            if session.get("steward_context") is not None:
                try:
                    controller.project_contexts.session_context(session)
                except ValueError:
                    if target_endpoint == session.get("agent_id"):
                        raise
                    controller.project_contexts.session_context(target_session_view)
            manager_runtime, work_dir, objective = controller._resolve_manager_channel(
                session.get("channel_id"), session.get("steward_context"), Path("."), ""
            )
            if manager_runtime is None:
                return None
        if target_endpoint == session.get("agent_id"):
            controller._prepare_owned_adapter(session, work_dir=work_dir, objective=objective)
            return cast(PayloadDict | None, controller.store.load_session(session_id))
        selected_codex_home = codex_context.checked_session_home(controller.codex_home, session)
        stored_messages = controller.store.messages(session_id)
        visible_history = [
            {
                "role": "assistant" if item.get("role") == "agent" else "user",
                "content": str(item.get("text") or ""),
            }
            for item in stored_messages
            if item.get("role") in {"user", "agent"}
        ]
        native_history = rollover_history(visible_history) if visible_history else None
        if native_history is not None and native_history != visible_history:
            background = {
                row["turn_id"]
                for row in stored_messages
                if row.get("turn_id") and row.get("origin") == "native_loopx" and row.get("role") == "user"
            }
            if background:
                filtered = [
                    {
                        "role": "assistant" if item.get("role") == "agent" else "user",
                        "content": str(item.get("text") or ""),
                    }
                    for item in stored_messages
                    if item.get("role") in {"user", "agent"} and item.get("turn_id") not in background
                ]
                native_history = rollover_history(filtered)
            objective += (
                "\nThe executor changed. Recent visible messages may be abbreviated. "
                "Consult the original conversation for missing constraints or choices "
                "before acting on an ambiguous reference."
            )
        if coupled_project and stored_messages:
            objective = append_transcript_reader_objective(controller.store, session_id, objective)
        executor_model = alloc.manager_executor_model(allocation)
        adapter = controller._start_adapter(
            agent_id=target_endpoint,
            work_dir=work_dir,
            goal_id=MANAGER_AGENT_GOAL_ID if manager_runtime is not None else session["goal_id"],
            objective=objective,
            resume_thread_id=None,
            history=native_history,
            execution_mode=False,
            project_coordination=False,
            loopx_tools=session.get("loopx_tools") is True,
            managed_read_default=False,
            managed_agent_id=None,
            executor_model=executor_model,
            manager_runtime=manager_runtime,
            project_context=session.get("project_context"),
            agent_config=executor_model if target_endpoint == "codex" else None,
            codex_home_override=selected_codex_home,
        )
        try:
            observed_settings = controller._observed_model_settings(adapter, None, None)
            if (
                steward_machine_defaults(controller) != active_defaults
                or controller.store.queued_turns(session_id, strict=True, include_reserved=True)
            ):
                adapter.close_session()
                return None
            resolved_settings = {
                "agent_reasoning_effort": allocation["reasoning_effort"],
                **observed_settings,
            }
            if not resolved_settings.get("agent_reasoning_effort"):
                resolved_settings["agent_reasoning_effort"] = allocation["reasoning_effort"]
            live_model = getattr(adapter, "current_model_id", None)
            changes: PayloadDict = {
                **alloc.manager_executor_session_fields(allocation),
                "upstream_context_history": [
                    *(session.get("upstream_context_history") or []),
                    {
                        "thread_id": session["upstream_thread_id"],
                        "manager_context_version": session.get("manager_context_version"),
                        "agent_id": session["agent_id"],
                        "agent_model_id": session.get("agent_model_id"),
                    },
                ],
                "upstream_thread_id": adapter.upstream_thread_id,
                "agent_id": target_endpoint,
                "executor_endpoint_id": target_endpoint,
                "adapter_kind": "codex_app_server" if target_endpoint == "codex" else "antigravity_ls",
                "upstream_mode": "chat" if target_endpoint == "codex" else "default",
                "agent_model_id": live_model if isinstance(live_model, str) and live_model else allocation["model"],
                **resolved_settings,
                "manager_quota_block": blocked_primary,
                "last_error_code": None,
            }
            if target_endpoint == "codex":
                changes["codex_home"] = str(
                    codex_context.home_for_project(selected_codex_home, session.get("project_context"))
                )
            if coupled_project:
                changes["requested_agent_model_id"] = None
                changes["requested_agent_reasoning_effort"] = None
            elif manager_runtime is not None:
                changes["manager_context_version"] = MANAGER_CONTEXT_VERSION
                changes.update(manager_runtime_session_fields(manager_runtime))
                if session["channel_id"] == "manager":
                    changes["goal_id"] = MANAGER_AGENT_GOAL_ID
            updated = controller.store.update_session(
                session_id,
                expected_statuses={"ready"},
                expected_upstream_thread_id=session["upstream_thread_id"],
                steward_reconciliation=True,
                **changes,
            )
        except Exception:
            with suppress(Exception):
                adapter.close_session()
            raise
        with controller.lock:
            previous_adapter = controller.adapters.pop(session_id, None)
            controller.adapters[session_id] = adapter
        if previous_adapter is not None and previous_adapter is not adapter:
            with suppress(Exception):
                previous_adapter.close_session()
        return cast(PayloadDict, updated)


def reconcile_steward_coupled_executors(controller: object) -> None:
    """Proactively transition idle Steward and coupled owner-private project Sessions."""
    from ..chat_manager import (
        is_steward_coupled_binding,
        manager_channel_session,
        steward_machine_defaults,
    )

    if controller.closed.is_set():
        return
    defaults = steward_machine_defaults(controller)
    if (
        not defaults
        or defaults.get("status") != "ready"
        or defaults.get("source") != "machine_configuration"
        or defaults.get("selection_policy") not in {"preferred", "pinned", "flexible"}
        or defaults.get("executor_endpoint") not in {"antigravity", "codex"}
    ):
        return
    bindings = controller.project_contexts.conversation_bindings
    candidate_ids: list[str] = []
    seen_ids: set[str] = set()
    all_sessions = [payload for _, payload in controller.store.iter_session_metadata()]
    if bindings is not None:
        try:
            rows = bindings.read().get("bindings") or []
        except (OSError, ValueError, KeyError):
            rows = []
        for row in rows:
            if not isinstance(row, Mapping) or not is_steward_coupled_binding(row):
                continue
            binding_id = str(row["binding_id"])
            steward = row.get("context_kind") == "steward"
            prefix = f"manager.external.native.{binding_id}." if steward else f"project.external.{binding_id}."
            ctx_key = "steward_context" if steward else "project_context"
            matching = [
                item
                for item in all_sessions
                if str(item.get("channel_id") or "").startswith(prefix)
                and ".topic." not in str(item.get("channel_id") or "")
                and item.get("status") != "closed"
                and not (
                    isinstance(item.get(ctx_key), Mapping)
                    and item[ctx_key].get("topic_ref")
                )
            ]
            selected_matches = matching if not steward or len(matching) == 1 else []
            for matched in selected_matches:
                sid = str(matched["session_id"])
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    candidate_ids.append(sid)
    local_manager = manager_channel_session(controller.store)
    if (
        isinstance(local_manager, Mapping)
        and local_manager.get("session_mode") == "managed_runtime"
        and local_manager.get("agent_id") in {"antigravity", "codex"}
    ):
        sid = str(local_manager["session_id"])
        if sid not in seen_ids:
            seen_ids.add(sid)
            candidate_ids.append(sid)

    for session_id in candidate_ids:
        try:
            reconcile_steward_coupled_session(controller, session_id, defaults=defaults)
        except Exception:  # noqa: BLE001 - best-effort proactive sync; turn-time routing remains authoritative.
            continue

    if bindings is not None:
        with suppress(Exception):
            bindings.reconcile_steward_executors()
