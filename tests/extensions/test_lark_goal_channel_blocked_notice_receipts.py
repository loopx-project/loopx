from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.extensions.conftest import notification_transport_synthesis  # noqa: F401

from loopx.extensions.lark.cli_transport import CommandRunner
from loopx.extensions.lark import goal_channel_lifecycle, goal_channel_notification
from loopx.extensions.lark.goal_channel_blocked_notice import deliver_blocked_notices
from loopx.extensions.lark.goal_channel_contracts import read_goal_channel_binding, write_goal_channel_binding
from tests.extensions.test_lark_goal_channel_blocked_notice import (
    CHAT_ID, GOAL_ID, MESSAGE_ID, _binding, _runner, _send, _status,
)


def _goal_binding(payload: dict[str, object]) -> dict[str, Any]:
    bindings = payload["bindings"]
    assert isinstance(bindings, dict)
    binding = bindings[GOAL_ID]
    assert isinstance(binding, dict)
    return binding


def _receipts(path: Path) -> dict[str, dict[str, Any]]:
    receipts = _goal_binding(read_goal_channel_binding(path))["receipts"]
    assert isinstance(receipts, dict)
    return receipts


def _agent_group(status: dict[str, object]) -> dict[str, Any]:
    queue = status["attention_queue"]
    assert isinstance(queue, dict)
    group = queue["items"][0]["agent_todos"]
    assert isinstance(group, dict)
    return group


@pytest.mark.parametrize("recovery_status,receipt_state", [("open", "resumed"), ("done", "resolved")])
def test_repeated_recovery_reopens_delivery_without_clock_or_dict_order_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recovery_status: str, receipt_state: str,
) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    # Separate transitions can be observed within the same timestamp precision.
    monkeypatch.setattr("loopx.extensions.lark.goal_channel_blocked_notice.now_iso", lambda: "2026-01-01T00:00:00Z")
    calls: list[list[str]] = []
    for _ in range(3):
        _send(path, _status(), calls)
        _send(path, _status(recovery_status, reason=""), calls)
        payload = read_goal_channel_binding(path)
        binding = _goal_binding(payload)
        binding["receipts"] = dict(reversed(list(binding["receipts"].items())))
        write_goal_channel_binding(path, payload)
    sends = [args for args in calls if "+messages-send" in args]
    assert len(sends) == 3
    assert len({args[args.index("--idempotency-key") + 1] for args in sends}) == 3
    receipts = _receipts(path)
    assert len(receipts) == 3
    assert {row["state"] for row in receipts.values()} == {receipt_state}


@pytest.mark.parametrize("observation", ["missing", "unknown", "waiting"])
def test_incomplete_or_still_blocked_observation_does_not_retire_receipt(
    tmp_path: Path, observation: str,
) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    _send(path, _status(), [])
    status = _status()
    group = _agent_group(status)
    if observation == "missing":
        group["items"] = []
        group["truncated"] = True
    elif observation == "unknown":
        group["items"][0].pop("status")
    else:
        group["items"][0].update(status="open", resume_when="todo_done:todo_dependency", resume_ready=False)
    _send(path, status, [])
    receipts = _receipts(path)
    assert all(row["state"] not in {"resolved", "resumed"} for row in receipts.values())


def test_delivery_budget_applies_to_pending_effects_across_refreshes(tmp_path: Path) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    status = _status()
    group = _agent_group(status)
    template = group["items"][0]
    group["items"] = [{**template, "todo_id": f"todo_blocker_{index}"} for index in range(17)]
    calls: list[list[str]] = []
    for expected_delivered in (8, 16, 17, 17):
        result = _send(path, status, calls)
        assert result["notice_count"] == 17
        assert result["delivered_count"] == expected_delivered
        assert result["pending_count"] == 17 - expected_delivered
        assert result["readback_verified"] is (expected_delivered == 17)
        assert result["status"] == ("sent_verified" if expected_delivered == 17 else "pending")
        assert len([args for args in calls if "+messages-send" in args]) == expected_delivered
        receipts = _receipts(path)
        assert sum(row["state"] == "pending" for row in receipts.values()) == 17 - expected_delivered
        assert result["deferred_count"] == 17 - expected_delivered
    receipts = _receipts(path)
    assert len(receipts) == 17
    assert all(row["state"] == "delivered" for row in receipts.values())


