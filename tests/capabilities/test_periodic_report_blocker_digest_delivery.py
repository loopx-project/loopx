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
    apply_change,
    managed_session_report_destination,
    normalize_change,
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
    managed_module_sqlite_runtime,
)

_SESSION_ID = "a1b2c3d4e5f60718293a4b5c6d7e8f90"


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "blocker-digest-deliv-rt-"):
        yield


def _setup_blocker_digest_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    goal_id: str = "demo-blocker-goal",
    blocker_digest_options: dict[str, Any] | None = None,
) -> tuple[Path, Path]:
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

    target_a = "sha256:" + "1" * 64
    target_b = "sha256:" + "2" * 64
    same_target = apply_blocker_digest_anti_fatigue(
        base,
        previous_digest_sha256=day2["digest_sha256"],
        previous_unchanged_streak=2,
        previous_target_digest=target_a,
        current_target_digest=target_a,
        require_matching_target=True,
    )
    assert same_target["anti_fatigue"]["unchanged_streak"] == 3
    assert same_target["anti_fatigue"]["collapsed"] is True

    rebound_target = apply_blocker_digest_anti_fatigue(
        base,
        previous_digest_sha256=day2["digest_sha256"],
        previous_unchanged_streak=2,
        previous_target_digest=target_a,
        current_target_digest=target_b,
        require_matching_target=True,
    )
    assert rebound_target["anti_fatigue"]["unchanged_streak"] == 1
    assert rebound_target["anti_fatigue"]["collapsed"] is False
    assert "Await external PR approval" in rebound_target["markdown"]

    unconfirmed_prev = apply_blocker_digest_anti_fatigue(
        base,
        previous_digest_sha256=day2["digest_sha256"],
        previous_unchanged_streak=2,
        previous_target_digest=None,
        current_target_digest=target_a,
        require_matching_target=True,
    )
    assert unconfirmed_prev["anti_fatigue"]["unchanged_streak"] == 1
    assert unconfirmed_prev["anti_fatigue"]["collapsed"] is False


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

    reg_path_local = registry_path
    runtime_root_local = runtime_root

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()
        registry_path = reg_path_local
        coordination_runtime_root = runtime_root_local

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
            }
        },
    )

    delivered_calls: list[dict[str, Any]] = []
    verified_target_digest = "sha256:" + "a" * 64

    def _fake_deliver(
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        window_id: str,
        digest: Any,
        history_start_at: str | None = None,
        finalize_digest: Any = None,
        before_send: Any = None,
    ) -> dict[str, Any]:
        active = finalize_digest(verified_target_digest) if finalize_digest is not None else digest
        if before_send is not None:
            before_send(verified_target_digest)
        call_index = len(delivered_calls) + 1
        delivered_calls.append(
            {
                "window_id": window_id,
                "digest": dict(active),
                "history_start_at": history_start_at,
            }
        )
        return {
            "status": "sent",
            "message_id": f"om_digest_{call_index}",
            "target_digest": verified_target_digest,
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


def _write_demo_goal_channel_binding(
    tmp_path: Path,
    goal_id: str,
    *,
    chat_id: str = "oc_demo_chat_1",
    sender_profile: str = "demo_project_bot",
    bot_app_id: str = "cli_a1b2c3d4e5f60718",
    bot_display_name: str = "Demo Project Bot",
) -> Path:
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
                        "channel": {"chat_id": chat_id},
                        "identity": {
                            "mode": "project_bot",
                            "sender_identity": "bot",
                            "sender_profile": sender_profile,
                            "bot_app_id": bot_app_id,
                            "bot_display_name": bot_display_name,
                            "cli_bin": "lark-cli",
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    return binding_path


def _make_lark_cli_double(
    *,
    fail_first_mget: bool = False,
    on_history_list: Any = None,
    bot_profiles: dict[str, tuple[str, str]] | None = None,
) -> tuple[Any, dict[str, Any]]:
    profiles = bot_profiles or {
        "demo_project_bot": ("cli_a1b2c3d4e5f60718", "Demo Project Bot"),
    }
    state: dict[str, Any] = {
        "calls": [],
        "send_calls": 0,
        "send_calls_by_chat": {},
        "mget_calls": 0,
        "history_starts": [],
        "history_starts_by_chat": {},
        "sent_cards": {},
        "sent_cards_by_chat": {},
        "message_meta": {},
        "provider_cache": {},
    }

    def _profile_identity(args: list[str]) -> tuple[str, str]:
        profile = args[args.index("--profile") + 1] if "--profile" in args else "demo_project_bot"
        return profiles[profile]

    def _run(
        args: list[str],
        _cwd: Path | None,
        _timeout: float | None,
    ) -> dict[str, Any]:
        state["calls"].append(list(args))
        app_id, bot_display_name = _profile_identity(args)
        if "auth" in args and "status" in args:
            payload: dict[str, Any] = {
                "ok": True,
                "appId": app_id,
                "identities": {
                    "bot": {
                        "available": True,
                        "verified": True,
                        "appName": bot_display_name,
                    }
                },
            }
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        if "chats" in args and "get" in args:
            requested_chat_id = "oc_demo_chat_1"
            if "--params" in args:
                params = json.loads(args[args.index("--params") + 1])
                requested_chat_id = str(params.get("chat_id") or requested_chat_id)
            elif "--chat-id" in args:
                requested_chat_id = args[args.index("--chat-id") + 1]
            payload = {"ok": True, "data": {"chat_id": requested_chat_id}}
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        if "+chat-members-list" in args:
            payload = {"ok": True, "data": {"bots": [{"app_id": app_id}]}}
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        if "+chat-messages-list" in args:
            requested_chat_id = args[args.index("--chat-id") + 1]
            start_at = args[args.index("--start") + 1]
            state["history_starts"].append(start_at)
            state["history_starts_by_chat"].setdefault(requested_chat_id, []).append(start_at)
            if on_history_list is not None:
                on_history_list()
            chat_cards = state["sent_cards_by_chat"].get(requested_chat_id, {})
            payload = {
                "ok": True,
                "messages": [
                    {
                        "message_id": mid,
                        "chat_id": requested_chat_id,
                        "sender": {
                            "sender_type": "app",
                            "id": state["message_meta"].get(mid, (requested_chat_id, app_id))[1],
                        },
                        "msg_type": "interactive",
                        "deleted": False,
                        "body": {"content": json.dumps(card)},
                    }
                    for mid, card in chat_cards.items()
                ],
                "has_more": False,
            }
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        if "+messages-send" in args:
            requested_chat_id = args[args.index("--chat-id") + 1]
            state["send_calls"] += 1
            state["send_calls_by_chat"][requested_chat_id] = (
                state["send_calls_by_chat"].get(requested_chat_id, 0) + 1
            )
            provider_key = (requested_chat_id, args[args.index("--idempotency-key") + 1])
            message_id = state["provider_cache"].get(provider_key)
            if message_id is None:
                message_id = f"om_blocker_digest_{len(state['sent_cards']) + 1}"
                card = json.loads(args[args.index("--content") + 1])
                state["sent_cards"][message_id] = card
                state["sent_cards_by_chat"].setdefault(requested_chat_id, {})[message_id] = card
                state["message_meta"][message_id] = (requested_chat_id, app_id)
                state["provider_cache"][provider_key] = message_id
            payload = {"ok": True, "data": {"message_id": message_id}}
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        if "+messages-mget" in args:
            state["mget_calls"] += 1
            if fail_first_mget and state["mget_calls"] == 1:
                return {"returncode": 1, "stdout": "", "stderr": '{"ok":false}'}
            message_id = args[args.index("--message-ids") + 1]
            card = state["sent_cards"][message_id]
            msg_chat_id, msg_app_id = state["message_meta"][message_id]
            payload = {
                "ok": True,
                "data": {
                    "items": [
                        {
                            "message_id": message_id,
                            "chat_id": msg_chat_id,
                            "sender": {"sender_type": "app", "id": msg_app_id},
                            "msg_type": "interactive",
                            "deleted": False,
                            "body": {"content": json.dumps(card)},
                        }
                    ]
                },
            }
            return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}
        raise AssertionError(f"Unexpected lark-cli invocation: {args}")

    return _run, state


def test_retry_anchors_history_start_at_to_immutable_window_due_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_1")
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )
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

    reg_path_local = registry_path
    runtime_root_local = runtime_root

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()
        registry_path = reg_path_local
        coordination_runtime_root = runtime_root_local

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
            }
        },
    )

    cli_double, cli_state = _make_lark_cli_double(fail_first_mget=True)
    runner = ManagedSessionBlockerDigest(
        _FakeController(),  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    # Attempt 1 at 09:35 Asia/Shanghai (01:35 UTC) to channel A: +messages-send succeeds,
    # +messages-mget fails. The pending window and frozen blocker_digest_intent (including
    # verified target_digest) are retained on disk.
    with pytest.raises((RuntimeError, ValueError)):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc))

    assert cli_state["send_calls"] == 1
    assert cli_state["send_calls_by_chat"] == {"oc_demo_chat_1": 1}
    assert list(cli_state["sent_cards_by_chat"]["oc_demo_chat_1"]) == ["om_blocker_digest_1"]
    journal_after_fail = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal_after_fail is not None
    window_id_attempt_1 = journal_after_fail["window"]["window_id"]
    assert journal_after_fail.get("blocker_digest_delivery") is None
    intent_after_fail = journal_after_fail.get("blocker_digest_intent")
    assert intent_after_fail is not None
    assert intent_after_fail["generated_at"] == "2026-12-14T01:35:00Z"
    assert str(intent_after_fail["target_digest"]).startswith("sha256:")
    assert "oc_demo_chat_1" not in json.dumps(intent_after_fail)
    assert "cli_a1b2c3d4e5f60718" not in json.dumps(intent_after_fail)

    # Mutate live blockers (add a new approval item) AND cross UTC midnight, then rebind the
    # Goal Channel to channel B (usable by the same project bot) while keeping subscription and
    # original session unchanged.
    add_goal_todo(**common, role="user", priority="P0", task_class="user_gate", text="Approve newly added release gate")
    _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_2")

    # Attempt 2 while bound to channel B must fail closed: zero sends to B, zero history reads
    # or settlement against B, same window remains pending.
    with pytest.raises(RuntimeError, match="target or project-Bot identity changed"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 15, 0, 2, tzinfo=timezone.utc))

    journal_after_rebind = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal_after_rebind is not None
    assert journal_after_rebind["window"]["window_id"] == window_id_attempt_1
    assert journal_after_rebind.get("blocker_digest_delivery") is None
    assert journal_after_rebind.get("blocker_digest_intent") == intent_after_fail
    assert cli_state["send_calls"] == 1
    assert cli_state["send_calls_by_chat"].get("oc_demo_chat_2", 0) == 0
    assert cli_state["history_starts_by_chat"].get("oc_demo_chat_2", []) == []

    # Even if channel B's independent history already holds an identical card, retry while
    # bound to B must still refuse to confirm/settle against channel B.
    cli_state["sent_cards_by_chat"]["oc_demo_chat_2"] = {
        "om_channel_b_copy": dict(cli_state["sent_cards"]["om_blocker_digest_1"])
    }
    cli_state["message_meta"]["om_channel_b_copy"] = ("oc_demo_chat_2", "cli_a1b2c3d4e5f60718")
    with pytest.raises(RuntimeError, match="target or project-Bot identity changed"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 15, 0, 3, tzinfo=timezone.utc))
    assert cli_state["send_calls"] == 1
    assert cli_state["send_calls_by_chat"].get("oc_demo_chat_2", 0) == 0
    journal_still_pending = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal_still_pending is not None
    assert journal_still_pending.get("blocker_digest_delivery") is None

    # Restore Goal Channel back to channel A: retry reconciles ONLY the existing message in A
    # via readback (zero new sends across both channels) on the exact same window_id.
    _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_1")
    receipt, mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 15, 0, 5, tzinfo=timezone.utc),
    )
    assert mutated is True
    assert receipt["window_id"] == window_id_attempt_1
    assert receipt["message_id"] == "om_blocker_digest_1"
    assert receipt["outcome"] == "delivered"
    assert cli_state["send_calls"] == 1
    assert cli_state["send_calls_by_chat"] == {"oc_demo_chat_1": 1}
    assert cli_state["send_calls_by_chat"].get("oc_demo_chat_2", 0) == 0
    assert cli_state["history_starts"] == ["2026-12-14T01:30:00Z", "2026-12-14T01:30:00Z"]
    assert cli_state["history_starts_by_chat"] == {
        "oc_demo_chat_1": ["2026-12-14T01:30:00Z", "2026-12-14T01:30:00Z"]
    }


