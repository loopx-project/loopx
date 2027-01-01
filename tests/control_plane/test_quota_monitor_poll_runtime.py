from __future__ import annotations

import json
from typing import Any

from loopx.control_plane.effect_runtime import EffectRuntimeRejected
from loopx.control_plane.quota import monitor_poll


def _quiet_decision() -> dict[str, Any]:
    return {
        "goal_id": "monitor-runtime-fixture",
        "should_run": False,
        "normal_delivery_allowed": False,
        "recovery_delivery_allowed": False,
        "effective_action": "monitor_quiet_skip",
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        "state": "waiting",
        "safe_bypass_allowed": False,
        "agent_identity": {"agent_id": "codex-main-control"},
        "heartbeat_recommendation": {
            "recommended_mode": "monitor_quiet_until_material_transition"
        },
    }


def test_no_provider_path_crosses_one_native_transaction(
    tmp_path, monkeypatch
) -> None:
    before = _quiet_decision()
    calls: list[tuple[str, dict[str, Any]]] = []

    def native(method: str, params: dict[str, Any]) -> dict[str, Any]:
        calls.append((method, params))
        return {
            "schema_version": monitor_poll.QUOTA_MONITOR_POLL_COMMIT_RESULT_SCHEMA,
            "status": "preview",
            "payload": {
                "ok": True,
                "monitor_event": {
                    "before": monitor_poll.compact_quota_decision(before)
                },
            },
            "index_record": None,
        }

    monkeypatch.setattr(monitor_poll, "effect_runtime_result", native)
    result = monitor_poll.record_quota_monitor_poll_for_decision(
        before,
        {"runtime_root": str(tmp_path)},
        goal_id="monitor-runtime-fixture",
        after_decision=lambda _status: before,
        render_markdown=lambda _record: "unused",
    )

    assert result["ok"] is True
    assert len(calls) == 1
    assert calls[0][0] == "quota.monitor_poll.commit"
    assert calls[0][1]["phase"] == "commit"


def test_capability_retry_uses_typed_admission_code_not_error_copy(
    tmp_path, monkeypatch
) -> None:
    before = {
        **_quiet_decision(),
        "capability_gate": {"missing": ["network"]},
    }
    errors = [
        EffectRuntimeRejected(
            "typed admission wording may change",
            diagnostic_code="monitor_poll_admission_rejected",
        ),
        EffectRuntimeRejected(
            "monitor-poll requires text alone is not authority",
            diagnostic_code="invalid_request",
        ),
    ]

    def native(_method: str, _params: dict[str, Any]) -> dict[str, Any]:
        raise errors.pop(0)

    monkeypatch.setattr(monitor_poll, "effect_runtime_result", native)

    typed = monitor_poll.record_quota_monitor_poll_for_decision(
        before,
        {"runtime_root": str(tmp_path)},
        goal_id="monitor-runtime-fixture",
        after_decision=lambda _status: before,
        render_markdown=lambda _record: "unused",
    )
    assert typed["capability_retry"]["missing"] == ["network"]

    prose_only = monitor_poll.record_quota_monitor_poll_for_decision(
        before,
        {"runtime_root": str(tmp_path)},
        goal_id="monitor-runtime-fixture",
        after_decision=lambda _status: before,
        render_markdown=lambda _record: "unused",
    )
    assert "capability_retry" not in prose_only