@pytest.mark.parametrize("named_target", [False, True])
def test_switching_channel_preserves_history_and_requires_current_destination_readback(
    tmp_path: Path, named_target: bool,
) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    calls: list[list[str]] = []
    for chat_id in (CHAT_ID, "oc_second_public_fixture", "oc_second_public_fixture"):
        payload = read_goal_channel_binding(path)
        binding = _goal_binding(payload)
        target = None
        if named_target:
            binding["target_ref"] = "notice-target"
            target = {"name": "notice-target", "provider": "lark",
                      "channel": {"chat_id": chat_id}, "identity": binding["identity"]}
        else:
            binding["channel"]["chat_id"] = chat_id
        write_goal_channel_binding(path, payload)
        result = deliver_blocked_notices(
            goal_id=GOAL_ID, binding_path=path, status=_status(), quota_packet={},
            provider_target=target, external_sink_delivery_authorized=True, runner=_runner(calls),
        )
        assert result["readback_verified"] is True
    sends = [args for args in calls if "+messages-send" in args]
    assert [args[args.index("--chat-id") + 1] for args in sends] == [CHAT_ID, "oc_second_public_fixture"]
    receipts = _receipts(path)
    assert {row["chat_id"] for row in receipts.values()} == {CHAT_ID, "oc_second_public_fixture"}


def test_persistent_failures_do_not_starve_unattempted_effects(tmp_path: Path) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    status = _status()
    group = _agent_group(status)
    template = group["items"][0]
    group["items"] = [{**template, "todo_id": f"todo_retry_{i}", "text": f"Blocked task {i}"} for i in range(9)]
    calls: list[list[str]] = []
    for _ in range(2):
        result = deliver_blocked_notices(
            goal_id=GOAL_ID, binding_path=path, status=status, quota_packet={},
            external_sink_delivery_authorized=True, runner=_runner(calls, fail_send=True),
        )
        assert result["pending_count"] == 9 and result["deferred_count"] == 1
    sends = [args for args in calls if "+messages-send" in args]
    assert len(sends) == 16  # Eight attempts per refresh, even when transport fails.
    assert "Blocked task 8" in sends[8][sends[8].index("--text") + 1]


def test_superseded_blocker_retires_once_without_resending(tmp_path: Path) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    calls: list[list[str]] = []
    _send(path, _status(), calls)
    status = _status()
    _agent_group(status)["items"][0]["superseded_by"] = "todo_successor"
    for _ in range(2):
        assert _send(path, status, calls)["status"] == "no_active_blocker"
    assert len([args for args in calls if "+messages-send" in args]) == 1
    receipts = _receipts(path)
    assert len(receipts) == 1 and next(iter(receipts.values()))["state"] == "superseded"


def test_return_to_earlier_cause_is_a_new_material_transition(tmp_path: Path) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    calls: list[list[str]] = []
    for reason in ("Input missing", "Dependency missing", "Input missing"):
        _send(path, _status(reason=reason), calls)
    sends = [args for args in calls if "+messages-send" in args]
    assert len(sends) == 3
    assert len({args[args.index("--idempotency-key") + 1] for args in sends}) == 3


@pytest.mark.parametrize("enabled,authorized", [(False, True), (True, False)])
def test_disabled_and_suppressed_delivery_leave_binding_and_transport_untouched(
    tmp_path: Path, enabled: bool, authorized: bool,
) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    payload = read_goal_channel_binding(path)
    _goal_binding(payload)["automation"]["blocked_notice_auto_notify_enabled"] = enabled
    write_goal_channel_binding(path, payload)
    before = path.read_bytes()
    calls: list[list[str]] = []
    result = deliver_blocked_notices(
        goal_id=GOAL_ID, binding_path=path, status=_status(), quota_packet={},
        external_sink_delivery_authorized=authorized, runner=_runner(calls),
    )
    assert result["status"] == ("external_sink_suppressed" if enabled else "disabled")
    assert not calls and path.read_bytes() == before


def test_default_off_refresh_does_not_enter_provider_or_notice_projection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry_path = tmp_path / ".loopx/registry.json"
    registry_path.parent.mkdir()
    path = registry_path.with_name("goal-channel.json")
    _binding(path)
    payload = read_goal_channel_binding(path)
    _goal_binding(payload)["automation"].pop("blocked_notice_auto_notify_enabled")
    write_goal_channel_binding(path, payload)
    before = path.read_bytes()
    monkeypatch.setattr(goal_channel_lifecycle, "load_registry", lambda path: {})
    monkeypatch.setattr(goal_channel_lifecycle, "resolve_goal_source_runtime_route", lambda **kwargs: {
        "source_registry": str(registry_path), "source_runtime_root": str(tmp_path / "runtime"),
    })
    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Default-off refresh entered blocked notice activation or projection")
    for name in ("resolve_extension_activation", "collect_status", "build_quota_should_run", "deliver_blocked_notices"):
        monkeypatch.setattr(goal_channel_lifecycle, name, unexpected)
    result = goal_channel_lifecycle.sync_blocked_notice_after_refresh(
        registry_path=registry_path, runtime_root_override=None, goal_id=GOAL_ID,
        agent_id=None, external_sink_delivery_authorized=True,
    )
    assert result["status"] == "disabled" and path.read_bytes() == before