def test_retry_fails_closed_on_project_bot_drift_and_legacy_intent_without_target_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_1")
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Verify bot drift and legacy intent")
    update_goal_todo(
        **common,
        todo_id=created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on verified retry",
    )

    reg_path_local = registry_path
    runtime_root_local = runtime_root

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()
        registry_path = reg_path_local
        coordination_runtime_root = runtime_root_local

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
            }
        },
    )

    cli_double, cli_state = _make_lark_cli_double(
        fail_first_mget=True,
        bot_profiles={
            "demo_project_bot": ("cli_a1b2c3d4e5f60718", "Demo Project Bot"),
            "demo_project_bot_2": ("cli_b2c3d4e5f6071809", "Demo Project Bot Two"),
        },
    )
    runner = ManagedSessionBlockerDigest(
        _FakeController(),  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    # Attempt 1 sends to channel A with Bot 1, then fails readback.
    with pytest.raises((RuntimeError, ValueError)):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc))
    assert cli_state["send_calls"] == 1

    # Rebind same channel A to a DIFFERENT project bot: retry must fail closed with zero new sends.
    _write_demo_goal_channel_binding(
        tmp_path,
        goal_id,
        chat_id="oc_demo_chat_1",
        sender_profile="demo_project_bot_2",
        bot_app_id="cli_b2c3d4e5f6071809",
        bot_display_name="Demo Project Bot Two",
    )
    with pytest.raises(RuntimeError, match="target or project-Bot identity changed"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 40, tzinfo=timezone.utc))
    assert cli_state["send_calls"] == 1

    # Restore original Bot 1 binding, then simulate a legacy unsettled intent on disk without
    # target_digest: retry must fail closed before calling Lark CLI at all.
    _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_1")
    journal_path = runtime_root / "goals" / goal_id / "periodic_reports" / "cadence.json"
    raw_journal = json.loads(journal_path.read_text(encoding="utf-8"))
    raw_journal["blocker_digest_intent"].pop("target_digest", None)
    journal_path.write_text(json.dumps(raw_journal, indent=2), encoding="utf-8")

    calls_before_legacy_retry = len(cli_state["calls"])
    with pytest.raises(RuntimeError, match="lacks verified target identity digest"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 45, tzinfo=timezone.utc))
    assert len(cli_state["calls"]) == calls_before_legacy_retry
    assert cli_state["send_calls"] == 1
    still_pending = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert still_pending is not None
    assert still_pending.get("blocker_digest_delivery") is None

    # A legacy SETTLED journal whose historical intent lacks target_digest remains readable,
    # allows the next day's window to admit and deliver cleanly, and conservatively resets the
    # unchanged streak to 1 (full card) because the previous recipient cannot be confirmed.
    raw_journal["blocker_digest_intent"]["unchanged_streak"] = 2
    raw_journal["blocker_digest_delivery"] = {
        "digest_sha256": raw_journal["blocker_digest_intent"]["digest_sha256"],
        "outcome": "delivered",
        "unchanged_streak": 2,
        "message_id": "om_blocker_digest_1",
        "completed_at": "2026-12-14T01:46:00Z",
    }
    journal_path.write_text(json.dumps(raw_journal, indent=2), encoding="utf-8")
    next_receipt, next_mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc),
    )
    assert next_mutated is True
    assert next_receipt["outcome"] == "delivered"
    assert next_receipt["unchanged_streak"] == 1
    next_journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert next_journal is not None
    assert str(next_journal["blocker_digest_intent"]["target_digest"]).startswith("sha256:")
    # The subsequent window on the same verified target increments cleanly to streak 2.
    day3_receipt, day3_mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 16, 1, 35, tzinfo=timezone.utc),
    )
    assert day3_mutated is True
    assert day3_receipt["outcome"] == "delivered"
    assert day3_receipt["unchanged_streak"] == 2


