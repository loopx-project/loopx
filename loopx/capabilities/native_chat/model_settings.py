"""Provider-neutral model values persisted by native Chat Sessions.

These are bounded visible provider values, not LoopX entity or file names.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from ...chat.runtime import ChatRuntimeController, ChatRuntimeAdapter


_AGENT_MODEL_ID_MAX_LENGTH = 160
MODEL_SELECTION_UNSET = object()


def native_adapter_configuration(controller: ChatRuntimeController, *, agent_id: str,
        goal_id: str | None, objective: str, manager_runtime: Mapping[str, Any] | None,
        executor_model: Mapping[str, Any] | None, agent_config: Mapping[str, str] | None,
        execution_mode: bool) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
    """Share native-provider selection; the existing manager owner decides policy."""
    from ...chat.manager import (
        MANAGER_AGENT_GOAL_ID,
        MANAGER_MODEL_SOURCE_VENDOR_DEFAULT,
        is_private_global_manager_scope,
        manager_agent_objective,
        manager_explicit_effort,
        manager_model_config,
        manager_model_resolution,
    )
    profile = (dict(manager_runtime or controller.manager_runtime_profile())
               if goal_id == MANAGER_AGENT_GOAL_ID else None)
    if profile is not None:
        raw_scope = profile.get("conversation_scope")
        objective = manager_agent_objective(
            str(profile["runtime_profile"]),
            private_global_scope=is_private_global_manager_scope(
                raw_scope if isinstance(raw_scope, Mapping) else None
            ),
        )
    if goal_id == MANAGER_AGENT_GOAL_ID and not execution_mode and not executor_model:
        defaults = controller.steward_executor_defaults()
        model: dict[str, Any] = dict(manager_model_config(endpoint=agent_id, machine_defaults=defaults))
        _, model_source = manager_model_resolution(endpoint=agent_id, machine_defaults=defaults)
        if agent_id == "antigravity" and model_source == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT:
            model["model_source"] = model_source
            effort = manager_explicit_effort(None, agent_id, defaults)
            if effort:
                model["configured_reasoning_effort"] = effort
    else:
        model = dict(executor_model or {})
    overrides = {
        key: agent_config[key] for key in ("model", "reasoning_effort", "service_tier")
        if agent_config and agent_config.get(key)
    }
    merged = {**model, **overrides}
    if overrides.get("model"):
        merged.pop("model_source", None)
        merged.pop("preferred_model", None)
        if agent_id == "antigravity" and model.get("model_source") == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT:
            if not overrides.get("reasoning_effort") and not model.get("configured_reasoning_effort"):
                merged.pop("reasoning_effort", None)
    elif agent_id == "antigravity" and (
        not merged.get("model") or merged.get("model_source") == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT
    ):
        if overrides.get("reasoning_effort"):
            merged["configured_reasoning_effort"] = overrides["reasoning_effort"]
        if agent_config and agent_config.get("preferred_model"):
            merged["preferred_model"] = agent_config["preferred_model"]
    return profile, objective, merged


def antigravity_resume_config(session: Mapping[str, Any]) -> dict[str, str]:
    """Share requested pins and observed affinity between preflight and restart."""
    config = dict(session.get("codex_chat_configuration") or {})
    if model := session.get("requested_agent_model_id"):
        config["model"] = model
    if effort := session.get("requested_agent_reasoning_effort"):
        config["reasoning_effort"] = effort
    if session.get("agent_id") == "antigravity" and session.get("agent_model_id"):
        config["preferred_model"] = session["agent_model_id"]
    return config


def resolve_antigravity_configured_model(
    model_config: Mapping[str, object] | None,
    dynamic_configs: Sequence[object] | None,
) -> tuple[str, str]:
    """Resolve one configured or vendor-default Antigravity model against live configs."""
    from ...hosts.errors import CodexChatAgentError
    from ...chat.manager import MANAGER_MODEL_SOURCE_VENDOR_DEFAULT
    from .antigravity_discovery import (
        ANTIGRAVITY_MODEL_PLACEHOLDERS,
        resolve_antigravity_model_placeholder,
    )

    requested = model_config or {}
    model = str(requested.get("model") or "").strip()
    effort = requested.get("reasoning_effort")
    if model and requested.get("model_source") != MANAGER_MODEL_SOURCE_VENDOR_DEFAULT:
        return resolve_antigravity_model_placeholder(model, effort, dynamic_configs=dynamic_configs)

    # The vendor model carries an inferred tier. Only a configured tier binds
    # every candidate, including the model observed on the previous connection.
    if model:
        effort = requested.get("configured_reasoning_effort")
    preferred = requested.get("preferred_model") or model
    for candidate in (preferred, *ANTIGRAVITY_MODEL_PLACEHOLDERS):
        try:
            return resolve_antigravity_model_placeholder(candidate, effort, dynamic_configs=dynamic_configs)
        except CodexChatAgentError as exc:
            if exc.error_code != "unsupported_configuration":
                raise
    raise CodexChatAgentError(
        "The local Antigravity account did not offer a supported model matching the requested effort.",
        gate=None, error_code="unsupported_configuration",
    )


def _managed_model_settings_supported(session: dict[str, Any]) -> bool:
    """Allow same-executor model/effort updates on local managed Goal sessions."""
    from ...chat.coordination import PROJECT_CONTEXT_VERSION
    from ...chat.endpoint_catalog import MANAGED_UNRESTRICTED_OAR_AGENT_IDS
    from ...chat.manager import is_manager_channel
    from ...chat.store import CHAT_SESSION_MODE_MANAGED
    from .steward_managed_mode import MANAGED_SESSION_EXECUTOR_HOSTS

    agent_id = session.get("agent_id")
    executor_id = session.get("executor_endpoint_id")
    managed_agent_id = session.get("managed_agent_id")
    if (
        session.get("session_mode") != CHAT_SESSION_MODE_MANAGED
        or not isinstance(managed_agent_id, str)
        or not managed_agent_id.strip()
        or session.get("status") not in {"ready", "busy", "resuming", "resume_failed"}
        or is_manager_channel(session.get("channel_id"))
        or session.get("steward_context") is not None
        or session.get("project_context") is not None
        or session.get("goal_id") is None
        or session.get("coordination_context_version") != PROJECT_CONTEXT_VERSION
        or agent_id not in MANAGED_SESSION_EXECUTOR_HOSTS
        or (executor_id is not None and executor_id != agent_id)
        or session.get("upstream_mode") == "chat_native_goal"
    ):
        return False
    if agent_id == "codex":
        return (
            session.get("upstream_mode") == "chat"
            and session.get("adapter_kind") in {None, "codex_app_server"}
        )
    return (
        agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
        and session.get("adapter_kind") == "oar_runtime"
    )


def session_model_settings_supported(session: dict[str, Any]) -> bool:
    """Project the same current-Session boundary used by the save operation.

    Host-owned, native Goal and legacy migration Sessions keep their existing
    configuration owner. A model choice must never trigger their thread replay.
    Imports are local because the Session store also uses these normalizers.
    """
    from ...chat.coordination import PROJECT_CONTEXT_VERSION
    from ...chat.manager import is_manager_channel
    from ...chat.store import CHAT_SESSION_MODE_MANAGED

    if _managed_model_settings_supported(session):
        return True
    return bool(
        session.get("agent_id") == "codex"
        and session.get("session_mode") == CHAT_SESSION_MODE_MANAGED
        and session.get("upstream_mode") == "chat"
        and session.get("status") in {"ready", "busy", "resuming", "resume_failed"}
        and session.get("managed_agent_id") is None
        and not is_manager_channel(session.get("channel_id"))
        and session.get("steward_context") is None
        and (session.get("project_context") or {}).get("audience") not in {"bound_owner", "bound_group"}
        and (session.get("goal_id") is None
             or session.get("coordination_context_version") == PROJECT_CONTEXT_VERSION)
    )


def normalize_agent_model_id(value: Any) -> str:
    """Keep a provider model value without applying file-name rules.

    ACP option values are protocol strings rather than LoopX entity IDs. They
    are persisted in JSON only, so retain a bounded printable value while
    rejecting controls that would make logs or projections unsafe.
    """
    token = str(value or "")
    if not token.strip() or len(token) > _AGENT_MODEL_ID_MAX_LENGTH or any(ord(character) < 32 for character in token):
        raise ValueError("agent_model_id must be a bounded model value")
    return token


def normalize_agent_reasoning_effort(value: Any) -> str:
    """Preserve an exact provider option; admission still belongs to the host."""
    if not isinstance(value, str):
        raise ValueError("agent_reasoning_effort must be a bounded provider value")
    try:
        return normalize_agent_model_id(value)
    except ValueError as exc:
        raise ValueError("agent_reasoning_effort must be a bounded provider value") from exc


def normalize_session_model_settings(
    *, model: Any, effort: Any, tier: Any,
    requested_model: Any = MODEL_SELECTION_UNSET,
    requested_effort: Any = MODEL_SELECTION_UNSET,
) -> dict[str, Any]:
    """Normalize before persistence; absent requests must not become user pins."""
    fields = {"agent_model_id": normalize_agent_model_id(model) if model else None,
              "agent_reasoning_effort": normalize_agent_model_id(effort) if effort else None,
              "agent_service_tier": normalize_agent_model_id(tier) if tier else None}
    if requested_model is not MODEL_SELECTION_UNSET:
        fields["requested_agent_model_id"] = normalize_agent_model_id(requested_model) if requested_model else None
    if requested_effort is not MODEL_SELECTION_UNSET:
        fields["requested_agent_reasoning_effort"] = normalize_agent_reasoning_effort(requested_effort) if requested_effort is not None else None
    return fields


def inspect_agent_model_options(controller: ChatRuntimeController, agent_id: str, *, work_dir: Path, goal_id: str | None = None,
                                agent_model_id: str | None = None, force_refresh: bool = False) -> dict[str, Any]:
    """Read model choices from one selected, available ACP endpoint.

    This is intentionally not a PATH scan: the controller launches only an
    endpoint already present in the built-in catalog or owner-local registry.
    The temporary upstream session is closed before returning.
    """
    from ...chat.agent import CodexChatAgentError, agent_endpoint_error
    from ...chat import providers
    from .machine_defaults import codex_profile_home, load_codex_chat_defaults
    from ...chat.endpoint_catalog import MANAGED_UNRESTRICTED_OAR_AGENT_IDS, steward_oar_available

    capability = next((row for row in controller.capabilities() if row["agent_id"] == agent_id), None)
    if capability is None or capability.get("available") is not True:
        resolver = getattr(controller, "manager_runtime_profile", None)
        runtime = resolver() if capability and capability.get("source") == "builtin_oar" and callable(resolver) else None
        managed_oar = bool(
            goal_id
            and agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
            and capability
            and capability.get("adapter_kind") == "oar_runtime"
            and capability.get("managed_unrestricted_available") is True
            and capability.get("unavailable_reason") == "oar_read_only_unavailable"
        )
        if not capability or (not steward_oar_available(capability, runtime) and not managed_oar):
            raise agent_endpoint_error(agent_id, reason=str((capability or {}).get("unavailable_reason") or ""))
    if agent_id == "codex":
        defaults = load_codex_chat_defaults(controller.store.root.parent) if goal_id else {}
        home = codex_profile_home(controller.codex_home, defaults)
        models = providers.codex_model_options(controller.codex_bin, codex_home=home)
        if models is None:
            raise CodexChatAgentError("The selected Codex account did not return model choices. Check Chat account settings, then retry; existing conversations are unchanged.",
                                      error_code="provider_unavailable", gate=None)
        return {"agent_id": agent_id, "model": models, "supported": True}
    if agent_id == "claude-code":
        if capability.get("adapter_kind") == "oar_runtime":
            from ...chat.oar_chat_adapter import oar_chat_model_options

            return oar_chat_model_options(
                work_dir,
                agent_id=agent_id,
                runtime_id=str(capability.get("oar_runtime_id") or "claude"),
                display_name=str(capability.get("display_name") or "Claude Code"),
                force_refresh=force_refresh,
            )
        return {
            "agent_id": agent_id,
            "supported": True,
            "model": {
                "id": "model", "label": "Model", "selected": "sonnet",
                "options": [
                    {"value": "sonnet", "label": "Sonnet"},
                    {"value": "opus", "label": "Opus"},
                    {"value": "fable", "label": "Fable"},
                ],
            },
        }
    if agent_id == "antigravity":
        from .antigravity_adapter import ANTIGRAVITY_DEFAULT_MODEL, offered_antigravity_model_options
        options = offered_antigravity_model_options()
        return {
            "agent_id": agent_id,
            "supported": True,
            "model": {
                "id": "model",
                "label": "Model",
                "selected": (ANTIGRAVITY_DEFAULT_MODEL
                             if any(item["id"] == ANTIGRAVITY_DEFAULT_MODEL for item in options) else None),
                "options": [
                    {
                        "value": str(item["id"]),
                        "label": str(item["display_name"]),
                        "description": str(item.get("description") or ""),
                        "is_default": bool(item.get("is_default")),
                        "default_reasoning_effort": str(item.get("default_reasoning_effort") or "high"),
                        "reasoning_efforts": [
                            str(effort["reasoning_effort"])
                            for effort in (item.get("supported_reasoning_efforts") or [])
                            if isinstance(effort, dict) and effort.get("reasoning_effort")
                        ],
                    }
                    for item in options
                ],
            },
        }
    if capability.get("adapter_kind") == "oar_runtime" and (
        capability.get("oar_runtime_id") == "grok" or agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
    ):
        from ...chat.oar_chat_adapter import oar_chat_model_options

        return oar_chat_model_options(
            work_dir,
            agent_id=agent_id,
            runtime_id=str(capability["oar_runtime_id"]),
            display_name=str(capability.get("display_name") or agent_id),
            force_refresh=force_refresh,
        )
    if str(capability.get("adapter_kind")) != "acp":
        return {"agent_id": agent_id, "model": None, "supported": False}
    adapter = controller._start_adapter(
        agent_id=agent_id,
        work_dir=work_dir,
        goal_id=None,
        objective="",
        agent_config={"model": agent_model_id} if agent_model_id else None,
    )
    try:
        return {"agent_id": agent_id, "model": adapter.model_options(),
                "reasoning_effort": adapter.reasoning_options(), "supported": True}
    finally:
        adapter.close_session()


def _session_model_catalog(
    controller: ChatRuntimeController,
    session: dict[str, Any],
    *,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    """Resolve the model catalog strictly for the session's current executor."""
    from ...chat import providers
    from ...chat.endpoint_catalog import MANAGED_OAR_RUNTIME_BY_AGENT_ID, MANAGED_UNRESTRICTED_OAR_AGENT_IDS
    from . import codex_context
    from .managed_worktree import observed_worktree

    agent_id = str(session.get("agent_id") or "")
    if agent_id == "codex":
        home = codex_context.checked_session_home(controller.codex_home, session)
        return providers.codex_model_options(controller.codex_bin, codex_home=home)
    work_dir = observed_worktree(controller.store, session) if session.get("managed_worktree") else None
    if work_dir is None:
        raw_workspace = session.get("managed_workspace_path")
        work_dir = Path(raw_workspace) if isinstance(raw_workspace, str) and raw_workspace.strip() else Path.cwd()
    if agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS and (
        agent_id != "claude-code" or session.get("adapter_kind") == "oar_runtime"
    ):
        from ...chat.oar_chat_adapter import oar_chat_model_options

        spec = MANAGED_OAR_RUNTIME_BY_AGENT_ID[agent_id]
        result = oar_chat_model_options(
            work_dir, agent_id=agent_id, runtime_id=spec["runtime_id"], display_name=spec["display_name"],
            force_refresh=force_refresh,
        )
        model_catalog = result.get("model") if result.get("supported") else None
        return model_catalog if isinstance(model_catalog, dict) else None
    return None


