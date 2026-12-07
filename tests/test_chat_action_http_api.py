from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from loopx import chat_server
from loopx.chat.action_http_api import ChatActionRequestMixin


class _FakeActionHandler(ChatActionRequestMixin):
    def __init__(self, *, action_service: Any, action_store: Any = None, body: dict[str, Any] | None = None, path: str = "/api/actions") -> None:
        self.server = SimpleNamespace(action_service=action_service, action_store=action_store)
        self.path = path
        self._body = body or {}
        self.sent_json: list[tuple[dict[str, Any], int]] = []
        self.sent_errors: list[tuple[str, int, str | None]] = []

    def _read_json(self, *, max_bytes: int | None = None) -> dict[str, Any]:
        return dict(self._body)

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        self.sent_json.append((payload, status))

    def _send_error(
        self,
        message: str,
        *,
        status: int = 400,
        error_code: str | None = None,
        delivery_state: str | None = None,
    ) -> None:
        self.sent_errors.append((message, status, error_code))


def test_chat_request_handler_inherits_chat_action_request_mixin() -> None:
    assert issubclass(chat_server.ChatRequestHandler, ChatActionRequestMixin)


def test_action_handler_mixin_list_snapshot_and_empty_body_validation() -> None:
    service = SimpleNamespace(
        list_proposals=lambda **kwargs: [{"proposal_id": "prop-1", "query": kwargs}],
        project_task_dispatch=lambda item: {**item, "projected": True},
        load=lambda proposal_id: None if proposal_id == "missing" else {"proposal_id": proposal_id},
        cancel=lambda proposal_id: {"proposal_id": proposal_id, "status": "cancelled"},
    )
    handler = _FakeActionHandler(action_service=service, path="/api/actions?goal_id=demo&status=preview")
    handler._action_list()
    assert handler.sent_json[-1][1] == 200
    assert handler.sent_json[-1][0]["proposals"] == [
        {
            "proposal_id": "prop-1",
            "query": {"goal_id": "demo", "context_kind": None, "status": "preview"},
            "projected": True,
        }
    ]

    handler._action_snapshot("missing")
    assert handler.sent_errors[-1] == ("typed Chat action proposal was not found", 404, "action_not_found")

    non_empty = _FakeActionHandler(action_service=service, body={"unexpected": True})
    non_empty._action_cancel("prop-1")
    assert non_empty.sent_errors[-1] == ("action cancel request must be empty", 400, "invalid_action_cancel")