def test_retry_reconciles_first_card_when_all_blockers_cleared_before_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id)
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Resolve flaky readback blocker")
    todo_id = created["todo"]["todo_id"]
    update_goal_todo(
        **common,
        todo_id=todo_id,
        role="agent",
        status="blocked",
        reason="Waiting on readback",
    )

    reg_path_local = registry_path
    runtime_root_local = runtime_root

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()
        registry_path = reg_path_local
        coordination_runtime_root = runtime_root_local

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
            }
        },
    )

    cli_double, cli_state = _make_lark_cli_double(fail_first_mget=True)
    runner = ManagedSessionBlockerDigest(
        _FakeController(),  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    with pytest.raises((RuntimeError, ValueError)):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc))
    assert cli_state["send_calls"] == 1

    # Clear all blockers before retry; retry must reconcile the sent card rather than recording suppressed_empty.
    update_goal_todo(**common, todo_id=todo_id, role="agent", status="open", reason="Unblocked")

    receipt, mutated = runner.deliver_due(
        _SESSION_ID,
        now=datetime(2026, 12, 14, 1, 42, tzinfo=timezone.utc),
    )
    assert mutated is True
    assert receipt["outcome"] == "delivered"
    assert receipt["message_id"] == "om_blocker_digest_1"
    assert cli_state["send_calls"] == 1


