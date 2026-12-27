"""Loopback model discovery and current-Session configuration routes."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
from ...hosts.errors import CodexChatAgentError
from .model_settings import normalize_agent_model_id


if TYPE_CHECKING:
    from ...chat.server import ChatRequestHandler


def handle_managed_handoff(handler: ChatRequestHandler, session_id: str) -> None:
    from ...chat.runtime import ChatTurnAcceptanceUnavailableError
    from .managed_handoff import ManagedHandoffConflict, handoff_managed_executor

    try:
        body = handler._read_json()
        session = handler.server.chat_store.load_session(session_id)
        if session is None:
            raise KeyError("chat session was not found")
        context = handler._session_context(session)
        updated = handoff_managed_executor(handler.server.runtime_controller, session_id=session_id,
                                           body=body, objective=str(context["objective"]))
    except KeyError:
        handler._send_error("chat session was not found", status=404)
    except (ManagedHandoffConflict, ChatTurnAcceptanceUnavailableError):
        handler._send_error("Refresh the conversation and retry when the member is idle.", status=409)
    except CodexChatAgentError as exc:
        handler._send_error("The receiving executor could not confirm its configuration.",
                         status=424, error_code=exc.error_code)
    except (TypeError, ValueError):
        handler._send_error("Invalid managed member or executor selection.", status=400)
    except (OSError, RuntimeError):
        handler._send_error("Handoff unavailable. Refresh the original conversation before retrying.", status=503)
    else:
        from ...chat.oar_observation import managed_oar_permission

        session = handler.server.chat_store.public_session(updated)
        permission = managed_oar_permission(handler.server.runtime_controller, updated)
        if permission is not None:
            session["managed_permission"] = permission
        handler._send_json({"ok": True, "session": session})


class ChatModelSettingsRequestMixin:
    def _agent_model_options(self) -> None:
        from ...chat.server import _compact_text, _goal_public_context
        from .model_settings import _session_model_catalog, session_model_settings_supported
        try:
            body = self._read_json()
            if "agent_id" not in body or set(body) - {"agent_id", "goal_id", "project_ref", "agent_model_id", "session_id", "force_refresh"}:
                raise ValueError("agent_id is required")
            force_refresh = body.get("force_refresh", False)
            if not isinstance(force_refresh, bool):
                raise ValueError("force_refresh must be a boolean")
            agent_id = _compact_text(body.get("agent_id"), limit=80)
            if not agent_id:
                raise ValueError("agent_id is required")
            goal_id = _compact_text(body.get("goal_id"), limit=160) or None
            project_ref = _compact_text(body.get("project_ref"), limit=80) or None
            raw_session_id = body.get("session_id")
            if raw_session_id is not None:
                if not isinstance(raw_session_id, str):
                    raise ValueError("session_id must be a non-empty string")
                session_id = _compact_text(raw_session_id, limit=160)
                if not session_id:
                    raise ValueError("session_id must be a non-empty string")
                if project_ref:
                    raise ValueError("session_id cannot be combined with project_ref")
                session = self.server.chat_store.load_session(session_id)
                if session is None or session.get("status") == "closed":
                    raise KeyError("chat session was not found")
                if session.get("agent_id") != agent_id:
                    raise ValueError("session_id does not match agent_id")
                if goal_id is not None and session.get("goal_id") != goal_id:
                    raise ValueError("session_id does not match goal_id")
                self._session_context(session)
                if not session_model_settings_supported(session):
                    raise CodexChatAgentError(
                        "Change this conversation's configuration in its owning host or settings.",
                        error_code="unsupported_configuration",
                        gate=None,
                    )
                catalog = _session_model_catalog(
                    self.server.runtime_controller,
                    session,
                    force_refresh=force_refresh,
                )
                if catalog is None:
                    label = "Codex account" if agent_id == "codex" else agent_id
                    raise CodexChatAgentError(
                        f"The selected {label} did not return model choices. Check Chat account settings, then retry; existing conversations are unchanged.",
                        error_code="provider_unavailable",
                        gate=None,
                    )
                result = {"agent_id": agent_id, "model": catalog, "supported": True}
            else:
                work_dir = Path.cwd()
                if project_ref:
                    if goal_id:
                        raise ValueError("ordinary project conversations cannot carry a Goal")
                    selected = self.server.runtime_controller.project_contexts.resolve(project_ref)
                    work_dir = Path(selected["context"]["workspace_path"])
                elif goal_id:
                    registry, goal = self._registry_and_goal(goal_id)
                    if agent_id in {"grok", "agy-cli", "pi", "opencode", "claude-code"}:
                        work_dir = _goal_public_context(registry, goal)["project"]
                requested_model = normalize_agent_model_id(body["agent_model_id"]) if body.get("agent_model_id") is not None else None
                # Discovery is deliberately bounded to a selected, known endpoint.
                # It opens no persisted LoopX Chat session and exposes no command or
                # local workspace data to the browser.
                result = self.server.runtime_controller.inspect_agent_model_options(
                    agent_id, work_dir=work_dir, **({"goal_id": goal_id} if goal_id else {}),
                    **({"agent_model_id": requested_model} if requested_model else {}),
                    **({"force_refresh": True} if force_refresh else {}),
                )
        except KeyError:
            self._send_error("chat session was not found", status=404)
            return
        except CodexChatAgentError as exc:
            self._send_error(str(exc), status=424, gate=exc.gate, error_code=exc.error_code)
            return
        except Exception as exc:  # noqa: BLE001 - compact local validation error.
            self._send_error(str(exc))
            return
        self._send_json({"ok": True, "schema_version": "loopx_chat_agent_model_options_v1", **result})


    def _configure_session_model(self, session_id: str) -> None:
        try:
            body = self._read_json()
            allowed_keys = {
                "agent_model_id",
                "agent_reasoning_effort",
                "expected_agent_id",
                "if_session_updated_at",
            }
            if "agent_model_id" not in body or set(body) - allowed_keys:
                raise ValueError(
                    "model settings require agent_model_id and optional "
                    "agent_reasoning_effort, expected_agent_id, if_session_updated_at"
                )
            for field in ("expected_agent_id", "if_session_updated_at"):
                if field in body and (not isinstance(body[field], str) or not body[field].strip()):
                    raise ValueError(f"{field} must be a non-empty string")
            session = self.server.chat_store.load_session(session_id)
            if session is None:
                raise KeyError("chat session was not found")
            self._session_context(session)
            updated = self.server.runtime_controller.configure_session_model(
                session_id,
                model=body["agent_model_id"],
                effort=body.get("agent_reasoning_effort"),
                expected_agent_id=body.get("expected_agent_id"),
                if_session_updated_at=body.get("if_session_updated_at"),
            )
        except KeyError:
            self._send_error("chat session was not found", status=404)
            return
        except CodexChatAgentError as exc:
            status = 409 if exc.error_code in {"session_busy", "session_conflict"} else 424
            self._send_error(str(exc), status=status, error_code=exc.error_code, gate=exc.gate)
            return
        except (ValueError, TypeError) as exc:
            self._send_error(str(exc))
            return
        except OSError:
            self._send_error("Conversation settings could not be saved; read the current settings and retry.", status=503)
            return
        from ...chat.oar_observation import managed_oar_permission

        public = self.server.chat_store.public_session(updated)
        permission = managed_oar_permission(self.server.runtime_controller, updated)
        if permission is not None:
            public["managed_permission"] = permission
        self._send_json({"ok": True, "session": public})

    def _parse_workbench_operator_capabilities(self, body: dict[str, object] | None = None) -> dict[str, object] | None:
        import json

        raw_body_caps = None
        if isinstance(body, dict):
            raw_body_caps = body.get("daemon_capabilities") or body.get("daemonCapabilities")
        if isinstance(raw_body_caps, dict):
            return dict(raw_body_caps)
        header_val = self.headers.get("X-LoopX-Workbench-Operator-Capabilities")
        if isinstance(header_val, str) and header_val.strip():
            try:
                parsed = json.loads(header_val)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                raise ValueError("invalid X-LoopX-Workbench-Operator-Capabilities header") from None
        return None

    def _dispatch_session_managed_operators(self, parts: list[str], *, apply: bool) -> bool:
        if len(parts) != 5 or parts[:3] != ["api", "chat", "sessions"]:
            return False
        action = parts[4]
        if action not in ("managed-operators", "launch-fingerprint"):
            return False
        if action == "launch-fingerprint" and apply:
            self._send_error("launch-fingerprint is read-only", status=405)
            return True
        session_id = parts[3]
        from ..managed_operator_config import (
            configure_session_managed_operators,
            inspect_session_launch_fingerprint,
            inspect_session_managed_operators,
        )

        runtime_root = getattr(
            self.server.runtime_controller,
            "coordination_runtime_root",
            self.server.runtime_root,
        )
        try:
            if apply:
                body = self._read_json()
                daemon_caps = self._parse_workbench_operator_capabilities(body)
                payload = configure_session_managed_operators(
                    store=self.server.chat_store,
                    registry_path=self.server.registry_path,
                    runtime_root=Path(runtime_root) if runtime_root is not None else None,
                    session_id=session_id,
                    body=body,
                    daemon_capabilities=daemon_caps,
                )
            elif action == "launch-fingerprint":
                daemon_caps = self._parse_workbench_operator_capabilities()
                payload = inspect_session_launch_fingerprint(
                    store=self.server.chat_store,
                    registry_path=self.server.registry_path,
                    runtime_root=Path(runtime_root) if runtime_root is not None else None,
                    session_id=session_id,
                    daemon_capabilities=daemon_caps,
                )
            else:
                daemon_caps = self._parse_workbench_operator_capabilities()
                payload = inspect_session_managed_operators(
                    store=self.server.chat_store,
                    registry_path=self.server.registry_path,
                    runtime_root=Path(runtime_root) if runtime_root is not None else None,
                    session_id=session_id,
                    daemon_capabilities=daemon_caps,
                )
        except KeyError:
            self._send_error("chat session was not found", status=404)
            return True
        except RuntimeError as exc:
            self._send_error(str(exc), status=409, error_code="managed_session_unavailable")
            return True
        except (TypeError, ValueError) as exc:
            self._send_error(str(exc), status=400)
            return True
        except OSError:
            self._send_error("Managed operator settings are temporarily unavailable.", status=503)
            return True
        self._send_json(payload)
        return True
