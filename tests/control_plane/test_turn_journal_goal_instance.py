from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.effect_runtime import EffectRuntimeConflict
from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
)
from loopx.control_plane.goals import turn_publication
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)
from loopx.control_plane.turn_driver.journal_store import (
    write_turn_journal_checkpoint,
)
from loopx.file_lock import exclusive_cross_runtime_file_lock


INSTANCE_A = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTANCE_B = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
TURN_A = f"sha256:{'a' * 64}"
TURN_B = f"sha256:{'b' * 64}"


@pytest.mark.parametrize("number", [1, 1.0, -0.0, 2**60 + 1, float(2**60), 1e-7])
def test_journal_retains_original_numbers_through_native_commit_and_replay(tmp_path, number):
    journal = _journal(None, TURN_A)
    journal["plan"]["original_evidence"] = {"values": [number, {"number": number}], "text": "1.0"}
    path = tmp_path / "turn.json"
    write_turn_journal_checkpoint(path, journal)
    expected = json.dumps(journal["plan"]["original_evidence"], sort_keys=True)
    assert json.dumps(json.loads(path.read_text())["plan"]["original_evidence"], sort_keys=True) == expected
    original = path.read_bytes()
    write_turn_journal_checkpoint(path, journal)
    assert path.read_bytes() == original


@pytest.mark.parametrize("before,after", [(1, 1.0), (-0.0, 0), (2**60 + 1, 2**60 + 2), (float(2**60), 2**60)])
def test_journal_immutable_plan_distinguishes_original_numeric_facts(tmp_path, before, after):
    journal = _journal(None, TURN_A)
    journal["plan"]["measurement"] = before
    path = tmp_path / "turn.json"
    write_turn_journal_checkpoint(path, journal)
    original = path.read_bytes()
    journal["plan"]["measurement"] = after
    with pytest.raises(EffectRuntimeConflict, match="plan is immutable"):
        write_turn_journal_checkpoint(path, journal)
    assert path.read_bytes() == original


def test_journal_preserves_numbers_without_double_escaping_large_quoted_evidence(tmp_path):
    journal = _journal(None, TURN_A)
    evidence = {"body": ('line "value"\n' * 130_000)[:1_550_000], "number": 2**60 + 1}
    journal["plan"]["original_evidence"] = evidence
    path = tmp_path / "turn.json"
    write_turn_journal_checkpoint(path, journal)
    assert json.loads(path.read_text())["plan"]["original_evidence"] == evidence


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_journal_nonfinite_source_is_rejected_before_transport(tmp_path, monkeypatch, number):
    from loopx.control_plane.turn_driver import turn_journal_runtime

    def unexpected_request(*args, **kwargs):
        pytest.fail("nonfinite journal reached the runtime")

    monkeypatch.setattr(turn_journal_runtime, "effect_runtime_result", unexpected_request)
    journal = _journal(None, TURN_A)
    journal["plan"]["measurement"] = number
    path = tmp_path / "turn.json"
    with pytest.raises(ValueError, match="finite"):
        write_turn_journal_checkpoint(path, journal)
    assert not path.exists()


