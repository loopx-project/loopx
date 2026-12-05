"""Loopback-only exact Task request reads over the existing Todo owner."""

from urllib.parse import parse_qs, urlparse

from .todo_source import resolve_chat_todo_source
from ..status_server import is_loopback_host
from ..control_plane.todos.list_readback import list_goal_todos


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


class TodoDetailRequestMixin:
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
            basis = ({"schema_version": "loopx_chat_canonical_update_basis_v0",
                "provider_revision": authority["provider_revision"],
                "source_authority": authority["source_authority"],
                "source_identity": source.source_identity,
                "registry_sha256": source.registry_sha256}
                if authority.get("decision_read_from_provider") is True else None)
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
