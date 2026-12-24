from __future__ import annotations

from loopx.control_plane.agents import supervisor


def test_supervisor_policy_wire_slices_omit_unrelated_goal_attention_and_run_fields(monkeypatch) -> None:
    captured: list[dict[str, object]] = []

    def fake_rpc(method: str, params: dict[str, object]) -> dict[str, object]:
        assert method == "agent.supervisor.policy"
        captured.append(params)
        op = params["operation"]
        if op == "peer_supervisor_for_goal":
            return {
                "result": {
                    "schema_version": "peer_supervisor_v0",
                    "agent_id": "sup-a",
                    "supervised_agents": ["peer-1"],
                    "execution_mode": "proposal_only",
                }
            }
        if op == "project_supervised_peer_alerts":
            return {"result": None}
        return {"result": {"ok": True}}

    monkeypatch.setattr(supervisor, "effect_runtime_result", fake_rpc)

    bloated_goal = {
        "id": "goal-a",
        "authority_registry": {"blob": "x" * 4096},
        "authority_sources": {"blob": "y" * 4096},
        "coordination": {
            "supervisor": {"agent_id": "sup-a", "supervised_agents": ["peer-1"]},
            "registered_agents": ["sup-a", "peer-1"],
            "unrelated": "z" * 1024,
        },
    }
    bloated_status = {
        "ok": True,
        "attention_queue": {
            "items": [
                {"goal_id": "other-goal", "status": "idle", "huge_blob": "a" * 8192},
                {
                    "goal_id": "goal-a",
                    "status": "active",
                    "waiting_on": "codex",
                    "severity": "info",
                    "recommended_action": "continue",
                    "huge_blob": "b" * 8192,
                    "project_asset": {
                        "user_todos": {"open": 2, "items": ["c" * 4096]},
                        "other_section": "d" * 4096,
                    },
                },
            ]
        },
        "agent_management_projection": {
            "agents": [
                {
                    "agent_id": "peer-1",
                    "stale_claim_hint": None,
                    "large_detail": "e" * 4096,
                }
            ]
        },
    }
    bloated_runs = [
        {
            "agent_id": "peer-1",
            "status": "failed",
            "result_kind": "writeback_failed",
            "summary": "f" * 4096,
        },
        {
            "agent_id": "unsupervised-peer",
            "status": "failed",
            "summary": "g" * 4096,
        },
    ]

    sup = supervisor.peer_supervisor_for_goal(bloated_goal)
    assert sup is not None
    supervisor.project_supervised_peer_alerts(
        goal=bloated_goal,
        current_agent_id="sup-a",
        status_payload=bloated_status,
        latest_runs=bloated_runs,
    )
    supervisor.build_supervisor_observation_packet(
        goal_id="goal-a",
        supervisor=sup,
        status_payload=bloated_status,
        evidence_logs={},
    )

    by_op = {row["operation"]: row for row in captured}
    goal_wire = by_op["peer_supervisor_for_goal"]["goal"]
    assert set(goal_wire.keys()) == {"coordination"}
    assert set(goal_wire["coordination"].keys()) == {"supervisor", "registered_agents"}

    alert_call = by_op["project_supervised_peer_alerts"]
    assert "attention_queue" not in alert_call["status_payload"]
    assert alert_call["status_payload"]["agent_management_projection"]["agents"] == [
        {"agent_id": "peer-1", "stale_claim_hint": None}
    ]
    assert alert_call["latest_runs"] == [
        {"agent_id": "peer-1", "status": "failed", "result_kind": "writeback_failed"}
    ]

    obs_call = by_op["build_supervisor_observation_packet"]
    obs_items = obs_call["status_payload"]["attention_queue"]["items"]
    assert len(obs_items) == 1
    assert obs_items[0]["goal_id"] == "goal-a"
    assert "huge_blob" not in obs_items[0]
    assert obs_items[0]["project_asset"] == {"user_todos": {"open": 2}}


def test_supervisor_policy_preserves_tuple_backed_status_rows() -> None:
    goal = {
        "id": "goal-tuple",
        "coordination": {
            "registered_agents": ["sup-a", "peer-1"],
            "supervisor": {
                "enabled": True,
                "agent_id": "sup-a",
                "supervises": ["peer-1"],
            },
        },
    }
    sup = supervisor.peer_supervisor_for_goal(goal)
    assert sup is not None

    attention_item = {
        "goal_id": "goal-tuple",
        "status": "blocked",
        "user_todos": {"open_count": 2},
        "project_asset": {"user_todos": {"open_count": 2}},
    }
    peer_agent = {"agent_id": "peer-1", "stale_claim_hint": True}

    list_status = {
        "ok": True,
        "attention_queue": {"items": [attention_item]},
        "agent_management_projection": {"agents": [peer_agent]},
    }
    tuple_status = {
        "ok": True,
        "attention_queue": {"items": (attention_item,)},
        "agent_management_projection": {"agents": (peer_agent,)},
    }

    list_obs = supervisor.build_supervisor_observation_packet(
        goal_id="goal-tuple",
        supervisor=sup,
        status_payload=list_status,
        evidence_logs={},
    )
    tuple_obs = supervisor.build_supervisor_observation_packet(
        goal_id="goal-tuple",
        supervisor=sup,
        status_payload=tuple_status,
        evidence_logs={},
    )
    assert tuple_obs["goal"] == list_obs["goal"]
    assert tuple_obs["goal"]["status"] == "blocked"
    assert tuple_obs["goal"]["user_open_count"] == 2

    list_alerts = supervisor.project_supervised_peer_alerts(
        goal=goal,
        current_agent_id="sup-a",
        status_payload=list_status,
        latest_runs=[],
    )
    tuple_alerts = supervisor.project_supervised_peer_alerts(
        goal=goal,
        current_agent_id="sup-a",
        status_payload=tuple_status,
        latest_runs=(),
    )
    assert tuple_alerts == list_alerts
    assert tuple_alerts["alert_count"] == 1
    assert tuple_alerts["alerts"][0]["reason_code"] == "peer_stale_claim"

    empty_status = {
        "ok": True,
        "attention_queue": {"items": ()},
        "agent_management_projection": {"agents": ()},
    }
    empty_alerts = supervisor.project_supervised_peer_alerts(
        goal=goal,
        current_agent_id="sup-a",
        status_payload=empty_status,
        latest_runs=(),
    )
    assert empty_alerts is None