def test_subscription_disabled_during_history_lookup_blocks_before_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id)
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )
    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Must not send after disable")
    update_goal_todo(
        **common,
        todo_id=created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Active blocker before disable",
    )

    reg_path_local = registry_path
    runtime_root_local = runtime_root

    class _FakeStore:
        def load_session(self, sid: str) -> dict[str, Any] | None:
            if sid == _SESSION_ID:
                return {"session_id": _SESSION_ID, "goal_id": goal_id, "managed_agent_id": "worker-alpha"}
            return None

    class _FakeController:
        store = _FakeStore()
        registry_path = reg_path_local
        coordination_runtime_root = runtime_root_local

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
        lambda _service, _sid, _aid: {
            "actor": {
                "goal_id": goal_id,
                "agent_id": "worker-alpha",
            }
        },
    )

    disabled_during_history = {"applied": False}

    def _disable_subscription_during_history_lookup() -> None:
        if disabled_during_history["applied"]:
            return
        disabled_during_history["applied"] = True
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        goal = registry["goals"][0]
        change = normalize_change({"enabled": False}, clear=False)
        apply_change(goal, change)
        registry_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")

    cli_double, cli_state = _make_lark_cli_double(
        on_history_list=_disable_subscription_during_history_lookup,
    )
    runner = ManagedSessionBlockerDigest(
        _FakeController(),  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    with pytest.raises(RuntimeError, match="no longer active"):
        runner.deliver_due(_SESSION_ID, now=datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc))

    assert disabled_during_history["applied"] is True
    assert cli_state["send_calls"] == 0
    assert cli_state["sent_cards"] == {}
    journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal is not None
    assert journal.get("blocker_digest_delivery") is None
    assert journal.get("blocker_digest_intent") is None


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


