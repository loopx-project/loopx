from __future__ import annotations

import json
import os
import subprocess

import threading
import time
from pathlib import Path

import pytest

from loopx.control_plane.goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
    capture_first_party_host_goal_ref,
)
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.control_plane.projects.registry_codec import (
    load_project_registry,
    project_registry_transaction,
    source_session_registry_transaction,
)
from loopx.file_lock import exclusive_cross_runtime_file_lock


INSTANCE_A = "ginst_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
INSTANCE_B = "ginst_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def _source_registry(instance_id: str) -> dict[str, object]:
    return {
        "schema_version": "0.2",
        "registry_role": "project-local",
        "profile_id": "source_session_v1",
        "common_runtime_root": "/tmp/loopx-runtime",
        "projects": [],
        "goals": [
            {
                "id": "release",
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


def _write_source_registry(path: Path, instance_id: str) -> None:
    create = None if path.exists() else lambda: _source_registry(instance_id)
    with source_session_registry_transaction(
        path,
        operation="first_party_host_runtime_test",
        create=create,
    ) as transaction:
        payload = transaction.payload_copy()
        payload["goals"] = _source_registry(instance_id)["goals"]
        transaction.commit(payload)


def _replace_goal_instance(path: Path, instance_id: str) -> None:
    with exclusive_cross_runtime_file_lock(
        guard_path(path, "release"),
        operation="first_party_host_runtime_test_recreate",
    ):
        _write_source_registry(path, instance_id)


def test_legacy_profile_preserves_callbacks_and_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text('{"schema_version":"0.1","goals":[]}\n', encoding="utf-8")
    before = registry.read_bytes()
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="release",
        planned_goal_ref=None,
    )
    monkeypatch.setattr(
        "loopx.control_plane.goals.first_party_host_admission.effect_runtime_result",
        lambda *_args, **_kwargs: pytest.fail("legacy flow must not call TypeScript"),
    )
    state = {"schema_version": "legacy", "goal_id": "release"}
    callbacks: list[str] = []

    assert (
        admission.select_state(
            read_state=lambda: state,
            goal_ref_of=lambda value: value,
        )
        is state
    )
    assert admission.accept_result(lambda: callbacks.append("commit")) is None
    assert callbacks == ["commit"]
    assert registry.read_bytes() == before


def test_legacy_launch_stale_registry_requires_fresh_plan_without_rewriting_identity(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    with project_registry_transaction(registry, operation="fixture_create", create=lambda: {
        "schema_version": "0.2", "goals": [{"id": "release"}],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    original = registry.read_bytes()
    def plan():
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry, goal_id="release", planned_goal_ref=None,
        )

    admitted = plan()
    with admitted.launch_lifetime(operation="fixture_launch"):
        assert registry.read_bytes() == original
    assert not admitted.enabled and admitted.planned_goal_ref is None
    with project_registry_transaction(registry, operation="fixture_independent_configuration") as transaction:
        payload = transaction.payload_copy()
        payload["goals"].append({"id": "unrelated"})
        transaction.commit(payload)
    changed = registry.read_bytes()
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        with admitted.launch_lifetime(operation="fixture_stale_launch"):
            pytest.fail("stale registry cannot launch")
    with plan().launch_lifetime(operation="fixture_fresh_launch"):
        assert registry.read_bytes() == changed
    assert registry.read_bytes() == changed


@pytest.mark.parametrize("mirror", [False, True])
def test_launch_rechecks_current_work_without_coupling_unrelated_goals(
    tmp_path: Path, mirror: bool, monkeypatch, caplog,
) -> None:
    from types import SimpleNamespace
    from loopx.control_plane.runtime import startup_timing

    now = 0
    monkeypatch.setattr(startup_timing, "time", SimpleNamespace(
        monotonic_ns=lambda: now, thread_time_ns=lambda: 0, time_ns=lambda: now,
    ))
    source = (tmp_path / "source.json").resolve()
    source.write_text(json.dumps({"schema_version": "0.2", "goals": [{"id": "release"}]}))
    registry = source
    if mirror:
        registry = (tmp_path / "global.json").resolve()
        registry.write_text(json.dumps({"schema_version": "0.2", "goals": [
            {"id": "release", "source_registry": str(source)},
        ]}))
    checked = []
    current = {"should_run": True, "status_health_ok": True, "effective_action": "normal_run"}

    def recheck(path):
        nonlocal now
        now += 8_000_000_000
        checked.append(path)
        return {"planned_effective_action": "normal_run", "current": current}

    from loopx.authority import register_authority_source
    from loopx.control_plane.projects import registry_codec

    reads = []
    read = registry_codec._read_document
    with monkeypatch.context() as patch:
        patch.setattr(registry_codec, "_read_document", lambda path: reads.append(path) or read(path))
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry, goal_id="release", planned_goal_ref=None, agent_id="worker",
        ).with_launch_decision(recheck)
    assert reads == ([registry, source] if mirror else [source])

    def propose(name, revision):
        register_authority_source(
            registry_path=source, goal_id="release", source_id=name, source_ref=None,
            source_kind="doc", role="proposal", freshness="current", owner_status="proposed",
            gate_status="owner_review_pending", boundary="private_redacted", revision=revision,
            conflict_rule=None, topic="guide", dry_run=False,
        )

    original = source.read_bytes()
    registered = json.loads(original)
    registered["goals"][0]["authority_registry"] = {"goal_direction_requirements": []}
    source.write_text(json.dumps(registered))
    declared = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id="release", planned_goal_ref=None, agent_id="worker",
    )
    propose("draft", "1")
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        declared.require_running(operation="fixture_direction_dependency")
    source.write_bytes(original)
    propose("draft", "1")
    for path in dict.fromkeys((source, registry)):
        with project_registry_transaction(path, operation="fixture_new_goal") as transaction:
            payload = transaction.payload_copy()
            payload["goals"][0]["display_name"] = "Renamed"
            payload["goals"].append({"id": "other"})
            payload["goal_authority_generations"] = {"other": 2}
            transaction.commit(payload)
    changed = source.read_bytes()
    with admission.launch_lifetime(operation="fixture_launch"):
        assert checked == ([source, registry] if mirror else [source])
        now += 6_000_000_000
    assert [message.split(" stage=")[1].split()[0] for message in caplog.messages
            if message.startswith("Slow LoopX startup")] == ["launch_recheck"] * len(checked) + ["host_dispatch"]
    assert source.read_bytes() == changed
    current["should_run"] = False
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_launch_not_allowed"):
        with admission.launch_lifetime(operation="fixture_hold"):
            pytest.fail("fresh Quota refusal cannot be overridden")
    current["should_run"] = True
    for key in ("common_runtime_root", "repo", "quota"):
        payload = json.loads(changed)
        if key == "common_runtime_root":
            payload[key] = str(tmp_path / "other")
        else:
            payload["goals"][0][key] = {"compute": 0} if key == "quota" else "moved"
        source.write_text(json.dumps(payload))
        with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
            with admission.launch_lifetime(operation="fixture_changed"):
                pytest.fail("the original work can no longer start")
    source.write_bytes(changed)
    updated = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id="release", planned_goal_ref=None, agent_id="worker",
    )
    for name in ("draft", "replacement"):
        source.write_bytes(changed)
        propose(name, "2")
        with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
            updated.require_running(operation="fixture_replace_material")


def test_mirror_uses_the_source_turn_generation(tmp_path: Path) -> None:
    source = tmp_path / "source.json"
    mirror = tmp_path / "global.json"
    source.write_text(json.dumps({"schema_version": "0.2", "goals": [{"id": "release"}]}))
    mirror.write_text(json.dumps({"schema_version": "0.2", "goals": [
        {"id": "release", "source_registry": str(source)},
    ]}))

    def plan(path):
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=path, goal_id="release", planned_goal_ref=None,
        )

    old = plan(mirror)
    assert old.turn_generation == plan(source).turn_generation
    with project_registry_transaction(source, operation="fixture_generation") as tx:
        registry = tx.payload_copy()
        registry["goal_authority_generations"] = {"release": 1}
        tx.commit(registry)
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        old.require_running(operation="fixture_replay")
    fresh = plan(mirror)
    assert old.turn_generation != fresh.turn_generation == plan(source).turn_generation
    fresh.require_running(operation="fixture_fresh")


