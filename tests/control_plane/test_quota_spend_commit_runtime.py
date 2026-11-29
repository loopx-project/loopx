from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from loopx.control_plane import effect_runtime

from loopx.control_plane.quota.spend_commit import (
    QuotaRunIndexConflict,
    build_quota_slot_spend_event,
    record_quota_slot_spend_from_preview,
    replay_quota_spend_by_effect_ref,
)
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)
from loopx.control_plane.testing.quota_fixtures import (
    quota_status_payload,
    quota_todo_item,
)
from loopx.presentation.renderers.quota_event_markdown import (
    render_quota_slot_preview_markdown,
)
from loopx.quota import spend_quota_slot


GOAL_ID = "quota-spend-commit-runtime"
AGENT_ID = "codex-main-control"
INSTANCE_A = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTANCE_B = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def _decision(spent_slots: int) -> dict[str, object]:
    return {
        "should_run": True,
        "normal_delivery_allowed": True,
        "recovery_delivery_allowed": False,
        "effective_action": "advance",
        "self_repair_allowed": False,
        "capability_repair_allowed": False,
        "workspace_repair_allowed": False,
        "state": "eligible",
        "safe_bypass_allowed": False,
        "safe_bypass_kind": None,
        "blocked_action_scope": None,
        "quota": {
            "compute": 1.0,
            "window_hours": 24,
            "slot_minutes": 1,
            "spent_slots": spent_slots,
            "allowed_slots": 1440,
        },
    }


def _preview(**updates: object) -> dict[str, object]:
    return {
        "ok": True,
        "mode": "spend-slot",
        "dry_run": True,
        "goal_id": GOAL_ID,
        "slots": 1,
        "agent_id": AGENT_ID,
        "appended": False,
        "registry_mutated": False,
        "expected_index_digest": None,
        "before": _decision(0),
        "after": _decision(1),
        "delivery_completion_spend": False,
        "safe_bypass_spend": False,
        "delivery_workspace_validated": False,
        **updates,
    }


def _commit(
    runtime_root: Path,
    preview: dict[str, object],
    *,
    registry_path: Path | None = None,
    goal_ref: dict[str, str] | None = None,
) -> dict[str, object]:
    return record_quota_slot_spend_from_preview(
        preview,
        {"runtime_root": str(runtime_root)},
        goal_id=GOAL_ID,
        execute=True,
        source="heartbeat",
        registry_path=registry_path,
        goal_ref=goal_ref,
    )


def _write_source_registry(
    registry_path: Path,
    runtime_root: Path,
    instance_id: str,
) -> None:
    expected = {
        "schema_version": "0.2",
        "registry_role": "project-local",
        "profile_id": "source_session_v1",
        "common_runtime_root": str(runtime_root),
        "projects": [],
        "goals": [
            {
                "id": GOAL_ID,
                "goal_instance_id": instance_id,
                "status": "active",
                "execution_authority": False,
            }
        ],
        "session_bindings": [],
        "session_receipts": [],
        "lifetime_receipts": [],
        "retired_goal_instances": [],
    }
    create = None if registry_path.exists() else lambda: expected
    with source_session_registry_transaction(
        registry_path,
        operation="quota_spend_goal_instance_test",
        create=create,
    ) as transaction:
        payload = transaction.payload_copy()
        payload["goals"] = expected["goals"]
        transaction.commit(payload)


def _status(runtime_root: Path) -> dict[str, object]:
    todo = quota_todo_item(
        todo_id="todo_quota_basis",
        title="Advance the bounded quota slice.",
    )
    status = quota_status_payload(
        goal_id=GOAL_ID,
        status="active",
        agent_todo_items=[todo],
        recommended_action=todo["text"],
        next_action=todo["text"],
    )
    status["runtime_root"] = str(runtime_root)
    status["run_history"]["goals"][0]["index_digest"] = None
    return status