@pytest.mark.parametrize("named_target", [False, True])
def test_public_readback_follows_current_target_and_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named_target: bool) -> None:
    from loopx.extensions.lark.goal_channel_targets import GOAL_CHANNEL_TARGETS_SCHEMA_VERSION
    registry_path = tmp_path / ".loopx/registry.json"
    registry_path.parent.mkdir()
    path = registry_path.with_name("goal-channel.json")
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    _binding(path)
    _send(path, _status(), [])
    payload = read_goal_channel_binding(path)
    binding = _goal_binding(payload)
    target = None
    if named_target:
        binding["target_ref"] = "notice-target"
        target = {"name": "notice-target", "provider": "lark",
                  "channel": {"chat_id": "oc_second_public_fixture"}, "identity": binding["identity"]}
        (runtime_root / "goal-channel-targets.json").write_text(json.dumps({
            "schema_version": GOAL_CHANNEL_TARGETS_SCHEMA_VERSION, "targets": {"notice-target": target},
        }), encoding="utf-8")
    else:
        binding["channel"]["chat_id"] = "oc_second_public_fixture"
    write_goal_channel_binding(path, payload)
    monkeypatch.setattr(goal_channel_notification, "resolve_goal_source_runtime_route", lambda **kwargs: {
        "source_registry": str(registry_path), "source_runtime_root": str(runtime_root),
    })
    def counts() -> dict[str, int]:
        projection = goal_channel_notification.build_goal_channel_notification_projection(
            registry_path=registry_path, registry={"goals": [{"id": GOAL_ID}]}, goal_id=GOAL_ID,
        )
        assert CHAT_ID not in json.dumps(projection)
        assert "oc_second_public_fixture" not in json.dumps(projection)
        goals = projection["goals"]
        assert isinstance(goals, list) and len(goals) == 1
        return dict(goals[0]["blocked_notice_delivery"])
    assert counts() == {"delivered_count": 0, "unverified_count": 0, "resolved_count": 0}
    for status, expected in [(_status(), (1, 0)), (_status("open", reason=""), (0, 1))]:
        deliver_blocked_notices(
            goal_id=GOAL_ID, binding_path=path, status=status, quota_packet={},
            provider_target=target, external_sink_delivery_authorized=True, runner=_runner([]),
        )
        assert counts() == {"delivered_count": expected[0], "unverified_count": 0, "resolved_count": expected[1]}


