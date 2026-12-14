"""Tests for `loopx doctor` Lark event inbox config_digest drift detection."""
from __future__ import annotations

import json
from pathlib import Path

from loopx.control_plane.operator_inbox_binding import local_private_config_digest
from loopx.doctor import collect_doctor


def _write_registry(
    tmp_path: Path,
    *,
    project: Path,
    config_rel: str | None,
    digest: str | None,
    agent_id: str | None = "worker-1",
    goal_status: str = "active",
) -> Path:
    reg_dir = project / ".loopx"
    reg_dir.mkdir(parents=True, exist_ok=True)
    control_plane: dict[str, object] = {}
    if config_rel is not None:
        entry = {"enabled": True, "config_path": config_rel, "config_digest": digest}
        if agent_id:
            control_plane["lark_event_inboxes"] = {agent_id: entry}
        else:
            control_plane["lark_event_inbox"] = entry
    reg_path = reg_dir / "registry.json"
    reg_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "goals": [
                    {
                        "id": "goal-inbox-guard",
                        "repo": str(project),
                        "state_file": ".codex/goals/goal-inbox-guard/ACTIVE_GOAL_STATE.md",
                        "status": goal_status,
                        "control_plane": control_plane,
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return reg_path


def test_doctor_omits_lark_inbox_binding_check_when_unconfigured(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    reg = _write_registry(tmp_path, project=project, config_rel=None, digest=None)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    payload = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    assert all(c.get("id") != "lark_inbox_binding_integrity" for c in payload["checks"])


def test_doctor_detects_drifted_and_unavailable_lark_inbox_bindings_without_auto_execute(
    tmp_path: Path,
) -> None:
    project = tmp_path / "proj"
    cfg_rel = ".loopx/config/collector.json"
    cfg_path = project / cfg_rel
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"enabled": True, "routes": []}), encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    initial_digest = local_private_config_digest(project=project, config_path=cfg_rel)
    assert initial_digest is not None
    reg = _write_registry(
        tmp_path, project=project, config_rel=cfg_rel, digest=initial_digest, agent_id="worker-1"
    )

    # 1. Verified binding is green.
    ok_payload = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    checks = [c for c in ok_payload["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(checks) == 1 and checks[0]["required"] is False and checks[0]["ok"] is True

    # 2. Mutating collector.json causes config_digest drift -> doctor flags red with preview-only command.
    cfg_path.write_text(json.dumps({"enabled": True, "routes": [], "joined_chats_policy": {"enabled": True}}), encoding="utf-8")
    drifted_payload = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    d_checks = [c for c in drifted_payload["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(d_checks) == 1 and d_checks[0]["required"] is False and d_checks[0]["ok"] is False
    detail = str(d_checks[0]["detail"])
    assert "goal-inbox-guard/worker-1 (drifted)" in detail
    assert "configure-goal --goal-id goal-inbox-guard --lark-event-inbox-config .loopx/config/collector.json --lark-event-inbox-agent-id worker-1" in detail
    assert " --execute" not in detail
    assert initial_digest not in detail

    # 3. Updating registry digest clears the warning cleanly.
    updated_digest = local_private_config_digest(project=project, config_path=cfg_rel)
    reg = _write_registry(
        tmp_path, project=project, config_rel=cfg_rel, digest=updated_digest, agent_id="worker-1"
    )
    recovered = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    r_checks = [c for c in recovered["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(r_checks) == 1 and r_checks[0]["ok"] is True

    # 4. Missing config file reports unavailable.
    reg_missing = _write_registry(
        tmp_path, project=project, config_rel=".loopx/config/missing.json", digest=updated_digest, agent_id=None
    )
    missing_payload = collect_doctor(registry_path=reg_missing, runtime_root_override=str(runtime_root))
    m_checks = [c for c in missing_payload["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(m_checks) == 1 and m_checks[0]["ok"] is False
    assert "goal-inbox-guard (unavailable)" in str(m_checks[0]["detail"])


def test_continuation_status_and_supervisor_drift_inspection_surface_inbox_binding_drift(
    tmp_path: Path,
) -> None:
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.control_plane.agents.lark_inbox_binding_doctor import (
        inspect_goal_lark_inbox_binding_drifts,
    )

    project = tmp_path / "proj"
    cfg_rel = ".loopx/config/collector.json"
    cfg_path = project / cfg_rel
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps({"enabled": True, "routes": []}), encoding="utf-8")
    old_digest = local_private_config_digest(project=project, config_path=cfg_rel)
    reg = _write_registry(
        tmp_path, project=project, config_rel=cfg_rel, digest=old_digest, agent_id="worker-1"
    )

    # Before drift: zero findings.
    assert inspect_goal_lark_inbox_binding_drifts(
        registry_path=reg, goal_id="goal-inbox-guard", agent_ids=["worker-1"]
    ) == []

    # After config edit: supervisor drift helper reports exact target/status/blocker without leaking digest.
    cfg_path.write_text(json.dumps({"enabled": True, "routes": [{"route_key": "r1"}]}), encoding="utf-8")
    drifts = inspect_goal_lark_inbox_binding_drifts(
        registry_path=reg, goal_id="goal-inbox-guard", agent_ids=["worker-1"]
    )
    assert drifts == [
        {
            "target": "goal-inbox-guard/worker-1",
            "goal_id": "goal-inbox-guard",
            "agent_id": "worker-1",
            "status": "drifted",
            "blocker": "agent_lark_inbox_config_binding_drift",
        }
    ]
    # Unrelated supervised agent filter excludes worker-1 cleanly.
    assert inspect_goal_lark_inbox_binding_drifts(
        registry_path=reg, goal_id="goal-inbox-guard", agent_ids=["worker-other"]
    ) == []

    # continuation_status exposes inbox_binding_drifted=True when guard carries binding drift.
    class _StubController:
        def __init__(self) -> None:
            self._managed_continuation_checks: dict[str, dict[str, object]] = {}

    ctrl = _StubController()
    drifted_guard = {
        "goal_boundary": {
            "capabilities": {
                "lark_event_inbox": {
                    "binding": {"status": "drifted", "attention_required": True},
                    "urgency": {
                        "projection_status": "unavailable",
                        "blocker": "agent_lark_inbox_config_binding_drift",
                    },
                }
            }
        }
    }
    facts = continuation._inbox_binding_drift_facts(drifted_guard)
    assert facts == {
        "inbox_binding_drifted": True,
        "inbox_binding_status": "drifted",
        "inbox_binding_blocker": "agent_lark_inbox_config_binding_drift",
    }
    continuation.record_check(ctrl, "sess-1", "eligible", action="normal_run", **facts)
    status = continuation.continuation_status(ctrl, {"session_id": "sess-1"})
    assert status["state"] == "eligible"
    assert status["inbox_binding_drifted"] is True
    assert status["inbox_binding_status"] == "drifted"
    assert status["inbox_binding_blocker"] == "agent_lark_inbox_config_binding_drift"

    # Clean guard produces zero drift flags.
    clean_guard = {
        "goal_boundary": {
            "capabilities": {
                "lark_event_inbox": {
                    "binding": {"status": "verified", "attention_required": False},
                    "urgency": {"reply_due": False},
                }
            }
        }
    }
    assert continuation._inbox_binding_drift_facts(clean_guard) == {}
