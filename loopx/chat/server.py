from __future__ import annotations

from ..capabilities.machine_configuration.verify_tree_packs import (
    VerifyTreePacksAcceptanceHttpMixin,
)
from ..control_plane.goals.acceptance_http import GoalAcceptanceRequestMixin

import json
import mimetypes
import os
import select
import socket
import time
import uuid
from collections.abc import Callable, Mapping
import webbrowser
from functools import partial
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from urllib.parse import parse_qs, urlparse

from . import ingress_common, steward_uploads

from ..presentation import configuration_api as config_api
from ..presentation.codex_accounts_api import CodexAccountService
if TYPE_CHECKING:
    from .goal_agent_api import ManagedSessionDirectory
    from ..capabilities.native_chat.transports import ChatConversationTransports
from ..attached_session_api import AttachedSessionRequestMixin
from ..hosts.zcode_goal_mode.api import ZCodeGoalRequestMixin
from . import TodoReviewPreviewConflict
from ..hosts.errors import CodexChatAgentError
from ..capabilities.native_chat.project_context import ChatProjectContexts
from .action_api import ChatActionRequestMixin
from .attachments import CHAT_JSON_MAX_BYTES, CHAT_TURN_MAX_BODY_BYTES, local_image_capabilities
from .actions import ChatActionService, goal_workspace_labels, goal_workspace_ref
from ..control_plane.collaboration.action_store import ACTION_KINDS, ChatActionStore
from .goal_subagent_api import (
    GoalSubagentConfigurationRequestMixin,
    add_goal_subagent_capability,
    add_goal_subagent_routes,
)
from .result_files_api import ChatResultFilesRequestMixin
from ..capabilities.native_chat.model_settings_api import ChatModelSettingsRequestMixin, handle_managed_handoff
from ..capabilities.native_chat.queue_api import ChatQueueRequestMixin
from .status_api import ChatStatusRequestMixin, WorkspaceStatusReader
from .todo_source import review_todo_create
from .runtime import (
    STEERING_NOT_DELIVERED_CODES,
    ChatRuntimeController,
    ChatTurnAcceptanceUnavailableError,
    ChatSessionConfigurationRejectedError,
)
from .manager import MANAGER_AGENT_GOAL_ID, manager_capabilities_with_steward_projection
from .session_open import ManagedSessionConflict, open_chat_session, session_context
from ..file_lock import LockAcquireTimeoutError
from .ssh_source_api import SshSourceRequestMixin
from ..capabilities.native_chat.turn_feedback import project_native_terminal_feedback, project_native_turn_feedback
from .store import TERMINAL_EVENT_BY_TURN_STATE, TERMINAL_EVENT_KINDS, ChatSessionStore
from ..capabilities.native_chat.model_settings import normalize_agent_reasoning_effort, normalize_agent_model_id
from ..extensions.lark.private_conversation_api import PrivateConversationRequestMixin, PRIVATE_CONVERSATIONS_PATH
from ..extensions.lark.conversation_identity import observe_lark_conversation_identity
from ..extensions.lark.private_conversations import (LarkPrivateConversations, PrivateUnsupportedMediaHistory,
    project_private_reply_history)
from .loopx_mode import DelegationWakeService, handle_loopx_request
from ..capabilities.manager_context.chat_history import StewardPageChanged, manager_tail_marker, open_steward_page
from ..capabilities.manager_context.roundtrip import (ReturnService, parse_chat_history_selection,
    prepare_chat_history_session, read_chat_history_selection)
from ..control_plane.goals.active_state_metadata import active_state_section_text
from ..control_plane.effect_runtime import effect_runtime_request_scope
from ..control_plane.status.ssh_host_catalog import SSH_HOST_CATALOG_PATH, ssh_host_catalog_payload
from .lark_api import (
    LarkChatRequestMixin,
    build_goal_repository_contexts as build_goal_repository_contexts,
    build_lark_goal_topic_runtime_snapshot,
    reconcile_lark_manager_route,
)
from ..extensions.lark import LARK_EXTENSION_ID, LARK_GOAL_CHANNEL_PERMISSION
from ..extensions.lark.app_setup import LarkAppSetupManager
from ..extensions.lark.cli_resolution import (
    LarkCliResolution,
    build_lark_command_runner,
    resolve_lark_cli,
)
from ..extensions.lark.goal_channel import (
    configure_lark_goal_channel_automation,
    default_goal_channel_target_path,
    goal_channel_target_for_name,
    list_goal_channel_targets,
    read_goal_channel_targets,
    setup_lark_goal_channel,
)
from ..extensions.lark.goal_topic_connections import list_lark_apps
from ..extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService
from ..presentation import background_services_api as background_api
from ..extensions.lark.cli_transport import CommandRunner
from ..extensions.runtime import (
    default_extension_state_file,
    resolve_extension_activation,
)
from ..control_plane.status.history_pages import CompletedTodoPages
from .completed_todos import CompletedTodoRequestMixin
from .goal_agent_api import CHAT_GOAL_AGENTS_PATH, handle_list_goal_agent_sessions, handle_register_goal_agent, managed_history_query
from ..presentation.explore_results_api import ExploreResultsRequestMixin
from ..presentation.research_analysis_api import RESEARCH_ANALYSIS_PATH, ResearchAnalysisRequestMixin
from ..presentation.goal_source_routing import (
    GOAL_SOURCE_DOCUMENT_PATH, GOAL_SOURCE_EXECUTION_PATH, GOAL_SOURCE_LINKS_PATH,
    GOAL_SOURCE_STRATEGIES_PATH, GoalSourceRequestMixin,
)
from .todo_detail import TodoDetailRequestMixin
from .server_defaults import (
    DEFAULT_CHAT_HOST as DEFAULT_CHAT_HOST,
    DEFAULT_CHAT_PORT as DEFAULT_CHAT_PORT,
)
from ..hosts.kiro_cli import KIRO_CLI_BIN
from ..paths import resolve_runtime_root
from ..release_manifest import release_runtime_identity
from ..control_plane.projects.registry_codec import load_registry
from ..registry import registry_goals, resolve_state_file
from ..thread_agent_binding import list_attached_session_bindings
from ..status_server import (
    DEFAULT_CONFIGURE_GOAL_APPLY_PATH,
    DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH,
    DEFAULT_EXTENSION_PRESENTATION_SURFACES_PATH,
    DEFAULT_EXTENSION_PROJECTION_PATH,
    DEFAULT_PERIODIC_REPORT_INDEX_PATH,
    DEFAULT_PERIODIC_REPORT_PROJECTION_PATH,
    DEFAULT_REVIEW_MATERIAL_PATH,
    DEFAULT_REWARD_APPEND_PATH,
    DEFAULT_REWARD_DRY_RUN_PATH,
    DisconnectSafeHTTPServer,
    is_client_disconnect_error,
    is_loopback_host,
    loopback_authority,
    parse_strict_json_object,
    send_http_response,
)


DEFAULT_CHAT_PATH = "/chat/"
DEFAULT_CHAT_STATUS_PATH = "/status.json"
CHAT_CAPABILITIES_PATH = "/api/chat/capabilities"
CHAT_READINESS_PATH = "/api/chat/readiness"
CHAT_ENDPOINTS_PATH = "/api/chat/endpoints"
CHAT_AGENT_MODEL_OPTIONS_PATH = "/api/chat/agent-model-options"
CHAT_SESSIONS_PATH = "/api/chat/sessions"
CHAT_ATTACH_SESSION_PATH = f"{CHAT_SESSIONS_PATH}/attach"
CHAT_PROJECTION_MESSAGES_PATH = "/api/chat/projection-messages"
CHAT_TODO_DRY_RUN_PATH = "/api/chat/todo/dry-run"
CHAT_TODO_APPLY_PATH = "/api/chat/todo/apply"
CHAT_GOAL_CHANNEL_TARGETS_PATH = "/api/chat/goal-channel/targets"
CHAT_GOAL_CHANNEL_SETUP_PATH = "/api/chat/goal-channel/setup"
CHAT_GOAL_CHANNEL_CONFIGURE_PATH = "/api/chat/goal-channel/configure"
CHAT_GOAL_CONTEXTS_PATH = "/api/chat/goals/contexts"
CHAT_LARK_APPS_PATH = "/api/chat/lark/apps"
CHAT_LARK_APP_SETUPS_PATH = "/api/chat/lark/app-setups"
CHAT_LARK_CHATS_PATH = "/api/chat/lark/chats"
CHAT_LARK_CONNECTIONS_PATH = "/api/chat/lark/connections"
CHAT_ACTIONS_PATH = "/api/actions"
CHAT_ACTION_PREVIEW_PATH = f"{CHAT_ACTIONS_PATH}/preview"


def _chat_origin_allowed(origin: str, host: tuple[str, int]) -> bool:
    return origin.startswith("http://") and loopback_authority(origin.removeprefix("http://")) == host


def chat_cors_response_headers(origin: str | None) -> dict[str, str]:
    # The request gate validates this origin before a route or response can use it.
    if origin is None:
        return {}
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
        "Vary": "Origin",
    }


def default_chat_assets_dir() -> Path:
    return Path(__file__).resolve().parents[1] / "web" / "chat"


def _compact_text(value: Any, *, limit: int = 600) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _query_text(query: Mapping[str, list[str]], key: str, *, limit: int) -> str | None:
    return _compact_text((query.get(key) or [""])[0], limit=limit) or None