def test_python_facade_uses_typed_event_and_durable_transaction(
    tmp_path: Path,
) -> None:
    preview = _preview()
    record = build_quota_slot_spend_event(
        preview,
        source="heartbeat",
        generated_at="2026-08-25T12:00:00+08:00",
    )
    assert record["classification"] == "quota_slot_spent"
    assert record["quota_spend_commit"]["schema_version"] == (
        "quota_spend_commit_receipt_v0"
    )
    assert record["quota_event"]["accounting_projection"] == {
        "schema_version": "quota_slot_accounting_projection_v0",
        "settlement_event_semantics": "append_only",
        "spent_slots_semantics": "rolling_window_aggregate",
        "before_after_semantics": "same_status_payload_projection",
        "window_hours": 24,
    }
    assert "does not replay or undo" in record["quota_event"]["rolling_window_note"]

    written = _commit(tmp_path, preview)
    assert written["appended"] is True
    assert written["idempotent_replay"] is False
    persisted = json.loads(Path(written["json_path"]).read_text(encoding="utf-8"))
    assert persisted["quota_spend_commit"]["effect_id"] == written["effect_id"]
    assert (
        persisted["quota_event"]["accounting_projection"]
        == written["accounting_projection"]
    )
    assert (
        persisted["quota_event"]["rolling_window_note"]
        == written["rolling_window_note"]
    )
    assert "settlement_event=append_only" in Path(written["markdown_path"]).read_text(
        encoding="utf-8"
    )
    assert Path(written["markdown_path"]).read_text(encoding="utf-8") == (
        render_quota_slot_preview_markdown(written) + "\n"
    )
    index_rows = Path(written["index_path"]).read_text(encoding="utf-8").splitlines()
    assert len(index_rows) == 1

    replayed = _commit(tmp_path, preview)
    assert replayed["appended"] is False
    assert replayed["idempotent_replay"] is True
    assert Path(written["index_path"]).read_text(encoding="utf-8").splitlines() == (
        index_rows
    )


def test_python_facade_serializes_concurrent_exact_effect_retries(
    tmp_path: Path,
) -> None:
    preview = _preview(effect_ref="provider-effect#quota_spend")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _commit(tmp_path, preview), range(2)))

    assert sorted(result["appended"] for result in results) == [False, True]
    assert sum(bool(result["idempotent_replay"]) for result in results) == 1
    index_path = Path(results[0]["index_path"])
    assert len(index_path.read_text(encoding="utf-8").splitlines()) == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipes")
def test_stdio_lost_spend_response_recovers_exact_receipt_without_a_second_debit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOOPX_EFFECT_RUNTIME_TRANSPORT", "stdio")
    monkeypatch.setattr(effect_runtime, "_runtime_dir", lambda: tmp_path / "runtime")
    effect_ref = "stdio-ambiguous-spend#quota_spend"
    preview = _preview(effect_ref=effect_ref)
    exchange = effect_runtime.EffectRuntimeStdio.exchange
    delivered: list[str] = []

    def lose_commit_reply(pipe, frame, timeout, limit):
        response = exchange(pipe, frame, timeout, limit)
        request = json.loads(frame)
        if request["method"] == "quota.spend.commit" and request["params"].get("execute") is True:
            delivered.append(request["request_id"])
            if len(delivered) == 1:
                assert json.loads(response)["result"]["payload"]["appended"] is True
                raise EOFError("simulated disconnect after the durable commit")
        return response

    monkeypatch.setattr(effect_runtime.EffectRuntimeStdio, "exchange", lose_commit_reply)
    try:
        original = effect_runtime.effect_runtime_result("runtime.ping", {})
        with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous, match="quota.spend.commit"):
            _commit(tmp_path, preview)
        assert len(delivered) == 1
        recovered = replay_quota_spend_by_effect_ref(
            tmp_path, goal_id=GOAL_ID, effect_ref=effect_ref, agent_id=AGENT_ID, read_only=True,
        )
        assert recovered["ok"] and recovered["replay_found"]
        assert recovered["effect_ref"] == effect_ref
        assert recovered["appended"] is False and recovered["idempotent_replay"] is True
        current = effect_runtime.effect_runtime_result("runtime.ping", {})
        assert current["pid"] != original["pid"]
        index = tmp_path / "goals" / GOAL_ID / "runs" / "index.jsonl"
        rows = index.read_bytes()
        assert len(rows.splitlines()) == 1
        assert json.loads(rows)["quota_spend_commit"]["effect_id"] == effect_ref
        assert len(delivered) == 1
        replayed = _commit(tmp_path, preview)
        assert replayed["appended"] is False and replayed["idempotent_replay"] is True
        assert index.read_bytes() == rows and len(delivered) == 2
    finally:
        effect_runtime.restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("context_size", [128, 1_100_000])
