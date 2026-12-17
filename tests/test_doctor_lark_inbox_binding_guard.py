"""Tests for `loopx doctor` Lark event inbox config_digest drift detection."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from loopx.control_plane.operator_inbox_binding import local_private_config_digest
from loopx.doctor import collect_doctor
from tests.test_native_steward_private import steward as steward_fixture

steward = steward_fixture


def _write_valid_inbox_config(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/demo",
                "capture_scope": "configured_chat_all",
                "bot_identity": "bot_a",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return path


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


def test_doctor_and_ready_score_handle_default_none_registry_in_empty_home(
    tmp_path: Path, monkeypatch
) -> None:
    """Default `collect_doctor(registry_path=None)` and `loopx ready-score` must never crash when empty."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main

    home = tmp_path / "empty-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.delenv("LOOPX_RUNTIME_ROOT", raising=False)
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)

    payload = collect_doctor(registry_path=None, runtime_root_override=str(home / ".loopx"))
    assert all(c.get("id") != "lark_inbox_binding_integrity" for c in payload["checks"])

    buf = io.StringIO()
    with redirect_stdout(buf):
        code = loopx_main(["--runtime-root", str(home / ".loopx"), "--format", "json", "ready-score"])
    assert code == 0
    rs = json.loads(buf.getvalue())
    assert rs.get("ok") is True and rs.get("schema_version") == "loopx_ready_score_report_v0" and "grade" in rs


def test_doctor_counts_unbound_separately_and_flags_missing_goal_level_config_via_configure_goal(
    tmp_path: Path,
) -> None:
    """A real goal-level `configure-goal --lark-event-inbox-config` without digest never claims verified when missing."""
    import io
    import subprocess
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main

    project = tmp_path / "proj-goal-inbox"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    state_file = project / ".codex/goals/demo/ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("# Active Goal State\n", encoding="utf-8")
    cfg_rel = ".loopx/config/demo-inbox.json"
    cfg_path = project / cfg_rel
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/demo",
                "capture_scope": "configured_chat_all",
            }
        ),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    reg = _write_registry(tmp_path, project=project, config_rel=None, digest=None)
    doc = json.loads(reg.read_text(encoding="utf-8"))
    doc["goals"][0]["id"] = "demo"
    doc["goals"][0]["state_file"] = ".codex/goals/demo/ACTIVE_GOAL_STATE.md"
    reg.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = loopx_main(
            [
                "--registry", str(reg),
                "--runtime-root", str(runtime_root),
                "--format", "json",
                "configure-goal",
                "--goal-id", "demo",
                "--lark-event-inbox-config", cfg_rel,
                "--execute",
            ]
        )
    assert rc == 0, buf.getvalue()

    # File present without pinned digest -> ok=True, reported as unbound (never falsely "verified 1").
    present = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    p_checks = [c for c in present["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(p_checks) == 1 and p_checks[0]["ok"] is True
    assert "unbound 1" in str(p_checks[0]["detail"])
    assert "verified 1" not in str(p_checks[0]["detail"])

    # Deleting the config file -> ok=False with unavailable status (never falsely verified!).
    cfg_path.unlink()
    missing = collect_doctor(registry_path=reg, runtime_root_override=str(runtime_root))
    m_checks = [c for c in missing["checks"] if c.get("id") == "lark_inbox_binding_integrity"]
    assert len(m_checks) == 1 and m_checks[0]["ok"] is False
    assert "demo (unavailable)" in str(m_checks[0]["detail"])
    assert "--execute" not in str(m_checks[0]["detail"])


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
                    "binding": {"status": "verified", "config_available": True, "attention_required": False},
                    "urgency": {"reply_due": False},
                }
            }
        }
    }
    assert continuation._inbox_binding_drift_facts(clean_guard) == {}

    # Goal-level config without a pinned digest: missing file reports unavailable, restored file clears alert.
    missing_goal_cfg_guard = {
        "goal_boundary": {
            "capabilities": {
                "lark_event_inbox": {
                    "binding": {
                        "status": "unbound",
                        "config_available": False,
                        "attention_required": False,
                    },
                    "urgency": {"projection_status": "unavailable"},
                }
            }
        }
    }
    unavailable_facts = continuation._inbox_binding_drift_facts(missing_goal_cfg_guard)
    assert unavailable_facts == {
        "inbox_binding_drifted": True,
        "inbox_binding_status": "unavailable",
        "inbox_binding_blocker": "lark_inbox_config_unavailable",
    }
    continuation.record_check(ctrl, "sess-2", "eligible", action="normal_run", **unavailable_facts)
    missing_status = continuation.continuation_status(ctrl, {"session_id": "sess-2"})
    assert missing_status["state"] == "eligible"
    assert missing_status["inbox_binding_drifted"] is True
    assert missing_status["inbox_binding_status"] == "unavailable"

    restored_goal_cfg_guard = {
        "goal_boundary": {
            "capabilities": {
                "lark_event_inbox": {
                    "binding": {
                        "status": "unbound",
                        "config_available": True,
                        "attention_required": False,
                    },
                    "urgency": {"reply_due": False},
                }
            }
        }
    }
    assert continuation._inbox_binding_drift_facts(restored_goal_cfg_guard) == {}