def _load_registry_and_goal(registry_path: Path, goal_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    registry = load_registry(registry_path)
    goal = next((item for item in registry_goals(registry) if str(item.get("id") or "") == goal_id), None)
    if goal is None:
        raise ValueError("goal_id was not found in the active LoopX registry")
    return registry, goal


def _goal_public_context(registry: dict[str, Any], goal: dict[str, Any]) -> dict[str, Any]:
    goal_id = str(goal.get("id") or "")
    project = Path(str(goal.get("repo") or ".")).expanduser().resolve()
    objective = ""
    title = str(goal.get("display_name") or "").strip()
    state_path = resolve_state_file(project, goal.get("state_file"))
    if state_path is not None and state_path.exists():
        try:
            state_text = state_path.read_text(encoding="utf-8")
            objective = _compact_text(active_state_section_text(state_text, "Objective"))
            if not title:
                heading = next((line[2:] for line in state_text.splitlines() if line.startswith("# ")), "")
                title = _compact_text(heading, limit=160)
                if title.casefold() in {"active goal state", "active state"}:
                    title = goal_id
        except OSError:
            pass
    return {
        "goal_id": goal_id,
        "title": title or goal_id,
        "objective": objective or _compact_text(goal.get("domain"), limit=200),
        "project": project,
        "runtime_root": resolve_runtime_root(registry),
    }


def configured_lark_cli_bin(target_payload: Mapping[str, Any]) -> str | None:
    """Return one deterministic private Target CLI reference for discovery."""

    targets = target_payload.get("targets")
    if not isinstance(targets, Mapping):
        return None
    for target_name in sorted(str(name) for name in targets):
        target = targets.get(target_name)
        identity = target.get("identity") if isinstance(target, Mapping) else None
        cli_bin = (
            str(identity.get("cli_bin") or "").strip()
            if isinstance(identity, Mapping)
            else ""
        )
        if cli_bin:
            return cli_bin
    return None


def resolve_lark_cli_for_runtime(
    *,
    runtime_root: Path,
    explicit: str | None,
) -> LarkCliResolution:
    """Resolve the shared CLI while preserving configured Target priority."""

    target_cli_bin = configured_lark_cli_bin(
        read_goal_channel_targets(default_goal_channel_target_path(runtime_root))
    )
    return resolve_lark_cli(
        explicit=explicit,
        target_cli_bin=target_cli_bin,
    )


class ChatHTTPServer(background_api.BackgroundServicesServerMixin, DisconnectSafeHTTPServer):
    allow_reuse_address = True

    registry_path: Path
    runtime_root: Path
    runtime_root_override: str | None
    codex_account_service: CodexAccountService
    scan_roots: list[Path]
    limit: int
    selected_goal_id: str | None
    workspace_status_reader: WorkspaceStatusReader | None = None
    codex_bin: str
    assets_dir: Path
    verbose: bool
    chat_store: ChatSessionStore
    action_store: ChatActionStore
    action_service: ChatActionService
    runtime_controller: ChatRuntimeController
    manager_return_service: ReturnService
    lark_runner: CommandRunner
    lark_cli_resolution: LarkCliResolution
    lark_app_setup_manager: LarkAppSetupManager
    lark_goal_topic_runtime: LarkGoalTopicRuntimeService
    lark_private_conversations: LarkPrivateConversations
    ssh_config_path: Path | None
    goal_subagent_configuration_enabled: bool
    reward_write_enabled: bool = False
    control_plane_write_enabled: bool = False
    conversation_transports: ChatConversationTransports
    delegation_wake_service: DelegationWakeService

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # Freeze before serving: an in-place package upgrade must not retag the
        # old process with the identity of bytes it has never loaded.
        self.runtime_identity = release_runtime_identity()
        super().__init__(*args, **kwargs)
        self.completed_todo_pages = CompletedTodoPages()
        self.private_media_history = PrivateUnsupportedMediaHistory()

    def server_close(self) -> None:
        if self.workspace_status_reader is not None:
            self.workspace_status_reader.close()
        background_api.close_chat_background_services(self)
        if hasattr(self, "lark_app_setup_manager"):
            self.lark_app_setup_manager.close()
        if hasattr(self, "conversation_transports"):
            self.conversation_transports.close()
        if hasattr(self, "delegation_wake_service"):
            self.delegation_wake_service.close()
        if hasattr(self, "runtime_controller"):
            self.runtime_controller.close()
        super().server_close()


class ChatRequestHandler(
    steward_uploads.StewardUploadRequestMixin,
    ChatResultFilesRequestMixin,
    background_api.BackgroundServicesRequestMixin,
    ChatActionRequestMixin,
    ChatModelSettingsRequestMixin,
    ChatQueueRequestMixin,
    GoalSourceRequestMixin,
    VerifyTreePacksAcceptanceHttpMixin,
    GoalAcceptanceRequestMixin,
    ZCodeGoalRequestMixin,
    PrivateConversationRequestMixin,
    CompletedTodoRequestMixin,
    ExploreResultsRequestMixin,
    ResearchAnalysisRequestMixin,
    TodoDetailRequestMixin,
    AttachedSessionRequestMixin,
    SshSourceRequestMixin,
    GoalSubagentConfigurationRequestMixin,
    LarkChatRequestMixin,
    config_api.ChatConfigurationRequestMixin,
    ChatStatusRequestMixin,
    BaseHTTPRequestHandler,
):
    server: ChatHTTPServer

    def parse_request(self) -> bool:
        if not super().parse_request():
            return False
        self._cors_origin: str | None = None
        hosts = self.headers.get_all("Host", [])
        origins = self.headers.get_all("Origin", [])
        host = loopback_authority(hosts[0]) if len(hosts) == 1 else None
        if host is None or len(origins) > 1 or (origins and not _chat_origin_allowed(origins[0], host)):
            self._send_error("LoopX Chat requires a loopback Host and an allowed browser origin.", status=403)
            return False
        self._cors_origin = origins[0] if origins else None
        return True

    def _send_json(self, payload: Mapping[str, object], *, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in chat_cors_response_headers(self._cors_origin).items():
            self.send_header(key, value)
        send_http_response(self, body)

    def _send_error(
        self,
        message: str,
        *,
        status: int = 400,
        gate: dict[str, str] | None = None,
        error_code: str | None = None,
        session_invalidated: bool = False,
        turn_replay_safe: bool = False,
        todo_receipt: dict[str, Any] | None = None,
        delivery_state: Literal["not_delivered", "unresolved"] | None = None,
        **unsupported: object,
    ) -> None:
        # Legacy mixins expose **kwargs; keep unknown options rejected at the
        # concrete boundary instead of silently widening the HTTP contract.
        if unsupported:
            raise TypeError("unsupported error response options")
        payload: dict[str, object] = {"ok": False, "error": _compact_text(message)}
        if error_code:
            payload["error_code"] = _compact_text(error_code, limit=80)
        if gate:
            payload["gate"] = gate
        if session_invalidated:
            payload["session_invalidated"] = True
        if turn_replay_safe:
            payload["turn_replay_safe"] = True
        if todo_receipt:
            payload["todo_receipt"] = todo_receipt
        if delivery_state:
            payload["delivery_state"] = delivery_state
        self._send_json(payload, status=status)

    def _read_json(self, *, max_bytes: int = CHAT_JSON_MAX_BYTES) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            raise ValueError("request body is empty")
        if length > max_bytes:
            raise ValueError("request body is too large")
        return parse_strict_json_object(self.rfile.read(length))

    def _require_loopback_origin(self) -> bool:
        if self._cors_origin is not None or not self.headers.get_all("Origin", []):
            return True
        self._send_error("LoopX Chat only accepts allowed browser origins.", status=403)
        return False

    def _ssh_hosts(self) -> None:
        if not is_loopback_host(str(self.server.server_address[0])):
            self._send_error(
                "SSH Host discovery requires a loopback LoopX Chat server.",
                status=403,
            )
            return
        if not self._require_loopback_origin():
            return
        self._send_json(
            ssh_host_catalog_payload(getattr(self.server, "ssh_config_path", None))
        )

    def _registry_and_goal(self, goal_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return _load_registry_and_goal(self.server.registry_path, goal_id)

    def _session_context(self, session: dict[str, object]) -> dict[str, object]:
        return session_context(self.server.runtime_controller, session,
                               lambda goal: _goal_public_context(*self._registry_and_goal(goal)))

    def _serve_asset(self, path: str) -> None:
        relative = "index.html" if path in {"/chat", "/chat/"} else path.removeprefix("/chat/")
        root = self.server.assets_dir.resolve()
        target = (root / relative).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            self._send_error("unknown asset", status=404)
            return
        if not target.is_file():
            self._send_error("unknown asset", status=404)
            return
        body = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header(
            "Content-Type",
            f"{content_type}; charset=utf-8"
            if content_type.startswith("text/")
            else content_type,
        )
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        send_http_response(self, body)

    def _create_session(self) -> None:
        try:
            body = self._read_json(max_bytes=CHAT_TURN_MAX_BODY_BYTES)
            unknown = set(body) - {
                "goal_id", "agent_id", "managed_agent_id", "subscription_slot", "if_no_managed_session",
                "agent_model_id", "agent_reasoning_effort", "mode", "context_kind", "project_ref",
                "initial_input",
            }
            if unknown:
                raise ValueError("unknown session field")
            from .attachments import parse_managed_initial_input
            initial_input = parse_managed_initial_input(body)
            if initial_input and initial_input["attachments"] and self._local_image_controller() is None:
                raise ValueError("Launch attachments require a local managed conversation")
            goal_id: str | None = _compact_text(body.get("goal_id"), limit=160)
            if "if_no_managed_session" in body:
                if not isinstance(body["if_no_managed_session"], dict) or not goal_id or body.get("goal_id") != goal_id:
                    raise ValueError("Select the exact Goal and managed session condition.")
            else:
                goal_id = goal_id or self.server.selected_goal_id or ""
            # ``agent_id`` is the caller's explicit executor pick and stays empty
            # when the caller does not make one. Each channel then resolves its
            # own default through its own owner instead of inheriting whatever
            # executor this client happens to ship with.
            if "subscription_slot" in body and not isinstance(body["subscription_slot"], str):
                raise ValueError("Select an approved native subscription.")
            requested_endpoint = _compact_text(body.get("agent_id"), limit=80)
            model_value = body.get("agent_model_id")
            requested_model = normalize_agent_model_id(model_value) if model_value not in (None, "") else None
            requested_effort = (normalize_agent_reasoning_effort(body["agent_reasoning_effort"])
                                if body.get("agent_reasoning_effort") is not None else None)
            mode = _compact_text(body.get("mode"), limit=40) or "resume_latest"
            context_kind = _compact_text(body.get("context_kind"), limit=40) or "goal"
            if context_kind not in {"goal", "manager", "project"}:
                raise ValueError("context_kind must be goal, manager or project")
            project_ref = _compact_text(body.get("project_ref"), limit=80)
            if context_kind != "project" and project_ref:
                raise ValueError("project_ref requires an ordinary project conversation")
            if context_kind == "manager":
                goal_id = MANAGER_AGENT_GOAL_ID
                context = self._session_context({"channel_id": "manager"})
            elif context_kind == "project":
                if body.get("goal_id") is not None and body.get("goal_id") != "":
                    raise ValueError("ordinary project conversations cannot carry a Goal")
                goal_id = None
                selected = self.server.runtime_controller.project_contexts.resolve(project_ref)
                context = self._session_context({"goal_id": None, "channel_id": selected["channel_id"],
                                                 "project_context": selected["context"]})
            else:
                registry, goal = self._registry_and_goal(goal_id or "")
                context = _goal_public_context(registry, goal)
            runtime_objective = str(context["objective"] or context["title"])
            project = cast(Path, context["project"])
            if not project.is_dir():
                raise CodexChatAgentError(
                    "The Goal project root is unavailable.",
                    gate={
                        "kind": "host_tool_gate",
                        "summary": "The Goal project root is unavailable on this host.",
                        "next_action": "Reconnect the Goal from its project root, then retry.",
                    },
                )
            host_container = _compact_text(self.headers.get("X-LoopX-Host-Container"), limit=40) or None
            extra: dict[str, object] = {}
            want_tail = body == {"context_kind": "manager"} and self.headers.get("X-LoopX-Manager-Tail") == "30"
            session, resumed = open_chat_session(
                project_steward=partial(open_steward_page, self.server.runtime_controller, self._render_history, extra) if want_tail else None,
                controller=self.server.runtime_controller, context_kind=context_kind, goal_id=goal_id,
                work_dir=project, objective=runtime_objective, mode=mode, requested_endpoint=requested_endpoint,
                agent_model_id=requested_model, managed_agent_id=body.get("managed_agent_id"),
                subscription_slot=body.get("subscription_slot"), if_no_managed_session=body.get("if_no_managed_session"),
                initial_input=initial_input, agent_reasoning_effort=requested_effort,
                project_ref=project_ref if context_kind == "project" else None,
                host_container=host_container if context_kind == "manager" else None,
            )
        except StewardPageChanged:
            return self._steward_unavailable()
        except ManagedSessionConflict as exc:
            return self._send_error(str(exc), status=409, error_code="managed_session_conflict")
        except LockAcquireTimeoutError:
            return self._send_error("Session opening is busy. Refresh before retrying.", status=409)
        except CodexChatAgentError as exc:
            return self._send_error(str(exc), status=424, gate=exc.gate, error_code=exc.error_code)
        except Exception as exc:  # noqa: BLE001 - compact local validation error.
            return self._send_error(str(exc))
        public = self.server.chat_store.public_session(session)
        self._send_json({"ok": True, "schema_version": "loopx_chat_session_v1",
                         "session_id": public["session_id"], "goal_id": public["goal_id"],
                         "agent_id": public.get("executor_endpoint_id") or requested_endpoint,
                         "agent_model_id": public.get("agent_model_id"), "context_kind": context_kind,
                         "resumed": resumed, "session": public, **extra}, status=200 if resumed else 201)

    def _record_projection_exchange(self) -> None:
        """Persist a status-only exchange in the same owner-local message store."""
        try:
            body = self._read_json()
            unknown = set(body) - {"goal_id", "context_kind", "question", "answer"}
            if unknown:
                raise ValueError("unknown projection message field")
            context_kind = _compact_text(body.get("context_kind"), limit=40) or "manager"
            if context_kind not in {"goal", "manager"}:
                raise ValueError("context_kind must be goal or manager")
            goal_id = _compact_text(body.get("goal_id"), limit=160)
            if context_kind == "goal" and not goal_id:
                raise ValueError("goal_id is required for Goal projection messages")
            question = str(body.get("question") or "").strip()
            answer = str(body.get("answer") or "").strip()
            if not question or not answer:
                raise ValueError("question and answer are required")
            if len(question) > 20_000 or len(answer) > 100_000:
                raise ValueError("projection message is too large")
            channel_id = "manager" if context_kind == "manager" else f"goal.{goal_id}"
            session = self.server.chat_store.latest_session(
                goal_id=None if context_kind == "manager" else goal_id,
                agent_id="status-only",
                channel_id=channel_id,
            )
            if session is None:
                session = self.server.chat_store.create_session(
                    goal_id=goal_id or MANAGER_AGENT_GOAL_ID,
                    agent_id="status-only",
                    adapter_kind="status_projection",
                    upstream_thread_id="local-status-projection",
                    upstream_mode="projection",
                    channel_id=channel_id,
                )
            session_id = str(session["session_id"])
            user_message = self.server.chat_store.append_message(session_id, role="user", text=question)
            answer_message = self.server.chat_store.append_message(session_id, role="agent", text=answer)
            self.server.chat_store.update_session(session_id, last_activity_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        except Exception as exc:  # noqa: BLE001 - local validation response.
            self._send_error(str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_projection_exchange_v1",
                "session_id": session_id,
                "user_message_id": user_message["message_id"],
                "answer_message_id": answer_message["message_id"],
            },
            status=201,
        )

    def _session_turn(self, session_id: str) -> None:
        self.server.runtime_controller.recover_exited_turn(session_id)
        session = self.server.chat_store.load_session(session_id)
        if session is None or session.get("status") == "closed":
            self._send_error("chat session was not found", status=404, session_invalidated=True,
                             turn_replay_safe=True, delivery_state="not_delivered")
            return
        session = self._local_attachment_session(session)
        try:
            body = self._read_json(max_bytes=CHAT_TURN_MAX_BODY_BYTES)
            message, version, attachments = ingress_common.local_turn_input(
                session, body, local_controller=self._local_image_controller())
            uploads = (steward_uploads.resolve_turn_uploads(self.server.chat_store.root, session_id, body.get("uploads"))
                       if "uploads" in body else [])
            client_turn_id = _compact_text(body.get("client_turn_id"), limit=160) or uuid.uuid4().hex
        except steward_uploads.UploadOwnershipError as exc:
            self._send_error(str(exc), status=403, error_code="steward_upload_owner",
                             turn_replay_safe=True, delivery_state="not_delivered")
            return
        except (ValueError, TypeError, OverflowError) as exc:
            self._send_error(str(exc), turn_replay_safe=True, delivery_state="not_delivered")
            return
        bound = session.get("steward_context") or session.get("project_context") or {}
        bound_input = bound.get("audience") in {"bound_owner", "bound_group"}
        try:
            # Bound local input resolves its context in the source admission
            # owner, once, outside the grant fence. Do not repeat provider IO
            # here or pass an unverified saved workspace as caller authority.
            context = None if bound_input else self._session_context(session)
            runtime_objective = str(context["objective"] or context["title"]) if context else ""
        except (ValueError, KeyError) as exc:
            # No Turn has been admitted when its owning context cannot resolve.
            self._send_error(str(exc), turn_replay_safe=True, delivery_state="not_delivered")
            return
        try:
            # Existing private bound Sessions share their canonical queue after
            # fresh local-source admission. The body cannot assert an origin,
            # provider principal or a broader local-owner conversation scope.
            if body.get("delivery") == "queue" or bound_input:
                turn, created = self.server.runtime_controller.enqueue_turn(
                    session_id=session_id, client_turn_id=client_turn_id,
                    message=message, attachments=attachments,
                    **({"uploads": uploads} if uploads else {}),
                    work_dir=cast(Path, context["project"]) if context else None, objective=runtime_objective, origin="web",
                )
            else:
                assert context is not None
                turn, created = self.server.runtime_controller.submit_turn(
                    session_id=session_id, client_turn_id=client_turn_id,
                    message=message, attachments=attachments,
                    **({"uploads": uploads} if uploads else {}),
                    work_dir=cast(Path, context["project"]), objective=runtime_objective,
                    if_session_updated_at=version,
                    **({"resume_queued_turn_id": body["resume_queued_turn_id"]} if "resume_queued_turn_id" in body else {}),
                )
            if body.get("client_turn_id"):
                turn_id = str(turn["turn_id"])
                self._send_json(
                    {
                        "ok": True,
                        "schema_version": "loopx_chat_turn_accepted_v1",
                        "session_id": session_id,
                        "turn_id": turn_id,
                        "created": created,
                        "status": turn["status"],
                        "events_url": f"{CHAT_SESSIONS_PATH}/{session_id}/turns/{turn_id}/events",
                    },
                    status=202,
                )
                return
            completed = self.server.runtime_controller.wait_for_turn(
                session_id=session_id,
                turn_id=str(turn["turn_id"]),
            )
            if completed.get("status") != "completed":
                self._send_error(
                    str(completed.get("error") or "Agent turn failed."),
                    status=424,
                    gate=(
                        completed.get("gate")
                        if isinstance(completed.get("gate"), dict)
                        else None
                    ),
                )
                return
            response = completed.get("response")
        except ingress_common.ChatTurnPreconditionFailed as exc:
            self._send_error(str(exc), status=409, error_code="managed_session_conflict",
                             delivery_state="not_delivered", turn_replay_safe=True)
            return
        except ChatSessionConfigurationRejectedError as exc:
            self._send_error(str(exc), status=424,
                             error_code="runtime_error" if exc.error_code == "resume_failed" else exc.error_code,
                             delivery_state="not_delivered", turn_replay_safe=True)
            return
        except (ChatTurnAcceptanceUnavailableError, ingress_common.ChatTurnAcceptanceReadError):
            self._send_error(
                "Chat turn acceptance is temporarily unavailable.",
                status=503,
                error_code="chat_turn_acceptance_unavailable",
                turn_replay_safe=True,
            )
            return
        except CodexChatAgentError as exc:
            self._send_error(
                str(exc),
                status=424,
                gate=exc.gate,
                error_code=exc.error_code,
            )
            return
        except RuntimeError as exc:
            if str(exc) == "session_queue_full":
                self._send_error("Session queue is full; the message was not accepted.", status=429,
                                 error_code="session_queue_full", delivery_state="not_delivered", turn_replay_safe=True)
                return
            self._send_json(
                {
                    "ok": False,
                    "error": "another turn is already running for this session",
                    "active_turn_id": str(exc),
                },
                status=409,
            )
            return
        except KeyError:
            self._send_error("chat session was not found", status=404, session_invalidated=True)
            return
        except ValueError as exc:
            self._send_error(str(exc), **({"delivery_state": "not_delivered", "turn_replay_safe": True}
                                          if bound_input else {}))
            return
        except Exception as exc:  # noqa: BLE001 - compact local validation error.
            self._send_error(str(exc))
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_turn_v0",
                "session_id": session_id,
                "goal_id": session["goal_id"],
                "response": response,
            }
        )

    def _project_queue_reply_history(self, store: object, session: dict[str, object], rows: list[dict[str, object]]) -> list[dict[str, object]]:
        return project_private_reply_history(store, session, rows)

    def _render_history(self, session_id, session, selection, bindings, *, managed_open=False):
        store = self.server.chat_store
        media = self.server.private_media_history
        scoped = selection["turn_id"] is not None or selection["report_message_id"] is not None
        markers = [] if scoped else media.read(store, bindings, session)
        payload = read_chat_history_selection(
            self.server.runtime_controller.coordination_runtime_root, store, session_id,
            registry=self.server.registry_path, selection=selection,
            project_history_messages=(lambda messages: media.insert(messages, markers)) if markers else None,
            project_page=lambda rows, source: project_native_turn_feedback(
                rows, session_id, store=store, controller=self.server.runtime_controller, source=source,
                session=session if managed_open else None),
            project_provider=lambda rows: self._link_history_images(
                session_id, session, selection, project_private_reply_history(store, session, rows)))
        if "session" in payload:
            if (controller := self._local_image_controller()) is not None:
                caps = local_image_capabilities(session, controller)
                if session.get("session_mode") == "managed_runtime":
                    caps["steering"] = ingress_common.session_live_steering_supported(session, controller=controller)
                payload["session"] = {**payload["session"], **caps}
            if markers:
                payload["session"] = media.summary(payload["session"], markers)
        return payload

    @effect_runtime_request_scope()
    def _session_snapshot(self, session_id: str, *,
                          managed_open: tuple[ManagedSessionDirectory, dict[str, Any]] | None = None) -> None:
        directory, admitted = managed_open or (None, None)
        try:
            store = self.server.chat_store
            query = managed_history_query(self) if directory is not None else parse_qs(urlparse(self.path).query, keep_blank_values=True)
            receipts = query.pop("turn_receipts", None)
            if receipts is not None and (receipts != ["1"] or "message_limit" not in query
                                         or set(query) - {"message_limit", "message_order", "turn_id"}):
                raise ValueError("turn receipts require a bounded history page")
            selection = parse_chat_history_selection(query, store=store, session_id=session_id)
            # An exact managed open already read the receiver in this request.
            # An exact local worker owns its own terminalization. A busy flag alone
            # cannot rule out a crash. Always read the snapshot and recheck binding.
            active = admitted.get("active_turn_id") if admitted else None
            if (admitted is not None and admitted.get("session_id") == session_id and (
                (admitted.get("status") == "ready" and active is None)
                or (admitted.get("status") == "busy" and isinstance(active, str) and active
                    and self.server.runtime_controller.owns_turn_worker(session_id, active))
            )):
                session = admitted
            else:
                session = prepare_chat_history_session(store, session_id, selection,
                    recover_turn=self.server.runtime_controller.recover_exited_turn)
            bindings = getattr(getattr(self.server.runtime_controller, "project_contexts", None), "conversation_bindings", None)
            known = self.headers.get("X-LoopX-If-Manager-Tail")
            marker = manager_tail_marker(store, session_id, session, selection,
                bindings=bindings) if directory is None else None
            if marker and marker.digest == known:
                return self._send_json({"ok": True, "session_id": session_id, "unchanged_manager_tail": marker.digest})
            if known and not marker and directory is None and session.get("steward_context"):
                return self._send_error("Manager conversation changed.", status=409)
            payload = self._render_history(session_id, session, selection, bindings, managed_open=managed_open is not None)
            if receipts:
                if (session.get("session_mode") != "managed_runtime" or not session.get("managed_agent_id")
                        or any(session.get(k) != payload["session"].get(k) for k in
                               ("session_id", "goal_id", "goal_instance_id", "managed_agent_id", "session_mode"))):
                    raise ValueError("turn receipts require a managed conversation")
                try:
                    payload["terminal_turns"] = store.history_turns(
                        session_id, payload["messages"], payload["session"].get("active_turn_id"))
                except RuntimeError:
                    return self._send_error("Chat history is temporarily unavailable", status=503)
            if managed_open is not None:
                directory, admitted = managed_open
                # Recovery and projection may race with a new Goal lifetime or revocation.
                from ..capabilities.native_chat.steward_managed_mode import registered_managed_session_identity
                current = store.load_session(session_id)
                expected = directory["sessions"][0]
                if (not current or current.get("session_id") != session_id
                        or any(current.get(key) != admitted.get(key) for key in
                               ("agent_id", "executor_endpoint_id", "managed_subscription"))
                        or any(payload["session"].get(key) != expected.get(key) for key in
                               ("session_id", "goal_id", "managed_agent_id", "goal_instance_id", "channel_id",
                                "session_mode", "agent_id", "executor_endpoint_id", "subscription_slot"))
                        or payload["session"].get("status") == "closed"):
                    return self._send_error("Managed conversation changed.", status=409)
                identity = registered_managed_session_identity(registry_path=self.server.registry_path,
                    goal_id=directory["goal_id"], agent_id=directory["managed_agent_id"], session=current)
                if identity["goal_instance_id"] != directory["goal_instance_id"]:
                    return self._send_error("Managed conversation changed.", status=409)
                payload = {**directory, "history": payload}
            elif marker and not marker.publish(payload, session, bindings) and known:
                return self._send_error("Manager conversation changed.", status=409)
            self._send_json(payload)
        except KeyError:
            self._send_error("chat session was not found", status=404)
        except ValueError as exc:
            if directory is not None:
                return self._send_error("Managed conversation unavailable.", status=409)
            self._send_error(str(exc), status=400)
        except OSError as exc:
            if is_client_disconnect_error(exc):
                self.close_connection = True
                return
            self._send_error("Chat history is temporarily unavailable", status=503)

    def _session_oar_status(self, session_id: str) -> None:
        from ..capabilities.native_chat.steward_managed_mode import registered_managed_session_identity
        from .oar_observation import conversation_oar_status
        from ..hosts.oar_client import OarHostError

        try:
            session = self.server.chat_store.load_session(session_id)
            if session is None:
                raise KeyError(session_id)
            identity = {}
            if session.get("managed_agent_id") is not None:
                # The selection can outlive its registered Agent or Goal lifetime.
                try:
                    binding = registered_managed_session_identity(
                        registry_path=self.server.registry_path, goal_id=session["goal_id"],
                        agent_id=session["managed_agent_id"], session=session,
                    )
                except (KeyError, ValueError, RuntimeError, OSError):
                    self._send_error("The registered Agent's original managed conversation is unavailable.", status=409)
                    return
                identity = {"goal_id": session["goal_id"], "managed_agent_id": binding["managed_agent_id"],
                            "goal_instance_id": binding["goal_instance_id"]}
            else:
                self._session_context(session)
            observation = conversation_oar_status(self.server.runtime_controller, session_id)
        except KeyError:
            self._send_error("Chat session was not found.", status=404)
            return
        except (OarHostError, OSError, ValueError):
            self._send_error("Runtime status is unavailable for this conversation.", status=503)
            return
        self._send_json({"ok": True, "session_id": session_id, **identity, "observation": observation})

    def _list_sessions(self) -> None:
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        if "managed_agent_id" in query or "session_id" in query:
            return handle_list_goal_agent_sessions(self, query)
        if "conversation_binding_id" in query:
            if set(query) != {"conversation_binding_id"} or len(query["conversation_binding_id"]) != 1 or not query["conversation_binding_id"][0]:
                return self._send_error("select one exact conversation binding without other Session filters", status=400)
            bindings = self.server.runtime_controller.project_contexts.conversation_bindings
            try:
                if bindings is None:
                    raise ValueError("conversation bindings unavailable")
                snapshot = bindings.local_session_snapshot(query["conversation_binding_id"][0])
                media = self.server.private_media_history
                store = self.server.chat_store
                snapshot["sessions"] = [media.summary(row, media.read(store, bindings,
                    store.load_session(row["session_id"]) or {})) for row in snapshot["sessions"]]
            except (ValueError, OSError, KeyError):
                # A failed provider/store read may contain private diagnostics.
                # Refuse this selector; never fall back to an unfiltered list.
                return self._send_error("Original private conversation is unavailable; verify its App, owner and workspace binding.", status=409)
            # Older services ignore this new query. A matching selector in the
            # response lets callers reject their ordinary, unfiltered result.
            return self._send_json({"ok": True, "schema_version": "loopx_chat_session_list_v1",
                                    "conversation_binding_id": query["conversation_binding_id"][0], **snapshot})
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_session_list_v1",
                "sessions": self.server.chat_store.list_sessions(
                    goal_id=_query_text(query, "goal_id", limit=160),
                    agent_id=_query_text(query, "agent_id", limit=80),
                    channel_id=_query_text(query, "channel_id", limit=160),
                ),
            }
        )

    @effect_runtime_request_scope()
    def _turn_events(self, session_id: str, turn_id: str) -> None:
        from ..presentation.codex_activity import public_activity_event

        self.server.runtime_controller.recover_exited_turn(session_id, turn_id)
        store = self.server.chat_store
        path = store._turn_path(session_id, turn_id)
        revision = store._event_revision(path)
        initial_turn = store.load_turn(session_id, turn_id)
        if initial_turn is None:
            self._send_error("chat turn was not found", status=404)
            return
        last_event_id = self.headers.get("Last-Event-ID")
        query = parse_qs(urlparse(self.path).query)
        if not last_event_id:
            last_event_id = (query.get("after") or [""])[0] or None
        awaiting_terminal = bool(last_event_id) and query.get("recover") == ["terminal"]
        if str(last_event_id or "0") != "0":
            self.server.chat_store.update_turn(
                session_id,
                turn_id,
                sse_reconnect_count=int(initial_turn.get("sse_reconnect_count") or 0) + 1,
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        for key, value in chat_cors_response_headers(self._cors_origin).items():
            self.send_header(key, value)
        if not send_http_response(self):
            return
        cursor = str(last_event_id or "0")
        heartbeat_at = checked_at = time.monotonic()
        turn = initial_turn
        terminal_sent = False
        recovered_terminal = initial_turn.get("status") in TERMINAL_EVENT_BY_TURN_STATE
        try:
            while True:
                terminal_kind = TERMINAL_EVENT_BY_TURN_STATE.get(turn.get("status"))
                # Failure status can precede its event. Sample the exact local worker
                # before reading the suffix: it may append and exit during that read.
                draining = (
                    terminal_kind is not None and not terminal_sent
                    and self.server.runtime_controller.owns_turn_worker(session_id, turn_id)
                )
                events = store.events_after(
                    session_id, turn_id, cursor, terminal_kind=terminal_kind, awaiting_terminal=awaiting_terminal,
                )
                if draining and not events:
                    recovered_terminal = False  # Allow orphan recovery after a failed append.
                elif terminal_kind and not events and not recovered_terminal:
                    recovered_terminal = True
                    self.server.runtime_controller.recover_exited_turn(session_id, turn_id)
                    events = store.events_after(
                        session_id, turn_id, cursor, terminal_kind=terminal_kind, awaiting_terminal=awaiting_terminal,
                    )
                for event in events:
                    cursor = str(event["event_id"])
                    event = public_activity_event(event)
                    if event["kind"] == "turn.completed":
                        event = project_native_terminal_feedback(event, turn, session_id, turn_id,
                            store=self.server.chat_store, controller=self.server.runtime_controller)
                    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
                    self.wfile.write(
                        f"id: {cursor}\nevent: {event['kind']}\ndata: {data}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    terminal_sent = terminal_sent or event["kind"] in TERMINAL_EVENT_KINDS
                    if awaiting_terminal and terminal_sent:
                        self.close_connection = True
                        return
                if terminal_kind and not draining and not events:
                    self.close_connection = True
                    break
                # Tail events every tick. A quiet stream need not fetch the whole
                # Turn 20 times per second. Bound reuse even on coarse filesystems.
                current = store._event_revision(path)
                if (current is None or current != revision or time.monotonic() - checked_at >= 1
                        or any(event["kind"] in TERMINAL_EVENT_KINDS for event in events)):
                    revision, checked_at = current, time.monotonic()
                    turn = store.load_turn(session_id, turn_id)
                    if turn is None:
                        self.close_connection = True
                        break
                if not terminal_sent and time.monotonic() - heartbeat_at >= 15.0:
                    heartbeat = json.dumps({"kind": "heartbeat", "created_at": time.time()})
                    self.wfile.write(f"event: heartbeat\ndata: {heartbeat}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    heartbeat_at = time.monotonic()
                time.sleep(0.05)
        except OSError as exc:
            if is_client_disconnect_error(exc):
                self.close_connection = True
                return
            raise

    def _steer_turn(self, session_id: str, turn_id: str) -> None:
        try:
            local = is_loopback_host(str(self.server.server_address[0]))
            body = self._read_json(max_bytes=CHAT_TURN_MAX_BODY_BYTES if local else CHAT_JSON_MAX_BYTES)
            message, ingress_id, attachments = ingress_common.steering_turn_input(body, local=local)
            controller = self.server.runtime_controller
            steer = controller.steer_active_turn
            from ..capabilities.native_chat.queued_admission import steer_web_turn, steering_message_id
            if local:
                def disconnected() -> bool:
                    readable, _, _ = select.select([self.connection], [], [], 0)
                    return bool(readable) and not self.connection.recv(1, socket.MSG_PEEK)

                controller.wait_for_web_steering_start(session_id, turn_id, ingress_id, disconnected=disconnected)
                steer = partial(steer_web_turn, controller)
            turn, created = steer(
                session_id=session_id, expected_turn_id=turn_id,
                client_ingress_id=ingress_id, message=message,
                **({"attachments": attachments} if attachments else {}),
            )
        except KeyError:
            self._send_error("chat session was not found", status=404)
            return
        except ValueError as exc:
            self._send_error(str(exc), status=400)
            return
        except CodexChatAgentError as exc:
            self._send_error(str(exc), status=424, error_code=exc.error_code, gate=exc.gate)
            return
        except (RuntimeError, OSError) as exc:
            code = str(exc) if isinstance(exc, RuntimeError) else "live_steering_delivery_unresolved"
            not_delivered = code in STEERING_NOT_DELIVERED_CODES
            self._send_error(
                "本轮追加指令未送达。请检查当前回合与执行器，条件恢复后可重试原文。" if not_delivered
                else "本轮追加指令未确认接收。请保留草稿并检查当前状态。",
                status=409, error_code=code,
                delivery_state="not_delivered" if not_delivered else "unresolved",
            )
            return
        self._send_json({
            "ok": True, "schema_version": "loopx_chat_turn_steer_v1", "status": "delivered",
            "session_id": session_id, "turn_id": turn["turn_id"], "created": created,
            "client_ingress_id": ingress_id, "message_id": steering_message_id(ingress_id),
        })

    def _interrupt_turn(self, session_id: str, turn_id: str) -> None:
        try:
            turn = self.server.runtime_controller.interrupt_turn(session_id=session_id, turn_id=turn_id)
        except KeyError:
            self._send_error("chat turn was not found", status=404)
            return
        except CodexChatAgentError as exc:
            self._send_error(str(exc), status=424, error_code=exc.error_code, gate=exc.gate)
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_turn_interrupt_v1",
                "session_id": session_id,
                "turn_id": turn_id,
                "status": turn["status"],
            }
        )


    def _resume_session(self, session_id: str) -> None:
        try:
            session = self.server.chat_store.load_session(session_id)
            if session is None:
                raise KeyError("chat session was not found")
            context = self._session_context(session)
            objective = str(context["objective"] or context["title"])
            restored = self.server.runtime_controller.resume_session(
                session_id=session_id,
                work_dir=cast(Path, context["project"]),
                objective=objective,
            )
        except KeyError:
            self._send_error("chat session was not found", status=404)
            return
        except CodexChatAgentError as exc:
            self._send_error(str(exc), status=424, error_code=exc.error_code, gate=exc.gate)
            return
        except ChatTurnAcceptanceUnavailableError:
            raise
        except Exception as exc:  # noqa: BLE001 - compact local validation error.
            self._send_error(str(exc), status=424, error_code="resume_failed")
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_session_resume_v1",
                "session": self.server.chat_store.public_session(restored),
            }
        )

    def _todo(self, *, apply: bool) -> None:
        try:
            body = self._read_json()
            base_fields = {"goal_id", "text", "role", "priority", "claimed_by", "resume_when", "unblocks_todo_id"}
            allowed = base_fields | {"preview_id"} if apply else base_fields
            if set(body) - allowed:
                raise ValueError("unknown Todo review field")
            goal_id = _compact_text(body.get("goal_id"), limit=160)
            text = str(body.get("text") or "")
            if not goal_id:
                raise ValueError("goal_id is required")
            role = _compact_text(body.get("role"), limit=20) or "agent"
            if role not in {"agent", "user"}:
                raise ValueError("role must be agent or user")
            priority = _compact_text(body.get("priority"), limit=20) or None
            claimed_by = _compact_text(body.get("claimed_by"), limit=120) or None
            resume_when = _compact_text(body.get("resume_when"), limit=240) or None
            unblocks_todo_id = _compact_text(body.get("unblocks_todo_id"), limit=120) or None
            self._registry_and_goal(goal_id)
            payload = review_todo_create(
                self.server, goal_id=goal_id, text=text,
                role=role, priority=priority, claimed_by=claimed_by,
                resume_when=resume_when, unblocks_todo_id=unblocks_todo_id,
                preview_id=str(body.get("preview_id") or "") if apply else None,
            )
        except TodoReviewPreviewConflict as exc:
            self._send_error(str(exc), status=409, todo_receipt=exc.receipt)
            return
        except ValueError as exc:
            self._send_error(str(exc), status=400)
            return
        except Exception:
            self._send_error("Todo review could not be completed.", status=400)
            return
        self._send_json(payload)

    def _goal_suggestions(self, goal_id: str, *, execute: bool) -> None:
        from urllib.parse import unquote
        from ..control_plane.work_items.suggestions_runtime import execute_goal_suggestions

        resolved_goal_id = unquote(goal_id).strip()
        if not resolved_goal_id:
            return self._send_error("goal_id is required", status=400)
        if execute:
            if not is_loopback_host(str(self.server.server_address[0])):
                return self._send_error("Suggestion mutations require a loopback server.", status=403, error_code="loopback_required")
            if self.headers.get_all("X-LoopX-Local-Owner", []) != ["1"]:
                return self._send_error("Owner access required for suggestion mutations.", status=403, error_code="owner_required")
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        runtime_root_arg = str(self.server.runtime_root_override) if self.server.runtime_root_override is not None else None
        try:
            self._registry_and_goal(resolved_goal_id)
            if not execute:
                receipt_vals = query.get("receipt_operation_id")
                receipt_op = receipt_vals[0] if receipt_vals else None
                payload = execute_goal_suggestions(
                    registry_path=self.server.registry_path, runtime_root_override=runtime_root_arg, goal_id=resolved_goal_id,
                    operation="receipt" if receipt_op else "inspect", parameters={"receipt_operation_id": receipt_op} if receipt_op else None,
                )
                return self._send_json(payload, status=200 if payload.get("ok") is True else 409)
            body = self._read_json()
            op = str(body.pop("operation", "decide"))
            if op not in {"propose", "decide"}:
                return self._send_error("operation must be propose or decide", status=400)
            dry_run = body.pop("dry_run", False) is True
            sync_global = (self.server.runtime_root_override is None) and (body.pop("no_global_sync", False) is not True)
            payload = execute_goal_suggestions(
                registry_path=self.server.registry_path, runtime_root_override=runtime_root_arg, goal_id=resolved_goal_id,
                operation=op, parameters=body, dry_run=dry_run, sync_global=sync_global,
            )
            return self._send_json(payload, status=200 if payload.get("ok") is True else 409)
        except ValueError as exc:
            return self._send_error(str(exc), status=400)

    def _goal_todo_supervise(self, goal_id: str, *, execute: bool) -> None:
        from urllib.parse import unquote
        from ..control_plane.todos.supervise import execute_goal_todo_supervise, plan_goal_todo_supervise

        resolved_goal_id = unquote(goal_id).strip()
        if not resolved_goal_id:
            return self._send_error("goal_id is required", status=400)
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        if execute:
            if not is_loopback_host(str(self.server.server_address[0])):
                return self._send_error("Todo supervise execution requires a loopback server.", status=403, error_code="loopback_required")
            owner = self.headers.get_all("X-LoopX-Local-Owner", []) == ["1"]
            if not owner:
                return self._send_error("Owner access required for todo supervise execution.", status=403, error_code="owner_required")
            try:
                body = self._read_json()
            except ValueError as exc:
                return self._send_error(str(exc), status=400)
            if body.get("read_only") is True or query.get("read_only") == ["true"]:
                return self._send_error("Read-only callers cannot execute todo supervise.", status=403, error_code="read_only")
            actor_agent_id = _compact_text(body.get("agent_id"), limit=120) or None
        else:
            actor_agent_id = None
        runtime_root_arg = (
            str(self.server.runtime_root_override)
            if self.server.runtime_root_override is not None
            else None
        )
        try:
            self._registry_and_goal(resolved_goal_id)
            if execute:
                payload = execute_goal_todo_supervise(
                    registry_path=self.server.registry_path,
                    goal_id=resolved_goal_id,
                    runtime_root_arg=runtime_root_arg,
                    actor_agent_id=actor_agent_id,
                )
            else:
                payload = plan_goal_todo_supervise(
                    registry_path=self.server.registry_path,
                    goal_id=resolved_goal_id,
                    runtime_root_arg=runtime_root_arg,
                )
        except ValueError as exc:
            return self._send_error(str(exc), status=400)
        except Exception as exc:  # noqa: BLE001
            return self._send_error(str(exc) or "Todo supervise failed.", status=500)
        self._send_json(payload, status=200 if payload.get("ok") else 409)

    def _goal_channel_extension_ready(self) -> str | None:
        try:
            registry = load_registry(self.server.registry_path)
            runtime_root = resolve_runtime_root(
                registry,
                self.server.runtime_root_override,
                registry_path=self.server.registry_path,
            )
            resolve_extension_activation(
                LARK_EXTENSION_ID,
                state_file=default_extension_state_file(runtime_root),
                required_permissions=(LARK_GOAL_CHANNEL_PERMISSION,),
            )
        except Exception:
            return "install, enable, and doctor the bundled LoopX Lark extension"
        return None

    def _goal_channel_targets(self) -> None:
        try:
            packet = list_goal_channel_targets(target_path=self._goal_channel_target_path())
        except Exception:
            self._send_error("Goal Channel targets could not be listed.", status=400)
            return
        details = packet.get("details")
        items = details.get("items") if isinstance(details, dict) else None
        self._send_json({"ok": True, "targets": items if isinstance(items, list) else []})

    def _send_goal_channel_packet(self, packet: dict[str, Any], default_error: str) -> None:
        if not packet.get("ok"):
            packet["error"] = _compact_text(packet.get("public_summary") or packet.get("blocker") or default_error)
        self._send_json(packet, status=200 if packet.get("ok") else 400)

    def _goal_channel_setup(self) -> None:
        try:
            body = self._read_json()
            if set(body) - {"goal_id", "target", "execute", "notifications_only"}:
                raise ValueError("unknown Goal Channel setup field")
            if "notifications_only" in body and not isinstance(body["notifications_only"], bool):
                raise ValueError("notifications_only must be a boolean")
            goal_id = _compact_text(body.get("goal_id"), limit=160)
            target_name = _compact_text(body.get("target"), limit=120)
            execute = body.get("execute") is True
            if not goal_id or not target_name:
                raise ValueError("goal_id and target are required")
            source_registry, binding_path = self._goal_channel_context(goal_id)
            extension_blocker = self._goal_channel_extension_ready()
            if extension_blocker is not None:
                self._send_error(extension_blocker, status=400, error_code="extension_unavailable")
                return
            provider_target = goal_channel_target_for_name(
                read_goal_channel_targets(self._goal_channel_target_path()),
                target_name,
            )
            if provider_target is None:
                self._send_error("configure the named shared provider target first", status=400, error_code="provider_target_missing")
                return
            packet = setup_lark_goal_channel(
                registry=source_registry,
                registry_path=self.server.registry_path,
                goal_id=goal_id,
                binding_path=binding_path,
                target_name=target_name,
                provider_target=provider_target,
                notifications_only=body.get("notifications_only", False),
                execute=execute,
            )
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_goal_channel_setup")
            return
        except Exception:
            self._send_error("the Goal Channel operation failed before a verified provider receipt", status=400, error_code="provider_api_failed")
            return
        self._send_goal_channel_packet(packet, "Goal Channel setup failed")

    def _goal_channel_configure(self) -> None:
        try:
            body = self._read_json()
            if set(body) - {"goal_id", "auto_notify_human_gates", "auto_notify_blocked_notices"}:
                raise ValueError("unknown Goal Channel configure field")
            goal_id = _compact_text(body.get("goal_id"), limit=160)
            auto_notify = body.get("auto_notify_human_gates")
            blocked_notify = body.get("auto_notify_blocked_notices")
            if (
                not goal_id
                or (isinstance(auto_notify, bool) == isinstance(blocked_notify, bool))
                or (auto_notify is not None and not isinstance(auto_notify, bool))
                or (blocked_notify is not None and not isinstance(blocked_notify, bool))
            ):
                raise ValueError("goal_id and exactly one boolean notification setting are required")
            source_registry, binding_path = self._goal_channel_context(goal_id)
            if auto_notify is True or blocked_notify is True:
                extension_blocker = self._goal_channel_extension_ready()
                if extension_blocker is not None:
                    self._send_error(extension_blocker, status=400, error_code="extension_unavailable")
                    return
            packet = configure_lark_goal_channel_automation(
                registry=source_registry,
                goal_id=goal_id,
                binding_path=binding_path,
                human_gate_auto_notify=auto_notify if isinstance(auto_notify, bool) else None,
                blocked_notice_auto_notify=blocked_notify if isinstance(blocked_notify, bool) else None,
                execute=True,
            )
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_goal_channel_configure")
            return
        except Exception:
            self._send_error("the Goal Channel automation setting could not be updated", status=400, error_code="provider_api_failed")
            return
        self._send_goal_channel_packet(packet, "Goal Channel configure failed")

    def _project_collaboration(self, session_id=None, *, apply=False):
        from ..capabilities.native_chat.conversation_bindings import OriginalConversationRequests
        try:
            service = OriginalConversationRequests(self.server.runtime_controller)
            if not apply:
                query = parse_qs(urlparse(self.path).query)
                return self._send_json(service.management_view(session_id, search=str(query.get("search", [""])[0])[:200], cursor=query.get("cursor", [None])[0]))
            body = self._read_json(max_bytes=128000)
            if session_id is not None:
                if set(body) - {"grant", "execute", "requester", "parent_request_id", "recipient", "source_id", "expected_policy_sha256"}:
                    raise ValueError("unsupported original conversation grant fields")
                return self._send_json(service.configure(session_id, body))
            if Path(str(body.pop("coordination_runtime_root", ""))).resolve() != service.root.resolve():
                raise ValueError("Chat service belongs to another coordination runtime")
            operation = body.pop("operation", None)
            common = {"requester", "parent_request_id"}
            if operation == "discover" and set(body) == common:
                return self._send_json(service.discover(body["requester"], body["parent_request_id"]))
            if operation == "request" and set(body) == common | {"recipient", "operation_id", "brief"}:
                return self._send_json(service.publish(body), status=202)
            if operation == "control" and set(body) == {"requester", "recipient", "request_id", "control", "parameters"}:
                return self._send_json(service.control(body))
            review_fields = {"requester", "todo_id", "bundle_sha256"}
            if operation == "deliver_report_review" and set(body) in (review_fields, review_fields | {"cadence_window"}):
                from ..capabilities.periodic_report.review import deliver_report_review

                if not is_loopback_host(str(self.server.server_address[0])):
                    return self._send_error("Steward report delivery requires a loopback Chat server.", status=403)
                controller = self.server.runtime_controller
                try:
                    return self._send_json(deliver_report_review(registry_path=controller.registry_path,
                        runtime_root=service.root, session_store=controller.store,
                        bindings=controller.project_contexts.conversation_bindings, **body))
                except OSError:
                    return self._send_error("The Steward report could not be published", status=409,
                                            delivery_state="unresolved")
            raise ValueError("unsupported original conversation collaboration request")
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            self._send_error(str(exc), status=409, delivery_state="unresolved")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/chat/report-review-destination":
            return self._report_review_destination()
        parts = path.strip("/").split("/")
        if self._dispatch_result_file_read(path):
            return
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "collaboration":
            return self._project_collaboration(parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "goals"] and parts[4] == "todo-supervise":
            with effect_runtime_request_scope():
                return self._goal_todo_supervise(parts[3], execute=False)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "goals"] and parts[4] == "suggestions":
            with effect_runtime_request_scope():
                return self._goal_suggestions(parts[3], execute=False)
        if path == DEFAULT_EXTENSION_PRESENTATION_SURFACES_PATH:
            return self._handle_extension_presentation_surfaces()
        if path == DEFAULT_EXTENSION_PROJECTION_PATH:
            return self._handle_extension_projection(parse_qs(urlparse(self.path).query))
        if path == DEFAULT_PERIODIC_REPORT_INDEX_PATH:
            return self._handle_periodic_report_index(parse_qs(urlparse(self.path).query, keep_blank_values=True))
        if path == DEFAULT_PERIODIC_REPORT_PROJECTION_PATH:
            return self._handle_periodic_report_projection(parse_qs(urlparse(self.path).query, keep_blank_values=True))
        if path == DEFAULT_REVIEW_MATERIAL_PATH:
            return self._handle_review_material(parse_qs(urlparse(self.path).query, keep_blank_values=True))
        if self._dispatch_zcode_goal(path):
            return
        if path == "/api/chat/projects":
            contexts = self.server.runtime_controller.project_contexts.available()
            roots = [Path(context["workspace_path"]) for context in contexts]
            service = getattr(self.server, "action_service", None)
            labels = goal_workspace_labels(roots)
            if service is not None:
                try:
                    labels = service.workspace_labels()
                except (OSError, ValueError):
                    # Granted project workspaces never depend on the Goal
                    # registry. An unreadable registry only loses naming that
                    # tells these roots apart from registered Goal directories;
                    # Goal preview and apply still refuse it on their own.
                    pass
            # The same roots admit Goal creation; their creation reference lets
            # the Goal form offer them by the name a review will show.
            self._send_json({"ok": True, "projects": [
                {"project_ref": context["project_ref"], "title": labels.get(root, root.name),
                 "grant": context["grant"], "goal_workspace_ref": goal_workspace_ref(root)}
                for context, root in zip(contexts, roots)
            ]})
            return
        if path == "/healthz":
            self._send_json({"ok": True})
            return
        if path == "/api/attached-sessions":
            # Read-only list of the external-session bindings the registry
            # accepts (host, session id, Goal, Agent) plus Core-owned managed
            # upstream session IDs so local session scanners suppress them from
            # ordinary chat lists and never auto-import/dual-write them.
            try:
                goals = registry_goals(load_registry(self.server.registry_path))
            except (OSError, ValueError):
                goals = []
            managed_upstream: list[dict[str, str | None]] = []
            managed_upstream_complete = True

            def _mark_incomplete(_path: Path, _exc: Exception) -> None:
                nonlocal managed_upstream_complete
                managed_upstream_complete = False

            try:
                for _, row in self.server.chat_store.iter_session_metadata(on_error=_mark_incomplete):
                    if row.get("status") == "closed":
                        continue
                    if row.get("session_mode") != "managed_runtime":
                        continue
                    upstream = str(row.get("upstream_thread_id") or "").strip()
                    if not upstream:
                        continue
                    managed_upstream.append(
                        {
                            "session_id": upstream,
                            "core_session_id": str(row.get("session_id") or ""),
                            "goal_id": str(row.get("goal_id") or "") or None,
                            "managed_agent_id": str(row.get("managed_agent_id") or "") or None,
                            "executor_endpoint_id": str(row.get("executor_endpoint_id") or row.get("agent_id") or "") or None,
                            "adapter_kind": str(row.get("adapter_kind") or "") or None,
                        }
                    )
            except (OSError, ValueError):
                managed_upstream = []
                managed_upstream_complete = False
            self._send_json(
                {
                    "ok": True,
                    "bindings": list_attached_session_bindings(goals),
                    "managed_upstream_sessions": managed_upstream,
                    "managed_upstream_complete": managed_upstream_complete,
                }
            )
            return
        if path == CHAT_READINESS_PATH:
            # Readiness pairs the frontend with this loaded service artifact.
            # Model/provider availability and original-conversation grants are
            # separate fresh reads, never prerequisites for this cheap probe.
            self._send_json({"ok": True, "schema_version": "loopx_chat_readiness_v1",
                "state": "ready", "runtime_identity": self.server.runtime_identity,
                **({"scan_roots_file": self.server.scan_roots_file} if getattr(self.server, "scan_roots_file", None) else {})})
            return
        if path == CHAT_CAPABILITIES_PATH:
            # The channel and adapter rows share one fresh endpoint observation;
            # separate requests and execution retain their own discovery.
            adapters = self.server.runtime_controller.capabilities()
            host_container = _compact_text(self.headers.get("X-LoopX-Host-Container"), limit=40) or None
            manager, adapters = manager_capabilities_with_steward_projection(
                self.server.runtime_controller, self.server.chat_store,
                endpoint_capabilities=adapters, host_container=host_container,
            )
            capabilities = {
                "ok": True,
                "schema_version": "loopx_chat_capabilities_v1",
                "manager": manager,
                "runtime_identity": self.server.runtime_identity,
                "agent_backend": "multi_adapter",
                "sandbox": "read-only",
                "approval_policy": "never",
                "todo_write": "preview_locked",
                "goal_id": self.server.selected_goal_id,
                "streaming": True,
                "resume": True,
                "interrupt": True,
                "typed_actions": True,
                "attached_session_broker": True,
                "action_kinds": sorted(ACTION_KINDS),
                "adapters": adapters,
                "lark_cli": self.server.lark_cli_resolution.public_snapshot(),
            }
            add_goal_subagent_capability(capabilities, server=self.server)
            self._send_json(capabilities)
            return
        if path == "/api/chat/managed-subscriptions":
            from ..capabilities.native_chat.managed_subscription import available_slots
            self._send_json({"ok": True, "slots": available_slots(self.server.runtime_controller)})
            return
        if path == CHAT_ENDPOINTS_PATH:
            return self._send_json(
                {
                    "ok": True,
                    "schema_version": "loopx_chat_endpoint_list_v1",
                    "endpoints": self.server.runtime_controller.capabilities(),
                }
            )
        get_dispatch: dict[str, Callable[[], None]] = {
            background_api.BACKGROUND_SERVICES_PATH: self._background_services_read,
            "/api/chat/request-inventory": self._request_inventory_read,
            GOAL_SOURCE_LINKS_PATH: self._goal_source_links,
            GOAL_SOURCE_STRATEGIES_PATH: self._goal_source_strategies,
            GOAL_SOURCE_DOCUMENT_PATH: self._goal_source_document,
            GOAL_SOURCE_EXECUTION_PATH: self._goal_source_execution,
            **self._todo_get_routes(),
            "/api/chat/completed-todos": self._completed_todos,
            "/api/chat/explore-results": self._explore_results,
            RESEARCH_ANALYSIS_PATH: self._research_analysis_read,
            RESEARCH_ANALYSIS_PATH + "/citation": self._research_analysis_read,
            RESEARCH_ANALYSIS_PATH + "/usage-turn": self._research_analysis_read,
            CHAT_SESSIONS_PATH: self._list_sessions,
            CHAT_ACTIONS_PATH: self._action_list,
            CHAT_GOAL_CONTEXTS_PATH: self._goal_contexts,
            CHAT_LARK_APPS_PATH: self._lark_apps,
            CHAT_LARK_CHATS_PATH: self._lark_chats,
            CHAT_LARK_CONNECTIONS_PATH: self._lark_connections,
            PRIVATE_CONVERSATIONS_PATH: self._private_conversations,
            "/api/chat/app-steward": self._app_steward,
            CHAT_GOAL_CHANNEL_TARGETS_PATH: self._goal_channel_targets,
            **self._configuration_get_routes(),
            DEFAULT_CHAT_STATUS_PATH: self._status,
            "/api/chat/status": self._chat_status,
            "/api/chat/agent-decision": self._agent_decision,
            "/api/chat/delivery-review": self._delivery_review,
            "/api/chat/goal-acceptance": self._goal_acceptance_inspect,
            SSH_HOST_CATALOG_PATH: self._ssh_hosts,
        }
        if path in get_dispatch:
            with effect_runtime_request_scope():
                return get_dispatch[path]()
        if self._dispatch_goal_result_read(path):
            return
        if len(parts) == 5 and parts[:4] == ["api", "chat", "lark", "app-setups"]:
            return self._lark_setup_snapshot(parts[4])
        if len(parts) == 3 and parts[:2] == ["api", "actions"]:
            return self._action_snapshot(parts[2])
        with effect_runtime_request_scope():
            if self._dispatch_chat_queue(path, apply=False):
                return
            if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "native-turn":
                return self._managed_native_turn(parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "oar-status":
            return self._session_oar_status(parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "loopx":
            return handle_loopx_request(self, parts[3])
        if len(parts) == 6 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "uploads":
            return self._download_steward_upload(parts[3], parts[5])
        if len(parts) == 4 and parts[:3] == ["api", "chat", "sessions"]:
            return self._session_snapshot(parts[3])
        if len(parts) == 7 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "turns" and parts[6] == "events":
            return self._turn_events(parts[3], parts[5])
        if path == "/":
            self.send_response(302)
            self.send_header("Location", DEFAULT_CHAT_PATH)
            send_http_response(self)
            return
        if path == "/chat" or path.startswith("/chat/"):
            return self._serve_asset(path)
        self._send_error("unknown path", status=404)

    @effect_runtime_request_scope()
    def do_POST(self) -> None:
        try:
            self._dispatch_post()
        except ChatTurnAcceptanceUnavailableError:
            self._send_error("Chat worker is switching. Retry this request.", status=503)

    def _dispatch_post(self) -> None:
        if not self._require_loopback_origin():
            return
        path = urlparse(self.path).path
        parts = path.strip("/").split("/")
        if path == "/api/chat/collaboration":
            return self._project_collaboration(apply=True)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "report-reviews"] and parts[4] == "feedback":
            return self._send_report_feedback(parts[3])
        if self._dispatch_chat_queue(path, apply=True):
            return
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "collaboration":
            return self._project_collaboration(parts[3], apply=True)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "goals"] and parts[4] == "todo-supervise":
            return self._goal_todo_supervise(parts[3], execute=True)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "goals"] and parts[4] == "suggestions":
            return self._goal_suggestions(parts[3], execute=True)
        if self._dispatch_zcode_goal(path, apply=True):
            return
        post_dispatch: dict[str, Callable[[], None]] = {
            background_api.BACKGROUND_SERVICES_PATH: self._background_services_recheck,
            GOAL_SOURCE_LINKS_PATH: self._goal_source_links,
            RESEARCH_ANALYSIS_PATH: self._research_analysis_write,
            RESEARCH_ANALYSIS_PATH + "/cancel": self._research_analysis_write,
            CHAT_SESSIONS_PATH: self._create_session,
            CHAT_GOAL_AGENTS_PATH: lambda: handle_register_goal_agent(self),
            CHAT_AGENT_MODEL_OPTIONS_PATH: self._agent_model_options,
            CHAT_ATTACH_SESSION_PATH: self._attach_session,
            CHAT_PROJECTION_MESSAGES_PATH: self._record_projection_exchange,
            CHAT_ACTION_PREVIEW_PATH: self._action_preview,
            "/api/chat/goal-acceptance": self._goal_acceptance_update,
            "/api/chat/todo/handoff": lambda: self._todo_handoff(post=True),
            CHAT_TODO_DRY_RUN_PATH: lambda: self._todo(apply=False),
            CHAT_TODO_APPLY_PATH: lambda: self._todo(apply=True),
            DEFAULT_REWARD_DRY_RUN_PATH: self._handle_reward_dry_run,
            DEFAULT_REWARD_APPEND_PATH: self._handle_reward_append,
            DEFAULT_CONFIGURE_GOAL_DRY_RUN_PATH: self._handle_configure_goal_dry_run,
            DEFAULT_CONFIGURE_GOAL_APPLY_PATH: self._handle_configure_goal_apply,
            CHAT_GOAL_CHANNEL_SETUP_PATH: self._goal_channel_setup,
            CHAT_GOAL_CHANNEL_CONFIGURE_PATH: self._goal_channel_configure,
            CHAT_LARK_APP_SETUPS_PATH: self._lark_setup_start,
            CHAT_LARK_CONNECTIONS_PATH: self._lark_connect,
            "/api/chat/lark/material-review/read": self._lark_material_read,
            PRIVATE_CONVERSATIONS_PATH: self._private_conversation_connect,
            "/api/chat/app-steward": self._select_app_steward,
            PRIVATE_CONVERSATIONS_PATH + "/agent-targets": self._private_conversation_agent_target,
            PRIVATE_CONVERSATIONS_PATH + "/owner-notifications": self._private_conversation_owner_notifications,
            PRIVATE_CONVERSATIONS_PATH + "/managed-steward": self._private_conversation_managed_steward,
            PRIVATE_CONVERSATIONS_PATH + "/managed-steward/monitor": self._private_conversation_steward_monitor,
            PRIVATE_CONVERSATIONS_PATH + "/managed-steward/report": self._private_conversation_steward_report,
            **self._configuration_post_routes(),
            **self._ssh_source_post_routes(),
        }
        add_goal_subagent_routes(post_dispatch, handler=self)
        if path in post_dispatch:
            return post_dispatch[path]()
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "uploads":
            return self._upload_steward_file(parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "native-turn":
            return self._managed_native_turn(parts[3], execute=True)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "loopx":
            return handle_loopx_request(self, parts[3], apply=True)
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "resume":
            return self._resume_session(parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "managed-handoff":
            return handle_managed_handoff(self, parts[3])
        if len(parts) == 5 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "model-settings":
            return self._configure_session_model(parts[3])
        if len(parts) == 4 and parts[:2] == ["api", "actions"] and parts[3] in {"apply", "cancel", "regenerate", "reject", "defer"}:
            if parts[3] == "apply":
                return self._action_apply(parts[2])
            if parts[3] == "cancel":
                return self._action_cancel(parts[2])
            return self._action_transition(parts[2], parts[3])
        prefix = f"{CHAT_SESSIONS_PATH}/"
        if path.startswith(prefix) and path.endswith("/turns"):
            session_id = path[len(prefix) : -len("/turns")].strip("/")
            return self._session_turn(session_id)
        if len(parts) == 7 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "turns" and parts[6] == "steer":
            return self._steer_turn(parts[3], parts[5])
        if len(parts) == 7 and parts[:3] == ["api", "chat", "sessions"] and parts[4] == "turns" and parts[6] == "interrupt":
            return self._interrupt_turn(parts[3], parts[5])
        self._send_error("unknown path", status=404)

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for key, value in chat_cors_response_headers(self._cors_origin).items():
            self.send_header(key, value)
        send_http_response(self)

    def do_DELETE(self) -> None:
        if not self._require_loopback_origin():
            return
        path = urlparse(self.path).path
        setup_parts = path.strip("/").split("/")
        if len(setup_parts) == 5 and setup_parts[:4] == ["api", "chat", "lark", "app-setups"]:
            return self._lark_setup_cancel(setup_parts[4])
        if path == CHAT_LARK_CONNECTIONS_PATH:
            return self._lark_disconnect()
        if path == PRIVATE_CONVERSATIONS_PATH:
            return self._private_conversation_disconnect()
        prefix = f"{CHAT_SESSIONS_PATH}/"
        if not path.startswith(prefix):
            return self._send_error("unknown path", status=404)
        session_id = path[len(prefix) :].strip("/")
        self._close_session(session_id)

    def log_message(self, format: str, *args: object) -> None:
        if self.server.verbose:
            super().log_message(format, *args)


def serve_chat(
    *,
    registry_path: Path | None = None,
    runtime_root_override: str | Path | None = None,
    scan_roots: list[Path] | None = None,
    scan_roots_file: Path | None = None,
    limit: int = 20,
    host: str = DEFAULT_CHAT_HOST,
    port: int = DEFAULT_CHAT_PORT,
    goal_id: str | None = None,
    codex_bin: str = "codex",
    claude_bin: str = "claude",
    kiro_cli_bin: str = KIRO_CLI_BIN,
    lark_cli_bin: str | None = None,
    startup_timeout_sec: float | None = None,
    idle_timeout_sec: float | None = None,
    hard_timeout_sec: float | None = None,
    assets_dir: Path | None = None,
    open_browser: bool = False,
    verbose: bool = False,
    enable_goal_subagent_configuration: bool = False,
    enable_reward_write_api: bool = False,
    enable_control_plane_write_api: bool = False,
    project_workspace_grant: str = "workspace_write",
    project_filesystem_scope: str = "host_default",
    private_reactions: bool = True,
    external_conversation_factories: tuple[Callable[[ChatHTTPServer], object], ...] = (),
) -> None:
    if not is_loopback_host(host):
        raise ValueError("loopx chat requires a loopback --host such as 127.0.0.1")
    resolved_assets = (assets_dir or default_chat_assets_dir()).expanduser().resolve()
    if assets_dir is None:
        from ..presentation.chat_bundle import runtime_source_root, validate_bundle
        validate_bundle(
            resolved_assets,
            source_root=runtime_source_root(Path(__file__).resolve().parents[2]),
        )
    if not (resolved_assets / "index.html").is_file():
        raise FileNotFoundError("LoopX Chat web assets are unavailable; reinstall LoopX or rebuild the chat bundle")
    resolved_registry_path = registry_path or (Path.home() / ".loopx" / "registry.json")
    resolved_runtime_root_override = str(runtime_root_override) if runtime_root_override else None
    resolved_scan_roots = scan_roots if scan_roots is not None else [Path.cwd()]
    # Startup needs routing metadata only. Source-session Goals may use named
    # settings owners; generic status/turn paths retain their profile refusal.
    from ..control_plane.projects.registry_codec import load_project_registry
    registry = load_project_registry(resolved_registry_path) if resolved_registry_path.exists() else {}
    runtime_root = resolve_runtime_root(
        registry,
        resolved_runtime_root_override,
        registry_path=resolved_registry_path,
    )
    lark_cli_resolution = resolve_lark_cli_for_runtime(
        runtime_root=runtime_root,
        explicit=lark_cli_bin,
    )
    from ..hosts.chat_generation import WORKER_FD, serve_generation
    worker_fd = os.environ.pop(WORKER_FD, None)
    server = ChatHTTPServer((host, port), ChatRequestHandler, bind_and_activate=worker_fd is None)
    if worker_fd is not None:
        server.server_name, server.server_port = host, port
    server.registry_path = resolved_registry_path
    server.runtime_root = runtime_root
    # Account policy follows the registry's native owner. A separate Chat
    # history directory must not silently create another account policy.
    account_runtime_root = (
        resolve_runtime_root(registry, registry_path=resolved_registry_path)
        if registry.get("common_runtime_root") else runtime_root
    )
    server.codex_account_service = CodexAccountService(account_runtime_root, start_observer=False)
    server.runtime_root_override = resolved_runtime_root_override
    server.scan_roots = resolved_scan_roots
    server.limit = limit
    server.selected_goal_id = goal_id
    if goal_id is None:
        server.workspace_status_reader = WorkspaceStatusReader()
    server.codex_bin = codex_bin
    server.assets_dir = resolved_assets
    server.verbose = verbose
    server.ssh_config_path = None
    server.goal_subagent_configuration_enabled = (
        enable_goal_subagent_configuration
    )
    server.reward_write_enabled = enable_reward_write_api
    server.control_plane_write_enabled = enable_control_plane_write_api
    server.lark_cli_resolution = lark_cli_resolution
    lark_cli_cmd = lark_cli_resolution.command or "lark-cli"
    server.lark_runner = build_lark_command_runner(server.lark_cli_resolution)
    server.lark_app_setup_manager = LarkAppSetupManager(
        cli_resolution=server.lark_cli_resolution,
        profile_verifier=lambda app_ref: any(
            app.get("app_ref") == app_ref and app.get("ready") is True
            for app in list_lark_apps(runner=server.lark_runner, cli_bin=lark_cli_cmd)
        ),
    )
    server.chat_store = ChatSessionStore(runtime_root, compact_on_init=False, startup_maintenance=worker_fd is None)
    server.action_store = ChatActionStore.for_runtime(runtime_root)
    from ..presentation.request_control_api import bound_steward_inventory_scope
    from .lark_api import manager_source_scope_resolver
    manager_scope = manager_source_scope_resolver(server,
        registry_path=resolved_registry_path, executor_runtime_root=runtime_root)
    server.scan_roots_file = str(scan_roots_file.expanduser().resolve()) if scan_roots_file is not None else None
    server.runtime_controller = ChatRuntimeController(
        queue_rollover=worker_fd is not None,
        store=server.chat_store,
        registry_path=resolved_registry_path,
        project_contexts=ChatProjectContexts(
            resolved_scan_roots, workspace_grant=project_workspace_grant, filesystem_scope=project_filesystem_scope, scan_roots_file=scan_roots_file),
        manager_scope_resolver=manager_scope,
        codex_bin=codex_bin,
        claude_bin=claude_bin,
        kiro_cli_bin=kiro_cli_bin,
        startup_timeout_sec=startup_timeout_sec,
        idle_timeout_sec=idle_timeout_sec,
        hard_timeout_sec=hard_timeout_sec,
    )
    server.request_inventory_scope_resolver = bound_steward_inventory_scope(
        server.runtime_controller, manager_scope_resolver=manager_scope)
    from ..capabilities.native_chat.transports import install_conversation_transports
    install_conversation_transports(server, factories=external_conversation_factories,
        observe_group=lambda profile: observe_lark_conversation_identity(profile=profile, runner=server.lark_runner,
            cli_bin=lark_cli_cmd, audience="group"),
        observe_default=lambda profile: observe_lark_conversation_identity(profile=profile, runner=server.lark_runner,
            cli_bin=lark_cli_cmd))
    private_transport = LarkPrivateConversations(controller=server.runtime_controller, runtime_root=runtime_root,
        runner=server.lark_runner, cli_bin=lark_cli_cmd, reaction_feedback=private_reactions)

    server.lark_private_conversations = private_transport

    def _lark_snapshot() -> dict[str, object]:
        snapshot = build_lark_goal_topic_runtime_snapshot(registry_path=server.registry_path,
            runtime_root_override=server.runtime_root_override)
        snapshot["private_profiles"] = private_transport.profiles()
        return snapshot

    server.action_service = ChatActionService(
        store=server.action_store,
        registry_path=resolved_registry_path,
        chat_store=server.chat_store,
        runtime_controller=server.runtime_controller,
        workspace_roots=resolved_scan_roots,
        workspace_roots_file=scan_roots_file,
        runtime_root_override=server.runtime_root_override,
    )
    private_transport.core.actions = server.action_service
    # An admitted steward team preview is projected into the typed action store,
    # because that store is what the product surfaces list: the chat action
    # service owns it, so the channel hands the preview to that owner instead of
    # teaching the runtime a second place where cards live.
    server.runtime_controller.team_plan_projector = (
        server.action_service.project_team_plan_preview
    )
    server.lark_goal_topic_runtime = LarkGoalTopicRuntimeService(
        snapshot_provider=_lark_snapshot,
        private_conversations=private_transport,
        runtime_root=runtime_root,
        runtime_controller=server.runtime_controller,
        action_service=server.action_service,
        manager_route_reconciler=lambda route: reconcile_lark_manager_route(
            route=route,
            registry_path=server.registry_path,
            runtime_root_override=server.runtime_root_override,
            runtime_controller=server.runtime_controller,
        ),
    )
    from ..extensions.lark.manager_returns import start_return_service
    server.manager_return_service = start_return_service(
        server, server.runtime_controller.coordination_runtime_root, start_service=False
    )

    def _wake_goal_context(session: dict[str, object]) -> dict[str, object]:
        return _goal_public_context(*_load_registry_and_goal(server.registry_path, str(session["goal_id"])))

    def start_services() -> None:
        server.runtime_controller.recover_dead_execution_turns()
        server.delegation_wake_service = DelegationWakeService(
            server.runtime_controller, goal_context=_wake_goal_context
        ).start()
        # Resume confirmed creation requests via Session queue (rechecking gates).
        server.runtime_controller.resume_creation_requests()
        bindings = server.runtime_controller.project_contexts.conversation_bindings
        if bindings is not None:
            bindings.reconcile_steward_executors()
        if external_conversation_factories:
            server.conversation_transports.start(server)
        background_api.register_chat_background_services(server)
        server.background_services.start()
        server.chat_store.start_background_compaction()

    if worker_fd is None:
        url = f"http://{host}:{port}{DEFAULT_CHAT_PATH}"
        print(f"Serving LoopX Chat at {url}", flush=True)
        print(f"Agent boundary: local adapters, project grant {project_workspace_grant}, approval policy never", flush=True)
        print("Todo writes: preview-locked on loopback", flush=True)
        if enable_goal_subagent_configuration:
            print("Goal sub-agent configuration: preview-locked opt-in enabled", flush=True)
        if open_browser:
            webbrowser.open(url)
    try:
        if worker_fd is not None:
            serve_generation(server, int(worker_fd), start_services)
        else:
            start_services()
            server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping LoopX Chat", flush=True)
    finally:
        server.server_close()
