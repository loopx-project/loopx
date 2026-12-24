"""Loopback Task detail and reviewed handoff through the existing Todo owner."""

from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .todo_source import resolve_chat_todo_source
from ..status_server import is_loopback_host
from ..control_plane.todos.list_readback import list_goal_todos


_REVIEW_FIELDS = {"schema_version", "provider_revision", "source_authority", "source_identity", "registry_sha256"}

_PUBLIC_DETAIL_FIELDS = (
    "role",
    "title",
    "priority",
    "claimed_by",
    "bound_agent",
    "blocks_agent",
    "task_class",
    "action_kind",
    "task_domain",
    "note",
    "evidence",
    "reason",
    "blocked_reason",
    "resume_when",
    "resume_ready",
    "resume_condition",
    "completed_at",
    "successor_todo_ids",
    "unblocks_todo_id",
    "superseded_by",
    "completion_validation_required",
    "completion_validation_sha256",
    "completion_validation_revision",
    "completion_validation_revision_history",
    "review_materials",
    "target_key",
    "cadence",
    "next_due_at",
    "expires_at",
    "last_checked_at",
    "watch_only",
    "consecutive_no_change",
    "material_change",
)


def _review_basis(source, authority):
    from .todo_action_contracts import CANONICAL_UPDATE_BASIS_SCHEMA_VERSION

    return {"schema_version": CANONICAL_UPDATE_BASIS_SCHEMA_VERSION,
            "provider_revision": authority["provider_revision"],
            "source_authority": authority["source_authority"],
            "source_identity": source.source_identity,
            "registry_sha256": source.registry_sha256}


def _task_output_checks(source, goal, todo, rows):
    """Resolve at most one current basis for this private page, only on demand."""
    from ..control_plane.collaboration.inbox import checked_output_basis
    from ..control_plane.effect_runtime import effect_runtime_result

    cited = [(row["agent_id"], reply) for row in rows for reply in row["return_replies"]
             if "checked_output" in reply]
    if not cited:
        return
    try:
        basis = checked_output_basis(source.runtime_root, source.registry_path, goal, todo)
    except (ValueError, RuntimeError, OSError):
        basis = None
    result = effect_runtime_result("collaboration.result.task_checked_outputs", {
        "todo_id": todo, "basis": basis,
        "citations": [{"producer": producer, "citation": reply.pop("checked_output")}
                      for producer, reply in cited],
    })
    for (_, reply), observed in zip(cited, result["items"], strict=True):
        reply["checked_output"] = observed


def _return_summary(row):
    # The inbox owns the result order and decisions. Keep private messages,
    # other linked tasks, diagnostic text and evidence bodies out of this read.
    replies = row["return_replies"]
    return {
        **{key: row[key] for key in ("request_id", "agent_id", "source_agent_id", "request_revision") if key in row},
        **{key: {field: row[key].get(field) for field in ("status", "at")}
           for key in ("delivery", "read", "decision")},
        "evidence_count": len(row["evidence_refs"]),
        "has_warnings": bool(row["warnings"]) or row.get("evidence_unavailable") is True,
        "return_count": len(replies),
        "return_replies": [
            {key: reply[key] for key in ("phase", "result_key", "request_revision", "status", "created_at",
                                         "delivered_at", "requester_disposition", "checked_output") if key in reply}
            for reply in replies[-16:]
        ],
    }


