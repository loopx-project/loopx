"""Phase 1B tests: scheduled zero-LLM blocker digest delivery, anti-fatigue folding, and boundaries."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.managed_blocker_digest import ManagedSessionBlockerDigest
from loopx.capabilities.periodic_report import (
    DEFAULT_COLLAPSE_AFTER_RUNS,
    apply_blocker_digest_anti_fatigue,
    build_goal_blocker_digest,
)
from loopx.capabilities.periodic_report.cadence_journal import (
    admit_cadence_window,
    read_cadence_journal,
    read_previous_blocker_digest_receipt,
    record_cadence_blocker_digest_delivery,
)
from loopx.capabilities.periodic_report.goal_configuration import (
    managed_session_report_destination,
    normalize_configuration,
)
from loopx.capabilities.periodic_report.machine_defaults import (
    resolve_active_goal_periodic_report_subscription,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
from loopx.extensions.lark.blocker_digest_delivery import (
    deliver_blocker_digest_to_goal_channel,
)
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)

_SESSION_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"


def _setup_blocker_digest_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    goal_id: str = "demo-blocker-goal",
    blocker_digest_options: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime_root = tmp_path / "runtime"
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_file.write_text("# Demo Goal\n\n## User Todo\n\n## Agent Todo\n", encoding="utf-8")
    periodic_report: dict[str, Any] = {
        "enabled": True,
        "profile_preset": "blocker-digest",
        "route_ref": f"managed-session:{_SESSION_ID}",
        "timezone": "Asia/Shanghai",
        "schedule": {
            "schema_version": "periodic_report_schedule_v0",
            "schedule_id": "weekday-morning",
            "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=30",
            "timezone": "Asia/Shanghai",
        },
    }
    if blocker_digest_options is not None:
        periodic_report["blocker_digest"] = blocker_digest_options
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "status": "active",
                        "goal_instance_id": f"{goal_id}-instance",
                        "domain": "engineering",
                        "adapter": {"kind": "generic"},
                        "repo": str(tmp_path),
                        "state_file": state_file.name,
                        "coordination": {"registered_agents": ["worker-alpha"]},
                        "control_plane": {"periodic_report": periodic_report},
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime_root,
        goal_id,
        build_todo_runtime_shadow_projection(
            goal_id=goal_id,
            handoff_mode="soft_claim",
            todos=[],
        ),
        state_path=state_file,
        provider="sqlite",
    )
    return registry_path, runtime_root


def test_anti_fatigue_folds_at_three_consecutive_unchanged_runs_and_auto_expands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Await external PR approval")
    todo_id = created["todo"]["todo_id"]
    update_goal_todo(
        **common,
        todo_id=todo_id,
        role="agent",
        status="blocked",
        reason="Waiting on code review sign-off",
    )

    base = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-14T02:00:00Z",
        locale="zh",
    )
    day1 = apply_blocker_digest_anti_fatigue(base, previous_digest_sha256=None, previous_unchanged_streak=0)
    assert day1["anti_fatigue"]["unchanged_streak"] == 1
    assert day1["anti_fatigue"]["collapsed"] is False
    assert day1["anti_fatigue"]["delivery_mode"] == "full"
    assert "Await external PR approval" in day1["markdown"]

    day2 = apply_blocker_digest_anti_fatigue(
        base,
        previous_digest_sha256=day1["digest_sha256"],
        previous_unchanged_streak=day1["anti_fatigue"]["unchanged_streak"],
    )
    assert day2["anti_fatigue"]["unchanged_streak"] == 2
    assert day2["anti_fatigue"]["collapsed"] is False
    assert day2["anti_fatigue"]["delivery_mode"] == "full"

    day3 = apply_blocker_digest_anti_fatigue(
        base,
        previous_digest_sha256=day2["digest_sha256"],
        previous_unchanged_streak=day2["anti_fatigue"]["unchanged_streak"],
        collapse_after_runs=DEFAULT_COLLAPSE_AFTER_RUNS,
    )
    assert day3["anti_fatigue"]["unchanged_streak"] == 3
    assert day3["anti_fatigue"]["collapsed"] is True
    assert day3["anti_fatigue"]["delivery_mode"] == "collapsed_unchanged"
    assert "无变化折叠" in day3["markdown"]
    assert "连续 **3** 次" in day3["markdown"]
    assert "<at " not in day3["markdown"]

    # Adding a new blocker changes digest_sha256 and immediately re-expands full digest.
    add_goal_todo(
        **common,
        role="user",
        priority="P0",
        task_class="user_gate",
        action_kind="approval",
        blocks_agent="worker-alpha",
        text="Approve production deploy gate",
    )
    changed = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
        locale="zh",
    )
    day4 = apply_blocker_digest_anti_fatigue(
        changed,
        previous_digest_sha256=day3["digest_sha256"],
        previous_unchanged_streak=day3["anti_fatigue"]["unchanged_streak"],
    )
    assert day4["digest_sha256"] != day3["digest_sha256"]
    assert day4["anti_fatigue"]["unchanged_streak"] == 1
    assert day4["anti_fatigue"]["collapsed"] is False
    assert "Approve production deploy gate" in day4["markdown"]


def test_optional_owner_grouping_next_action_and_fallback_routing_without_mentions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    t1 = add_goal_todo(**common, role="agent", priority="P0", text="Merge service auth fix")
    update_goal_todo(
        **common,
        todo_id=t1["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Awaiting reviewer approval",
    )
    t2 = add_goal_todo(
        **common,
        role="user",
        priority="P1",
        task_class="user_gate",
        action_kind="credential",
        blocks_agent="worker-alpha",
        text="Grant read-only log viewer permission",
    )

    digest = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
        locale="en",
        group_by_owner=True,
        default_fallback_owner="Platform Triage",
        owner_routing={t1["todo"]["todo_id"]: "Reviewer Alpha"},
    )
    assert digest["mentions"] == []
    assert "#### Reviewer Alpha (1)" in digest["markdown"]
    assert "#### Platform Triage (1)" in digest["markdown"]
    assert t2["todo"]["todo_id"] in digest["markdown"]
    assert "<at " not in digest["markdown"]


def test_goal_configuration_and_cadence_journal_blocker_digest_rollover(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(
        tmp_path,
        monkeypatch,
        goal_id=goal_id,
        blocker_digest_options={
            "locale": "zh",
            "suppress_empty": True,
            "collapse_after_runs": 3,
            "group_by_owner": True,
            "default_fallback_owner": "On-Call Lead",
        },
    )
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    goal = registry["goals"][0]
    cfg = normalize_configuration(goal["control_plane"]["periodic_report"])
    assert managed_session_report_destination(cfg) == _SESSION_ID
    assert cfg["blocker_digest"]["collapse_after_runs"] == 3

    subscription = resolve_active_goal_periodic_report_subscription(goal, None)
    assert subscription is not None
    assert subscription["profile_preset"] == "blocker-digest"
    assert subscription["blocker_digest"]["locale"] == "zh"

    # Monday 09:35 Asia/Shanghai == 01:35 UTC
    mon = datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc)
    adm1 = admit_cadence_window(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id="worker-alpha",
        subscription=subscription,
        now=mon,
    )
    assert adm1["status"] == "pending"
    win1 = adm1["window"]
    assert win1["profile_ref"]["profile_id"] == "blocker_digest"

    digest_hash = "sha256:" + "1" * 64
    record_cadence_blocker_digest_delivery(
        runtime_root=runtime_root,
        goal_id=goal_id,
        expected_window_id=win1["window_id"],
        receipt={
            "digest_sha256": digest_hash,
            "outcome": "delivered",
            "unchanged_streak": 1,
            "message_id": "om_mon_001",
            "completed_at": "2026-12-14T01:35:00Z",
        },
    )
    # Re-admitting same window must be idempotent (already_delivered).
    adm1_again = admit_cadence_window(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id="worker-alpha",
        subscription=subscription,
        now=datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc),
    )
    assert adm1_again["status"] == "already_delivered"

    # Tuesday 09:35 Asia/Shanghai rolls over and archives Monday so streak lookup succeeds.
    tue = datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc)
    adm2 = admit_cadence_window(
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id="worker-alpha",
        subscription=subscription,
        now=tue,
    )
    assert adm2["status"] == "pending"
    win2 = adm2["window"]
    assert win2["window_id"] != win1["window_id"]

    prev = read_previous_blocker_digest_receipt(
        runtime_root=runtime_root,
        goal_id=goal_id,
        exclude_window_id=win2["window_id"],
    )
    assert prev is not None
    assert prev["digest_sha256"] == digest_hash
    assert prev["unchanged_streak"] == 1
    assert prev["message_id"] == "om_mon_001"


def test_managed_session_blocker_digest_zero_llm_multi_day_folding_and_empty_suppression(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(
        tmp_path,
        monkeypatch,
        goal_id=goal_id,
        blocker_digest_options={"locale": "zh", "collapse_after_runs": 3, "suppress_empty": True},
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P1", text="Wait for upstream release")
    blocker_id = created["todo"]["todo_id"]
    update_goal_todo(
        **common,
        todo_id=blocker_id,
        role="agent",
        status="blocked",
        reason="Upstream release window opens Friday",
    )

    class _FakeStore:
        def get_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
                "registry_path": str(registry_path),
                "runtime_root": str(runtime_root),
            }
        },
    )

    delivered_calls: list[dict[str, Any]] = []

    def _fake_deliver(
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        window_id: str,
        digest: Any,
        history_start_at: str | None = None,
    ) -> dict[str, Any]:
        call_index = len(delivered_calls) + 1
        delivered_calls.append(
            {
                "window_id": window_id,
                "digest": dict(digest),
                "history_start_at": history_start_at,
            }
        )
        return {
            "status": "sent",
            "message_id": f"om_digest_{call_index}",
            "readback_verified": True,
            "goal_channel_verified": True,
            "sender_identity_verified": True,
            "external_writes_performed": 1,
        }

    runner = ManagedSessionBlockerDigest(_FakeController(), deliver_fn=_fake_deliver)  # type: ignore[arg-type]

    # Mon, Tue, Wed -> Day 1 full, Day 2 full, Day 3 anti-fatigue collapsed!
    days = [
        datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc),
        datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc),
        datetime(2026, 12, 16, 1, 35, tzinfo=timezone.utc),
    ]
    results = []
    for day in days:
        receipt, mutated = runner.deliver_due(_SESSION_ID, now=day)
        assert mutated is True
        assert receipt["llm_turn_created"] is False
        results.append(receipt)
        # Second pump tick in the same window is a strict no-op.
        noop_receipt, noop_mutated = runner.deliver_due(_SESSION_ID, now=day)
        assert noop_mutated is False
        assert noop_receipt == {}

    assert [r["outcome"] for r in results] == ["delivered", "delivered", "collapsed_unchanged"]
    assert [r["unchanged_streak"] for r in results] == [1, 2, 3]
    assert len(delivered_calls) == 3
    assert "无变化折叠" in delivered_calls[2]["digest"]["markdown"]

    # Thursday: blocker resolved -> empty suppression with ZERO external writes!
    update_goal_todo(**common, todo_id=blocker_id, role="agent", status="open")
    thu_receipt, thu_mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 17, 1, 35, tzinfo=timezone.utc),
    )
    assert thu_mutated is True
    assert thu_receipt["outcome"] == "suppressed_empty"
    assert thu_receipt["message_id"] is None
    assert thu_receipt["unchanged_streak"] == 0
    assert len(delivered_calls) == 3  # No external write performed!
    journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal is not None
    assert journal["blocker_digest_delivery"]["outcome"] == "suppressed_empty"


def test_lark_blocker_digest_delivery_adapter_uses_goal_channel_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = tmp_path / "lark-goal-channel-bindings.json"
    binding_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_goal_channel_lark_binding_v0",
                "bindings": {
                    goal_id: {
                        "goal_id": goal_id,
                        "provider": "lark",
                        "enabled": True,
                        "channel": {"chat_id": "oc_demo_chat_1"},
                        "identity": {
                        "mode": "project_bot",
                        "sender_identity": "bot",
                        "sender_profile": "demo_project_bot",
                        "bot_app_id": "cli_a1b2c3d4e5f60718",
                        "bot_display_name": "Demo Project Bot",
                        "cli_bin": "lark-cli",
                    },
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    recorded_calls: list[dict[str, Any]] = []

    class _FakeDeliverySession:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        def resolve(self, requested_goal_id: str) -> dict[str, Any]:
            recorded_calls.append({"op": "resolve", "goal_id": requested_goal_id})
            return {
                "goal_id": requested_goal_id,
                "provider": "lark",
                "enabled": True,
                "channel": {"chat_id": "oc_demo_chat_1"},
                "identity": {
                        "mode": "project_bot",
                        "sender_identity": "bot",
                        "sender_profile": "demo_project_bot",
                        "bot_app_id": "cli_a1b2c3d4e5f60718",
                        "bot_display_name": "Demo Project Bot",
                        "cli_bin": "lark-cli",
                    },
            }

        def verify(self, route: Any) -> bool:
            recorded_calls.append({"op": "verify", "route": dict(route)})
            return True

        def send(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            recorded_calls.append({"op": "send", "args": args, "kwargs": kwargs})
            return {
                "status": "sent",
                "message_id": "om_verified_digest_1",
                "external_writes_performed": 1,
                "goal_channel_verified": True,
                "sender_identity_verified": True,
            }

        def readback(self, message_id: str) -> dict[str, Any]:
            recorded_calls.append({"op": "readback", "message_id": message_id})
            return {
                "ok": True,
                "verified": True,
                "readback_verified": True,
                "receipt_ref": message_id,
                "message_id": message_id,
                "chat_id": "oc_demo_chat_1",
                "sender_app_id": "cli_a1b2c3d4e5f60718",
                "sender_identity": "bot",
                "sender_evidence_source": "message_readback",
            }

    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.GoalChannelMessageDeliverySession",
        _FakeDeliverySession,
    )

    digest = {
        "should_deliver": True,
        "goal_id": goal_id,
        "generated_at": "2026-12-17T01:30:00Z",
        "locale": "zh",
        "digest_sha256": "sha256:" + "a" * 64,
        "markdown": "### 周期卡点汇总\n\n- [P0] 等待审批",
        "anti_fatigue": {"collapsed": False, "unchanged_streak": 1},
    }
    captured_sessions: list[_FakeDeliverySession] = []

    class _CapturingDeliverySession(_FakeDeliverySession):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            captured_sessions.append(self)

    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.GoalChannelMessageDeliverySession",
        _CapturingDeliverySession,
    )

    result = deliver_blocker_digest_to_goal_channel(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        window_id="cadence_" + "b" * 64,
        digest=digest,
        history_start_at="2026-12-17T01:30:00Z",
        execute=True,
    )
    assert result["status"] == "sent"
    assert result["message_id"] == "om_verified_digest_1"
    assert result["readback_verified"] is True
    assert result["goal_channel_verified"] is True
    assert result["sender_identity_verified"] is True
    assert [c["op"] for c in recorded_calls] == ["resolve", "verify", "send", "readback"]
    assert captured_sessions[0].kwargs["history_start_at"] == "2026-12-17T01:30:00Z"

    with pytest.raises(ValueError, match="history_start_at or generated_at"):
        deliver_blocker_digest_to_goal_channel(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            window_id="cadence_" + "b" * 64,
            digest={**digest, "generated_at": ""},
            execute=True,
        )

    with pytest.raises(ValueError, match="valid sha256 envelope"):
        deliver_blocker_digest_to_goal_channel(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            window_id="cadence_" + "b" * 64,
            digest={**digest, "digest_sha256": "sha256:short"},
            execute=True,
        )


def test_retry_anchors_history_start_at_to_immutable_window_due_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Await retry-safe delivery")
    update_goal_todo(
        **common,
        todo_id=created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Temporary delivery readback timeout",
    )

    class _FakeStore:
        def get_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
                "registry_path": str(registry_path),
                "runtime_root": str(runtime_root),
            }
        },
    )

    attempts: list[dict[str, Any]] = []

    def _flaky_deliver(
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        window_id: str,
        digest: Any,
        history_start_at: str | None = None,
    ) -> dict[str, Any]:
        attempts.append(
            {
                "window_id": window_id,
                "generated_at": digest["generated_at"],
                "history_start_at": history_start_at,
            }
        )
        if len(attempts) == 1:
            return {
                "status": "sent",
                "message_id": "om_unverified_1",
                "readback_verified": False,
                "goal_channel_verified": True,
                "sender_identity_verified": True,
            }
        return {
            "status": "sent",
            "message_id": "om_verified_retry_1",
            "readback_verified": True,
            "goal_channel_verified": True,
            "sender_identity_verified": True,
        }

    runner = ManagedSessionBlockerDigest(_FakeController(), deliver_fn=_flaky_deliver)  # type: ignore[arg-type]

    # Attempt 1 at 09:35 Asia/Shanghai (01:35 UTC) fails readback verification -> retains pending window.
    with pytest.raises(RuntimeError, match="retaining pending cadence window"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc))

    # Attempt 2 at 09:42 Asia/Shanghai (01:42 UTC) retries the SAME pending window with immutable due_at (01:30 UTC).
    receipt, mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 14, 1, 42, tzinfo=timezone.utc),
    )
    assert mutated is True
    assert receipt["message_id"] == "om_verified_retry_1"
    assert len(attempts) == 2
    assert attempts[0]["window_id"] == attempts[1]["window_id"]
    assert attempts[0]["generated_at"] == "2026-12-14T01:35:00Z"
    assert attempts[1]["generated_at"] == "2026-12-14T01:42:00Z"
    assert attempts[0]["history_start_at"] == "2026-12-14T01:30:00Z"
    assert attempts[1]["history_start_at"] == "2026-12-14T01:30:00Z"


def test_mention_tags_stripped_owner_change_unfolds_and_routing_rejects_non_strings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(
        **common,
        role="agent",
        priority="P0",
        text='Fix <at id="all"></at> prod TLS gate',
    )
    todo_id = created["todo"]["todo_id"]
    update_goal_todo(
        **common,
        todo_id=todo_id,
        role="agent",
        status="blocked",
        reason='Need <at user_id="ou_123">Alice</at> sign-off',
    )

    first = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-17T02:00:00Z",
        locale="en",
        group_by_owner=True,
        default_fallback_owner='<at id="all">OnCall</at>',
        owner_routing={todo_id: '<at user_id="ou_456">Owner A</at>'},
    )
    assert "<at" not in first["markdown"].lower()
    assert "</at>" not in first["markdown"].lower()
    assert "Owner A" in first["markdown"]
    assert "Alice" in first["markdown"]

    reassigned = build_goal_blocker_digest(
        registry_path=registry_path,
        goal_id=goal_id,
        runtime_root=runtime_root,
        now="2026-12-18T02:00:00Z",
        locale="en",
        group_by_owner=True,
        owner_routing={todo_id: "Owner B"},
    )
    assert reassigned["digest_sha256"] != first["digest_sha256"]
    unfolded = apply_blocker_digest_anti_fatigue(
        reassigned,
        previous_digest_sha256=first["digest_sha256"],
        previous_unchanged_streak=3,
        collapse_after_runs=3,
    )
    assert unfolded["anti_fatigue"]["collapsed"] is False
    assert unfolded["anti_fatigue"]["unchanged_streak"] == 1

    with pytest.raises(ValueError, match="owner_routing entries must be non-empty strings"):
        normalize_configuration(
            {
                "enabled": True,
                "profile_preset": "blocker-digest",
                "route_ref": f"managed-session:{_SESSION_ID}",
                "timezone": "Asia/Shanghai",
                "schedule": {
                    "schema_version": "periodic_report_schedule_v0",
                    "schedule_id": "weekday-morning",
                    "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR;BYHOUR=9;BYMINUTE=30",
                    "timezone": "Asia/Shanghai",
                },
                "blocker_digest": {"owner_routing": {"todo_1": 123}},
            }
        )