def _registry_payload(path: Path, instance_id: str) -> dict[str, Any]:
    return {
        "schema_version": "0.2",
        "registry_role": "project-local",
        "profile_id": "source_session_v1",
        "common_runtime_root": str(path.parent),
        "projects": [],
        "goals": [
            {
                "id": "fixture-goal",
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


def _write_registry(path: Path, instance_id: str) -> None:
    expected = _registry_payload(path, instance_id)
    create = None if path.exists() else lambda: expected
    with source_session_registry_transaction(
        path,
        operation="turn_journal_goal_instance_test",
        create=create,
    ) as transaction:
        payload = transaction.payload_copy()
        payload["goals"] = expected["goals"]
        transaction.commit(payload)


def _replace_goal(path: Path, instance_id: str) -> None:
    with exclusive_cross_runtime_file_lock(
        guard_path(path, "fixture-goal"),
        operation="turn_journal_goal_instance_test_recreate",
    ):
        _write_registry(path, instance_id)


def _journal(
    instance_id: str | None,
    turn_key: str,
    *,
    completed_phases: list[str] | None = None,
) -> dict[str, Any]:
    effect_id = (
        f"fixture-goal:fixture-agent:todo_fixture0001:{turn_key}"
    )
    transaction: dict[str, Any] = {
        "turn_key": turn_key,
        "settlement_plan": {
            "schema_version": "quota_settlement_plan_v1",
            "identity": {
                "schema_version": "quota_settlement_identity_v0",
                "effect_id": effect_id,
                "goal_id": "fixture-goal",
                "agent_id": "fixture-agent",
                "todo_id": "todo_fixture0001",
                "turn_instance_id": turn_key,
            },
        },
    }
    plan: dict[str, Any] = {
        "turn_envelope": {
            "goal_id": "fixture-goal",
            "agent_id": "fixture-agent",
            "action": {"selected_todo": {"todo_id": "todo_fixture0001"}},
        },
        "transaction": transaction,
    }
    if instance_id is not None:
        goal_ref = {
            "goal_id": "fixture-goal",
            "goal_instance_id": instance_id,
        }
        plan["goal_ref"] = goal_ref
        transaction["goal_ref"] = goal_ref
    return {
        "schema_version": "loopx_turn_journal_v0",
        "goal_id": "fixture-goal",
        "turn_key": turn_key,
        "status": "in_progress",
        "completed_phases": completed_phases or [],
        "plan": plan,
    }


def _commit_source(
    path: Path,
    journal: dict[str, Any],
    admission: FirstPartyHostGoalAdmission,
) -> None:
    write_turn_journal_checkpoint(path, journal, goal_admission=admission)


@pytest.mark.parametrize("maintenance", [False, True])
@pytest.mark.parametrize("source", [False, True])
@pytest.mark.parametrize("release", [False, True])
def test_checkpoint_contends_with_a_peer_write_before_publication(tmp_path, monkeypatch, source, release, maintenance):
    from contextlib import ExitStack
    from types import SimpleNamespace
    import time

    from loopx import file_lock
    from loopx.control_plane.coordination.shadow_management import runtime_artifact_lock_target, shadow_maintenance_lock_target
    from loopx.control_plane.effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS

    goal = "fixture-goal"
    path = tmp_path / "goals" / goal / "turns" / ("a" * 64 + ".json")
    journal = _journal(INSTANCE_A if source else None, TURN_A)
    if source:
        registry = tmp_path / "project" / ".loopx" / "registry.json"
        _write_registry(registry, INSTANCE_A)
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry, goal_id=goal, planned_goal_ref=journal["plan"]["goal_ref"],
        )

    def save():
        if source:
            _commit_source(path, journal, admission)
        else:
            write_turn_journal_checkpoint(path, journal)

    save()
    previous = path.read_bytes()
    journal["completed_phases"] = ["host_execute", "typed_result"]
    elapsed = 0.0
    with ExitStack() as peer:
        target = (shadow_maintenance_lock_target if maintenance else runtime_artifact_lock_target)(tmp_path, goal)
        peer.enter_context(exclusive_cross_runtime_file_lock(target))

        def advance(_interval):
            nonlocal elapsed
            assert path.read_bytes() == previous
            assert elapsed < CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
            if maintenance and source:
                with exclusive_cross_runtime_file_lock(guard_path(registry, goal), timeout_seconds=0):
                    pass
            if release and elapsed:
                peer.close()
            elapsed += 6.0  # Cross the generic mutation timeout with the marker still held.

        clock = SimpleNamespace(monotonic=lambda: elapsed, sleep=advance, time=time.time)
        monkeypatch.setattr(file_lock, "time", clock)
        monkeypatch.setattr(turn_publication, "time", clock)
        if release:
            save()
            assert elapsed and json.loads(path.read_text()) == journal
            assert not file_lock.lock_incident_path(target).exists()
        else:
            with pytest.raises(file_lock.LockAcquireTimeoutError):
                save()
            assert path.read_bytes() == previous


def test_source_journal_commit_is_fenced_by_current_exact_goal_ref(
    tmp_path: Path,
) -> None:
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    runtime = tmp_path / "runtime" / "goals" / "fixture-goal" / "turns"
    path_a = runtime / f"{'a' * 64}.json"
    path_b = runtime / f"{'b' * 64}.json"
    _write_registry(registry, INSTANCE_A)
    admission_a = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="fixture-goal",
        planned_goal_ref={
            "goal_id": "fixture-goal",
            "goal_instance_id": INSTANCE_A,
        },
    )
    journal_a = _journal(INSTANCE_A, TURN_A)

    _commit_source(path_a, journal_a, admission_a)
    _commit_source(path_a, journal_a, admission_a)
    before_a = path_a.read_bytes()
    assert "source_admission" not in json.loads(before_a)

    _replace_goal(registry, INSTANCE_B)
    advanced_a = copy.deepcopy(journal_a)
    advanced_a["completed_phases"] = ["host_execute", "typed_result"]
    with pytest.raises(EffectRuntimeConflict) as exc_info:
        _commit_source(path_a, advanced_a, admission_a)
    assert exc_info.value.diagnostic_code == "stale_goal_instance"
    assert path_a.read_bytes() == before_a
    assert not path_b.exists()

    journal_b = _journal(INSTANCE_B, TURN_B)
    admission_b = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="fixture-goal",
        planned_goal_ref={
            "goal_id": "fixture-goal",
            "goal_instance_id": INSTANCE_B,
        },
    )
    _commit_source(path_b, journal_b, admission_b)

    assert json.loads(path_a.read_text(encoding="utf-8")) == journal_a
    assert json.loads(path_b.read_text(encoding="utf-8")) == journal_b
    assert not Path(
        f"{guard_path(registry, 'fixture-goal')}.ts-effect.lock"
    ).exists()