def test_pump_process_managed_session_with_real_chat_session_store_and_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real ChatSessionStore + real admit_idle_request + real _process_managed_session."""
    import threading

    import loopx.capabilities.native_chat.managed_blocker_digest as mbd_mod
    from loopx.capabilities.native_chat.steward_monitor_pump import _process_managed_session
    from loopx.chat.store import ChatSessionStore

    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)

    store = ChatSessionStore(runtime_root)
    session = store.create_session(
        goal_id=goal_id,
        goal_instance_id=f"{goal_id}-instance",
        managed_agent_id="worker-alpha",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-real-store-1",
        session_id=_SESSION_ID,
    )

    class _RealStoreController:
        def __init__(self) -> None:
            self.store = store
            self.registry_path = registry_path
            self.coordination_runtime_root = runtime_root
            self.closed = threading.Event()
            self.lock = threading.Lock()
            from types import SimpleNamespace
            self.project_contexts = SimpleNamespace(conversation_bindings=None)

        def recover_exited_turn(self, session_id: str, turn_id: str | None = None) -> None:
            return None

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    due_monday = datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc)

    class _FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return due_monday.astimezone(tz) if tz is not None else due_monday.replace(tzinfo=None)

    monkeypatch.setattr(mbd_mod, "datetime", _FrozenDateTime)

    controller = _RealStoreController()
    failures: dict[str, tuple[int, str]] = {}
    witnesses: dict[str, Any] = {}
    changed: list[dict[str, Any]] = []

    _process_managed_session(
        controller,  # type: ignore[arg-type]
        session,
        launching=set(),
        cache={},
        failures=failures,
        witnesses=witnesses,
        changed=changed,
    )

    assert failures == {}
    assert len(changed) == 1
    assert changed[0]["outcome"] == "suppressed_empty"
    assert changed[0]["llm_turn_created"] is False
    journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal is not None
    assert journal["blocker_digest_delivery"]["outcome"] == "suppressed_empty"
    first_window_id = journal["window"]["window_id"]

    # Second call in the same due window must be a no-op with zero duplicate processing.
    changed_again: list[dict[str, Any]] = []
    _process_managed_session(
        controller,  # type: ignore[arg-type]
        session,
        launching=set(),
        cache={},
        failures=failures,
        witnesses=witnesses,
        changed=changed_again,
    )
    assert failures == {}
    assert changed_again == []
    journal_after = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal_after is not None
    assert journal_after["window"]["window_id"] == first_window_id
    assert journal_after["blocker_digest_delivery"]["outcome"] == "suppressed_empty"


def test_configuration_guard_blocks_stranding_edit_on_pending_blocker_digest_intent_and_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pending blocker_digest_intent rejects stranding edits, allows pause/restore, and reconciles cleanly."""
    import threading

    from loopx.capabilities.native_chat.steward_reports import (
        PendingStewardReportError,
        session_report_configuration_guard,
    )
    from loopx.chat.store import ChatSessionStore

    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_guard")
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )

    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Guard pending blocker digest")
    update_goal_todo(
        **common,
        todo_id=created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on delivery readback reconciliation",
    )

    store = ChatSessionStore(runtime_root)
    store.create_session(
        goal_id=goal_id,
        goal_instance_id=f"{goal_id}-instance",
        managed_agent_id="worker-alpha",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-guard-1",
        session_id=_SESSION_ID,
    )

    class _RealStoreController:
        def __init__(self) -> None:
            self.store = store
            self.registry_path = registry_path
            self.coordination_runtime_root = runtime_root
            self.closed = threading.Event()
            self.lock = threading.Lock()
            from types import SimpleNamespace
            self.project_contexts = SimpleNamespace(conversation_bindings=None)

        def recover_exited_turn(self, session_id: str, turn_id: str | None = None) -> None:
            return None

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    controller = _RealStoreController()
    cli_double, cli_state = _make_lark_cli_double(fail_first_mget=True)
    runner = ManagedSessionBlockerDigest(
        controller,  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    day1 = datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError, match="could not verify project-Bot send and readback"):
        runner.deliver_due(_SESSION_ID, now=day1)

    assert cli_state["send_calls"] == 1
    journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal is not None
    assert journal.get("blocker_digest_intent") is not None
    assert journal.get("blocker_digest_delivery") is None

    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    original_config = dict(registry["goals"][0]["control_plane"]["periodic_report"])

    def _save_config(proposed: dict[str, Any] | None) -> None:
        with session_report_configuration_guard(controller, goal_id, proposed):  # type: ignore[arg-type]
            reg = json.loads(registry_path.read_text(encoding="utf-8"))
            change = normalize_change(proposed, clear=(proposed is None))
            apply_change(reg["goals"][0], change)
            registry_path.write_text(json.dumps(reg, indent=2), encoding="utf-8")

    # 1. Editing locale while blocker_digest_intent is pending must be rejected.
    edited_locale = {**original_config, "blocker_digest": {"locale": "zh"}}
    with pytest.raises(PendingStewardReportError, match="reconcil"):
        _save_config(edited_locale)

    # 2. Clearing configuration while pending must also be rejected.
    with pytest.raises(PendingStewardReportError, match="reconcil"):
        _save_config(None)

    # 3. Pausing AND mutating locale in one edit must also be rejected.
    paused_mutated = {**original_config, "enabled": False, "blocker_digest": {"locale": "zh"}}
    with pytest.raises(PendingStewardReportError, match="reconcil"):
        _save_config(paused_mutated)

    # 4. Pure pause (preserving original config) is allowed.
    paused_original = {**original_config, "enabled": False}
    _save_config(paused_original)

    # 5. Restoring the original config is allowed.
    _save_config(original_config)

    # 6. Retry reconciles by reading back the original message with zero duplicate send.
    receipt, mutated = runner.deliver_due(_SESSION_ID, now=day1)
    assert mutated is True
    assert receipt["outcome"] == "delivered"
    assert cli_state["send_calls"] == 1

    # 7. After reconciliation succeeds, editing locale is allowed and next window delivers normally.
    _save_config(edited_locale)
    day2 = datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc)
    receipt2, mutated2 = runner.deliver_due(_SESSION_ID, now=day2)
    assert mutated2 is True
    assert receipt2["outcome"] == "delivered"
    assert cli_state["send_calls"] == 2


