from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlparse

from ..control_plane.runtime.runtime_projection_route import (
    resolve_goal_source_runtime_route,
)
from ..extensions.lark.goal_channel import (
    default_goal_channel_binding_path,
    default_goal_channel_target_path,
    read_goal_channel_binding,
    read_goal_channel_targets,
)
from ..extensions.lark.app_setup import LarkAppSetupManager
from ..extensions.lark.cli_resolution import LarkCliResolution, LarkCliUnavailableError
from ..extensions.lark.goal_topic_connections import (
    LarkGroupChatLookupError,
    connect_lark_goal_topic,
    disconnect_lark_goal_topic,
    list_lark_apps,
    list_lark_connections,
    list_lark_group_chats,
    rebind_lark_manager_session,
)
from ..extensions.lark.goal_topic_batch import connect_lark_goal_topics
from ..extensions.lark.cli_transport import CommandRunner, default_subprocess_runner
from ..chat_agent import CodexChatAgentError
from ..chat_manager import (
    controller_runtime_root,
    manager_channel,
    manager_connection_executor_endpoint,
    manager_executor_endpoint_default,
    open_manager_session,
    steward_machine_defaults,
)
from ..chat_store import (
    CHAT_SESSION_MODE_ATTACHED,
    RESUMABLE_SESSION_STATES,
    session_live_steering_supported,
)
from ..extensions.lark.goal_channel_contracts import binding_for_goal, goal_from_registry
from ..extensions.lark.goal_channel_targets import goal_channel_target_for_name
from ..history import load_registry
from ..paths import resolve_runtime_root
from ..registry import registry_goals
from ..repository_identity import normalize_repository_identity


def manager_source_scope_resolver(
    server: Any, *, registry_path: Path, executor_runtime_root: Path,
) -> Callable[[dict[str, Any]], list[str] | None]:
    """Keep the default manager's native and legacy source routing together."""
    from ..extensions.lark.manager_routing import authorized_manager_goal_ids

    def read(session):
        controller = server.runtime_controller
        if isinstance(session.get("steward_context"), dict):
            bindings = controller.project_contexts.conversation_bindings
            if bindings is None:
                raise ValueError("Steward conversation bindings are unavailable")
            return bindings.steward_scope(session)
        if isinstance(session.get("steward_background_context"), dict) and session.get("steward_context") is None:
            bindings = controller.project_contexts.conversation_bindings
            if bindings is None:
                raise ValueError("Steward conversation bindings are unavailable")
            bg_context = session["steward_background_context"]
            binding_id = str(bg_context.get("binding_id") or "")
            if (
                session.get("goal_id") != "loopx-manager"
                or session.get("project_context") is not None
                or session.get("session_id") != f"steward.background.{binding_id}"
                or session.get("channel_id") != f"manager.external.steward.background.{binding_id}"
            ):
                raise ValueError("bound steward background audience changed")
            return list(bindings.session_context(bg_context)["context"]["goal_ids"])
        return authorized_manager_goal_ids(
            build_lark_goal_topic_runtime_snapshot(
                registry_path=server.registry_path, runtime_root_override=server.runtime_root_override,
            ), session, runtime_root=controller.coordination_runtime_root,
            registry_path=registry_path, executor_runtime_root=executor_runtime_root,
        )
    return read


def _compact_text(value: Any, *, limit: int = 600) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def _parse_lark_agent_bindings(
    body: Mapping[str, Any],
) -> dict[str, str] | None:
    raw_bindings = body.get("agent_bindings")
    if raw_bindings is None:
        return None
    if body.get("agent_id") or body.get("app_ref"):
        raise ValueError("agent_bindings cannot be combined with agent_id or app_ref")
    if not isinstance(raw_bindings, list):
        raise ValueError("agent_bindings must be a list")
    bindings: dict[str, str] = {}
    for item in raw_bindings:
        if not isinstance(item, Mapping) or set(item) != {"agent_id", "app_ref"}:
            raise ValueError("each agent binding must contain agent_id and app_ref")
        agent_id = _compact_text(item.get("agent_id"), limit=160)
        app_ref = _compact_text(item.get("app_ref"), limit=100)
        if not agent_id or not app_ref:
            raise ValueError("each agent binding requires agent_id and app_ref")
        if agent_id in bindings:
            raise ValueError("each Agent may appear only once in a batch")
        bindings[agent_id] = app_ref
    return bindings


def _connection_packet_has_committed_binding(packet: Mapping[str, Any]) -> bool:
    """Return whether an executed connection packet committed any binding."""

    if packet.get("ok") is True:
        return True
    details = packet.get("details")
    if not isinstance(details, Mapping):
        return False
    completed = details.get("completed_agent_ids")
    return isinstance(completed, list) and bool(completed)


