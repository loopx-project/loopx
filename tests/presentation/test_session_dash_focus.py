from __future__ import annotations

import io
import json
from pathlib import Path

from loopx import dash_server
from loopx.presentation.projections.session_dash import build_session_dash_projection
from loopx.presentation.public_safety import scan_public_boundary_text
from loopx.presentation.renderers.session_dash_html import (
    render_session_dash_html,
    render_session_dash_main,
)


def _unscoped_status_payload() -> dict[str, object]:
    return {
        "ok": True,
        "attention_queue": {
            "items": [
                {
                    "goal_id": "unscoped-alpha",
                    "display_name": "Unscoped Alpha",
                    "status": "active-progress",
                    "waiting_on": "codex",
                    "recommended_action": "Validate focused unassigned dash output.",
                },
                {
                    "goal_id": "unscoped-beta",
                    "display_name": "Unscoped Beta",
                    "status": "active",
                    "waiting_on": "codex",
                    "recommended_action": "Sibling goal that must stay excluded.",
                },
            ]
        },
        "run_history": {
            "run_count": 2,
            "goals": [
                {
                    "id": "unscoped-alpha",
                    "display_name": "Unscoped Alpha",
                    "domain": "engineering",
                    "status": "active-progress",
                    "lifecycle_phase": "adapter_running",
                    "registry_member": True,
                    "latest_runs": [
                        {
                            "generated_at": "2026-12-14T08:00:00Z",
                            "classification": "validated_progress",
                            "recommended_action": "Validate focused unassigned dash output.",
                        }
                    ],
                },
                {
                    "id": "unscoped-beta",
                    "display_name": "Unscoped Beta",
                    "domain": "engineering",
                    "status": "active",
                    "lifecycle_phase": "adapter_running",
                    "registry_member": True,
                    "latest_runs": [],
                },
            ],
        },
        "todo_index": {
            "items": [
                {
                    "todo_id": "todo_a1",
                    "goal_id": "unscoped-alpha",
                    "role": "agent",
                    "status": "open",
                    "done": False,
                },
                {
                    "todo_id": "todo_a2",
                    "goal_id": "unscoped-alpha",
                    "role": "agent",
                    "status": "done",
                    "done": True,
                },
                {
                    "todo_id": "todo_b1",
                    "goal_id": "unscoped-beta",
                    "role": "agent",
                    "status": "open",
                    "done": False,
                },
            ]
        },
        "agent_management_projection": None,
        "usage_summary": {
            "generated_at": "2026-12-14T09:00:00Z",
            "totals": {"runs_24h": 2, "runs_7d": 2},
        },
    }


def test_focus_goal_id_projects_and_renders_unscoped_unassigned_goal() -> None:
    status = _unscoped_status_payload()
    projection = build_session_dash_projection(
        status_payload=status,
        run_history=status["run_history"],  # type: ignore[arg-type]
        todo_index=status["todo_index"],  # type: ignore[arg-type]
        agent_management=None,
        usage_summary=status["usage_summary"],  # type: ignore[arg-type]
        focus_goal_id="unscoped-alpha",
        generated_at="2026-12-14T09:00:00Z",
    )

    assert projection["focus_goal_id"] == "unscoped-alpha"
    assert projection["sessions"] == []
    assert [g["goal_id"] for g in projection["unassigned_goals"]] == ["unscoped-alpha"]
    assert projection["overview"]["session_count"] == 0
    assert projection["overview"]["goal_count"] == 1
    assert projection["overview"]["open_agent_todos"] == 1
    assert projection["overview"]["done_todos"] == 1
    assert projection["overview"]["goals_by_status"]["active"] == 1

    html = render_session_dash_html(projection)
    fragment = render_session_dash_main(projection)
    for rendered in (html, fragment):
        assert 'data-panel="unassigned"' in rendered
        assert 'data-goal-id="unscoped-alpha"' in rendered
        assert "Unscoped Alpha" in rendered
        assert "unscoped-beta" not in rendered
        assert "No sessions projected." not in rendered
    assert scan_public_boundary_text(html)["ok"] is True