def test_anti_fatigue_folding_resets_when_goal_channel_or_bot_rebinds_across_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    blocker_title = "Await cross-channel release approval"

    def _run_sequence(
        subdir: str,
        *,
        rebind_before_day3: str | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        work = tmp_path / subdir
        work.mkdir()
        goal_id = "demo-blocker-goal"
        registry_path, runtime_root = _setup_blocker_digest_goal(
            work,
            monkeypatch,
            goal_id=goal_id,
            blocker_digest_options={"locale": "zh", "collapse_after_runs": 3, "suppress_empty": True},
        )
        binding_path = _write_demo_goal_channel_binding(work, goal_id, chat_id="oc_demo_chat_1")
        monkeypatch.setattr(
            "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
            lambda _rp: binding_path,
        )
        common = {
            "registry_path": registry_path,
            "runtime_root_arg": str(runtime_root),
            "goal_id": goal_id,
            "agent_id": "worker-alpha",
        }
        created = add_goal_todo(**common, role="agent", priority="P0", text=blocker_title)
        update_goal_todo(
            **common,
            todo_id=created["todo"]["todo_id"],
            role="agent",
            status="blocked",
            reason="Waiting on external release sign-off",
        )

        reg_path_local = registry_path
        runtime_root_local = runtime_root

        class _FakeStore:
            def load_session(self, sid: str) -> dict[str, Any] | None:
                if sid == _SESSION_ID:
                    return {
                        "session_id": _SESSION_ID,
                        "goal_id": goal_id,
                        "managed_agent_id": "worker-alpha",
                    }
                return None

        class _FakeController:
            store = _FakeStore()
            registry_path = reg_path_local
            coordination_runtime_root = runtime_root_local

            def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("blocker-digest must never submit an LLM turn")

        monkeypatch.setattr(
            "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
            lambda _service, _sid, _aid: {
                "actor": {"goal_id": goal_id, "agent_id": "worker-alpha"}
            },
        )

        cli_double, cli_state = _make_lark_cli_double(
            fail_first_mget=False,
            bot_profiles={
                "demo_project_bot": ("cli_a1b2c3d4e5f60718", "Demo Project Bot"),
                "demo_project_bot_2": ("cli_b2c3d4e5f6071809", "Demo Project Bot Two"),
            },
        )
        runner = ManagedSessionBlockerDigest(
            _FakeController(),  # type: ignore[arg-type]
            deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
                **kwargs,
                execute=True,
                runner=cli_double,
            ),
        )

        weekdays = [
            datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc),  # Mon
            datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc),  # Tue
            datetime(2026, 12, 16, 1, 35, tzinfo=timezone.utc),  # Wed
            datetime(2026, 12, 17, 1, 35, tzinfo=timezone.utc),  # Thu
            datetime(2026, 12, 18, 1, 35, tzinfo=timezone.utc),  # Fri
        ]
        receipts: list[dict[str, Any]] = []
        for idx, day in enumerate(weekdays):
            if idx == 2 and rebind_before_day3 == "channel_b":
                _write_demo_goal_channel_binding(work, goal_id, chat_id="oc_demo_chat_2")
            elif idx == 2 and rebind_before_day3 == "bot_2":
                _write_demo_goal_channel_binding(
                    work,
                    goal_id,
                    chat_id="oc_demo_chat_1",
                    sender_profile="demo_project_bot_2",
                    bot_app_id="cli_b2c3d4e5f6071809",
                    bot_display_name="Demo Project Bot Two",
                )
            receipt, mutated = runner.deliver_due(_SESSION_ID, now=day)
            assert mutated is True
            assert receipt["llm_turn_created"] is False
            receipts.append(receipt)
        return receipts, cli_state

    # 1. Rebind A -> A -> B -> B -> B: B's first two cards are full (streak 1, 2) with titles;
    #    B folds only on its 3rd consecutive unchanged delivery (Fri).
    rebound_receipts, rebound_state = _run_sequence("rebind_channel", rebind_before_day3="channel_b")
    assert [r["outcome"] for r in rebound_receipts] == [
        "delivered",
        "delivered",
        "delivered",
        "delivered",
        "collapsed_unchanged",
    ]
    assert [r["unchanged_streak"] for r in rebound_receipts] == [1, 2, 1, 2, 3]
    assert rebound_state["send_calls_by_chat"] == {"oc_demo_chat_1": 2, "oc_demo_chat_2": 3}
    chat_b_cards = list(rebound_state["sent_cards_by_chat"]["oc_demo_chat_2"].values())
    assert len(chat_b_cards) == 3
    assert blocker_title in json.dumps(chat_b_cards[0], ensure_ascii=False)
    assert "无变化折叠" not in json.dumps(chat_b_cards[0], ensure_ascii=False)
    assert blocker_title in json.dumps(chat_b_cards[1], ensure_ascii=False)
    assert "无变化折叠" in json.dumps(chat_b_cards[2], ensure_ascii=False)

    # 2. Same channel A -> A -> A -> A -> A still folds on the 3rd consecutive unchanged delivery.
    steady_receipts, steady_state = _run_sequence("steady_channel", rebind_before_day3=None)
    assert [r["outcome"] for r in steady_receipts[:4]] == [
        "delivered",
        "delivered",
        "collapsed_unchanged",
        "collapsed_unchanged",
    ]
    assert [r["unchanged_streak"] for r in steady_receipts[:4]] == [1, 2, 3, 4]
    assert steady_state["send_calls_by_chat"] == {"oc_demo_chat_1": 5}
    chat_a_cards = list(steady_state["sent_cards_by_chat"]["oc_demo_chat_1"].values())
    assert blocker_title in json.dumps(chat_a_cards[0], ensure_ascii=False)
    assert "无变化折叠" in json.dumps(chat_a_cards[2], ensure_ascii=False)

    # 3. Same channel A with changed project-Bot identity also resets to full card & streak 1.
    bot_rebound_receipts, bot_rebound_state = _run_sequence("rebind_bot", rebind_before_day3="bot_2")
    assert [r["outcome"] for r in bot_rebound_receipts] == [
        "delivered",
        "delivered",
        "delivered",
        "delivered",
        "collapsed_unchanged",
    ]
    assert [r["unchanged_streak"] for r in bot_rebound_receipts] == [1, 2, 1, 2, 3]
    bot_cards = list(bot_rebound_state["sent_cards_by_chat"]["oc_demo_chat_1"].values())
    assert blocker_title in json.dumps(bot_cards[2], ensure_ascii=False)
    assert "无变化折叠" not in json.dumps(bot_cards[2], ensure_ascii=False)