def _default_git_runner(args: list[str]) -> dict[str, Any]:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            check=False,
            text=True, encoding="utf-8", errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"returncode": 1, "stdout": ""}
    return {"returncode": completed.returncode, "stdout": completed.stdout}


def build_goal_repository_contexts(
    *,
    registry: dict[str, Any],
    git_runner: Any = _default_git_runner,
) -> list[dict[str, Any]]:
    """Return local-API Goal repository labels without checkout paths."""

    rows: list[dict[str, Any]] = []
    for goal in registry_goals(registry):
        goal_id = str(goal.get("id") or "").strip()
        repo_text = str(goal.get("repo") or "").strip()
        if not goal_id or not repo_text:
            continue
        project = Path(repo_text).expanduser().resolve()
        remote_result = git_runner(
            ["git", "-C", str(project), "config", "--get", "remote.origin.url"]
        )
        remote = str(remote_result.get("stdout") or "").strip()
        try:
            identity = normalize_repository_identity(remote)
        except ValueError:
            identity = f"loopx:{goal_id}"
        branch_result = git_runner(
            ["git", "-C", str(project), "branch", "--show-current"]
        )
        branch = _compact_text(branch_result.get("stdout"), limit=160)
        label = (
            identity.split("/", 1)[1]
            if identity.startswith("git:") and "/" in identity
            else goal_id
        )
        rows.append(
            {
                "goal_id": goal_id,
                "repository": {
                    "branch": branch,
                    "identity": identity,
                    "label": label,
                    "read_only": True,
                },
            }
        )
    return rows


def build_lark_goal_topic_runtime_snapshot(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
) -> dict[str, Any]:
    """Load local-private App targets, per-Goal bindings, and execution context."""

    registry = load_registry(registry_path)
    runtime_root = resolve_runtime_root(
        registry,
        runtime_root_override,
        registry_path=registry_path,
    )
    target_payload = read_goal_channel_targets(
        default_goal_channel_target_path(runtime_root)
    )
    binding_payloads: dict[str, dict[str, Any]] = {}
    goal_contexts: dict[str, dict[str, str]] = {}
    for goal in registry_goals(registry):
        goal_id = str(goal.get("id") or "").strip()
        repo = str(goal.get("repo") or "").strip()
        if not goal_id or not repo:
            continue
        goal_contexts[goal_id] = {
            "work_dir": str(Path(repo).expanduser().resolve()),
            "objective": _compact_text(goal.get("objective") or goal_id, limit=600),
        }
        try:
            route = resolve_goal_source_runtime_route(
                registry_path=registry_path,
                goal_id=goal_id,
                registry=registry,
            )
            source_registry_path = Path(str(route["source_registry"]))
            if source_registry_path.parent.name != ".loopx":
                continue
            binding_payloads[goal_id] = read_goal_channel_binding(
                default_goal_channel_binding_path(source_registry_path)
            )
        except (KeyError, OSError, ValueError):
            continue
    return {
        "target_payload": target_payload,
        "binding_payloads": binding_payloads,
        "goal_contexts": goal_contexts,
    }