def test_local_host_wait_rechecks_quota_and_keeps_other_registries_independent(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from loopx.control_plane.goals import first_party_host_admission as admission

    def plan(path):
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=path, goal_id="release", planned_goal_ref=None, agent_id="worker",
        )

    source, mirror, other = (tmp_path / name for name in ("source.json", "mirror.json", "other.json"))
    for path in (source, mirror, other):
        goal = {"id": "release"}
        if path == mirror:
            goal["source_registry"] = str(source)
        path.write_text(json.dumps({"schema_version": "0.2", "goals": [goal]}))

    current = {"should_run": True, "status_health_ok": True, "effective_action": "normal_run"}
    reads = []
    started = threading.Event()

    def check(path):
        reads.append(path)
        return {"planned_effective_action": "normal_run", "current": current}

    pending = plan(mirror).with_launch_decision(check)

    def dispatch():
        started.set()
        with pending.launch_lifetime(operation="fixture_pending"):
            pytest.fail("quota changed while this launch was waiting")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with plan(source).launch_lifetime(operation="fixture_peer"):
            with monkeypatch.context() as patch:
                patch.setattr(admission, "CANONICAL_AUTHORITY_READ_TIMEOUT_SECONDS", 0)
                for path in (source, mirror):
                    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_authority_unavailable"):
                        pool.submit(plan, path).result(timeout=2)
                with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_authority_unavailable"):
                    pool.submit(pending.require_running, operation="fixture_running").result(timeout=2)
                with plan(other).launch_lifetime(operation="fixture_independent"):
                    pass
            attempt = pool.submit(dispatch)
            assert started.wait(2)
            assert not reads
            current["should_run"] = False
        with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_launch_not_allowed"):
            attempt.result(timeout=3)

    assert reads == [source.resolve()]
    current["should_run"] = True
    with pending.launch_lifetime(operation="fixture_next"):
        assert reads[1:] == [source.resolve(), mirror.resolve()]