def test_focus_goal_id_narrows_multi_goal_session_without_sibling_leak() -> None:
    status = _unscoped_status_payload()
    agent_management = {
        "agents": [
            {
                "agent_id": "shared-worker",
                "agent_model": "peer_v1",
                "profile_role": "builder",
                "state": "active",
                "next_action": "Continue alpha",
                "last_activity_at": "2026-12-14T08:30:00Z",
                "goal_ids": ["unscoped-alpha", "unscoped-beta", "unscoped-alpha"],
            }
        ]
    }
    projection = build_session_dash_projection(
        status_payload=status,
        run_history=status["run_history"],  # type: ignore[arg-type]
        todo_index=status["todo_index"],  # type: ignore[arg-type]
        agent_management=agent_management,
        focus_goal_id="unscoped-alpha",
    )

    assert projection["overview"]["goal_count"] == 1
    assert projection["unassigned_goals"] == []
    assert len(projection["sessions"]) == 1
    session = projection["sessions"][0]
    assert session["goal_count"] == 1
    assert [g["goal_id"] for g in session["goals"]] == ["unscoped-alpha"]

    html = render_session_dash_html(projection)
    assert 'data-goal-id="unscoped-alpha"' in html
    assert "unscoped-beta" not in html


def test_missing_goal_placeholder_is_filtered_fail_closed() -> None:
    projection = build_session_dash_projection(
        status_payload={"ok": True, "attention_queue": {"items": []}},
        run_history={
            "run_count": 0,
            "goals": [
                {
                    "id": "unknown-goal",
                    "status": "legacy-runtime",
                    "registry_member": False,
                    "legacy_runtime_goal": True,
                    "index_exists": False,
                    "unique_runs": 0,
                    "latest_runs": [],
                }
            ],
        },
        focus_goal_id="unknown-goal",
    )

    assert projection["sessions"] == []
    assert projection["unassigned_goals"] == []
    assert projection["overview"]["goal_count"] == 0
    html = render_session_dash_html(projection)
    assert "No sessions projected." in html
    assert 'data-panel="unassigned"' not in html


def test_real_legacy_runtime_goal_with_index_is_preserved_when_focused() -> None:
    projection = build_session_dash_projection(
        status_payload={"ok": True, "attention_queue": {"items": []}},
        run_history={
            "run_count": 3,
            "goals": [
                {
                    "id": "legacy-recorded-goal",
                    "status": "legacy-runtime",
                    "registry_member": False,
                    "legacy_runtime_goal": True,
                    "index_exists": True,
                    "unique_runs": 3,
                    "latest_runs": [
                        {
                            "generated_at": "2026-12-13T10:00:00Z",
                            "classification": "progress_signal",
                        }
                    ],
                }
            ],
        },
        focus_goal_id="legacy-recorded-goal",
    )

    assert [g["goal_id"] for g in projection["unassigned_goals"]] == [
        "legacy-recorded-goal"
    ]
    assert projection["overview"]["goal_count"] == 1


def test_whitespace_focus_goal_id_normalizes_to_fleet_view() -> None:
    status = _unscoped_status_payload()
    projection = build_session_dash_projection(
        status_payload=status,
        run_history=status["run_history"],  # type: ignore[arg-type]
        todo_index=status["todo_index"],  # type: ignore[arg-type]
        focus_goal_id="   ",
    )

    assert projection["focus_goal_id"] is None
    assert [g["goal_id"] for g in projection["unassigned_goals"]] == [
        "unscoped-alpha",
        "unscoped-beta",
    ]


def test_live_dash_server_serves_focused_unscoped_goal(monkeypatch) -> None:
    status = _unscoped_status_payload()
    monkeypatch.setattr(dash_server, "collect_status", lambda **kwargs: status)

    class _StubServer:
        registry_path = Path("registry.json")
        runtime_root_override = None
        goal_id = "unscoped-alpha"
        refresh_seconds = 10
        verbose = False

    class _FakeConn:
        def __init__(self, req: bytes) -> None:
            self._in = io.BytesIO(req)
            self._out = io.BytesIO()

        def makefile(self, mode: str, *args: object) -> io.BytesIO:
            return self._in if "r" in mode else self._out

        def sendall(self, data: bytes) -> None:
            self._out.write(data)

        def close(self) -> None:
            pass

    def _get(path: str) -> tuple[str, str]:
        conn = _FakeConn(
            f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode("ascii")
        )
        dash_server.DashRequestHandler(conn, ("127.0.0.1", 0), _StubServer())  # type: ignore[arg-type]
        raw = conn._out.getvalue().decode("utf-8", "replace")
        head, _, body = raw.partition("\r\n\r\n")
        return head.splitlines()[0], body

    status_line, json_body = _get("/status.json")
    assert "200" in status_line
    payload = json.loads(json_body)
    assert payload["focus_goal_id"] == "unscoped-alpha"
    assert [g["goal_id"] for g in payload["unassigned_goals"]] == ["unscoped-alpha"]

    for route in ("/", "/panel"):
        code_line, html_body = _get(route)
        assert "200" in code_line
        assert 'data-panel="unassigned"' in html_body
        assert 'data-goal-id="unscoped-alpha"' in html_body
        assert "unscoped-beta" not in html_body
        assert "No sessions projected." not in html_body