def reconcile_lark_manager_route(
    *,
    route: Mapping[str, Any],
    registry_path: Path,
    runtime_root_override: str | None,
    runtime_controller: Any,
) -> dict[str, Any]:
    """Converge a durable manager route on this machine's live executor.

    The replacement Session is opened before the durable compare-and-swap, so
    a failed open or write keeps the previous binding intact. A concurrent
    successful repair is accepted after canonical readback.
    """

    if route.get("conversation_kind") != "manager":
        return dict(route)
    goal_id = _compact_text(route.get("goal_id"), limit=160)
    connection_id = _compact_text(route.get("connection_id"), limit=160)
    if not goal_id or not connection_id:
        raise ValueError("manager route has no durable connection identity")

    registry = load_registry(registry_path)
    goal = goal_from_registry(registry, goal_id)
    source_route = resolve_goal_source_runtime_route(
        registry_path=registry_path,
        goal_id=goal_id,
        registry=registry,
    )
    source_registry_path = Path(str(source_route["source_registry"]))
    binding_path = default_goal_channel_binding_path(source_registry_path)
    binding = binding_for_goal(
        read_goal_channel_binding(binding_path),
        goal_id,
        connection_id=connection_id,
    )
    if not binding or binding.get("enabled") is not True:
        raise ValueError("manager connection is no longer durably configured")
    routing = binding.get("routing")
    routing = routing if isinstance(routing, Mapping) else {}
    if routing.get("conversation_kind") != "manager":
        raise ValueError("durable connection is no longer a manager route")

    runtime_root = resolve_runtime_root(
        registry,
        runtime_root_override,
        registry_path=registry_path,
    )
    target = goal_channel_target_for_name(
        read_goal_channel_targets(default_goal_channel_target_path(runtime_root)),
        str(binding.get("target_ref") or ""),
    )
    if not target or target.get("enabled") is not True:
        raise ValueError("manager connection target is unavailable")
    identity = target.get("identity")
    identity = identity if isinstance(identity, Mapping) else {}
    channel = target.get("channel")
    channel = channel if isinstance(channel, Mapping) else {}
    app_ref = str(identity.get("sender_profile") or "")
    chat_id = str(channel.get("chat_id") or "")
    if not app_ref or not chat_id:
        raise ValueError("manager connection target has no provider audience")
    audience = f"{app_ref}\0{chat_id}"
    expected_channel = manager_channel(provider="lark", audience=audience)
    executor_endpoint_id, executor_endpoint_source = (
        manager_connection_executor_endpoint(runtime_root)
    )

    def current_session(
        current_binding: Mapping[str, Any],
    ) -> Mapping[str, Any] | None:
        session_id = str(current_binding.get("session_id") or "")
        if not session_id:
            return None
        try:
            return runtime_controller.store.load_session(session_id)
        except KeyError:
            return None

    def session_matches(
        session: Mapping[str, Any] | None,
        current_binding: Mapping[str, Any],
    ) -> bool:
        return bool(
            session
            and session.get("session_id") == current_binding.get("session_id")
            and session.get("agent_id") == executor_endpoint_id
            and session.get("channel_id") == expected_channel
            and str(session.get("status") or "") in RESUMABLE_SESSION_STATES
        )

    session = current_session(binding)
    if not session_matches(session, binding):
        replacement, _created = open_manager_session(
            controller=runtime_controller,
            goal_id=goal_id,
            work_dir=Path(str(goal.get("repo") or "")).expanduser().resolve(),
            executor_endpoint_id=executor_endpoint_id,
            provider="lark",
            audience=audience,
        )
        try:
            binding = rebind_lark_manager_session(
                binding_path=binding_path,
                goal_id=goal_id,
                connection_id=connection_id,
                expected_session_id=str(binding.get("session_id") or ""),
                session_id=str(replacement["session_id"]),
                executor_endpoint_id=executor_endpoint_id,
                executor_endpoint_source=executor_endpoint_source,
            )
        except ValueError:
            # Another event may have completed the same repair after our read.
            binding = binding_for_goal(
                read_goal_channel_binding(binding_path),
                goal_id,
                connection_id=connection_id,
            ) or {}
        session = current_session(binding)
        if not session_matches(session, binding):
            raise ValueError("manager connection Session rebind did not converge")

    return {
        **dict(route),
        "agent_id": str(binding.get("agent_id") or ""),
        "session_id": str(binding.get("session_id") or ""),
        "executor_endpoint_id": executor_endpoint_id,
        "executor_endpoint_source": executor_endpoint_source,
        "manager_channel_id": expected_channel,
        **(
            {"connector": dict(connector)}
            if isinstance((connector := binding.get("connector")), Mapping)
            else {}
        ),
    }