def test_legacy_launch_serializes_with_the_activation_registry_writer(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    with project_registry_transaction(registry, operation="fixture_create", create=lambda: {
        "schema_version": "0.2", "goals": [{"id": "release"}],
    }) as transaction:
        transaction.commit(transaction.payload_copy())
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id="release", planned_goal_ref=None,
    )
    writer_started, stopped = threading.Event(), threading.Event()

    def stop_goal():
        writer_started.set()
        with project_registry_transaction(registry, operation="fixture_stop") as transaction:
            payload = transaction.payload_copy()
            payload["goals"][0]["activation"] = {
                "schema_version": "loopx_goal_activation_v1", "state": "stopped",
                "updated_at": "2026-10-10T12:00:00Z", "reason": "Owner stopped this Goal",
            }
            transaction.commit(payload)
        stopped.set()

    writer = threading.Thread(target=stop_goal)
    try:
        with admission.launch_lifetime(operation="fixture_launch"):
            writer.start()
            assert writer_started.wait(2)
            assert not stopped.wait(0.1)
        assert stopped.wait(2)
        with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_stopped"):
            with admission.launch_lifetime(operation="fixture_stopped_launch"):
                pytest.fail("stopped Goal cannot launch")
    finally:
        if writer.ident is not None:
            writer.join(timeout=3)
    assert not writer.is_alive()


def test_source_profile_initializes_absent_state_with_exact_goal_ref(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    goal_ref = capture_first_party_host_goal_ref(
        registry_path=registry,
        goal_id="release",
    )
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="release",
        planned_goal_ref=goal_ref,
    )

    selected = admission.select_state(
        read_state=lambda: None,
        goal_ref_of=lambda value: value,
        initialize_state=lambda exact: {"goal_ref": exact},
    )

    assert selected == {
        "goal_ref": {
            "goal_id": "release",
            "goal_instance_id": INSTANCE_A,
        }
    }


def _admit_release_instance(registry):
    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id="release",
        planned_goal_ref={"goal_id": "release", "goal_instance_id": INSTANCE_A},
    )