def test_complete_spend_context_survives_preview_commit_and_replay(
    tmp_path: Path, context_size: int,
) -> None:
    # Small and above-wire-budget callers have the same accounting semantics;
    # diagnostics remain complete without becoming a second decision owner.
    context = {"requirements": "x" * context_size, "tail": "完整🙂"}
    preview = _preview(
        effect_ref="wide-context#quota_spend",
        before={**_decision(0), "context": context},
        after={**_decision(1), "context": context},
        evidence={"keep": "opaque caller evidence"},
    )
    projected = record_quota_slot_spend_from_preview(
        preview, {"runtime_root": str(tmp_path)},
        goal_id=GOAL_ID, execute=False, source="heartbeat",
    )
    assert projected["before"] == preview["before"]
    assert projected["after"] == preview["after"]
    assert projected["evidence"] == preview["evidence"]
    assert projected["dry_run"] is True
    assert not (tmp_path / "goals").exists()

    written = _commit(tmp_path, preview)
    assert written["appended"] is True
    index_path = Path(written["index_path"])
    original_rows = index_path.read_bytes()
    record_path = Path(written["json_path"])
    original_record = record_path.read_bytes()
    assert json.loads(original_record)["quota_event"]["after"]["spent_slots"] == 1

    replayed = _commit(tmp_path, preview)
    assert replayed["appended"] is False
    assert replayed["idempotent_replay"] is True
    assert replayed["effect_id"] == written["effect_id"]
    assert index_path.read_bytes() == original_rows
    assert record_path.read_bytes() == original_record
    assert len(original_rows.splitlines()) == 1


def test_large_spend_preserves_validation_before_effects(tmp_path: Path) -> None:
    preview = _preview(
        before={**_decision(0), "context": "x" * 1_100_000},
        after={**_decision(2), "context": "x" * 1_100_000},
    )
    with pytest.raises(ValueError, match="after.spent_slots"):
        _commit(tmp_path, preview)
    runs_dir = tmp_path / "goals" / GOAL_ID / "runs"
    assert not (runs_dir / "index.jsonl").exists()
    assert not (runs_dir / ".transactions").exists()


def test_spend_snapshot_limit_rejects_before_commit(
    tmp_path: Path, monkeypatch,
) -> None:
    # Cross the inline threshold first so the private snapshot guard is used.
    monkeypatch.setattr(effect_runtime, "MAX_REQUEST_BYTES", 1_000_000)
    monkeypatch.setattr(effect_runtime, "MAX_LOCAL_SNAPSHOT_BYTES", 2_100_000)
    preview = _preview(
        before={**_decision(0), "context": "x" * 1_100_000},
        after={**_decision(1), "context": "x" * 1_100_000},
    )
    with pytest.raises(ValueError, match="local snapshot is oversized"):
        _commit(tmp_path, preview)
    runs_dir = tmp_path / "goals" / GOAL_ID / "runs"
    assert not (runs_dir / "index.jsonl").exists()
    assert not (runs_dir / ".transactions").exists()