def test_reconcile_reuses_batch_collected_notices_without_per_receipt_rpc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.quota.blocked_transition_notice as notice_mod
    from loopx.control_plane.effect_runtime import effect_runtime_projection_result as actual_eval

    recorded_ops: list[str] = []

    def traced_eval(method: str, params: dict[str, object]) -> Any:
        if method == "quota.blocked_transition_notice.evaluate":
            recorded_ops.append(str(params.get("operation")))
        return actual_eval(method, params)

    def make_status(count: int, *, overrides: dict[int, dict[str, object]] | None = None) -> dict[str, object]:
        status = _status()
        group = _agent_group(status)
        template = group["items"][0]
        items = []
        for idx in range(count):
            row = {**template, "todo_id": f"todo_blocker_{idx}"}
            if overrides and idx in overrides:
                row.update(overrides[idx])
            items.append(row)
        group["items"] = items
        return status

    for count in (1, 17):
        path = tmp_path / f"goal-channel-{count}.json"
        _binding(path)
        status = make_status(count)
        # Deliver all receipts first across refreshes.
        for _ in range((count + 7) // 8):
            _send(path, status, [])
        receipts = _receipts(path)
        assert len(receipts) == count
        assert all(
            row["state"] == "delivered" and row["readback_verified"] is True
            for row in receipts.values()
        )

        # Steady-state refresh must issue exactly one batch collect RPC, never N build RPCs.
        recorded_ops.clear()
        calls: list[list[str]] = []
        monkeypatch.setattr(notice_mod, "effect_runtime_projection_result", traced_eval)
        result = _send(path, status, calls)
        assert recorded_ops == ["collect"], (count, recorded_ops)
        assert result["delivered_count"] == count
        assert [args for args in calls if "+messages-send" in args] == []

        if count == 17:
            # Revision change, recovery, terminal, and supersession all reconcile in the same single collect RPC.
            updated = make_status(
                17,
                overrides={
                    0: {"reason": "Revised blocker cause after retry"},
                    1: {"status": "open", "reason": ""},
                    2: {"status": "done", "reason": ""},
                    3: {"superseded_by": "todo_replacement"},
                },
            )
            # Omit row 4 to verify pagination/missing rows are NOT retired as recovered.
            _agent_group(updated)["items"] = [
                row
                for row in _agent_group(updated)["items"]
                if row["todo_id"] != "todo_blocker_4"
            ]
            recorded_ops.clear()
            calls = []
            update_result = _send(path, updated, calls)
            assert recorded_ops == ["collect"], recorded_ops
            assert len([args for args in calls if "+messages-send" in args]) == 1
            after_receipts = _receipts(path)
            by_identity: dict[str, list[dict[str, Any]]] = {}
            for row in after_receipts.values():
                by_identity.setdefault(row["blocker_identity"], []).append(row)
            assert {r["state"] for r in by_identity["todo:todo_blocker_0"]} == {"superseded", "delivered"}
            assert {r["state"] for r in by_identity["todo:todo_blocker_1"]} == {"resumed"}
            assert {r["state"] for r in by_identity["todo:todo_blocker_2"]} == {"resolved"}
            assert {r["state"] for r in by_identity["todo:todo_blocker_3"]} == {"superseded"}
            assert {r["state"] for r in by_identity["todo:todo_blocker_4"]} == {"delivered"}
            assert update_result["ok"] is True

        monkeypatch.setattr(notice_mod, "effect_runtime_projection_result", actual_eval)


def test_unverified_send_survives_interrupt_and_retries_only_the_read(tmp_path: Path) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    calls: list[list[str]] = []
    transport: CommandRunner = _runner(calls)

    def interrupted(args: list[str], cwd: Path | None, timeout: float | None) -> dict[str, Any]:
        if "+messages-mget" in args:
            raise SystemExit("interrupted after send")
        return transport(args, cwd, timeout)

    def refresh(runner: CommandRunner) -> dict[str, Any]:
        return deliver_blocked_notices(
            goal_id=GOAL_ID, binding_path=path, status=_status(), quota_packet={},
            external_sink_delivery_authorized=True, runner=runner,
        )

    def receipt() -> dict[str, Any]:
        stored = _receipts(path)
        assert len(stored) == 1
        return next(iter(stored.values()))

    with pytest.raises(SystemExit, match="interrupted after send"):
        refresh(interrupted)
    saved = receipt()
    assert saved["state"] == "sent_unverified" and saved["message_id"] == MESSAGE_ID
    mismatch = refresh(_runner(calls, verify=False))
    assert mismatch["external_write_performed"] is False
    assert mismatch["status"] == "sent_unverified" and mismatch["pending_count"] == 1
    assert receipt()["verified_at"] is None

    def wrong_destination(args: list[str], cwd: Path | None, timeout: float | None) -> dict[str, Any]:
        result = transport(args, cwd, timeout)
        if "+messages-mget" in args:
            payload = json.loads(result["stdout"])
            rows = payload["data"]["items"]
            rows[0]["chat_id"] = "oc_other_fixture"
            rows.append({**rows[0], "message_id": "om_sibling", "chat_id": CHAT_ID})
            result["stdout"] = json.dumps(payload)
        return result

    wrong = refresh(wrong_destination)
    assert wrong["readback_verified"] is False and wrong["pending_count"] == 1
    assert receipt()["state"] == "sent_unverified"
    # The CLI may omit the chat field on the correct row of a sent message.
    for _ in range(2):
        recovered = refresh(transport)
        assert recovered["readback_verified"] is True and recovered["pending_count"] == 0
        assert recovered["external_write_performed"] is False
    final = receipt()
    assert final["state"] == "delivered" and final["verified_at"]
    assert final["sent_at"] == saved["sent_at"]
    assert sum("+messages-send" in args for args in calls) == 1
    reads = [args[args.index("--message-ids") + 1] for args in calls if "+messages-mget" in args]
    assert reads == [MESSAGE_ID] * 3


@pytest.mark.parametrize("invalid_id", [None, "", "invalid", 42])
def test_unverified_receipt_without_usable_id_does_not_resend(tmp_path: Path, invalid_id: object) -> None:
    path = tmp_path / "goal-channel.json"
    _binding(path)
    assert _send(path, _status(), [], verify=False)["status"] == "sent_unverified"
    payload = read_goal_channel_binding(path)
    saved = next(iter(_goal_binding(payload)["receipts"].values()))
    saved["message_id"] = invalid_id
    write_goal_channel_binding(path, payload)
    before = path.read_bytes()
    calls: list[list[str]] = []
    result = _send(path, _status(), calls)
    assert result["external_write_performed"] is False
    assert result["ok"] is False and result["pending_count"] == 1
    assert not any("+messages-send" in args or "+messages-mget" in args for args in calls)
    assert path.read_bytes() == before