def test_source_lifetime_does_not_nest_legacy_launch_quota_reader(tmp_path: Path) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_release_instance(registry).with_launch_decision(
        lambda _registry: pytest.fail("legacy quota admission nested inside source guard"),
    )
    with admission.launch_lifetime(operation="fixture_exact_source_lifetime"):
        assert admission.planned_goal_ref["goal_instance_id"] == INSTANCE_A
    _replace_goal_instance(registry, INSTANCE_B)
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_instance"):
        with admission.launch_lifetime(operation="fixture_stale_exact_source_lifetime"):
            pytest.fail("the exact source lifetime check must remain active")


def test_source_profile_rejects_legacy_host_state_without_rewriting_it(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_release_instance(registry)
    state = {"goal_id": "release"}
    initialized: list[dict[str, str]] = []

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        admission.select_state(
            read_state=lambda: state,
            goal_ref_of=lambda value: value,
            initialize_state=lambda exact: initialized.append(exact) or state,
        )

    assert exc_info.value.code == "legacy_host_state"
    assert initialized == []


def _admit_captured_release(registry):
    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="release",
        planned_goal_ref=capture_first_party_host_goal_ref(
            registry_path=registry,
            goal_id="release",
        ),
    )


def test_late_result_is_rejected_after_goal_recreation(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_captured_release(registry)
    _replace_goal_instance(registry, INSTANCE_B)
    commits: list[str] = []

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        admission.accept_result(lambda: commits.append("accepted"))

    assert exc_info.value.code == "stale_goal_instance"
    assert commits == []


def test_post_writeback_scope_rejects_a_recreated_goal(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_captured_release(registry)
    _replace_goal_instance(registry, INSTANCE_B)
    callbacks: list[str] = []

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        with admission.current_lifetime(operation="test_post_writeback"):
            callbacks.append("dispatched")

    assert exc_info.value.code == "stale_goal_instance"
    assert callbacks == []


def test_post_writeback_scope_blocks_goal_recreation_until_dispatch_finishes(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_captured_release(registry)
    dispatch_started = threading.Event()
    allow_dispatch = threading.Event()
    recreation_finished = threading.Event()

    def dispatch() -> None:
        with admission.current_lifetime(operation="test_post_writeback"):
            dispatch_started.set()
            assert allow_dispatch.wait(timeout=5)

    dispatch_thread = threading.Thread(target=dispatch)
    recreate_thread = threading.Thread(
        target=lambda: (
            _replace_goal_instance(registry, INSTANCE_B),
            recreation_finished.set(),
        ),
    )
    dispatch_thread.start()
    assert dispatch_started.wait(timeout=5)
    recreate_thread.start()
    time.sleep(0.05)
    assert recreation_finished.is_set() is False

    allow_dispatch.set()
    dispatch_thread.join(timeout=5)
    recreate_thread.join(timeout=5)

    assert dispatch_thread.is_alive() is False
    assert recreate_thread.is_alive() is False
    assert recreation_finished.is_set() is True


@pytest.mark.parametrize("registry_state", ["missing", "unreadable"])
def test_source_result_fails_closed_when_registry_is_unavailable(
    tmp_path: Path,
    registry_state: str,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    if registry_state == "unreadable":
        registry.parent.mkdir(parents=True)
        registry.write_text("{not-json", encoding="utf-8")
    admission = _admit_release_instance(registry)
    commits: list[str] = []

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        admission.accept_result(lambda: commits.append("accepted"))

    assert exc_info.value.code == "goal_authority_unavailable"
    assert commits == []


def test_old_source_plan_without_instance_id_fails_closed(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry,
        goal_id="release",
        planned_goal_ref=None,
    )
    callbacks: list[str] = []

    with pytest.raises(FirstPartyHostRuntimeRejected) as exc_info:
        admission.accept_result(lambda: callbacks.append("accepted"))

    assert exc_info.value.code == "goal_instance_id_missing"
    assert callbacks == []


def test_result_commit_and_recreation_are_serialized_by_the_lifetime_guard(
    tmp_path: Path,
) -> None:
    registry = tmp_path / ".loopx" / "registry.json"
    _write_source_registry(registry, INSTANCE_A)
    admission = _admit_captured_release(registry)
    commit_started = threading.Event()
    allow_commit = threading.Event()
    recreation_finished = threading.Event()

    def commit_result() -> None:
        commit_started.set()
        assert allow_commit.wait(timeout=5)

    commit_thread = threading.Thread(
        target=lambda: admission.accept_result(commit_result),
    )
    recreate_thread = threading.Thread(
        target=lambda: (
            _replace_goal_instance(registry, INSTANCE_B),
            recreation_finished.set(),
        ),
    )
    commit_thread.start()
    assert commit_started.wait(timeout=5)
    recreate_thread.start()
    time.sleep(0.05)
    assert recreation_finished.is_set() is False

    allow_commit.set()
    commit_thread.join(timeout=5)
    recreate_thread.join(timeout=5)

    assert commit_thread.is_alive() is False
    assert recreate_thread.is_alive() is False
    assert recreation_finished.is_set() is True
    goal = load_project_registry(registry)["goals"][0]
    assert goal["goal_instance_id"] == INSTANCE_B


@pytest.mark.parametrize("invalid_source", ["missing", "self", "cycle"])
def test_legacy_mirror_launch_refuses_invalid_source_route_without_nested_lock(
    tmp_path: Path, invalid_source: str,
) -> None:
    mirror, source = tmp_path / "global.json", tmp_path / "source.json"
    target = mirror if invalid_source == "self" else source
    mirror.write_text(json.dumps({"schema_version": "0.2", "goals": [
        {"id": "release", "source_registry": str(target)},
    ]}))
    if invalid_source == "cycle":
        source.write_text(json.dumps({"schema_version": "0.2", "goals": [
            {"id": "release", "source_registry": str(mirror)},
        ]}))
    before = mirror.read_bytes()
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_authority_unavailable"):
        FirstPartyHostGoalAdmission.for_plan(
            registry_path=mirror, goal_id="release", planned_goal_ref=None,
        )
    assert mirror.read_bytes() == before
    with project_registry_transaction(mirror, operation="fixture_route_lock_released"):
        pass


@pytest.mark.parametrize("padding", ["", " "])
def test_legacy_mirror_source_witness_requires_fresh_plan_after_independent_change(tmp_path: Path, padding: str) -> None:
    mirror, source = tmp_path / "global.json", tmp_path / "source.json"
    source.write_text(json.dumps({"schema_version": "0.2", "goals": [{"id": "release"}]}))
    mirror.write_text(json.dumps({"schema_version": "0.2", "goals": [
        {"id": "release", "source_registry": padding + str(source) + padding},
    ]}))
    def plan():
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=mirror, goal_id="release", planned_goal_ref=None,
        )
    admitted = plan()
    before = mirror.read_bytes()
    with admitted.launch_lifetime(operation="fixture_initial_mirror_launch"):
        assert not admitted.enabled and admitted.planned_goal_ref is None
    with project_registry_transaction(source, operation="fixture_unrelated_source_edit") as transaction:
        payload = transaction.payload_copy()
        payload["goals"].append({"id": "unrelated"})
        transaction.commit(payload)
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        with admitted.launch_lifetime(operation="fixture_stale_source_launch"):
            pytest.fail("a mirror cannot override a changed source witness")
    with plan().launch_lifetime(operation="fixture_fresh_source_launch"):
        assert mirror.read_bytes() == before


def test_turn_effect_admission_prepare_and_release_share_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.effect_program import SettlementStepKind
    from loopx.control_plane.goals import source_session_turn_effects

    runtime = (tmp_path / "runtime").resolve()
    registry = tmp_path / ".loopx" / "registry.json"
    with source_session_registry_transaction(
        registry,
        operation="first_party_host_runtime_request_scope",
        create=lambda: {**_source_registry(INSTANCE_A), "common_runtime_root": str(runtime)},
    ) as transaction:
        payload = transaction.payload_copy()
        payload["goals"] = _source_registry(INSTANCE_A)["goals"]
        payload["common_runtime_root"] = str(runtime)
        transaction.commit(payload)

    turn_digest = "a" * 64
    journal_path = runtime / "goals" / "release" / "turns" / f"{turn_digest}.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    admission = _admit_release_instance(registry)
    turn_effects = admission.turn_effect_admission(
        turn_key=f"sha256:{turn_digest}",
        journal_path=journal_path,
    )
    assert turn_effects is not None

    seen_by_phase: dict[str, list[object | None]] = {"prepare": [], "release": []}
    phase = "prepare"
    orig_decision = source_session_turn_effects._decision

    def spy_decision(method: str, facts):
        seen_by_phase[phase].append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_decision(method, facts)

    monkeypatch.setattr(source_session_turn_effects, "_decision", spy_decision)

    def record_persist(admission_payload: dict[str, object]) -> None:
        assert admission_payload["goal_id" if "goal_id" in admission_payload else "profile_id"]
        seen_by_phase[phase].append(effect_runtime._REQUEST_RUNTIME_REVISION.get())

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    turn_effects.prepare(SettlementStepKind.DURABLE_WRITEBACK, "claim-ref", record_persist)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    phase = "release"
    turn_effects.release(SettlementStepKind.DURABLE_WRITEBACK, "claim-ref", record_persist)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    for key in ("prepare", "release"):
        tokens = seen_by_phase[key]
        assert len(tokens) == 2
        assert all(token is not None for token in tokens)
        assert len({id(token) for token in tokens}) == 1


@pytest.mark.parametrize("alias", [False, True])
@pytest.mark.parametrize("mirror", [False, True])
def test_member_rejoin_requires_fresh_admission_only_for_removed_peer(tmp_path, alias, mirror):
    source = tmp_path / "source.json"
    goal = {"id": "release", "coordination": {"registered_agents": ["alice", "bob"]}}
    if alias:
        goal["registered_agents"] = ["alice"]
    source.write_text(json.dumps({"schema_version": "0.2", "goals": [goal]}))
    registry = source
    if mirror:
        registry = tmp_path / "mirror.json"
        registry.write_text(json.dumps({"schema_version": "0.2", "goals": [
            {**goal, "source_registry": str(source)},
        ]}))

    def plan(agent):
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry, goal_id="release", planned_goal_ref=None, agent_id=agent,
        )

    bob = plan("bob")
    retired = []
    changes, checks = [], []
    for generation in (1, 2):
        retired.append(plan("alice"))
        for members in (["bob"], ["alice", "bob"]):
            with project_registry_transaction(source, operation="fixture_membership") as tx:
                payload = tx.payload_copy()
                # A replacement assembled from the original public fields must
                # not reset the transaction owner's generation.
                payload["goals"][0] = {**goal, "coordination": {"registered_agents": members}}
                assert tx.commit(payload)
            counters = load_project_registry(source)["goal_agent_generations"]["release"]
            assert counters == {"alice": generation}
            changes.append("[]" if "alice" in members else "[0]")
            for peer, name in enumerate(("alice", "bob")):
                checks.append(
                    f"example : CrashRecovery.AgentGeneration.history (fun _ => 0) [{', '.join(changes)}] {peer}"
                    f" = {counters.get(name, 0)} := by decide"
                )
            bob.require_running(operation="unrelated_peer")
        for old in retired:
            with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
                old.require_running(operation="retired_member")
        plan("alice").require_running(operation="fresh_member")
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = (Path(__file__).resolve().parents[2] / "regression" / "CrashRecovery.lean").read_text()
        subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True, timeout=90,
                       input=model + "\nopen CrashRecovery.GoalLifetime\n" + "\n".join(checks), text=True)


def test_member_rejoin_then_registry_rebuild_cannot_restore_the_first_grant(tmp_path):
    from loopx.control_plane.goals.turn_publication import check_turn_publication, turn_publication_scope

    path = tmp_path / "registry.json"
    goal = {"id": "release", "coordination": {"registered_agents": ["worker"]}}
    path.write_text(json.dumps({"goals": [goal]}))

    def plan():
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=path, goal_id="release", agent_id="worker", planned_goal_ref=None,
        )

    def publish(admission):
        with turn_publication_scope(admission, recovering=False):
            check_turn_publication("release")

    first = plan()
    journal = {"status": "prepared", "goal_authority_generation": first.turn_generation}
    # A configuration rebuild can omit both the row and any derived counters.
    # Exercise that transaction directly, without relying on a lifecycle stop.
    removed = {**goal, "coordination": {"registered_agents": []}}
    for rows in ([removed], [goal], [], [goal]):
        with project_registry_transaction(path, operation="test_rebuild") as tx:
            assert tx.commit({"goals": rows})
    assert load_project_registry(path)["goal_agent_generations"] == {"release": {"worker": 2}}
    restored = plan()
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        first.require_running(operation="test_first_grant")
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        publish(first)
    with pytest.raises(FirstPartyHostRuntimeRejected, match="stale_goal_authority"):
        restored.require_turn_recovery(journal)
    restored.require_running(operation="test_fresh_grant")
    publish(restored)