def test_source_spend_rejects_stale_goal_before_any_write_and_stamps_successor(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "project" / ".loopx" / "registry.json"
    goal_ref_a = {"goal_id": GOAL_ID, "goal_instance_id": INSTANCE_A}
    goal_ref_b = {"goal_id": GOAL_ID, "goal_instance_id": INSTANCE_B}
    _write_source_registry(registry_path, runtime_root, INSTANCE_A)
    preview_a = _preview(effect_ref="provider-effect-a#quota_spend")

    _write_source_registry(registry_path, runtime_root, INSTANCE_B)
    with pytest.raises(ValueError, match="stale_goal_instance"):
        _commit(
            runtime_root,
            preview_a,
            registry_path=registry_path,
            goal_ref=goal_ref_a,
        )

    runs_dir = runtime_root / "goals" / GOAL_ID / "runs"
    assert not (runs_dir / "index.jsonl").exists()
    assert not (runs_dir / ".transactions").exists()
    # Windows lock-holder metadata is not a committed quota run.
    assert not [path for path in runs_dir.glob("*.json")
                if not path.name.endswith(".lock.holder.json")]
    assert not list(runs_dir.glob("*.md"))
    assert not list(tmp_path.rglob("*.ts-effect.lock"))

    written = _commit(
        runtime_root,
        _preview(effect_ref="provider-effect-b#quota_spend"),
        registry_path=registry_path,
        goal_ref=goal_ref_b,
    )

    assert written["goal_ref"] == goal_ref_b
    record = json.loads(Path(written["json_path"]).read_text(encoding="utf-8"))
    row = json.loads(Path(written["index_path"]).read_text(encoding="utf-8"))
    receipt_paths = list(runs_dir.glob(".transactions/quota-spend/*.json"))
    assert len(receipt_paths) == 1
    receipt = json.loads(receipt_paths[0].read_text(encoding="utf-8"))
    assert record["goal_ref"] == goal_ref_b
    assert record["quota_event"]["goal_ref"] == goal_ref_b
    assert row["goal_ref"] == goal_ref_b
    assert receipt["goal_ref"] == goal_ref_b
    assert not list(tmp_path.rglob("*.ts-effect.lock"))


def test_python_facade_rejects_a_second_effect_from_the_same_quota_basis(
    tmp_path: Path,
) -> None:
    first_preview = _preview(
        effect_ref="provider-effect-a#quota_spend",
        expected_index_digest=None,
    )
    second_preview = _preview(
        effect_ref="provider-effect-b#quota_spend",
        expected_index_digest=None,
    )

    written = _commit(tmp_path, first_preview)

    assert written["appended"] is True
    with pytest.raises(
        ValueError,
        match="quota run index compare-and-swap precondition failed",
    ):
        _commit(tmp_path, second_preview)
    index_path = Path(written["index_path"])
    assert len(index_path.read_text(encoding="utf-8").splitlines()) == 1


def test_spend_quota_slot_rejects_reusing_a_stale_status_snapshot(
    tmp_path: Path,
) -> None:
    status = _status(tmp_path)

    written = spend_quota_slot(
        status,
        goal_id=GOAL_ID,
        execute=True,
        source="controller",
        effect_ref="provider-effect-a#quota_spend",
    )

    assert written["appended"] is True
    with pytest.raises(
        QuotaRunIndexConflict,
        match="quota run index compare-and-swap precondition failed",
    ) as conflict:
        spend_quota_slot(
            status,
            goal_id=GOAL_ID,
            execute=True,
            source="controller",
            effect_ref="provider-effect-b#quota_spend",
        )
    assert conflict.value.reason_code == "index_digest_conflict"
    index_path = Path(written["index_path"])
    assert len(index_path.read_text(encoding="utf-8").splitlines()) == 1


def test_python_facade_rejects_malformed_and_semantically_invalid_requests(
    tmp_path: Path,
) -> None:
    missing_basis = _preview()
    missing_basis.pop("expected_index_digest")
    with pytest.raises(ValueError, match="does not include its index basis"):
        _commit(tmp_path, missing_basis)
    with pytest.raises(ValueError, match="after.spent_slots"):
        _commit(tmp_path, _preview(after=_decision(2)))
    with pytest.raises(ValueError, match="source must be one of"):
        record_quota_slot_spend_from_preview(
            _preview(),
            {"runtime_root": str(tmp_path)},
            goal_id=GOAL_ID,
            execute=True,
            source="invalid",
        )
    with pytest.raises(ValueError, match="does not match commit goal_id"):
        record_quota_slot_spend_from_preview(
            _preview(),
            {"runtime_root": str(tmp_path)},
            goal_id="other-goal",
            execute=True,
        )


def test_python_facade_rejects_unsafe_goal_before_filesystem_effect(
    tmp_path: Path,
) -> None:
    unsafe_goal_id = "../outside"
    with pytest.raises(ValueError, match="single path segment"):
        record_quota_slot_spend_from_preview(
            _preview(goal_id=unsafe_goal_id),
            {"runtime_root": str(tmp_path)},
            goal_id=unsafe_goal_id,
            execute=True,
        )
    assert not (tmp_path / "goals").exists()


def test_quota_rpc_chains_share_effect_runtime_request_scope_and_unwind(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.control_plane.quota.spend_commit as spend_commit_mod
    import loopx.control_plane.quota.unsettled_host_turn as unsettled_mod
    import loopx.control_plane.quota.void_commit as void_commit_mod

    runtime_root = tmp_path / "runtime"
    (runtime_root / "goals" / "goal-scoped" / "runs").mkdir(parents=True)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"schema_version": 1, "common_runtime_root": str(runtime_root), "goals": []}),
        encoding="utf-8",
    )

    fingerprint_calls = 0

    def counting_fingerprint() -> str:
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return "fp-quota-scoped"

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", counting_fingerprint)

    def fake_rpc(method: str, _params: dict, **_kwargs):
        assert effect_runtime._runtime_fingerprint_for_request() == "fp-quota-scoped"
        if method == "quota.prior_host_turn_closeout.preflight":
            return {
                "schema_version": "loopx_prior_host_turn_closeout_preflight_result_v0",
                "status": "candidate",
                "turns_validated": 1,
                "candidate": {
                    "prior_turn_instance_id": "turn-0",
                    "event_id": "evt-0",
                    "binding_kind": "todo",
                    "binding_id": "todo_missing",
                    "settlement_effect_id": "eff-0",
                },
                "missing_receipts": ["durable_writeback_receipt"],
                "recovery_admissions": {"count": 0, "owner_action_id": None, "checkpoint": {}},
            }
        if method == unsettled_mod.UNSETTLED_HOST_TURN_RECOVERY_METHOD:
            return {
                "schema_version": unsettled_mod.UNSETTLED_HOST_TURN_RECOVERY_RESULT_SCHEMA,
                "status": "none",
            }
        if method == "quota.spend.commit":
            return {
                "schema_version": spend_commit_mod.QUOTA_SPEND_COMMIT_RESULT_SCHEMA,
                "status": "written",
                "payload": {"ok": True, "appended": True},
            }
        if method == "quota.void.commit":
            raise RuntimeError("synthetic void failure")
        raise AssertionError(f"unexpected method: {method}")

    for target in (effect_runtime, spend_commit_mod, unsettled_mod, void_commit_mod):
        monkeypatch.setattr(target, "effect_runtime_result", fake_rpc)
    monkeypatch.setattr(
        unsettled_mod,
        "_bound_todo_item",
        lambda **_k: {"todo_id": "todo_missing", "status": "open"},
    )

    # 1. unsettled recovery preflight -> recover chain shares one request scope
    payload: dict[str, object] = {"should_run": True, "blocked_priority_fallback": False}
    assert (
        unsettled_mod.apply_unsettled_host_turn_recovery_if_required(
            payload,
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id="goal-scoped",
            agent_id="antigravity",
            current_turn_instance_id="turn-1",
            available_capabilities=[],
            project_scheduler_hint=lambda *_a, **_k: {},
            scheduler_execution_context=None,
        )
        is False
    )
    assert fingerprint_calls == 1

    # 2. replay_quota_spend_by_effect_ref shares one request scope
    replay = replay_quota_spend_by_effect_ref(
        runtime_root,
        goal_id="goal-scoped",
        effect_ref="eff-1",
        agent_id="antigravity",
    )
    assert replay["ok"] is True
    assert fingerprint_calls == 2

    # 3. record_quota_slot_spend_from_preview (execute=True) shares one request scope
    committed = record_quota_slot_spend_from_preview(
        _preview(goal_id="goal-scoped"),
        {"runtime_root": str(runtime_root)},
        goal_id="goal-scoped",
        execute=True,
    )
    assert committed["ok"] is True
    assert fingerprint_calls == 3

    # 4. commit_quota_slot_void shares one request scope and unwinds cleanly on error
    with pytest.raises(RuntimeError, match="synthetic void failure"):
        void_commit_mod.commit_quota_slot_void(
            {"runtime_root": str(runtime_root)},
            goal_id="goal-scoped",
            voided_run_generated_at="2026-01-01T00:00:00Z",
            before={"spent_slots": 1},
            execute=True,
        )
    assert fingerprint_calls == 4
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
