"""HTTP transport for original Session Tasks and the existing persisted queue."""

from functools import partial
from typing import Any
from urllib.parse import parse_qs, urlparse

from ...chat.store import CHAT_STORE_SCHEMA_VERSION, public_chat_turn
from ...status_server import is_loopback_host
from .queued_admission import unbound_input_source_denial


class ChatQueueRequestMixin:
    def _project_queue_reply_history(
        self,
        store: Any,
        session: dict[str, Any],
        rows: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return rows
    def _managed_native_turn(self, session_id: str, *, execute: bool = False) -> None:
        from ...control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous
        from .steward_managed_mode import ManagedSessionTurn
        service = ManagedSessionTurn(self.server.runtime_controller)
        try:
            if execute:
                from ...chat.attachments import CHAT_TURN_MAX_BODY_BYTES, validate_chat_turn_envelope
                from ...chat.ingress_common import local_turn_input

                body = self._read_json(max_bytes=CHAT_TURN_MAX_BODY_BYTES)
                validate_chat_turn_envelope(body)
                if "message" in body:
                    owner = self._local_image_controller()
                    fields = {"agent_id", "operation_id", "if_executor_id", "if_permission_mode", "goal_instance_id"}
                    if (owner is None or set(body) - {"message", "attachments"} != fields
                            or not isinstance(body["message"], str)):
                        raise ValueError("select the original local Loop and its current permission")
                    session = self.server.chat_store.load_session(session_id)
                    if not session or session.get("status") == "closed":
                        raise KeyError(session_id)
                    message, _, images = local_turn_input(session, {
                        k: body[k] for k in ("message", "attachments") if k in body}, local_controller=owner)
                    context = self._session_context(session)
                    turn, created = service.instruct(session_id, **{k: body[k] for k in fields},
                        message=message, attachments=images, work_dir=context["project"],
                        objective=str(context["objective"] or context["title"]))
                    self._send_json({"ok": True, "session_id": session_id, "turn_id": turn["turn_id"],
                        "client_turn_id": turn["client_turn_id"], "status": turn["status"], "created": created}, status=202)
                    return
                if set(body) == {"agent_id", "prepare_continuation"} and body["prepare_continuation"] is True:
                    result = service.prepare_continuation(session_id, agent_id=body["agent_id"])
                elif set(body) == {"agent_id", "continue_goal", "if_session_updated_at"}:
                    if body["continue_goal"] is not True or not isinstance(body["if_session_updated_at"], str):
                        raise ValueError("invalid initial continuation request")
                    result = service.configure_continuation(session_id, **body)
                elif set(body) in (
                    {"agent_id", "continue_goal"},
                    {"agent_id", "continue_goal", "reply_route"},
                    {"agent_id", "continue_goal", "reply_routes"},
                    {"agent_id", "continue_goal", "reply_route", "reply_routes"},
                ):
                    result = service.configure_continuation(session_id, **body)
                else:
                    if "owner_wake" in body:
                        if set(body) != {"agent_id", "operation_id", "owner_wake"} or body["owner_wake"] is not True:
                            raise ValueError("invalid managed recheck")
                    elif "if_session_updated_at" in body:
                        if (set(body) != {"agent_id", "operation_id", "if_session_updated_at"}
                                or not isinstance(body["if_session_updated_at"], str)
                                or not body["if_session_updated_at"].strip()):
                            raise ValueError("invalid initial managed Turn request")
                    elif set(body) - {"agent_id", "operation_id", "todo_id"}:
                        raise ValueError("unsupported managed Turn arguments")
                    if "todo_id" in body and body["todo_id"] is None:
                        del body["todo_id"]
                    submit = service.advance if set(body) - {"owner_wake"} == {"agent_id", "operation_id"} else service.submit
                    turn, created = submit(session_id, **body)
                    self._send_json({"ok": True, "session_id": session_id,
                        "turn": public_chat_turn(turn), "created": created}, status=202)
                    return
                self._send_json(result)
                return
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            sources = query.get("calendar_task_sources", ["false"])
            if sources not in (["true"], ["false"]):
                raise ValueError("calendar_task_sources must be one true or false value")
            include_sources = sources == ["true"]
            original_task = query.get("original_task", ["false"])
            if original_task not in (["true"], ["false"]):
                raise ValueError("original_task must be one true or false value")
            include_original_task = original_task == ["true"]
            if (include_sources or include_original_task) and (set(query) - {"calendar_task_sources", "original_task", "agent_id", "operation_id"}
                    or any(len(values) != 1 for values in query.values())):
                raise ValueError("select one original managed Session and Agent for Task sources")
            self._send_json(service.inspect(session_id, agent_id=query.get("agent_id", [None])[0],
                operation_id=query.get("operation_id", [None])[0], include_calendar_task_sources=include_sources,
                include_original_task=include_original_task))
        except KeyError:
            self._send_error("chat session was not found", status=404)
        except EffectRuntimeResponseAmbiguous:
            self._send_error("Could not verify the original request.", status=503,
                             error_code="runtime_response_ambiguous")
        except (TypeError, ValueError, RuntimeError) as exc:
            self._send_error(str(exc), status=409, error_code="managed_turn_unavailable")

    def _dispatch_chat_queue(self, path: str, *, apply: bool) -> bool:
        parts = path.strip("/").split("/")
        if parts[:3] != ["api", "chat", "sessions"] or len(parts) < 5 or parts[4] != "queue":
            return False
        if len(parts) == 5 and not apply:
            self._session_queue(parts[3])
        elif len(parts) == 6 and parts[5] == "reorder" and apply:
            self._reorder_queued_turns(parts[3])
        elif len(parts) == 7 and parts[6] == "input" and apply:
            self._mutate_queued_turn(parts[3], parts[5])
        elif len(parts) == 7 and parts[6] == "steer" and apply:
            self._steer_queued_turn(parts[3], parts[5])
        else:
            return False
        return True

    def _session_queue(self, session_id: str) -> None:
        try:
            store = self.server.chat_store
            session = store.load_session(session_id)
            if session is None:
                raise KeyError("chat session was not found")
            if session.get("steward_context") is not None:
                self.server.runtime_controller.project_contexts.session_context(session)
            else:
                self._session_context(session)
            mutable_source = unbound_input_source_denial(session) is None
            queued, mutation_allowed_ids = store.queued_turns_with_mutation_allowed(
                session_id, strict=True, include_reserved=True
            )
            if not mutable_source:
                mutation_allowed_ids = set()
            rows: list[dict[str, Any]] = []
            for turn in queued:
                # Reuse history's exact admission/source checks before truncating;
                # a preview cannot decode a partial context envelope.
                original = {"role": "user", "origin": turn.get("origin"),
                            "turn_id": turn["turn_id"], "text": str(turn.get("message") or "")}
                visible = self._project_queue_reply_history(store, session, [original])[0]
                text = visible.get("reply_context", {}).get("source_text", original["text"])
                rows.append({
                    "turn_id": turn["turn_id"],
                    "created_at": turn["created_at"],
                    "origin": turn.get("origin"),
                    "preview": text[:240],
                    "character_count": len(text),
                    "attachment_count": len(turn.get("attachments") or []),
                    "steering": turn.get("_queue_steering"),
                    "input_revision": turn.get("input_revision", 0),
                    "input_mutation_allowed": turn["turn_id"] in mutation_allowed_ids,
                    "mutation": turn.get("_queue_mutation"),
                })
            self._send_json({"ok": True, "schema_version": CHAT_STORE_SCHEMA_VERSION,
                             "session_id": session_id, "active_turn_id": session.get("active_turn_id"), "turns": rows})
        except KeyError:
            self._send_error("chat session was not found", status=404)
        except ValueError as exc:
            self._send_error(str(exc), status=400)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, RuntimeError):
            self._send_error("Queued messages are temporarily unavailable", status=503)

    def _mutate_queued_turn(self, session_id: str, queued_turn_id: str) -> None:
        try:
            controller = self.server.runtime_controller
            # Reuse current Session/source admission without requiring native
            # steering support. Bound sources retain their original input entry.
            controller._require_steering_session(session_id)
            result = controller.store.mutate_queued_input(session_id, queued_turn_id, self._read_json())
            self._send_json({"ok": True, **result})
        except KeyError:
            self._send_error("chat turn was not found", status=404)
        except ValueError as exc:
            self._send_error(str(exc), status=400)
        except RuntimeError as exc:
            self._send_error(str(exc), status=409, error_code=str(exc))
        except OSError:
            self._send_error("Queue change is unconfirmed; retry the original operation", status=503)

    def _reorder_queued_turns(self, session_id: str) -> None:
        try:
            controller = self.server.runtime_controller
            controller._require_steering_session(session_id)
            result = controller.store.reorder_queued_turns(session_id, self._read_json())
            self._send_json({"ok": True, **result})
        except KeyError:
            self._send_error("chat session was not found", status=404)
        except ValueError as exc:
            self._send_error(str(exc), status=400)
        except RuntimeError as exc:
            self._send_error(str(exc), status=409, error_code=str(exc))
        except OSError:
            self._send_error("Queue order change is unconfirmed; retry the operation", status=503)

    def _steer_queued_turn(self, session_id: str, queued_turn_id: str) -> None:
        try:
            body = self._read_json()
            if set(body) != {"target_turn_id", "client_ingress_id"}:
                raise ValueError("target_turn_id and client_ingress_id are required")
            for key in body:
                if not isinstance(body[key], str) or not body[key] or len(body[key]) > 160:
                    raise ValueError("invalid queue steering identity")
            controller = self.server.runtime_controller
            steer = controller.steer_queued_turn
            if is_loopback_host(str(self.server.server_address[0])):
                from .queued_admission import steer_queued_web_turn
                steer = partial(steer_queued_web_turn, controller)
            result = steer(session_id=session_id,
                queued_turn_id=queued_turn_id, expected_turn_id=body["target_turn_id"],
                client_ingress_id=body["client_ingress_id"])
            self._send_json({"ok": True, **result})
        except KeyError:
            self._send_error("chat turn was not found", status=404)
        except ValueError as exc:
            self._send_error(str(exc), status=400)
        except RuntimeError as exc:
            self._send_error(str(exc), status=409, error_code=str(exc))
        except OSError:
            self._send_error("Queue steering is temporarily unavailable; retain the original request", status=503)