@pytest.mark.parametrize("value", [False, 0, -1, "1"])
def test_unobserved_membership_rejects_invalid_counters_at_capture(tmp_path, value):
    from loopx.control_plane.projects.registry_codec import ProjectRegistryProtocolError

    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "goals": [{"id": "release", "coordination": {"registered_agents": ["worker"]}}],
        "goal_agent_generations": {"release": {"worker": value}},
    }))
    with pytest.raises(ProjectRegistryProtocolError, match="invalid Agent generations"):
        FirstPartyHostGoalAdmission.for_plan(
            registry_path=path, goal_id="release", planned_goal_ref=None, agent_id="worker",
        )


@pytest.mark.parametrize("missing", ["goal", "snapshot"])
def test_unobserved_membership_is_not_generation_zero(tmp_path, missing):
    from loopx.control_plane.goals.turn_publication import check_turn_publication, turn_publication_scope

    registry = tmp_path / "registry.json"
    goal = {"id": "release", "coordination": {"registered_agents": ["worker"]}}
    registry.write_text(json.dumps({"goals": [] if missing == "goal" else [goal]}))
    old = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id="release", planned_goal_ref=None, agent_id="worker",
        capture_launch_authority=missing != "snapshot",
    )
    registry.write_text(json.dumps({"goals": [goal]}))
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_authority_unavailable"):
        with turn_publication_scope(old, recovering=False):
            check_turn_publication("release")
    with pytest.raises(FirstPartyHostRuntimeRejected, match="goal_authority_unavailable"):
        _ = old.turn_generation