class TodoDetailRequestMixin:
    def _todo_get_routes(self) -> dict[str, Callable[[], None]]:
        return {
            "/api/chat/todo/handoff": self._todo_handoff,
            "/api/chat/todo/detail": self._todo_detail,
            "/api/chat/todo/returns": self._todo_returns,
        }

    def _todo_handoff(self, *, post: bool = False) -> None:
        """Share the original session and source checks across preview and explicit confirmation."""
        from ..chat import _stable_digest
        from ..agent_registry import registered_agent_ids_for_goal
        from ..capabilities.native_chat.managed_worktree import observed_worktree
        from ..capabilities.native_chat.steward_managed_mode import registered_managed_session_identity
        from ..control_plane.effect_runtime import CANONICAL_AUTHORITY_READ_TIMEOUT_SECONDS, effect_runtime_result
        from ..thread_agent_binding import resolve_thread_agent_binding

        if not is_loopback_host(str(self.server.server_address[0])):
            return self._send_error("Task previews require a loopback server.", status=403)
        if not self._require_loopback_origin():
            return
        query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        identity = {"goal_id", "agent_id", "goal_instance_id", "session_id"}
        # A draft has no recipient. Keep the session summary unselectable
        # and require the full task basis for either owner action.
        basis = _REVIEW_FIELDS
        drafting = post and "target_agent_id" not in query
        selection = {"todo_id"} | basis
        if not drafting:
            selection.add("target_agent_id")
        selected = selection <= set(query)
        extra = set(query) - identity
        if selected:
            extra -= selection
        if (extra not in ({"host_surface"}, {"if_session_updated_at"})
                or not identity <= set(query)
                or any(len(v) != 1 or (not v[0] and k != "goal_instance_id") for k, v in query.items())):
            return self._send_error("Select one original Agent session.", status=400)
        managed = selected and "if_session_updated_at" in query
        owner = self.headers.get_all("X-LoopX-Local-Owner", []) == ["1"]
        if post and (not managed or not owner):
            return self._send_error("Select a managed session as the local owner.", status=403)
        goal, agent, session_id = (query[k][0] for k in ("goal_id", "agent_id", "session_id"))
        instance = query["goal_instance_id"][0] or None

        def original_source():
            source = resolve_chat_todo_source(self.server, goal)
            session = None
            if "host_surface" in query:
                binding = resolve_thread_agent_binding(source.goal, host_surface=query["host_surface"][0],
                                                       thread_id=session_id, exact_surface=True)
                if (binding["status"] != "bound" or len(binding["matches"]) != 1 or binding["agent_id"] != agent
                        or binding["thread_id"] != session_id or binding["host_surface"] != query["host_surface"][0]):
                    raise ValueError("Attached session changed")
            else:
                session = self.server.chat_store.load_session(session_id)
                if (not session or session.get("session_id") != session_id or session.get("status") != "ready"
                        or session.get("active_turn_id") or session.get("updated_at") != query["if_session_updated_at"][0]):
                    raise ValueError("Managed session changed")
            current = registered_managed_session_identity(registry_path=source.registry_path, goal_id=goal,
                                                         agent_id=agent, session=session)
            if current["goal_instance_id"] != instance or source.goal.get("goal_instance_id") != instance:
                raise ValueError("Goal changed")
            workspace = Path(source.goal["repo"]).resolve()
            if managed and owner:
                workspace = observed_worktree(self.server.chat_store, session) or workspace
            return source, workspace

        try:
            source, workspace = original_source()
            scope: dict[str, object] = {"inspect_claims": True}
            if selected:
                source.require_review({"source_identity": query["source_identity"][0]})
                if query["registry_sha256"][0] != source.registry_sha256:
                    raise ValueError("Task registration changed")
                scope = {"todo_id": query["todo_id"][0],
                         "expected_provider_revision": query["provider_revision"][0]}
                if not drafting:
                    scope["target_agent_id"] = query["target_agent_id"][0]
            request = {
                **scope, "runtime_root": str(source.runtime_root),
                "goal_id": goal, "agent_id": agent, "session_id": session_id,
                "registered_agents": registered_agent_ids_for_goal(source.goal),
                "workspace": str(workspace),
            }
            review_id = None
            if managed and owner:
                if not drafting:
                    request["review_outputs"] = True
                review_id = _stable_digest({"selection": query, "workspace": str(workspace),
                                            "routing": source.routing_registry_witness}, length=64)
            if post:
                body = self._read_json(max_bytes=32768 if drafting else 1024)
                if drafting:
                    context = body.get("context")
                    if not isinstance(context, dict) or set(context) - {
                            "work_summary", "approaches_tried", "next_steps", "files_touched"}:
                        raise ValueError("Review the handoff fields")
                    request.update(idle=True, context=context)
                    if set(body) == {"preview_draft", "context"} and body["preview_draft"] is True:
                        request.update(action="inspect", draft=True)
                    elif (set(body) == {"confirm_prepare", "context", "draft_id", "review_id"}
                          and body["confirm_prepare"] is True and isinstance(body["draft_id"], str)
                          and body["review_id"] == _stable_digest({"selection": review_id, "draft": body["draft_id"]}, length=64)):
                        review_id = body["review_id"]
                        request.update(action="prepare", draft_id=body["draft_id"],
                                       operation_id="chat-prepare:" + review_id)
                    else:
                        raise ValueError("Review the draft before saving")
                else:
                    if (body.get("confirm_transfer") is not True or set(body) != {"confirm_transfer", "review_id"}
                            or body["review_id"] != review_id or review_id is None):
                        raise ValueError("Review the original selection")
                    request.update(action="transfer", operation_id="chat-handoff:" + review_id)
                receipt = self._reviewed_task(source, workspace, request, original_source, review_id,
                                              {k: query[k][0] for k in basis})
                return self._send_json({"goal_instance_id": instance, **receipt})
            result = effect_runtime_result("coordination.local_authority.todo_continuation",
                {"action": "inspect", **request}, timeout=CANONICAL_AUTHORITY_READ_TIMEOUT_SECONDS)
            if (result.get("ok") is not True or result.get("decision_read_from_provider") is not True
                    or result.get("legacy_fallback_used") is not False or result.get("goal_id") != goal
                    or result.get("agent_id") != agent or original_source() != (source, workspace)):
                raise ValueError("Task source changed")
            if selected:
                preview = result["preview"]
                if (_review_basis(source, result) != {key: query[key][0] for key in basis}
                        or result.get("target_agent_id") != scope["target_agent_id"]
                        or not isinstance(preview, dict) or preview.get("todo_id") != scope["todo_id"]
                        or preview.get("claimed_by") != agent or preview.get("agent_id") != agent
                        or preview.get("goal_id") != goal or preview.get("provider_revision") != result["provider_revision"]):
                    raise ValueError("Selected task changed")
            confirmation = {}
            if review_id and (result["preview"].get("recorded_outputs") or {}).get("ready") is True:
                confirmation["review_id"] = review_id
            field = "target_agent_id" if selected else "claimed_count"
            return self._send_json({"ok": True, "goal_instance_id": instance, **confirmation,
                **{k: result[k] for k in ("goal_id", "agent_id", "provider_revision", field, "preview")}})
        except (KeyError, TypeError, ValueError, RuntimeError, OSError):
            return self._send_error("Refresh the original Agent session to check its tasks.", status=409)

    def _reviewed_task(self, source, workspace, request, original_source, review_id, basis):
        from ..chat import _stable_digest
        from .session_open import require_regular_session_paths
        from ..control_plane.coordination.authority_source_capture import authority_registry_source
        from ..control_plane.effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS, effect_runtime_result
        from ..control_plane.quota.unsettled_host_turn import owed_host_turn_recovery
        from ..control_plane.todos.provider_projection import settle_canonical_todo_projection
        from ..file_lock import exclusive_cross_runtime_file_lock
        from ..rollout_event_log import rollout_event_log_path

        goal, agent, sid = (request[k] for k in ("goal_id", "agent_id", "session_id"))
        store = self.server.chat_store
        require_regular_session_paths(store, sid)
        log = rollout_event_log_path(source.runtime_root, goal)
        log.parent.mkdir(parents=True, exist_ok=True)
        # Serialize with host admission and session changes. Never reuse the
        # browser's view as proof of idle execution or rebase onto a new head.
        with exclusive_cross_runtime_file_lock(log, operation="reviewed_task_handoff"), \
                store._locked_session_path(sid, "reviewed_task_handoff"):
            if (original_source() != (source, workspace)
                    or store.queued_turns(sid, strict=True, include_reserved=True)
                    or owed_host_turn_recovery(registry_path=source.registry_path, runtime_root=source.runtime_root,
                                               goal_id=goal, agent_id=agent) is not None):
                raise ValueError("Finish pending work in the original session")
            existing = list_goal_todos(**source.writer_scope(), goal_id=goal, role="agent", todo_id=request["todo_id"])
            authority = existing.get("authority_read") or {}
            # The operation receipt handles exact retries after the provider revision advances.
            if (authority.get("decision_read_from_provider") is not True
                    or _review_basis(source, authority) != {**basis, "provider_revision": authority["provider_revision"]}):
                raise ValueError("Task authority changed")
            with authority_registry_source(source.registry_path, routing_registry_witness=source.routing_registry_witness) as witness:
                if witness["sha256"] != source.registry_sha256:
                    raise ValueError("Task registration changed")
                result = effect_runtime_result("coordination.local_authority.todo_continuation", {
                    **request,
                    "expected_registry_sha256": source.registry_sha256, "registry_source": witness,
                }, timeout=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS)
        if (result.get("ok") is not True or result.get("decision_read_from_provider") is not True
                or result.get("legacy_fallback_used") is not False or result.get("source_authority") != basis["source_authority"]
                or any(result.get(k) != request[k] for k in ("goal_id", "todo_id", "agent_id"))):
            raise ValueError("Task source changed")
        scope = {"ok": True, "goal_id": goal, "todo_id": request["todo_id"]}
        if request["action"] == "inspect":
            draft = result["draft"]
            if (result.get("action") != "inspect" or _review_basis(source, result) != basis
                    or original_source() != (source, workspace) or draft["recorded_outputs"]["ready"] is not True):
                raise ValueError("Draft changed")
            return {**scope, "agent_id": agent, "provider_revision": result["provider_revision"],
                    "review_id": _stable_digest({"selection": review_id, "draft": draft["id"]}, length=64),
                    "draft_id": draft["id"], "work_summary": draft["context"]["work_summary"],
                    "failed_attempt_count": draft["failed_attempt_count"], "recorded_outputs": draft["recorded_outputs"]}
        receipt = result.get("result") or {}
        preparing = request["action"] == "prepare"
        expected = agent if preparing else request["target_agent_id"]
        if preparing:
            if (result.get("action") != "prepare" or result.get("note_readback_verified") is not True
                    or receipt.get("operation_id") != request["operation_id"]):
                raise ValueError("The note could not be confirmed")
        elif (receipt.get("transferred") is not True or result.get("target_agent_id") != expected
              or receipt.get("claimed_by") != expected):
            raise ValueError("The transfer could not be confirmed")
        delivery = settle_canonical_todo_projection(result, registry_path=source.registry_path,
                                                     runtime_root=source.runtime_root, goal_id=goal)
        # A replay proves the earlier commit. Show success only for a matching current assignment.
        read = list_goal_todos(**source.writer_scope(), goal_id=goal, role="agent", todo_id=request["todo_id"])
        todo = read.get("todo") or {}
        authority = read.get("authority_read") or {}
        if (original_source() != (source, workspace) or todo.get("todo_id") != request["todo_id"]
                or todo.get("claimed_by") != expected or authority.get("decision_read_from_provider") is not True
                or authority.get("source_authority") != basis["source_authority"]
                or (preparing and authority["provider_revision"] != result["provider_revision"])):
            raise ValueError("Refresh the current task owner")
        return {**scope, "claimed_by": todo["claimed_by"], **({"prepared": True} if preparing else {}),
                "review_id": review_id, "projection_delivery": delivery.get("projection_delivery")}

    def _todo_returns(self) -> None:
        """Read one page only for the original Task detail and the local owner."""
        if (not is_loopback_host(str(self.server.server_address[0]))
                or self.headers.get_all("X-LoopX-Local-Owner", []) != ["1"]):
            return self._send_error("Task returns require the local owner.", status=403)
        if not self._require_loopback_origin():
            return
        params = parse_qs(urlparse(self.path).query, keep_blank_values=True)
        required = _REVIEW_FIELDS | {"goal_id", "todo_id"}
        offset = params.get("offset", ["0"])[0]
        if (set(params) - {"offset"} != required or any(len(v) != 1 or not v[0] for v in params.values())
                or not offset.isascii() or not offset.isdecimal() or len(offset) > 8):
            return self._send_error("Select one Task from its current detail.", status=400)
        goal, todo = params["goal_id"][0], params["todo_id"][0]
        basis = {key: params[key][0] for key in _REVIEW_FIELDS}

        def verify(source):
            page = list_goal_todos(**source.writer_scope(), goal_id=goal, role="agent", todo_id=todo,
                                   include_acceptance=False)
            authority = page.get("authority_read") or {}
            item = page.get("todo") or {}
            if (page.get("ambiguous") or item.get("todo_id") != todo or item.get("role") != "agent"
                    or authority.get("decision_read_from_provider") is not True
                    or authority.get("legacy_fallback_used") is not False or _review_basis(source, authority) != basis):
                raise ValueError("Task detail changed")

        try:
            from ..capabilities.manager_context.tracking import query

            source = resolve_chat_todo_source(self.server, goal)
            verify(source)
            history = query(source.runtime_root, source.registry_path, goal_ids=[goal], owner_scope=True,
                            related_todo_id=todo, include_checked_outputs=True, offset=int(offset), limit=8)
            rows = [_return_summary(row) for row in history["rows"]]
            _task_output_checks(source, goal, todo, rows)
            verify(source)
            if history.get("related_todo_id") != todo or resolve_chat_todo_source(self.server, goal) != source:
                raise ValueError("Task source changed")
            self._send_json({
                "ok": True, "goal_id": goal, "todo_id": todo, "review_basis": basis, "offset": int(offset),
                "observed_at": history["observed_at"], "coverage": history["coverage"],
                "matched": history["matched"], "rows": rows,
            })
        except ValueError:
            self._send_error("Refresh the Task detail before reading returns.", status=409)
        except (KeyError, TypeError, RuntimeError, OSError):
            self._send_error("Task returns are unavailable. Retry when the source is available.", status=503)

    def _todo_detail(self) -> None:
        if not is_loopback_host(str(self.server.server_address[0])):
            self._send_error("Task requests require a loopback LoopX Chat server.", status=403)
            return
        if not self._require_loopback_origin():
            return
        query = parse_qs(urlparse(self.path).query)
        if any(len(query.get(key, [])) != 1 for key in ("goal_id", "todo_id")):
            self._send_error("Choose one Goal and Task to read.", status=400)
            return
        goal_id, todo_id = query["goal_id"][0], query["todo_id"][0]
        roles = query.get("role")
        if roles is not None and (len(roles) != 1 or roles[0] not in {"agent", "user"}):
            self._send_error("Task role must be agent or user.", status=400)
            return
        requested_role = roles[0] if roles else None
        try:
            if not self.server.registry_path.is_file():
                raise OSError("Task registry is unavailable")
            source = resolve_chat_todo_source(self.server, goal_id)
            payload = list_goal_todos(
                **source.writer_scope(), goal_id=goal_id,
                role=requested_role or "agent", todo_id=todo_id,
            )
            if requested_role is None and payload.get("todo") is None and not payload.get("ambiguous"):
                payload = list_goal_todos(
                    **source.writer_scope(), goal_id=goal_id,
                    role="user", todo_id=todo_id,
                )
            if payload.get("ambiguous"):
                self._send_error("The Task source is ambiguous. Refresh its Goal.", status=409)
                return
            item = payload.get("todo")
            if item is None:
                self._send_error("The Task is no longer available in this Goal.", status=404)
                return
            current = resolve_chat_todo_source(self.server, goal_id)
            if (current.source_identity, current.registry_sha256) != (
                    source.source_identity, source.registry_sha256):
                raise OSError("Task registration changed during the read")
            authority = payload.get("authority_read") or {}
            # Echo the same canonical CAS used by the existing Chat edit owner.
            # Legacy display reads deliberately cannot authorize inline edits.
            basis = _review_basis(source, authority) if authority.get("decision_read_from_provider") is True else None
            extra = {
                field: item[field]
                for field in _PUBLIC_DETAIL_FIELDS
                if field in item and item[field] is not None
            }
            self._send_json({
                "ok": True, "goal_id": goal_id, "todo_id": item["todo_id"],
                "text": item["text"], "status": item["status"],
                "archive_state": item.get("archive_state", "active"),
                "updated_at": item.get("updated_at"),
                **extra,
                **({"stride_meta_goal": item["stride_meta_goal"]} if "stride_meta_goal" in item else {}),
                **({"review_basis": basis} if basis is not None else {}),
            })
        except ValueError:
            self._send_error("The Goal or Task source could not be verified.", status=400)
        except (OSError, RuntimeError):
            self._send_error("The Task request could not be read. Retry when its source is available.", status=503)