def _optional_snapshot_token(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def configure_session_model(controller: ChatRuntimeController, session_id: str, *, model: str,
                            effort: str | None = None,
                            expected_agent_id: str | None = None,
                            if_session_updated_at: str | None = None) -> dict[str, Any]:
    """Save same-executor choices for the Session's next Turn, never replace it.

    Ordinary Codex sessions may save while busy (the active Turn keeps its
    adapter). Managed Goal sessions require expected_agent_id and
    if_session_updated_at and reject updates while a Turn is active so both the
    executor binding and the in-flight execution boundary stay unambiguous.
    Between Turns the existing resume owner confirms the requested settings on
    the same thread.
    """
    from ...chat.store import ChatSessionConflictError
    from ...hosts.errors import CodexChatAgentError

    model = normalize_agent_model_id(model)
    if effort is not None:
        effort = normalize_agent_reasoning_effort(effort)
    expected_agent_id = _optional_snapshot_token(expected_agent_id, "expected_agent_id")
    if_session_updated_at = _optional_snapshot_token(if_session_updated_at, "if_session_updated_at")
    with controller._session_adapter_lock(session_id):
        session = controller.store.load_session(session_id)
        if session is None or session.get("status") == "closed":
            raise KeyError("chat session was not found")
        if not session_model_settings_supported(session):
            raise CodexChatAgentError("Change this conversation's configuration in its owning host or settings.",
                                      error_code="unsupported_configuration", gate=None)
        is_managed = session.get("managed_agent_id") is not None
        if is_managed and (expected_agent_id is None or if_session_updated_at is None):
            raise ValueError("managed model settings require expected_agent_id and if_session_updated_at")
        if (
            (expected_agent_id is not None and session.get("agent_id") != expected_agent_id)
            or (if_session_updated_at is not None and session.get("updated_at") != if_session_updated_at)
        ):
            raise CodexChatAgentError(
                "The session changed; refresh its current executor and settings before retrying.",
                error_code="session_conflict",
                gate=None,
            )
        if is_managed and (session.get("status") in {"busy", "resuming"} or session.get("active_turn_id")):
            raise CodexChatAgentError("Wait for the active turn to finish before changing this session's model.",
                                      error_code="session_busy", gate=None)
        if session.get("project_context") is not None:
            controller.project_contexts.session_context(session)
        catalog = _session_model_catalog(controller, session)
        if catalog is None:
            label = "Codex account" if session.get("agent_id") == "codex" else str(session.get("agent_id") or "Agent")
            raise CodexChatAgentError(f"The selected {label} did not return model choices; retry before changing settings.",
                                      error_code="provider_unavailable", gate=None)
        option = next((row for row in (catalog or {}).get("options", []) if row["value"] == model), None)
        if option is None:
            raise CodexChatAgentError("The selected executor did not offer this model; the saved configuration is unchanged.",
                                      error_code="unsupported_configuration", gate=None)
        supported_efforts = option.get("reasoning_efforts") or []
        if effort is not None:
            selected_effort: str | None = effort
            if selected_effort not in supported_efforts:
                raise CodexChatAgentError("Choose a supported reasoning effort for this model; the saved configuration is unchanged.",
                                          error_code="unsupported_configuration", gate=None)
        else:
            previous_effort = session.get("requested_agent_reasoning_effort") or session.get("agent_reasoning_effort")
            if is_managed:
                selected_effort = previous_effort if previous_effort and previous_effort in supported_efforts else None
            else:
                selected_effort = previous_effort
                if selected_effort and selected_effort not in supported_efforts:
                    raise CodexChatAgentError("Choose a supported reasoning effort for this model; the saved configuration is unchanged.",
                                              error_code="unsupported_configuration", gate=None)
        if session.get("project_context") is not None:
            controller.project_contexts.session_context(session)
        expected_statuses = {"ready", "resume_failed"} if is_managed else {"ready", "busy", "resuming", "resume_failed"}
        try:
            return controller.store.update_session(
                session_id,
                expected_statuses=expected_statuses,
                expected_updated_at=if_session_updated_at,
                expected_agent_id=expected_agent_id,
                requested_agent_model_id=model,
                requested_agent_reasoning_effort=selected_effort,
            )
        except ChatSessionConflictError as exc:
            raise CodexChatAgentError(
                "The session changed; refresh its current executor and settings before retrying.",
                error_code="session_conflict",
                gate=None,
            ) from exc


def observed_model_settings(adapter: ChatRuntimeAdapter, requested_effort: str | None = None,
                             requested_model: str | None = None) -> dict[str, Any]:
    from ...chat.acp import ACPStdioAdapter
    from .antigravity_adapter import AntigravityAdapter
    from .codex_adapter import CodexAppServerAdapter
    from ...hosts.errors import CodexChatAgentError
    from ...chat.oar_chat_adapter import OarChatAdapter

    settings = (
        adapter.model_settings
        if isinstance(adapter, (ACPStdioAdapter, CodexAppServerAdapter, AntigravityAdapter, OarChatAdapter))
        else {}
    )
    confirmed_model = requested_model
    if isinstance(adapter, AntigravityAdapter) and requested_model:
        from .antigravity_adapter import resolve_antigravity_model_placeholder
        confirmed_model, _ = resolve_antigravity_model_placeholder(requested_model, requested_effort)
    if (
        confirmed_model
        and (
            isinstance(adapter, (ACPStdioAdapter, CodexAppServerAdapter, AntigravityAdapter))
            or (isinstance(adapter, OarChatAdapter) and (
                adapter.runtime_id == "grok" or adapter.permission_mode == "unrestricted_explicit"
            ))
        )
        and adapter.current_model_id != confirmed_model
    ):
        raise CodexChatAgentError("The Agent did not confirm the requested model; no message was sent.",
                                  error_code="unsupported_configuration", gate=None)
    if requested_effort and settings.get("agent_reasoning_effort") != requested_effort:
        raise CodexChatAgentError(
            "The Agent did not confirm the requested reasoning effort; no message was sent.",
            error_code="unsupported_configuration", gate=None,
        )
    return settings


def session_model_settings_pending(session: dict[str, Any]) -> bool:
    return bool(session_model_settings_supported(session) and any(
        session.get(requested) is not None and session[requested] != session.get(observed)
        for requested, observed in (("requested_agent_model_id", "agent_model_id"),
                                    ("requested_agent_reasoning_effort", "agent_reasoning_effort"))))


def normalize_session_model_changes(changes: dict[str, object]) -> None:
    """Normalize the existing mutable store fields through their shared grammar."""
    if "agent_model_id" in changes:
        changes["agent_model_id"] = normalize_agent_model_id(changes["agent_model_id"]) if changes["agent_model_id"] else None
    for field in ("requested_agent_model_id", "requested_agent_reasoning_effort"):
        if field in changes:
            changes[field] = normalize_agent_model_id(changes[field]) if changes[field] is not None else None
    for key in ("agent_reasoning_effort", "agent_service_tier"):
        if key in changes:
            changes[key] = normalize_agent_model_id(changes[key]) if changes[key] else None