def test_pending_replan_preserves_inbox_drift_facts_for_scheduled_and_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scheduled/blocked replan observations keep both next_eligible_at_ms and inbox drift fields."""
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation

    class _FakeController:
        def __init__(self) -> None:
            self._managed_continuation_checks: dict[str, dict[str, object]] = {}

    class _FakeService:
        def __init__(self) -> None:
            self.controller = _FakeController()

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
    actor = {"session_id": "sess-replan", "goal_id": "g1", "agent_id": "agent-a"}
    for due_ms, expected_state in ((1_900_000_000_000, "scheduled"), (None, "blocked")):
        svc = _FakeService()
        monkeypatch.setattr(
            continuation,
            "next_replan_attempt",
            lambda *args, _due=due_ms, **kwargs: (None, _due),
        )
        assert continuation._pending_replan(svc, actor, drifted_guard, "obl-1") is None
        status = continuation.continuation_status(svc.controller, {"session_id": "sess-replan"})
        assert status["state"] == expected_state
        assert status["action"] == "autonomous_replan_required"
        assert status.get("next_eligible_at_ms") == due_ms
        assert status["inbox_binding_drifted"] is True
        assert status["inbox_binding_status"] == "drifted"
        assert status["inbox_binding_blocker"] == "agent_lark_inbox_config_binding_drift"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("binding_mode", ["goal_missing", "agent_drifted"])
def test_prepare_continuation_preserves_inbox_warning_during_autonomous_replan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    binding_mode: str,
    request: pytest.FixtureRequest,
) -> None:
    """End-to-end prepare_continuation preserves inbox warnings on normal turns AND eligible replans."""
    import sys
    from tests import test_native_steward_turn_host as host_mod

    steward = request.getfixturevalue("steward")
    service, session, actor, todo_id, _observation, _capture = host_mod.managed_fixture(
        steward, tmp_path, monkeypatch, provider
    )
    store, runtime, *_ = steward
    sid = session["session_id"]
    goal_id = actor["goal_id"]
    agent_id = actor["agent_id"]

    # Configure execution_replan_after_turns=1 on the registered goal so finishing 1 Todo triggers replan.
    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    goal_repo = next(Path(g["repo"]) for g in reg["goals"] if g["id"] == goal_id)

    inbox_cfg = _write_valid_inbox_config(
        goal_repo / ".loopx" / "config" / f"inbox-{provider}-{binding_mode}.json"
    )
    original_cfg_text = inbox_cfg.read_text(encoding="utf-8")
    cfg_args = [
        "configure-goal",
        "--goal-id",
        goal_id,
        "--execution-replan-after-turns",
        "1",
        "--lark-event-inbox-config",
        str(inbox_cfg.relative_to(goal_repo)),
    ]
    if binding_mode == "agent_drifted":
        cfg_args.extend(["--lark-event-inbox-agent-id", agent_id])
    cfg_args.append("--execute")
    configured = host_mod.cli(runtime, *cfg_args)
    assert configured.get("ok") is True, configured

    backup_cfg = tmp_path / f"inbox-backup-{provider}-{binding_mode}.json"
    expected_status = "unavailable" if binding_mode == "goal_missing" else "drifted"

    def _break_config() -> None:
        if binding_mode == "goal_missing":
            inbox_cfg.rename(backup_cfg)
        else:
            inbox_cfg.write_text(
                original_cfg_text.replace("bot_a", "bot_b_drifted"),
                encoding="utf-8",
            )

    def _restore_config() -> None:
        if binding_mode == "goal_missing":
            if backup_cfg.exists():
                backup_cfg.rename(inbox_cfg)
        else:
            inbox_cfg.write_text(original_cfg_text, encoding="utf-8")

    # 1. Normal turn preview sees the warning when broken and clears it when restored.
    _break_config()
    normal_broken = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert normal_broken["state"] == "eligible", normal_broken
    assert normal_broken["action"] == "normal_run", normal_broken
    assert normal_broken["inbox_binding_drifted"] is True, normal_broken
    assert normal_broken["inbox_binding_status"] == expected_status, normal_broken
    assert normal_broken.get("inbox_binding_blocker"), normal_broken

    _restore_config()
    normal_clean = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert normal_clean["state"] == "eligible", normal_clean
    assert "inbox_binding_drifted" not in normal_clean
    assert "inbox_binding_status" not in normal_clean
    assert "inbox_binding_blocker" not in normal_clean

    # 2. Complete the first Todo and add a follow-up Todo for the same agent so replan becomes due.
    accepted, created = service.submit(sid, agent_id=agent_id, operation_id="op-replan-1", todo_id=todo_id)
    assert created
    completed = host_mod.finish(runtime, accepted)
    assert completed["response"]["native_loopx"]["status"] == "committed", completed
    followup = host_mod.cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        "Follow-up verification task after initial completion.",
        "--claimed-by",
        agent_id,
        "--action-kind",
        "validate",
        "--validation-command-json",
        json.dumps([sys.executable, "-c", "print('ok')"]),
        "--execute",
    )
    assert followup.get("todo_id"), followup

    # 3. Replan preview must STILL report the warning when broken and clear it when restored.
    _break_config()
    replan_broken = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert replan_broken["action"] == "autonomous_replan_required", replan_broken
    assert replan_broken["state"] == "eligible", replan_broken
    assert replan_broken["inbox_binding_drifted"] is True, replan_broken
    assert replan_broken["inbox_binding_status"] == expected_status, replan_broken
    assert replan_broken.get("inbox_binding_blocker"), replan_broken

    _restore_config()
    replan_clean = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert replan_clean["action"] == "autonomous_replan_required", replan_clean
    assert replan_clean["state"] == "eligible", replan_clean
    assert "inbox_binding_drifted" not in replan_clean
    assert "inbox_binding_status" not in replan_clean
    assert "inbox_binding_blocker" not in replan_clean


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_advance_idle_session_retained_wait_preserves_and_clears_inbox_drift_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    request: pytest.FixtureRequest,
) -> None:
    """Idle retained_wait readback keeps inbox drift flags without launching extra turns and clears on restore."""
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from tests import test_native_steward_turn_host as host_mod

    steward = request.getfixturevalue("steward")
    wait_candidate = {
        "result_kind": "wait",
        "classification": "observation",
        "summary": "Waiting on external evidence before completing.",
        "next_action": "Wait for the next external update.",
    }
    service, session, actor, _todo_id, _observation, capture = host_mod.managed_fixture(
        steward,
        tmp_path,
        monkeypatch,
        provider,
        validator=False,
        candidate=wait_candidate,
    )
    store, runtime, *_ = steward
    sid = session["session_id"]
    goal_id = actor["goal_id"]
    agent_id = actor["agent_id"]

    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    goal_repo = next(Path(g["repo"]) for g in reg["goals"] if g["id"] == goal_id)
    inbox_cfg = _write_valid_inbox_config(
        goal_repo / ".loopx" / "config" / f"inbox-retained-{provider}.json"
    )
    original_cfg_text = inbox_cfg.read_text(encoding="utf-8")
    configured = host_mod.cli(
        runtime,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--lark-event-inbox-config",
        str(inbox_cfg.relative_to(goal_repo)),
        "--lark-event-inbox-agent-id",
        agent_id,
        "--execute",
    )
    assert configured.get("ok") is True, configured

    service.configure_continuation(sid, agent_id=agent_id, continue_goal=True)
    idle_actor = service._request(sid, agent_id, "preview")["actor"]
    first_turn = continuation.advance_idle_session(service, idle_actor)
    assert first_turn is not None
    completed = host_mod.finish(runtime, first_turn)
    receipt = completed["response"]["native_loopx"]
    assert receipt["status"] == "stopped" and receipt["result_kind"] == "wait", completed
    capture_after_wait = capture.stat().st_size

    # 1. Clean config: preview + idle check -> retained_wait, task_read_only=True, no drift flags.
    clean_preview = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert "inbox_binding_drifted" not in clean_preview
    assert continuation.advance_idle_session(service, idle_actor) is None
    assert capture.stat().st_size == capture_after_wait
    clean_inspect = service.inspect(sid, agent_id=agent_id)["continuation"]
    clean_status = continuation.continuation_status(runtime, store.load_session(sid))
    for observed in (clean_inspect, clean_status):
        assert observed["state"] == "retained_wait", observed
        assert observed.get("task_read_only") is True, observed
        assert "inbox_binding_drifted" not in observed
        assert "inbox_binding_status" not in observed
        assert "inbox_binding_blocker" not in observed

    # 2. Mutated config (trailing space): preview + idle check -> retained_wait keeps drift flags, no new turn.
    inbox_cfg.write_text(original_cfg_text + " ", encoding="utf-8")
    drifted_preview = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert drifted_preview["inbox_binding_drifted"] is True, drifted_preview
    assert drifted_preview["inbox_binding_status"] == "drifted", drifted_preview
    assert continuation.advance_idle_session(service, idle_actor) is None
    assert capture.stat().st_size == capture_after_wait
    drifted_inspect = service.inspect(sid, agent_id=agent_id)["continuation"]
    drifted_status = continuation.continuation_status(runtime, store.load_session(sid))
    for observed in (drifted_inspect, drifted_status):
        assert observed["state"] == "retained_wait", observed
        assert observed.get("task_read_only") is True, observed
        assert observed["inbox_binding_drifted"] is True, observed
        assert observed["inbox_binding_status"] == "drifted", observed
        assert observed["inbox_binding_blocker"] == "agent_lark_inbox_config_binding_drift", observed

    # 3. Restored config: preview + idle check -> retained_wait clears drift flags, no new turn.
    inbox_cfg.write_text(original_cfg_text, encoding="utf-8")
    restored_preview = service.prepare_continuation(sid, agent_id=agent_id)["continuation"]
    assert "inbox_binding_drifted" not in restored_preview
    assert continuation.advance_idle_session(service, idle_actor) is None
    assert capture.stat().st_size == capture_after_wait
    restored_inspect = service.inspect(sid, agent_id=agent_id)["continuation"]
    restored_status = continuation.continuation_status(runtime, store.load_session(sid))
    for observed in (restored_inspect, restored_status):
        assert observed["state"] == "retained_wait", observed
        assert observed.get("task_read_only") is True, observed
        assert "inbox_binding_drifted" not in observed
        assert "inbox_binding_status" not in observed
        assert "inbox_binding_blocker" not in observed


def test_lark_inbox_binding_doctor_ignores_permission_error_on_unreadable_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.agents.lark_inbox_binding_doctor import (
        build_lark_inbox_binding_doctor_check,
    )

    registry_path = tmp_path / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"

    def _raise_permission_error(self: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "is_file", _raise_permission_error)
    assert build_lark_inbox_binding_doctor_check(
        registry_path=registry_path,
        runtime_root=runtime_root,
    ) is None


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs POSIX permission bits")
def test_lark_inbox_binding_doctor_survives_unreadable_loopx_directory(tmp_path: Path) -> None:
    from loopx.control_plane.agents.lark_inbox_binding_doctor import (
        build_lark_inbox_binding_doctor_check,
    )

    loopx_dir = tmp_path / ".loopx"
    loopx_dir.mkdir(parents=True)
    registry_path = loopx_dir / "registry.json"
    registry_path.write_text('{"goals": []}', encoding="utf-8")
    runtime_root = tmp_path / "runtime"

    loopx_dir.chmod(0o000)
    try:
        result = build_lark_inbox_binding_doctor_check(
            registry_path=registry_path,
            runtime_root=runtime_root,
        )
    finally:
        loopx_dir.chmod(0o700)
    assert result is None