class LarkChatRequestMixin:
    if TYPE_CHECKING:
        # Host-provided response fields used by this mixin; no runtime override.
        def _send_error(self, message: str, *, status: int = 400,
                        gate: dict[str, str] | None = None, error_code: str | None = None) -> None: ...

    """Loopback HTTP handlers for Goal repository and Lark topic connections."""

    server: Any
    path: str

    def _goal_channel_context(self, goal_id: str) -> tuple[dict[str, Any], Path]:
        registry, _goal = self._registry_and_goal(goal_id)
        route = resolve_goal_source_runtime_route(
            registry_path=self.server.registry_path,
            goal_id=goal_id,
            registry=registry,
        )
        source_registry_path = Path(str(route["source_registry"]))
        source_registry = (
            registry
            if source_registry_path.expanduser().resolve()
            == self.server.registry_path.expanduser().resolve()
            else load_registry(source_registry_path)
        )
        return source_registry, default_goal_channel_binding_path(source_registry_path)

    def _goal_channel_target_path(self) -> Path:
        registry = load_registry(self.server.registry_path)
        runtime_root = resolve_runtime_root(
            registry,
            self.server.runtime_root_override,
            registry_path=self.server.registry_path,
        )
        return default_goal_channel_target_path(runtime_root)

    def _lark_runner(self) -> CommandRunner:
        return getattr(self.server, "lark_runner", default_subprocess_runner)

    def _lark_resolution(self) -> LarkCliResolution:
        resolution = getattr(self.server, "lark_cli_resolution", None)
        if isinstance(resolution, LarkCliResolution):
            return resolution
        return LarkCliResolution(
            command="lark-cli",
            available=True,
            source="path",
            version=None,
            error_code=None,
        )

    def _lark_cli_bin(self) -> str:
        resolution = self._lark_resolution()
        if not resolution.available or not resolution.command:
            raise LarkCliUnavailableError(
                resolution.error_code or "lark_cli_not_installed"
            )
        return resolution.command

    def _require_lark_cli(self) -> str | None:
        try:
            return self._lark_cli_bin()
        except LarkCliUnavailableError as exc:
            self._send_error(
                str(exc),
                status=503,
                error_code=exc.error_code,
            )
            return None

    def _lark_setup_manager(self) -> LarkAppSetupManager:
        return self.server.lark_app_setup_manager

    def _refresh_lark_goal_topic_runtime(self) -> None:
        runtime = getattr(self.server, "lark_goal_topic_runtime", None)
        if runtime is not None:
            runtime.refresh()

    def _lark_binding_paths(self, registry: dict[str, Any]) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        for goal in registry_goals(registry):
            goal_id = str(goal.get("id") or "").strip()
            if not goal_id:
                continue
            try:
                route = resolve_goal_source_runtime_route(
                    registry_path=self.server.registry_path,
                    goal_id=goal_id,
                    registry=registry,
                )
                source_registry_path = Path(str(route["source_registry"]))
                if source_registry_path.parent.name == ".loopx":
                    paths[goal_id] = default_goal_channel_binding_path(
                        source_registry_path
                    )
            except (OSError, ValueError):
                continue
        return paths

    def _goal_contexts(self) -> None:
        registry = load_registry(self.server.registry_path)
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_goal_contexts_v0",
                "goals": build_goal_repository_contexts(registry=registry),
            }
        )

    def _lark_apps(self) -> None:
        cli_bin = self._require_lark_cli()
        if cli_bin is None:
            return
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        try:
            if set(query) - {"verify", "app_ref"} or any(len(values) != 1 for values in query.values()):
                raise ValueError("Invalid Lark App query")
            verification = query.get("verify", ["true"])[0]
            if verification not in {"true", "false"}:
                raise ValueError("Lark App verify must be true or false")
            app_ref = query.get("app_ref", [None])[0]
            runner = self._lark_runner()
            # Settings observations have a bounded probe. Mutation owners keep
            # their existing fresh provider/identity checks and timeout policy.
            def observation_runner(args: list[str], cwd: Path | None, timeout: float | None) -> dict[str, Any]:
                return runner(args, cwd, min(timeout or 5, 5))
            apps = list_lark_apps(
                runner=observation_runner if query else runner,
                cli_bin=cli_bin, verify=verification == "true", app_ref=app_ref,
            )
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_lark_app")
            return
        except RuntimeError as exc:
            self._send_error(str(exc), status=502, error_code="lark_configuration_unavailable")
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_lark_apps_v0",
                "apps": apps,
            }
        )

    def _lark_material_read(self) -> None:
        from ..control_plane.runtime.goal_project_route import resolve_goal_project_route
        from ..extensions.lark import (
            LARK_EXTENSION_ID,
            LARK_INBOX_READ_PERMISSION,
            goal_inbox_config,
        )
        from ..extensions.lark.routed_inbox import (
            LarkInboxConfigUnavailableError,
            read_routed_material_review,
        )
        from ..extensions.runtime import (
            ExtensionDoctorNotReadyError,
            default_extension_state_file,
            resolve_extension_activation,
        )
        from ..status_server import is_loopback_host

        if not is_loopback_host(str(self.server.server_address[0])):
            self._send_error("Inbox lookup requires a local server.", status=403)
            return
        try:
            body = self._read_json()
            if (
                set(body) - {"goal_id", "message_id", "agent_id", "route_key"}
                or not {"goal_id", "message_id"} <= body.keys()
                or any(not isinstance(v, str) or not v.strip() for v in body.values())
            ):
                raise ValueError("invalid lookup")
        except ValueError:
            self._send_error("Invalid inbox lookup fields.", status=400)
            return
        try:
            goal, project, route = resolve_goal_project_route(
                registry_path=self.server.registry_path, goal_id=body["goal_id"]
            )
            config = goal_inbox_config(goal, agent_id=body.get("agent_id"))
            if config is None:
                raise ValueError("unconfigured inbox")
            runtime_root = route["source_runtime_root"]
            if Path(route["source_registry"]).resolve() == self.server.registry_path.resolve():
                runtime_root = self.server.runtime_root_override or runtime_root
            resolve_extension_activation(
                LARK_EXTENSION_ID,
                state_file=default_extension_state_file(runtime_root),
                required_permissions=(LARK_INBOX_READ_PERMISSION,),
            )
        except ExtensionDoctorNotReadyError as exc:
            self._send_error(str(exc), status=409, error_code=exc.error_code)
            return
        except (ValueError, OSError):
            self._send_error("The selected inbox is unavailable.", status=409, error_code="inbox_unavailable")
            return
        try:
            result = read_routed_material_review(
                project=project, config_path=config, message_id=body["message_id"],
                route_key=body.get("route_key"),
            )
        except (LarkInboxConfigUnavailableError, OSError):
            self._send_error("The selected inbox is unavailable.", status=409, error_code="inbox_unavailable")
            return
        except ValueError:
            self._send_error("Check the message ID and configured route.", status=400, error_code="invalid_inbox_lookup")
            return
        self._send_json(result)

    def _lark_setup_start(self) -> None:
        try:
            body = self._read_json()
            if set(body) - {"app_ref", "brand"}:
                raise ValueError("unknown Lark App setup field")
            snapshot = self._lark_setup_manager().start(
                app_ref=_compact_text(body.get("app_ref"), limit=100),
                brand=_compact_text(body.get("brand"), limit=20) or "feishu",
            )
        except LarkCliUnavailableError as exc:
            self._send_error(str(exc), status=503, error_code=exc.error_code)
            return
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_lark_app_setup")
            return
        self._send_json({"ok": True, **snapshot}, status=202)

    def _lark_setup_snapshot(self, setup_id: str) -> None:
        try:
            snapshot = self._lark_setup_manager().snapshot(setup_id)
        except KeyError:
            self._send_error(
                "Lark App setup was not found",
                status=404,
                error_code="lark_app_setup_not_found",
            )
            return
        self._send_json({"ok": True, **snapshot})

    def _lark_setup_cancel(self, setup_id: str) -> None:
        try:
            snapshot = self._lark_setup_manager().cancel(setup_id)
        except KeyError:
            self._send_error(
                "Lark App setup was not found",
                status=404,
                error_code="lark_app_setup_not_found",
            )
            return
        self._send_json({"ok": True, **snapshot})

    def _lark_chats(self) -> None:
        cli_bin = self._require_lark_cli()
        if cli_bin is None:
            return
        query = parse_qs(urlparse(self.path).query)
        app_ref = _compact_text(query.get("app_ref", [""])[0], limit=100)
        keyword = _compact_text(query.get("query", [""])[0], limit=120)
        if not app_ref:
            self._send_error(
                "app_ref is required", status=400, error_code="lark_app_required"
            )
            return
        try:
            chats = list_lark_group_chats(
                app_ref=app_ref,
                query=keyword or None,
                runner=self._lark_runner(),
                cli_bin=cli_bin,
            )
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_lark_app")
            return
        except LarkGroupChatLookupError as exc:
            self._send_error(
                str(exc),
                status=502,
                error_code=exc.error_code,
            )
            return
        from ..extensions.lark.conversation_identity import identity_ref
        bindings = self.server.runtime_controller.project_contexts.conversation_bindings
        binding = next((row for row in bindings.read()["bindings"] if row["transport_ref"] == app_ref), None) if bindings else None
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_lark_group_chats_v0",
                "chats": [{**chat, "selected": identity_ref(binding["provider_ref"], chat["chat_id"]) in binding.get("group_refs", [])}
                          for chat in chats] if binding else chats,
            }
        )

    def _lark_connections(self) -> None:
        cli_bin = self._require_lark_cli()
        if cli_bin is None:
            return
        registry = load_registry(self.server.registry_path)
        connections = list_lark_connections(
            registry=registry,
            target_path=self._goal_channel_target_path(),
            binding_paths=self._lark_binding_paths(registry),
            runner=self._lark_runner(),
            cli_bin=cli_bin,
            runtime_health=(
                self.server.lark_goal_topic_runtime.health_snapshot()
                if getattr(self.server, "lark_goal_topic_runtime", None) is not None
                else None
            ),
        )
        from ..capabilities.manager_context import evidence_scope_readback

        targets = read_goal_channel_targets(self._goal_channel_target_path())
        for row in connections:
            if row.get("conversation_kind") != "manager":
                continue
            controller = getattr(self.server, "runtime_controller", None)
            policy_root = getattr(controller, "coordination_runtime_root", None) or controller_runtime_root(controller)
            target = goal_channel_target_for_name(targets, row["target_ref"]) or {}
            audience = f"{(target.get('identity') or {}).get('sender_profile') or 'default'}\0{(target.get('channel') or {}).get('chat_id') or ''}"
            readback = evidence_scope_readback(
                policy_root, manager_channel(provider="lark", audience=audience),
                registry_path=self.server.registry_path,
            ) if policy_root is not None else {"goal_scope": None}
            row["read_goal_scope"] = readback["goal_scope"]
        self._send_json({"ok": True, "schema_version": "loopx_lark_goal_topic_connections_v0", "connections": connections})

    def _lark_connect(self) -> None:
        cli_bin = self._require_lark_cli()
        if cli_bin is None:
            return
        try:
            body = self._read_json()
            allowed = {
                "agent_id",
                "agent_bindings",
                "app_ref",
                "capture_scope",
                "connection_id",
                "conversation_kind",
                "turn_trigger",
                "read_goal_scope",
                "executor_endpoint_id",
                "chat_id",
                "chat_name",
                "execute",
                "goal_id",
                "incoming_mode",
                "ingress_mode",
                "reply_mode",
            }
            if set(body) - allowed:
                raise ValueError("unknown Lark connection field")
            goal_id = _compact_text(body.get("goal_id"), limit=160)
            app_ref = _compact_text(body.get("app_ref"), limit=100)
            chat_id = _compact_text(body.get("chat_id"), limit=160)
            chat_name = _compact_text(body.get("chat_name"), limit=120)
            incoming_mode = (
                _compact_text(body.get("incoming_mode"), limit=40) or "mentions"
            )
            connection_id = _compact_text(body.get("connection_id"), limit=160) or None
            agent_id = _compact_text(body.get("agent_id"), limit=160) or None
            capture_scope = _compact_text(body.get("capture_scope"), limit=40) or None
            ingress_mode = _compact_text(body.get("ingress_mode"), limit=40) or None
            reply_mode = (
                _compact_text(body.get("reply_mode"), limit=40) or "topic_reply"
            )
            app_refs_by_agent = _parse_lark_agent_bindings(body)
            if connection_id and app_refs_by_agent is not None:
                raise ValueError(
                    "connection_id edits exactly one connection, not an Agent batch"
                )
            if (
                not goal_id
                or (not connection_id and not chat_id)
                or (not connection_id and not chat_name)
                or (not connection_id and app_refs_by_agent is None and not app_ref)
                or (app_refs_by_agent is not None and not app_refs_by_agent)
            ):
                raise ValueError(
                    "goal_id, one or more App bindings, chat_id, and chat_name are required"
                )
            registry, binding_path = self._goal_channel_context(goal_id)
            stored = (
                binding_for_goal(
                    read_goal_channel_binding(binding_path),
                    goal_id,
                    connection_id=connection_id,
                )
                if connection_id
                else None
            )
            raw_stored_routing = (stored or {}).get("routing")
            stored_routing = raw_stored_routing if isinstance(raw_stored_routing, Mapping) else {}
            conversation_kind = (
                _compact_text(body.get("conversation_kind"), limit=40)
                or stored_routing.get("conversation_kind")
                or "goal"
            )
            if "turn_trigger" in body:
                from ..control_plane.collaboration import conversation_trigger
                if conversation_kind != "manager" or app_refs_by_agent is not None:
                    raise ValueError("turn_trigger is only supported for manager connections")
                conversation_trigger(body["turn_trigger"])
            if "read_goal_scope" in body and (
                conversation_kind != "manager" or not isinstance(body["read_goal_scope"], str)
                or body["read_goal_scope"] not in {"all_registered", "selected"}
            ):
                raise ValueError("read_goal_scope requires a manager and all_registered or selected")
            # The machine owns its manager channel's executor, so the machine
            # setting -- not a stored connection field or a request field --
            # decides which endpoint this connection runs on and which Session
            # it binds. The connection write below records the resolution.
            private = getattr(getattr(getattr(self.server, "runtime_controller", None), "project_contexts", None), "conversation_bindings", None)
            selected_profiles = [app_ref] if app_ref else [str(row.get("app_ref") or "") for row in body.get("agent_bindings", [])]
            provider_runner = self._lark_runner()
            if private is not None:
                from ..extensions.lark.conversation_identity import identity_ref
                configured = private.read()["bindings"]
                # Only active private bindings require the collision check.
                if configured:
                    cached_auth = {}
                    original_runner = provider_runner
                    def provider_runner(args, cwd, timeout):
                        key = tuple(args)
                        if tuple(args[-4:]) != ("auth", "status", "--verify", "--json"):
                            return original_runner(args, cwd, timeout)
                        if key not in cached_auth:
                            cached_auth[key] = original_runner(args, cwd, timeout)
                        return cached_auth[key]
                for profile in selected_profiles if configured else []:
                    shared_private = next((row for row in configured if row["transport_ref"] == profile), None)
                    if shared_private is not None and shared_private.get("audience", "owner") != "owner":
                        raise ValueError("this App owns a private listener; disconnect it first")
                    identity = _app_identity_for_private_guard(profile, provider_runner, cli_bin)
                    if shared_private is not None and (not identity or shared_private["provider_ref"] != identity_ref(identity)):
                        raise ValueError("the shared App identity changed; verify its original profile")
                    if identity and any(row["provider_ref"] == identity_ref(identity) and row["transport_ref"] != profile for row in configured):
                        raise ValueError("this App alias owns a private listener; disconnect it first")
            executor_endpoint_id = (
                manager_executor_endpoint_default(
                    machine_defaults=steward_machine_defaults(
                        self.server.runtime_controller
                    )
                )
                if conversation_kind == "manager"
                else None
            )
            session_id: str | None = None
            session_ids_by_agent: dict[str, str] = {}
            if conversation_kind == "manager":
                if app_refs_by_agent is not None:
                    raise ValueError(
                        "the machine manager is one recipient, not an Agent batch"
                    )
                if ingress_mode and ingress_mode != "session_queue":
                    raise ValueError(
                        "the machine manager uses synchronous session_queue delivery"
                    )
                ingress_mode = "session_queue"
                audience_app, audience_chat = app_ref, chat_id
                if stored:
                    target = (
                        goal_channel_target_for_name(
                            read_goal_channel_targets(self._goal_channel_target_path()),
                            str(stored.get("target_ref") or ""),
                        )
                        or {}
                    )
                    audience_app = str(
                        (target.get("identity") or {}).get("sender_profile")
                        or "default"
                    )
                    audience_chat = str(
                        (target.get("channel") or {}).get("chat_id") or ""
                    )
                if not audience_app or not audience_chat:
                    raise ValueError(
                        "the manager requires an exact App and group audience"
                    )
                audience = f"{audience_app}\0{audience_chat}"
                read_scope = body.get("read_goal_scope", "all_registered" if not stored else None)
                read_scope_args = None
                if read_scope is not None:
                    from ..capabilities.manager_context import configure_evidence_scope, evidence_scope_readback
                    policy_root = getattr(self.server.runtime_controller, "coordination_runtime_root", None) or controller_runtime_root(self.server.runtime_controller)
                    if policy_root is None:
                        raise ValueError("manager runtime is unavailable")
                    read_channel = manager_channel(provider="lark", audience=audience)
                    previous = evidence_scope_readback(policy_root, read_channel, registry_path=self.server.registry_path)
                    if previous["goal_scope"] is None:
                        raise ValueError("manager read scope is unavailable; restore its policy before editing")
                    read_scope_args = {"channel": read_channel, "goal_scope": read_scope,
                                       "goal_ids": previous["goal_ids"] if previous["goal_scope"] == "selected" and previous["goal_ids"] is not None else [goal_id]}
                    configure_evidence_scope(policy_root, self.server.registry_path, **read_scope_args)
                if body.get("execute") is True:
                    goal = goal_from_registry(registry, goal_id)
                    session, _ = open_manager_session(
                        controller=self.server.runtime_controller,
                        goal_id=goal_id,
                        work_dir=Path(str(goal.get("repo") or ""))
                        .expanduser()
                        .resolve(),
                        executor_endpoint_id=executor_endpoint_id,
                        provider="lark",
                        audience=audience,
                    )
                else:
                    session = self.server.chat_store.latest_session(
                        goal_id=None,
                        agent_id=executor_endpoint_id,
                        channel_id=manager_channel(provider="lark", audience=audience),
                    )
                session_id = str(session["session_id"]) if session else None
            elif ingress_mode in {"live_steering", "session_queue"}:
                session_agent_ids = (
                    list(app_refs_by_agent)
                    if app_refs_by_agent is not None
                    else [agent_id]
                )
                if not all(session_agent_ids):
                    raise ValueError(f"{ingress_mode} requires a registered agent_id")
                for session_agent_id in session_agent_ids:
                    session = self.server.chat_store.latest_session(
                        goal_id=goal_id,
                        agent_id=session_agent_id,
                        channel_id=f"goal.{goal_id}",
                    )
                    if session is None:
                        raise ValueError(
                            f"{ingress_mode} requires an existing working session for this Goal and Agent"
                        )
                    if ingress_mode == "live_steering" and not session_live_steering_supported(session):
                        if session.get("session_mode") == CHAT_SESSION_MODE_ATTACHED:
                            raise ValueError("The selected attached session does not support live steering.")
                        raise ValueError("The selected session does not support live steering.")
                    session_ids_by_agent[str(session_agent_id)] = str(
                        session["session_id"]
                    )
                if agent_id:
                    session_id = session_ids_by_agent[agent_id]
            common = {
                "registry": registry,
                "goal_id": goal_id,
                "target_path": self._goal_channel_target_path(),
                "binding_path": binding_path,
                "chat_id": chat_id,
                "chat_name": chat_name,
                "incoming_mode": incoming_mode,
                "capture_scope": capture_scope,
                "ingress_mode": ingress_mode or "async_inbox",
                "reply_mode": reply_mode,
                "registry_path": binding_path.parent / "registry.json",
                "runtime_root": controller_runtime_root(
                    getattr(self.server, "runtime_controller", None)
                ),
                "execute": body.get("execute") is True,
                "runner": provider_runner,
                "cli_bin": cli_bin,
            }
            if app_refs_by_agent is not None:
                packet = connect_lark_goal_topics(
                    **common,
                    app_refs_by_agent=app_refs_by_agent,
                    session_ids_by_agent=session_ids_by_agent,
                )
            else:
                packet = connect_lark_goal_topic(
                    **common,
                    app_ref=app_ref,
                    agent_id=agent_id,
                    connection_id=connection_id,
                    conversation_kind=conversation_kind,
                    turn_trigger=body.get("turn_trigger"),
                    executor_endpoint_id=executor_endpoint_id
                    if conversation_kind == "manager"
                    else None,
                    session_id=session_id,
                )
                if conversation_kind == "manager" and read_scope_args is not None and packet.get("ok") is True:
                    try:
                        packet.setdefault("details", {})["read_scope"] = configure_evidence_scope(
                            policy_root, self.server.registry_path, **read_scope_args,
                            execute=body.get("execute") is True,
                        )
                    except (OSError, ValueError, RuntimeError):
                        # The provider binding has already committed. Preserve its
                        # receipt and refresh routing even when the read grant fails.
                        if body.get("execute") is True:
                            self._refresh_lark_goal_topic_runtime()
                        packet.update(
                            ok=False,
                            status="partially_connected" if body.get("execute") is True else "failed",
                            error="Connection saved, but its Goal read scope could not be verified. Retry saving the read scope.",
                        )
                        self._send_json(packet, status=400)
                        return
        except CodexChatAgentError as exc:
            self._send_error(
                str(exc), status=400, gate=exc.gate, error_code=exc.error_code
            )
            return
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_lark_connection")
            return
        except Exception:
            self._send_error(
                "the Lark connection operation failed before a verified provider receipt",
                status=400,
                error_code="provider_api_failed",
            )
            return
        if not packet.get("ok"):
            packet["error"] = _compact_text(
                packet.get("public_summary")
                or packet.get("blocker")
                or "Lark connection failed"
            )
        if body.get("execute") is True and _connection_packet_has_committed_binding(
            packet
        ):
            self._refresh_lark_goal_topic_runtime()
        self._send_json(packet, status=200 if packet.get("ok") else 400)

    def _lark_disconnect(self) -> None:
        query = parse_qs(urlparse(self.path).query)
        goal_id = _compact_text(query.get("goal_id", [""])[0], limit=160)
        connection_id = _compact_text(query.get("connection_id", [""])[0], limit=160)
        if not goal_id or not connection_id:
            self._send_error(
                "goal_id and connection_id are required",
                status=400,
                error_code="connection_required",
            )
            return
        try:
            _registry, binding_path = self._goal_channel_context(goal_id)
            packet = disconnect_lark_goal_topic(
                binding_path=binding_path,
                goal_id=goal_id,
                connection_id=connection_id,
                registry_path=binding_path.parent / "registry.json",
            )
        except (OSError, ValueError) as exc:
            self._send_error(str(exc), status=400, error_code="invalid_lark_connection")
            return
        self._refresh_lark_goal_topic_runtime()
        self._send_json(packet)


def _app_identity_for_private_guard(profile: str, runner: Any, cli_bin: str) -> str:
    from ..extensions.lark.goal_channel_transport import APP_ID_PATTERN, call, json_payload, lark_args
    result = call(runner, lark_args(cli_bin=cli_bin, profile=profile, tail=["auth", "status", "--verify", "--json"]))
    payload = json_payload(result)
    app_id = str(payload.get("appId") or "")
    identities = payload.get("identities")
    bot = identities.get("bot") if isinstance(identities, Mapping) else None
    if (result.get("returncode") != 0 or not APP_ID_PATTERN.fullmatch(app_id)
            or not isinstance(bot, Mapping) or bot.get("available") is not True or bot.get("verified") is not True):
        raise ValueError("the App identity could not be verified")
    return app_id