def test_turn_monitor_effect_identity_replays_legacy_receipt_then_scopes_new_todo(
    tmp_path,
) -> None:
    goal_id = "monitor-runtime-fixture"
    agent_id = "codex-main-control"
    turn_id = "turn-legacy-monitor-identity"
    runs = tmp_path / "goals" / goal_id / "runs"
    runs.mkdir(parents=True)
    legacy_effect_id = f"quota-monitor-poll:{goal_id}:{agent_id}:{turn_id}"
    (runs / "index.jsonl").write_text(
        json.dumps(
            {
                "classification": monitor_poll.QUOTA_MONITOR_POLL_CLASSIFICATION,
                "goal_id": goal_id,
                "agent_id": agent_id,
                "turn_instance_id": turn_id,
                "todo_id": "todo_monitor_legacy",
                "target_key": "legacy-target",
                "quota_monitor_poll_commit": {"effect_id": legacy_effect_id},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    assert monitor_poll._monitor_poll_effect_id(
        runtime_root=tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_id,
        todo_id="todo_monitor_legacy",
        target_key="legacy-target",
        goal_ref=None,
    ) == legacy_effect_id
    assert monitor_poll._monitor_poll_effect_id(
        runtime_root=tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_id,
        todo_id="todo_monitor_new",
        target_key="new-target",
        goal_ref=None,
    ) == (
        f"quota-monitor-poll:{goal_id}:{agent_id}:{turn_id}:"
        "todo:todo_monitor_new"
    )


def test_monitor_poll_transport_reexport_identity_parity() -> None:
    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    reexported_symbols = (
        "Payload",
        "PayloadView",
        "QUOTA_MONITOR_POLL_CLASSIFICATION",
        "QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA",
        "_mapping",
        "_clean_text",
        "_opt_str",
        "_opt_int",
        "_str_list",
        "_list_items",
        "_normalized_poll_targets",
        "_monitor_poll_receipt_path",
        "_index_digest",
        "_find_monitor_poll_turn",
        "find_quota_monitor_poll_turn",
        "_persisted_monitor_effect_id",
        "_monitor_poll_effect_id",
        "resolve_due_monitor_candidate",
        "resolve_monitor_poll_target",
        "_observation_packet",
        "_request",
        "_prepend_unique_run",
        "_status_with_monitor_poll",
        "_reload_status_after_monitor_writeback",
        "_provider_writeback",
    )
    for name in reexported_symbols:
        assert getattr(monitor_poll, name) is getattr(transport, name), name


def test_transport_coercion_and_normalized_targets_characterization() -> None:
    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    assert transport._mapping({1: "a", "b": 2}) == {"1": "a", "b": 2}
    assert transport._mapping("not-a-mapping") == {}
    assert transport._clean_text("  watch-pr  ") == "watch-pr"
    assert transport._clean_text("   ") is None
    assert transport._clean_text(None) is None
    assert transport._opt_str("abc") == "abc"
    assert transport._opt_str(123) is None
    assert transport._opt_int(7) == 7
    assert transport._opt_int(True) is None
    assert transport._opt_int("7") is None
    assert transport._str_list(("a", 2)) == ["a", "2"]
    assert transport._str_list("abc") == []
    assert transport._str_list(b"abc") == []
    assert transport._list_items([1, 2]) == [1, 2]
    assert transport._list_items((1, 2)) == []

    todo_id, target_key, result_hash, turn_id = transport._normalized_poll_targets(
        todo_id="todo_valid_123",
        target_key="  pr:42  ",
        result_hash="  sha256:abc  ",
        turn_instance_id="turn-42",
    )
    assert (todo_id, target_key, result_hash, turn_id) == (
        "todo_valid_123",
        "pr:42",
        "sha256:abc",
        "turn-42",
    )
    assert transport._normalized_poll_targets(
        todo_id=None, target_key=" ", result_hash="", turn_instance_id=None
    ) == (None, None, None, None)


def test_receipt_path_index_digest_turn_lookup_and_effect_id_characterization(
    tmp_path,
) -> None:
    import hashlib
    import pytest
    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    goal_id = "monitor-transport-goal"
    agent_id = "codex-agent"
    turn_id = "turn-lookup-1"
    effect_id = f"quota-monitor-poll:{goal_id}:{agent_id}:{turn_id}:todo:todo_watch_1"

    expected_path = (
        tmp_path
        / "goals"
        / goal_id
        / "runs"
        / ".transactions"
        / "quota-monitor-poll"
        / f"{hashlib.sha256(effect_id.encode()).hexdigest()[:24]}.json"
    )
    assert transport._monitor_poll_receipt_path(tmp_path, goal_id, effect_id) == expected_path

    index_path = tmp_path / "goals" / goal_id / "runs" / "index.jsonl"
    assert transport._index_digest(index_path) is None
    with pytest.raises(ValueError, match="turn_instance_id"):
        transport.find_quota_monitor_poll_turn(
            tmp_path, goal_id=goal_id, agent_id=agent_id, turn_instance_id=""
        )
    assert transport.find_quota_monitor_poll_turn(
        tmp_path, goal_id=goal_id, agent_id=agent_id, turn_instance_id=turn_id
    ) is None

    index_path.parent.mkdir(parents=True)
    goal_ref = {"goal_id": goal_id, "authority": "local"}
    rows = [
        "{not-json",
        json.dumps({"classification": "other", "goal_id": goal_id}),
        json.dumps(
            {
                "classification": transport.QUOTA_MONITOR_POLL_CLASSIFICATION,
                "goal_id": goal_id,
                "agent_id": agent_id,
                "turn_instance_id": turn_id,
                "todo_id": "todo_watch_1",
                "target_key": "watch-1",
                "marker": "older",
                "quota_monitor_poll_commit": {"effect_id": "effect-older"},
            }
        ),
        json.dumps(
            {
                "classification": transport.QUOTA_MONITOR_POLL_CLASSIFICATION,
                "goal_id": goal_id,
                "agent_id": agent_id,
                "turn_instance_id": turn_id,
                "todo_id": "todo_watch_1",
                "target_key": "watch-1",
                "marker": "latest",
                "quota_monitor_poll_commit": {"effect_id": "effect-latest"},
            }
        ),
        json.dumps(
            {
                "classification": transport.QUOTA_MONITOR_POLL_CLASSIFICATION,
                "goal_id": goal_id,
                "agent_id": agent_id,
                "turn_instance_id": turn_id,
                "todo_id": "todo_watch_1",
                "target_key": "watch-1",
                "goal_ref": goal_ref,
                "marker": "scoped-goal-ref",
                "quota_monitor_poll_commit": {"effect_id": "effect-goal-ref"},
            }
        ),
    ]
    index_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    digest = transport._index_digest(index_path)
    assert digest is not None and digest.startswith("sha256:") and len(digest) == 71

    matched = transport.find_quota_monitor_poll_turn(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_id,
        todo_id="todo_watch_1",
    )
    assert matched is not None and matched["marker"] == "latest"
    assert transport._persisted_monitor_effect_id(matched) == "effect-latest"
    assert transport._persisted_monitor_effect_id(None) is None
    assert transport._persisted_monitor_effect_id({"quota_monitor_poll_commit": "bad"}) is None

    scoped = transport.find_quota_monitor_poll_turn(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_id,
        goal_ref=goal_ref,
    )
    assert scoped is not None and scoped["marker"] == "scoped-goal-ref"

    # Effect ID scopes: no turn (random), target-only (sha256), bare fallback
    ephemeral = transport._monitor_poll_effect_id(
        runtime_root=tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=None,
        todo_id=None,
        target_key=None,
        goal_ref=None,
    )
    assert ephemeral.startswith(f"quota-monitor-poll:{goal_id}:")

    target_only = transport._monitor_poll_effect_id(
        runtime_root=tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="turn-fresh",
        todo_id=None,
        target_key="pr:99",
        goal_ref=None,
    )
    assert target_only == (
        f"quota-monitor-poll:{goal_id}:{agent_id}:turn-fresh:target:sha256:"
        f"{hashlib.sha256(b'pr:99').hexdigest()}"
    )

    bare = transport._monitor_poll_effect_id(
        runtime_root=tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="turn-fresh",
        todo_id=None,
        target_key=None,
        goal_ref=None,
    )
    assert bare == f"quota-monitor-poll:{goal_id}:{agent_id}:turn-fresh"


def test_observation_packet_request_schema_status_and_writeback_characterization(
    tmp_path, monkeypatch
) -> None:
    import pytest
    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    before = _quiet_decision()
    unleased = transport._observation_packet(
        before=before,
        reason_summary="unchanged",
        todo_id="todo_watch_1",
        target_key="pr:10",
        result_hash="hash-1",
        material_change=False,
        material_change_scope=None,
    )
    assert "lease_proof" not in unleased
    assert unleased["actor_agent_id"] == "codex-main-control"
    assert "material_change_scope" not in unleased

    req_v0 = transport._request(
        phase="preflight",
        effect_id="eff-1",
        runtime_root=tmp_path,
        goal_id="g1",
        source="heartbeat",
        generated_at="2026-12-05T00:00:00Z",
        execute=False,
        expected_index_digest=None,
        turn_instance_id="turn-1",
        decision={"goal_id": "g1"},
        observation=unleased,
    )
    assert req_v0["schema_version"] == transport.QUOTA_MONITOR_POLL_COMMIT_REQUEST_SCHEMA
    assert "goal_ref" not in req_v0
    assert "source_admission" not in req_v0

    leased = transport._observation_packet(
        before=before,
        reason_summary="changed",
        todo_id="todo_watch_1",
        target_key="pr:10",
        result_hash="hash-2",
        material_change=True,
        material_change_scope="pr_ci",
        task_lease_idempotency_key="lease-key-1",
        task_lease_expected_version=4,
    )
    assert leased["lease_proof"] == {
        "idempotency_key": "lease-key-1",
        "expected_version": 4,
    }
    assert leased["material_change_scope"] == "pr_ci"

    req_v1 = transport._request(
        phase="commit",
        effect_id="eff-2",
        runtime_root=tmp_path,
        goal_id="g1",
        source="heartbeat",
        generated_at="2026-12-05T00:00:00Z",
        execute=True,
        expected_index_digest="sha256:deadbeef",
        turn_instance_id="turn-2",
        decision={"goal_id": "g1"},
        observation=leased,
        goal_ref={"goal_id": "g1"},
        source_admission={"token": "ok"},
    )
    assert req_v1["schema_version"] == "loopx_quota_monitor_poll_commit_request_v1"
    assert req_v1["goal_ref"] == {"goal_id": "g1"}
    assert req_v1["source_admission"] == {"token": "ok"}

    # Status projection and deduplication (without mutating source payload)
    record = {"classification": "quota_monitor_poll", "effect_id": "eff-2"}
    original_status = {
        "run_history": {
            "goals": [{"id": "g1", "latest_runs": [], "runs": []}],
            "recent_runs": [],
        }
    }
    updated = transport._status_with_monitor_poll(
        original_status, goal_id="g1", index_record=record
    )
    assert original_status["run_history"]["recent_runs"] == []
    assert updated["run_history"]["recent_runs"] == [record]
    assert updated["run_history"]["goals"][0]["latest_runs"] == [record]
    updated_again = transport._status_with_monitor_poll(
        updated, goal_id="g1", index_record=record
    )
    assert updated_again["run_history"]["recent_runs"] == [record]

    # Status reloader: None, valid dict, invalid type, exception
    cloned, warning = transport._reload_status_after_monitor_writeback(
        original_status, status_reloader=None
    )
    assert cloned == original_status and warning is None

    reloaded, warning = transport._reload_status_after_monitor_writeback(
        original_status, status_reloader=lambda: {"fresh": True}
    )
    assert reloaded == {"fresh": True} and warning is None

    fallback, warning = transport._reload_status_after_monitor_writeback(
        original_status, status_reloader=lambda: ["not-a-dict"]  # type: ignore[arg-type,return-value]
    )
    assert fallback == original_status
    assert warning is not None
    assert warning["schema_version"] == "monitor_poll_status_reload_warning_v0"
    assert warning["error_type"] == "TypeError"

    # Provider writeback forwarding + non-dict rejection
    captured: dict[str, Any] = {}

    def fake_write(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"ok": True, "schema_version": "monitor_poll_todo_writeback_v0"}

    monkeypatch.setattr(transport, "write_monitor_poll_todo_state", fake_write)
    receipt = transport._provider_writeback(
        {
            "goal_id": "g1",
            "generated_at": "2026-12-05T00:00:00Z",
            "execute": True,
            "todo_id": "todo_watch_1",
            "lease_proof": {"idempotency_key": "k1", "expected_version": 2},
            "next_required_capabilities": ["network"],
            "gate_scope_guard": True,
        },
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        available_capabilities=["network"],
    )
    assert receipt["ok"] is True
    assert captured["task_lease_idempotency_key"] == "k1"
    assert captured["task_lease_expected_version"] == 2
    assert captured["gate_scope_guard"] is True
    assert captured["available_capabilities"] == ["network"]

    monkeypatch.setattr(transport, "write_monitor_poll_todo_state", lambda **_kwargs: None)
    with pytest.raises(TypeError, match="no writeback receipt"):
        transport._provider_writeback(
            {"goal_id": "g1"},
            registry_path=tmp_path / "registry.json",
            runtime_root=tmp_path,
        )


def test_resolve_due_and_target_transport_characterization(
    tmp_path, monkeypatch
) -> None:
    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    assert transport.resolve_due_monitor_candidate(
        registry_path=None,
        runtime_root=tmp_path,
        goal_id="g1",
        todo_id="todo_watch_1",
        target_key=None,
    ) == {}
    assert transport.resolve_due_monitor_candidate(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id="g1",
        todo_id=None,
        target_key=None,
    ) == {}

    def raise_missing(**_kwargs: Any) -> dict[str, Any]:
        raise ValueError("not found")

    monkeypatch.setattr(transport, "resolve_monitor_todo_item", raise_missing)
    assert transport.resolve_due_monitor_candidate(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id="g1",
        todo_id="todo_watch_1",
        target_key=None,
    ) == {}

    # Non-due target with an existing transaction receipt routes to that exact effect_id.
    stored = {
        "todo_id": "todo_watch_1",
        "target_key": "watch-target",
        "task_class": "continuous_monitor",
        "claimed_by": "codex-main-control",
    }
    monkeypatch.setattr(transport, "resolve_monitor_todo_item", lambda **_kwargs: stored)
    monkeypatch.setattr(transport, "monitor_todo_is_due", lambda _item: False)

    goal_id = "monitor-runtime-fixture"
    before = _quiet_decision()
    turn_id = "turn-replay-1"
    effect_id = f"quota-monitor-poll:{goal_id}:codex-main-control:{turn_id}:todo:todo_watch_1"

    assert transport.resolve_monitor_poll_target(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id=goal_id,
        target_key="watch-target",
        before=before,
        turn_instance_id=turn_id,
        execute=True,
        goal_ref=None,
    ) == (None, None)

    receipt_path = transport._monitor_poll_receipt_path(tmp_path, goal_id, effect_id)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_path.write_text("{}", encoding="utf-8")

    assert transport.resolve_monitor_poll_target(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id=goal_id,
        target_key="watch-target",
        before=before,
        turn_instance_id=turn_id,
        execute=False,
        goal_ref=None,
    ) == (None, None)

    assert transport.resolve_monitor_poll_target(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id=goal_id,
        target_key="watch-target",
        before=before,
        turn_instance_id=turn_id,
        execute=True,
        goal_ref=None,
    ) == ("todo_watch_1", effect_id)


def test_monitor_poll_lease_transport_streaming_index_digest_parity(tmp_path) -> None:
    import hashlib

    from loopx.control_plane.quota import monitor_poll_lease_transport as transport

    missing = tmp_path / "missing.jsonl"
    assert transport._index_digest(missing) is None

    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert transport._index_digest(empty) == f"sha256:{hashlib.sha256(b'').hexdigest()}"

    multi_chunk = tmp_path / "multi-chunk.jsonl"
    payload = (b'{"classification":"seed","pad":"' + b"x" * 4096 + b'"}\n') * 160
    multi_chunk.write_bytes(payload)
    assert (
        transport._index_digest(multi_chunk)
        == f"sha256:{hashlib.sha256(payload).hexdigest()}"
    )