def test_legacy_journal_commit_keeps_the_existing_wire_shape(
    tmp_path: Path,
) -> None:
    path = tmp_path / "runtime" / "legacy.json"
    journal = _journal(None, TURN_A)

    write_turn_journal_checkpoint(path, journal)

    assert json.loads(path.read_text(encoding="utf-8")) == journal
    assert "source_admission" not in path.read_text(encoding="utf-8")


def test_write_turn_journal_checkpoint_shares_single_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.turn_driver import journal_store

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    @contextmanager
    def spy_lock(*_args: object, **_kwargs: object):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        yield

    def spy_write(path: str, journal: dict[str, object], **_kwargs: object) -> None:
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(journal), encoding="utf-8")

    monkeypatch.setattr(turn_publication, "exclusive_cross_runtime_file_lock", spy_lock)
    monkeypatch.setattr(journal_store, "write_turn_journal", spy_write)

    target = tmp_path / "goals" / "fixture-goal" / "turns" / ("a" * 64 + ".json")
    write_turn_journal_checkpoint(target, _journal(None, TURN_A))
    assert len(revisions) == 3
    assert revisions[0] is not None and len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


@pytest.mark.parametrize("outcome", ["committed", "absent", "older", "different_number", "unreachable"])
def test_lost_checkpoint_reply_confirms_only_exact_durable_snapshot(tmp_path, monkeypatch, outcome):
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    from loopx.control_plane.turn_driver import turn_journal_runtime as bridge

    path = tmp_path / "turn.json"
    journal = _journal(None, TURN_A)
    journal["plan"]["measurement"] = 1.0
    initial = copy.deepcopy(journal)
    if outcome == "different_number":
        initial["plan"]["measurement"] = 1
        initial["host_attempt_count"] = 1
    if outcome != "absent":
        write_turn_journal_checkpoint(path, initial)
    journal["host_attempt_count"] = 1
    calls = []
    dispatch = bridge.effect_runtime_result
    lost = EffectRuntimeResponseAmbiguous("turn_journal.write", timeout=10)

    def drop_reply(method, params, **kwargs):
        calls.append(method)
        if method == "turn_journal.write":
            if outcome in {"committed", "unreachable"}:
                dispatch(method, params, **kwargs)
            raise lost
        if outcome == "unreachable":
            raise EffectRuntimeResponseAmbiguous(method, timeout=10)
        return dispatch(method, params, **kwargs)

    monkeypatch.setattr(bridge, "effect_runtime_result", drop_reply)
    if outcome == "committed":
        write_turn_journal_checkpoint(path, journal)
    else:
        with pytest.raises(EffectRuntimeResponseAmbiguous) as exc:
            write_turn_journal_checkpoint(path, journal)
        assert exc.value is lost
    assert calls == ["turn_journal.write", "turn_journal.confirm"]
    if outcome == "absent":
        assert not path.exists()
    else:
        expected = journal if outcome in {"committed", "unreachable"} else initial
        assert json.dumps(json.loads(path.read_text()), sort_keys=True) == json.dumps(expected, sort_keys=True)
