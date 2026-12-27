"""Source-owner request controls on the conversation that created the request."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from importlib import import_module
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "redact_local_paths": ("loopx.chat", "redact_local_paths"),
    "validate_goal_id": ("loopx.feedback", "validate_goal_id"),
    "conversation_scope": ("loopx.control_plane.collaboration", "conversation_scope"),
    "collaboration_goal_scope": (
        "loopx.control_plane.collaboration.goal_instance_scope",
        "collaboration_goal_scope",
    ),
    "decide_collaboration_lifecycle": (
        "loopx.control_plane.collaboration.goal_instance_scope",
        "decide_collaboration_lifecycle",
    ),
    "_entry": ("loopx.control_plane.collaboration.inbox", "_entry"),
    "_read": ("loopx.control_plane.collaboration.inbox", "_read"),
    "_root": ("loopx.control_plane.collaboration.inbox", "_root"),
    "control_request": ("loopx.control_plane.collaboration.request_amendment", "control_request"),
    "is_source_chat_host": (
        "loopx.control_plane.collaboration.source_chat_observation",
        "is_source_chat_host",
    ),
    "original_delivery_facts": (
        "loopx.control_plane.collaboration.source_chat_observation",
        "original_delivery_facts",
    ),
    "EffectRuntimeRemoteError": ("loopx.control_plane.effect_runtime", "EffectRuntimeRemoteError"),
    "EffectRuntimeStartupError": ("loopx.control_plane.effect_runtime", "EffectRuntimeStartupError"),
    "effect_runtime_request_scope": ("loopx.control_plane.effect_runtime", "effect_runtime_request_scope"),
    "exact_goal_ref": ("loopx.control_plane.goals.goal_ref_validation", "exact_goal_ref"),
    "load_project_registry": ("loopx.control_plane.projects.registry_codec", "load_project_registry"),
    "target_authority": ("loopx.capabilities.manager_context", "target_authority"),
    "source_registry_for_goal": ("loopx.presentation.goal_source_routing", "source_registry_for_goal"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

REQUEST_CONTROL_PATH = "/api/chat/request-control"
_ROUTING = {"goal_id", "goal_instance_id", "agent_id", "request_id", "session_id", "turn_id"}


def _operator_payload(value: Any) -> Any:
    """Preserve the authorized editable brief; redact diagnostic locations."""
    if isinstance(value, str):
        return _resolve("redact_local_paths")(value)
    if isinstance(value, list):
        return [_operator_payload(item) for item in value]
    if isinstance(value, dict):
        return {key: item if key == "brief" else _operator_payload(item) for key, item in value.items()}
    return value


def bound_steward_inventory_scope(
    controller: Any, *, manager_scope_resolver: Callable[[dict[str, Any]], list[str] | None],
) -> Callable[[dict[str, Any]], list[str] | None]:
    """Reuse one fresh native selection for Session validation and Goal scope.

    The server supplies its ordinary binding resolver. A later custom resolver
    keeps the compatibility path; no provider observation survives this call.
    """
    def read(session):
        if controller.manager_scope_resolver is not manager_scope_resolver:
            return None
        bindings = controller.project_contexts.conversation_bindings
        if bindings is None:
            raise ValueError("bound steward authority is unavailable")
        selected = bindings.session_context(session["steward_context"], session=session)
        controller.project_contexts.runtime_context(session, selected)
        return list(selected["context"]["goal_ids"])
    return read




class RequestControlMixin:
    server: Any
    path: str

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        raise NotImplementedError

    def _send_error(self, message: str, **kwargs: Any) -> None:
        raise NotImplementedError

    def _read_json(self, *, max_bytes: int = 256 * 1024) -> dict[str, Any]:
        raise NotImplementedError

    def _request_inventory_scope(self, session_id):
        from ..capabilities.manager_context import evidence_goal_scope

        controller = self.server.runtime_controller
        session = self.server.chat_store.load_session(session_id)
        if not session:
            raise ValueError("original conversation is unavailable")
        scope = _resolve("conversation_scope")(session)
        if scope["kind"] not in {"owner_portfolio", "owner_goal"} and not scope.get("bound_steward"):
            raise ValueError("request inventory requires an authorized steward conversation")
        verified_goals = None
        if session.get("steward_context") is not None:
            read_scope = getattr(self.server, "request_inventory_scope_resolver", None)
            verified_goals = read_scope(session) if read_scope is not None else None
            if verified_goals is None:
                controller.project_contexts.session_context(session)
        selected = getattr(self.server, "selected_goal_id", None)
        if selected and scope.get("goal_ids") != [selected]:
            raise ValueError("request inventory is outside this Goal workspace")
        if scope["private_conversation"]:
            goals, core = scope["goal_ids"], None
        else:
            if controller.manager_scope_resolver is None:
                raise ValueError("current steward read scope is unavailable")
            goals = verified_goals if verified_goals is not None else controller.manager_scope_resolver(session)
            if not isinstance(goals, list):
                raise ValueError("current steward read scope is unavailable")
            core = evidence_goal_scope(controller.coordination_runtime_root, session["channel_id"],
                registry_path=self.server.registry_path) or []
        return session, goals, core

    def _request_inventory_read(self) -> None:
        from ..control_plane.collaboration.conversation_inventory import read_conversation_requests

        remote_err = _resolve("EffectRuntimeRemoteError")
        startup_err = _resolve("EffectRuntimeStartupError")
        with _resolve("effect_runtime_request_scope")():
            try:
                query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
                if (set(query) - {"session_id", "view", "offset", "search", "limit", "include_work"} or "session_id" not in query
                        or any(len(values) != 1 for values in query.values())):
                    raise ValueError("select one original conversation")
                view = query.get("view", ["unfinished"])[0]
                if view not in {"unfinished", "history"}:
                    raise ValueError("invalid request inventory view")
                include_work = query.get("include_work", ["true"])[0]
                if include_work not in {"true", "false"}:
                    raise ValueError("invalid linked work selection")
                session, goals, core = self._request_inventory_scope(query["session_id"][0])
                controller = self.server.runtime_controller
                source_bases = {}
                scope_fn = _resolve("conversation_scope")

                def source_basis(source):
                    # Reuse only the pure identity projection for identical host
                    # facts in this read. Keep all Session fields in the key so
                    # changed or newly supported inputs reach the typed owner.
                    sid = source["session_id"]
                    signature = json.dumps(source, sort_keys=True, separators=(",", ":"))
                    previous = source_bases.get(sid)
                    if previous is None or previous[0] != signature:
                        previous = (signature, (scope_fn(source), deepcopy(source.get("steward_context"))))
                        source_bases[sid] = previous
                    return previous[1]
                # Provider identity belongs to a source, not to every historical row.
                # Keep this proof within one read and fence every observed source
                # again before returning any content. Receipt/grant IO stays live.
                sources = {session["session_id"]: (source_basis(session), goals, core)}

                def validate_source(source):
                    sid = source["session_id"]
                    if sid not in sources:
                        observed, permitted, evidence = self._request_inventory_scope(sid)
                        if observed["channel_id"] != session["channel_id"] or permitted != goals:
                            raise ValueError("original conversation authorization changed")
                        sources[sid] = source_basis(observed), permitted, evidence
                    if source_basis(source) != sources[sid][0]:
                        raise ValueError("original conversation authorization changed")
                result = read_conversation_requests(controller.coordination_runtime_root, self.server.registry_path,
                    self.server.chat_store, session, goal_ids=goals, core_goal_ids=core,
                    validate_source_session=validate_source, history=view == "history", offset=int(query.get("offset", ["0"])[0]),
                    limit=int(query.get("limit", ["12"])[0]), search=query.get("search", [""])[0],
                    include_work=include_work == "true")
                for sid, proof in sources.items():
                    current, current_goals, current_core = self._request_inventory_scope(sid)
                    if (source_basis(current), current_goals, current_core) != proof:
                        raise ValueError("conversation authorization changed during read")
                self._send_json(_operator_payload(result))
            except (BrokenPipeError, ConnectionResetError):
                return
            except (OSError, ValueError, TypeError, KeyError, remote_err, startup_err) as exc:
                self._send_error(_resolve("redact_local_paths")(str(exc)), status=400, error_code="request_inventory_unavailable")

    def _request_control_source(self, body: dict[str, Any]) -> dict[str, Any]:
        if any(not isinstance(body.get(key), str) or not body[key] for key in _ROUTING):
            raise ValueError("original conversation and exact request identities are required")
        _resolve("validate_goal_id")(body["goal_id"])
        selected = getattr(self.server, "selected_goal_id", None)
        if selected and selected != body["goal_id"]:
            raise ValueError("request is outside this Goal workspace")
        registry = _resolve("source_registry_for_goal")(self.server.registry_path, body["goal_id"])
        configured = _resolve("load_project_registry")(registry).get("common_runtime_root")
        if not isinstance(configured, str) or not configured:
            raise ValueError("request source runtime is unavailable")
        root = Path(configured).expanduser().resolve()
        ref = _resolve("exact_goal_ref")(body["goal_id"], body["goal_instance_id"])
        store = self.server.chat_store
        session = store.load_session(body["session_id"])
        turn = store.load_turn(body["session_id"], body["turn_id"])
        if not session or not turn or not _resolve("conversation_scope")(session, origin=turn.get("origin"))["private_conversation"]:
            raise ValueError("request control requires its original private conversation")
        with _resolve("collaboration_goal_scope")(registry, goal_id=body["goal_id"], agents=(), caller_goal_ref=ref) as scope:
            row = _resolve("_entry")(root, body["goal_id"], body["agent_id"], body["request_id"], scope=scope)
            route = _resolve("_read")(_resolve("_root")(root) / "roundtrips" / (body["request_id"] + ".json"))
            if (row.get("source_kind") == "peer" or route.get("session_id") != session["session_id"]
                    or route.get("client_turn_id") != turn["client_turn_id"]
                    or not _resolve("is_source_chat_host")(root, route, store)):
                raise ValueError("browser cannot control another source or impersonate a requesting Agent")
            grant = _resolve("target_authority")(root, session=session, turn=turn,
                target={"goal_id": body["goal_id"], "agent_id": body["agent_id"]})
            _resolve("decide_collaboration_lifecycle")(scope, operation="original_request_inspect", record=row, route=route,
                initial_delivery=_resolve("original_delivery_facts")(row, route, turn, source_id=grant["source_id"]))
        return dict(registry_path=registry, runtime_root=root, goal_ref=ref, receiver_agent_id=body["agent_id"],
            request_id=body["request_id"], actor_agent_id=None)

    def _request_control_read(self) -> None:
        remote_err = _resolve("EffectRuntimeRemoteError")
        startup_err = _resolve("EffectRuntimeStartupError")
        try:
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if set(query) != _ROUTING or any(len(value) != 1 for value in query.values()):
                raise ValueError("request routing fields are required exactly once")
            result = _resolve("control_request")(**self._request_control_source({key: values[0] for key, values in query.items()}), operation="inspect")
            self._send_json(_operator_payload(result))
        except (OSError, ValueError, TypeError, KeyError, remote_err, startup_err) as exc:
            self._send_error(_resolve("redact_local_paths")(str(exc)), status=400, error_code="request_control_unavailable")

    def _request_control_write(self) -> None:
        remote_err = _resolve("EffectRuntimeRemoteError")
        startup_err = _resolve("EffectRuntimeStartupError")
        try:
            body = self._read_json(max_bytes=128000)
            if (set(body) != _ROUTING | {"operation", "parameters", "execute"}
                    or body["operation"] not in {"revise", "cancel", "recover"}
                    or not isinstance(body["parameters"], dict) or type(body["execute"]) is not bool):
                raise ValueError("only original source correction, cancellation or recovery is accepted here")
            result = _resolve("control_request")(**self._request_control_source(body), operation=body["operation"],
                parameters=body["parameters"], execute=body["execute"])
            self._send_json(_operator_payload(result))
        except (OSError, ValueError, TypeError, KeyError, remote_err, startup_err) as exc:
            code = getattr(exc, "diagnostic_code", "request_control_unavailable")
            self._send_error(_resolve("redact_local_paths")(str(exc)), status=409 if code == "request_basis_changed" else 400, error_code=code)