def test_turn_generation_parity(tmp_path):
    """Compare actual Host, storage and journal decisions, including a stale mirror."""
    from itertools import product
    from loopx.control_plane.goals.turn_publication import check_turn_publication, turn_publication_scope

    source, mirror = tmp_path / "registry.json", tmp_path / "mirror.json"
    goal = {"id": "release", "coordination": {"registered_agents": ["worker"]}}
    mirror.write_text(json.dumps({"goals": [{**goal, "source_registry": str(source)}]}))

    def snapshot(generation, member, stopped=False):
        row = {**goal, "activation": {"state": "stopped" if stopped else "active"}}
        data = {"goals": [row], "goal_authority_generations": {"release": generation}}
        if member:
            data["goal_agent_generations"] = {"release": {"worker": member}}
        source.write_text(json.dumps(data))

    def plan(path):
        return FirstPartyHostGoalAdmission.for_plan(
            registry_path=path, goal_id="release", planned_goal_ref=None, agent_id="worker",
        )

    def accepts(action):
        try:
            action()
        except FirstPartyHostRuntimeRejected as exc:
            assert exc.code in {"stale_goal_authority", "goal_stopped"}
            return False
        return True

    checks = ["open CrashRecovery.GoalLifetime"]
    for path, (g, m) in product((source, mirror), ((0, 0), (1, 1))):
        snapshot(g, m)
        original = plan(path)
        journal = {"status": "prepared", "goal_authority_generation": original.turn_generation}

        def publish():
            with turn_publication_scope(original, recovering=False):
                check_turn_publication("release")

        for now, member, stopped in product(range(3), range(3), (False, True)):
            snapshot(now, member, stopped)
            current = plan(path)
            live = accepts(lambda: original.require_running(operation="generation_parity"))
            write = accepts(publish)
            resume = accepts(lambda: current.require_turn_recovery(journal))
            same = now == g and member == m and not stopped
            assert live == resume == same
            assert write == (member == m and now == g + int(stopped))
            checks.append(
                f"example : turnDecisions {g} {m} {now} {member} {str(stopped).lower()} = "
                f"({str(live).lower()}, {str(write).lower()}, {str(resume).lower()}) := by decide"
            )
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        model = (Path(__file__).resolve().parents[2] / "regression" / "CrashRecovery.lean").read_text()
        subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True, timeout=90,
                       input=model + "\n" + "\n".join(checks), text=True)