def test_anti_fatigue_folding_threshold_one_expands_first_rebind_and_new_blocker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_title = "Await initial release sign-off"
    added_title = "Resolve newly escalated staging gate"

    # Unit-level contract for collapse_after_runs=1 vs None.
    sample = {
        "goal_id": "demo-blocker-goal",
        "generated_at": "2026-12-14T01:35:00Z",
        "should_deliver": True,
        "digest_sha256": "sha256:" + "a" * 64,
        "counts": {"total_active_blockers": 1, "blocked_agent_todos": 1, "open_user_gates": 0},
        "blocked_agent_todos": [{"todo_id": "todo_1", "priority": "P0", "text": initial_title}],
        "open_user_gates": [],
        "markdown": f"# Blockers\n- {initial_title}",
    }
    target_a = "sha256:" + "1" * 64
    target_b = "sha256:" + "2" * 64
    first = apply_blocker_digest_anti_fatigue(
        sample,
        previous_digest_sha256=None,
        previous_unchanged_streak=0,
        previous_target_digest=None,
        current_target_digest=target_a,
        require_matching_target=True,
        collapse_after_runs=1,
        locale="zh",
    )
    assert first["anti_fatigue"]["collapsed"] is False
    assert first["anti_fatigue"]["unchanged_streak"] == 1
    assert initial_title in first["markdown"]

    repeat_same = apply_blocker_digest_anti_fatigue(
        sample,
        previous_digest_sha256=sample["digest_sha256"],
        previous_unchanged_streak=1,
        previous_target_digest=target_a,
        current_target_digest=target_a,
        require_matching_target=True,
        collapse_after_runs=1,
        locale="zh",
    )
    assert repeat_same["anti_fatigue"]["collapsed"] is True
    assert repeat_same["anti_fatigue"]["unchanged_streak"] == 2

    rebound = apply_blocker_digest_anti_fatigue(
        sample,
        previous_digest_sha256=sample["digest_sha256"],
        previous_unchanged_streak=2,
        previous_target_digest=target_a,
        current_target_digest=target_b,
        require_matching_target=True,
        collapse_after_runs=1,
        locale="zh",
    )
    assert rebound["anti_fatigue"]["collapsed"] is False
    assert rebound["anti_fatigue"]["unchanged_streak"] == 1
    assert initial_title in rebound["markdown"]

    disabled = apply_blocker_digest_anti_fatigue(
        sample,
        previous_digest_sha256=sample["digest_sha256"],
        previous_unchanged_streak=5,
        previous_target_digest=target_a,
        current_target_digest=target_a,
        require_matching_target=True,
        collapse_after_runs=None,
        locale="zh",
    )
    assert disabled["anti_fatigue"]["collapsed"] is False
    assert disabled["anti_fatigue"]["unchanged_streak"] == 6

    # End-to-end 5-weekday SQLite + isolated channel histories comparison for 1, 3, and None:
    # Mon (A, blocker 1) -> Tue (A, unchanged) -> Wed (B, rebind) -> Thu (B, +blocker 2) -> Fri (B, unchanged)
    def _run_five_day_matrix(
        subdir: str,
        *,
        collapse_after_runs: int | None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        work = tmp_path / subdir
        work.mkdir()
        goal_id = "demo-blocker-goal"
        registry_path, runtime_root = _setup_blocker_digest_goal(
            work,
            monkeypatch,
            goal_id=goal_id,
            blocker_digest_options={
                "locale": "zh",
                "collapse_after_runs": collapse_after_runs,
                "suppress_empty": True,
            },
        )
        binding_path = _write_demo_goal_channel_binding(work, goal_id, chat_id="oc_demo_chat_1")
        monkeypatch.setattr(
            "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
            lambda _rp: binding_path,
        )
        common = {
            "registry_path": registry_path,
            "runtime_root_arg": str(runtime_root),
            "goal_id": goal_id,
            "agent_id": "worker-alpha",
        }
        created = add_goal_todo(**common, role="agent", priority="P0", text=initial_title)
        update_goal_todo(
            **common,
            todo_id=created["todo"]["todo_id"],
            role="agent",
            status="blocked",
            reason="Waiting on external release sign-off",
        )

        reg_path_local = registry_path
        runtime_root_local = runtime_root

        class _FakeStore:
            def load_session(self, sid: str) -> dict[str, Any] | None:
                if sid == _SESSION_ID:
                    return {
                        "session_id": _SESSION_ID,
                        "goal_id": goal_id,
                        "managed_agent_id": "worker-alpha",
                    }
                return None

        class _FakeController:
            store = _FakeStore()
            registry_path = reg_path_local
            coordination_runtime_root = runtime_root_local

            def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
                raise AssertionError("blocker-digest must never submit an LLM turn")

        monkeypatch.setattr(
            "loopx.capabilities.native_chat.managed_blocker_digest.admit_idle_request",
            lambda _service, _sid, _aid: {
                "actor": {"goal_id": goal_id, "agent_id": "worker-alpha"}
            },
        )

        cli_double, cli_state = _make_lark_cli_double(fail_first_mget=False)
        runner = ManagedSessionBlockerDigest(
            _FakeController(),  # type: ignore[arg-type]
            deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
                **kwargs,
                execute=True,
                runner=cli_double,
            ),
        )

        weekdays = [
            datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc),  # Day 1 (Mon): A, initial
            datetime(2026, 12, 15, 1, 35, tzinfo=timezone.utc),  # Day 2 (Tue): A, repeat
            datetime(2026, 12, 16, 1, 35, tzinfo=timezone.utc),  # Day 3 (Wed): B, rebind
            datetime(2026, 12, 17, 1, 35, tzinfo=timezone.utc),  # Day 4 (Thu): B, +new blocker
            datetime(2026, 12, 18, 1, 35, tzinfo=timezone.utc),  # Day 5 (Fri): B, repeat
        ]
        receipts: list[dict[str, Any]] = []
        for idx, day in enumerate(weekdays):
            if idx == 2:
                _write_demo_goal_channel_binding(work, goal_id, chat_id="oc_demo_chat_2")
            elif idx == 3:
                second = add_goal_todo(**common, role="agent", priority="P1", text=added_title)
                update_goal_todo(
                    **common,
                    todo_id=second["todo"]["todo_id"],
                    role="agent",
                    status="blocked",
                    reason="Waiting on newly escalated staging check",
                )
            receipt, mutated = runner.deliver_due(_SESSION_ID, now=day)
            assert mutated is True
            assert receipt["llm_turn_created"] is False
            receipts.append(receipt)
        return receipts, cli_state

    # Threshold 1: Days 1, 3, 4 expand with full titles; Days 2 and 5 fold on first repeat.
    r1, s1 = _run_five_day_matrix("threshold_1", collapse_after_runs=1)
    assert [r["outcome"] for r in r1] == [
        "delivered",
        "collapsed_unchanged",
        "delivered",
        "delivered",
        "collapsed_unchanged",
    ]
    assert [r["unchanged_streak"] for r in r1] == [1, 2, 1, 1, 2]
    assert s1["send_calls_by_chat"] == {"oc_demo_chat_1": 2, "oc_demo_chat_2": 3}
    t1_a = list(s1["sent_cards_by_chat"]["oc_demo_chat_1"].values())
    t1_b = list(s1["sent_cards_by_chat"]["oc_demo_chat_2"].values())
    assert initial_title in json.dumps(t1_a[0], ensure_ascii=False)
    assert "无变化折叠" not in json.dumps(t1_a[0], ensure_ascii=False)
    assert "无变化折叠" in json.dumps(t1_a[1], ensure_ascii=False)
    assert initial_title in json.dumps(t1_b[0], ensure_ascii=False)
    assert "无变化折叠" not in json.dumps(t1_b[0], ensure_ascii=False)
    assert initial_title in json.dumps(t1_b[1], ensure_ascii=False)
    assert added_title in json.dumps(t1_b[1], ensure_ascii=False)
    assert "无变化折叠" not in json.dumps(t1_b[1], ensure_ascii=False)
    assert "无变化折叠" in json.dumps(t1_b[2], ensure_ascii=False)

    # Threshold 3 & disabled (None): same 5-day sequence never reaches streak 3, so all 5 stay full.
    for label, threshold in (("threshold_3", 3), ("threshold_none", None)):
        receipts, state = _run_five_day_matrix(label, collapse_after_runs=threshold)
        assert [r["outcome"] for r in receipts] == ["delivered"] * 5
        assert [r["unchanged_streak"] for r in receipts] == [1, 2, 1, 1, 2]
        cards_b = list(state["sent_cards_by_chat"]["oc_demo_chat_2"].values())
        assert initial_title in json.dumps(cards_b[0], ensure_ascii=False)
        assert added_title in json.dumps(cards_b[1], ensure_ascii=False)
        assert added_title in json.dumps(cards_b[2], ensure_ascii=False)
        assert all("无变化折叠" not in json.dumps(c, ensure_ascii=False) for c in cards_b)
