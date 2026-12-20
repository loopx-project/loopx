"""Owner-local report reading and explicit feedback to the authorized Steward."""
from contextlib import contextmanager
import hashlib
import time
from urllib.parse import parse_qs, urlparse

from ..capabilities.periodic_report.review import report_review_inventory, read_report_review
from ..control_plane.coordination.local_authority import CanonicalAuthorityRequired


class ReportReviewsRequestMixin:
    def _report_review_destination(self) -> None:
        from datetime import datetime, timezone

        from ..capabilities.periodic_report.cadence import report_cadence_next_due_at
        from ..capabilities.periodic_report.goal_configuration import configuration_summary, uses_default_review_destination
        from ..capabilities.periodic_report.review import resolve_default_report_feedback_route

        goal_id = parse_qs(urlparse(self.path).query).get("goal_id", [""])[0]
        try:
            if self._goal_result_scope(goal_id) is None:
                return
            _, goal = self._registry_and_goal(goal_id)
            config = configuration_summary(goal) or {}
            configured = uses_default_review_destination(config)
            enabled = configured and config.get("enabled") is True
            bindings = self.server.runtime_controller.project_contexts.conversation_bindings
            self._send_json({
                "ok": True,
                "available": resolve_default_report_feedback_route(goal_id, bindings) is not None,
                "configured": configured,
                "enabled": enabled,
                "next_due_at": report_cadence_next_due_at(config["schedule"], now=datetime.now(timezone.utc))
                if enabled and config.get("schedule") is not None else None,
            })
        except (KeyError, OSError, TypeError, ValueError, RuntimeError):
            self._send_error("The default review destination could not be verified.", status=503)

    @contextmanager
    def _feedback_review(self, root, goal_id: str, todo_id: str):
        """Retry only snapshot contention, outside the Goal locks and before admission."""
        from ..chat.store import ChatSessionBusyError
        from ..control_plane.collaboration.goal_instance_scope import collaboration_goal_scope

        controller = self.server.runtime_controller
        original = None
        for delay in (0.02, 0.06, None):
            with collaboration_goal_scope(self.server.registry_path, goal_id=goal_id, agents=(),
                                          require_active=True, lock_registry=True) as scope:
                identity = (scope.profile_id, scope.current_goal_ref)
                if original is not None and original != identity:
                    raise ValueError("The original report Goal lifetime changed")
                original = identity
                try:
                    item = read_report_review(registry_path=self.server.registry_path, runtime_root=root,
                        goal_id=goal_id, todo_id=todo_id, session_store=controller.store,
                        bindings=controller.project_contexts.conversation_bindings, for_submission=True)
                except ChatSessionBusyError as exc:
                    if delay is None:
                        raise TimeoutError("The report conversation is busy") from exc
                else:
                    yield item
                    return
            time.sleep(delay)

    def _send_report_feedback(self, todo_id: str) -> None:
        from ..capabilities.native_chat.queued_admission import enqueue_report_feedback

        goal_id = parse_qs(urlparse(self.path).query).get("goal_id", [""])[0]
        try:
            root = self._goal_result_scope(goal_id)
            if root is None:
                return
            payload = self._read_json(max_bytes=48_000)
            if set(payload) != {"bundle_sha256", "binding_id", "session_id", "feedback"}:
                raise ValueError("Unexpected report feedback fields")
            feedback = payload["feedback"]
            if not isinstance(feedback, str) or not feedback.strip() or len(feedback) > 8000:
                raise ValueError("Enter between 1 and 8000 characters of feedback")
            controller = self.server.runtime_controller
            with self._feedback_review(root, goal_id, todo_id) as item:
                row = item["review"]
                route = {"kind": "bound", "binding_id": payload["binding_id"], "session_id": payload["session_id"]}
                agent = row.get("bound_agent") or row.get("created_by")
                if (item.get("feedback_route") != route or row["bundle_sha256"] != payload["bundle_sha256"]
                        or row.get("superseded_by") or not agent):
                    raise ValueError("The feedback conversation or edition changed. Refresh the report.")
                digest = row["bundle_sha256"]
                message = (f"Report feedback\nGoal: {goal_id}\nAgent: {agent}\nTodo: {todo_id}\n"
                           f"Material SHA-256: {digest}\n\n{feedback.strip()}")
                turn_key = hashlib.sha256(message.encode()).hexdigest()
                turn, _ = enqueue_report_feedback(controller, session_id=route["session_id"],
                    binding_id=route["binding_id"], goal_id=goal_id, client_turn_id=f"report-feedback-{turn_key}",
                    message=message)
            self._send_json({"ok": True, "turn_id": turn["turn_id"]}, status=202)
        except (ValueError, KeyError, TypeError):
            self._send_error("The feedback conversation or edition could not be verified. Refresh the report.",
                             status=409, error_code="report_feedback_route_changed")
        except (OSError, RuntimeError):
            self._send_error("Report feedback is unavailable. Retry the same feedback.",
                             status=503, error_code="report_feedback_unavailable")

    def _report_reviews(self, todo_id=None):
        query = parse_qs(urlparse(self.path).query)
        goal_id = query.get("goal_id", [""])[0]
        search = query.get("query", [""])[0]
        try:
            root = self._goal_result_scope(goal_id)
            if root is None:
                return
            if todo_id:
                controller = getattr(self.server, "runtime_controller", None)
                result = read_report_review(registry_path=self.server.registry_path,
                    runtime_root=root, goal_id=goal_id, todo_id=todo_id,
                    session_store=getattr(controller, "store", None),
                    bindings=getattr(getattr(controller, "project_contexts", None), "conversation_bindings", None))
            else:
                result = self.server.completed_todo_pages.page(scope=("report_reviews", goal_id, search),
                    cursor=query.get("cursor", [""])[0], load=lambda: report_review_inventory(
                        registry_path=self.server.registry_path, runtime_root=root, goal_id=goal_id, query=search))
            self._send_json(result)
        except CanonicalAuthorityRequired as exc:
            if todo_id:
                self._send_error(str(exc), status=409, error_code=exc.code)
            else:
                self._send_json({"ok": True, "available": False, "reason_code": exc.code,
                    "items": [], "total": 0, "next_cursor": None})
        except (ValueError, KeyError, TypeError):
            self._send_error("Report or review state changed. Refresh the original material.", status=409)
        except (OSError, RuntimeError):
            self._send_error("Report review is unavailable. Retry the original read.", status=503)
