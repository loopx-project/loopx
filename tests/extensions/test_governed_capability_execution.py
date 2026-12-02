from __future__ import annotations

import json
import shutil
import subprocess
import stat
import sys
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

import loopx.extensions.governed_capability_execution as governed_execution
from loopx import paths
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.effect_program import SettlementIdentity
from loopx.control_plane.effect_runtime import EffectRuntimeRejected
from loopx.extensions.capability_admission import (
    bind_external_capability_to_goal,
    invoke_external_capability,
)
from loopx.extensions.governed_capability_execution import (
    reconcile_governed_external_capability,
    start_governed_external_capability,
    validate_governed_capability_result,
)
from loopx.extensions.runtime import install_extension
from loopx.todos import list_goal_todos
from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority


def test_default_governed_run_dir_follows_single_runtime_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current_root = tmp_path / ".loopx"
    legacy_root = tmp_path / ".codex" / "loopx"
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", current_root)
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", legacy_root)
    suffix = Path("extensions") / "governed-capability-runs"

    assert governed_execution.default_governed_capability_run_dir() == current_root / suffix
    legacy_root.mkdir(parents=True)
    (legacy_root / paths.GLOBAL_REGISTRY_FILENAME).write_text("{}", encoding="utf-8")
    assert governed_execution.default_governed_capability_run_dir() == legacy_root / suffix

    current_root.mkdir()
    (current_root / paths.GLOBAL_REGISTRY_FILENAME).write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="Both default LoopX registries exist"):
        governed_execution.default_governed_capability_run_dir()
    assert governed_execution.default_governed_capability_run_dir(current_root) == current_root / suffix


def _provider(path: Path, *, call_log: Path) -> Path:
    path.write_text(
        f"""#!{sys.executable}
import hashlib
import json
import sys
from pathlib import Path

if "--doctor" in sys.argv:
    raise SystemExit(0)

request = json.load(sys.stdin)
phase = request["lifecycle"]["phase"]
run_ref = request["invocation_id"]
service = Path({str(call_log.parent)!r})
if phase == "start" and (service / "reject-before-delivery").exists():
    (service / "reject-before-delivery").unlink()
    (service / "closed-without-delivery.json").write_text(json.dumps(request["input"]))
    print(json.dumps({{"ok": False}}))
    raise SystemExit(0)
permit = request["lifecycle"].pop("restored_start_reservation", None)
canonical = json.dumps(request, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
wire_digest = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
if permit is not None:
    pending = service / "provider-reservation.json"
    if json.loads(pending.read_text()) != permit or permit["request_digest"] != wire_digest:
        raise ValueError("service refused stale reservation")
    pending.rename(service / "consumed-reservation.json")
with Path({str(call_log)!r}).open("a", encoding="utf-8") as output:
    output.write(phase + "\\n")
result = {{
    "schema_version": "fixture_material_capability_result_v0",
    "invocation_id": request["invocation_id"],
    "status": "running" if phase == "start" else "succeeded",
    "observations": [{{
        "kind": "synthetic-progress",
        "phase": phase,
        "confidence": 1.0,
        "label": "材料",
    }}],
    "domain_state_mutations": [],
    "domain_transition_receipts": [],
    "transition_proposals": [{{
        "schema_version": "loopx_continuous_monitor_proposal_v0",
        "proposal_id": "fixture_monitor_upsert_1",
        "kind": "continuous_monitor_upsert",
        "monitor_key": "fixture:" + run_ref,
        "text": "Poll the synthetic material run.",
        "action_kind": "poll_material_delivery",
        "target_key": "fixture-run:" + run_ref,
        "cadence": "5m",
        "next_due_at": "2099-01-01T00:05:00+00:00",
        "expires_at": "2099-01-02T00:00:00+00:00",
        "required_capabilities": ["network"],
    }}],
    "effect_receipt": None,
    "follow_up": {{"kind": "poll", "ref": run_ref}},
}}
if phase == "reconcile":
    result["domain_state_mutations"] = [{{"kind": "synthetic-update"}}]
    result["domain_transition_receipts"] = [{{"kind": "synthetic-commit"}}]
    result["effect_receipt"] = {{
        "schema_version": "loopx_external_effect_receipt_v0",
        "invocation_id": request["invocation_id"],
        "idempotency_key": request["lifecycle"]["idempotency_key"],
        "status": "committed",
        "external_ref": run_ref,
        "evidence_digest": "sha256:synthetic-evidence",
    }}
    result["transition_proposals"] = [{{
        "schema_version": "loopx_continuous_monitor_proposal_v0",
        "proposal_id": "fixture_monitor_complete_1",
        "kind": "continuous_monitor_complete",
        "monitor_key": "fixture:" + run_ref,
        "evidence": "Synthetic provider reached its terminal state.",
    }}]
if phase == "start":
    (service / (run_ref + ".digest")).write_text(wire_digest)
# Provider-owned lookup state persists separately from the LoopX journal.
Path({str(call_log.parent)!r}, request["invocation_id"] + ".remote.json").write_text(json.dumps(result))
json.dump(result, sys.stdout)
""",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


_MONITOR_PROPOSAL_KINDS = ("continuous_monitor_upsert", "continuous_monitor_complete")


def _installed_material_extension(
    tmp_path: Path, *, proposal_kinds: tuple[str, ...] = _MONITOR_PROPOSAL_KINDS
) -> tuple[Path, Path, Path]:
    call_log = tmp_path / "provider-calls.txt"
    provider = _provider(tmp_path / "provider", call_log=call_log)
    (tmp_path / "profile.json").write_text(
        json.dumps(
            {
                "schema_version": "loopx_external_domain_capability_profile_v0",
                "capability_id": "fixture-material-delivery",
                "protocol": "fixture_material_provider_v0",
                "operations": [
                    {
                        "id": "publish",
                        "effect_class": "external_write",
                        "todo_contract": {
                            "action_kinds": ["fixture_material_delivery"],
                            "target_key_prefixes": ["fixture-material:"],
                        },
                        "transition_contract": {
                            "proposal_kinds": list(proposal_kinds),
                            "monitor_key_prefixes": ["fixture:"],
                            "monitor_action_kinds": ["poll_material_delivery"],
                            "monitor_target_key_prefixes": ["fixture-run:"],
                            "monitor_required_capabilities": ["network"],
                        },
                        "required_permission": "fixture.delivery.write",
                        "request_schema": "fixture_material_capability_request_v0",
                        "result_schema": "fixture_material_capability_result_v0",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "extension.toml"
    manifest.write_text(
        f"""\
schema_version = "loopx_extension_manifest_v0"
id = "fixture-material-provider"
version = "0.1.0"
requires_loopx_api = ">=1,<2"
permissions = ["fixture.delivery.write"]

[runtime]
protocol = "fixture_material_provider_v0"
entrypoint = {json.dumps(str(provider))}
doctor_args = ["--doctor"]
required_permissions = ["fixture.delivery.write"]
timeout_seconds = 5

[[provides]]
id = "fixture-material-delivery"
kind = "requirement_delivery"
title = "Fixture material delivery"
status = "active-preview"
user_value = "Publish one synthetic external change."
next_real_step = "Reconcile one governed provider run."
real_world_anchor = "A synthetic external service."
entry_command = "loopx capability invoke"
visibility = "public"
integration_profile = "profile.json"
""",
        encoding="utf-8",
    )
    state_file = tmp_path / "extensions.json"
    install_extension(manifest, state_file=state_file, execute=True)
    active_state = tmp_path / "ACTIVE_GOAL_STATE.md"
    active_state.write_text(
        "---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v1",
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": "fixture-goal",
                        "title": "Fixture Goal",
                        "repo": str(tmp_path),
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {
                            "registered_agents": ["fixture-agent", "receiving-agent"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    bind_external_capability_to_goal(
        registry_path=registry,
        state_file=state_file,
        goal_id="fixture-goal",
        capability_id="fixture-material-delivery",
        operations=["publish"],
        execute=True,
    )
    initialize_canonical_authority(
        tmp_path / "runtime",
        "fixture-goal",
        build_todo_runtime_shadow_projection(
            goal_id="fixture-goal",
            todos=[],
            handoff_mode="soft_claim",
        ),
        state_path=active_state,
    )
    return state_file, registry, call_log


def _identity(
    *, turn_instance_id: str = "fixture-material-turn-1"
) -> SettlementIdentity:
    return SettlementIdentity(
        goal_id="fixture-goal",
        agent_id="fixture-agent",
        todo_id="todo_fixturematerial1",
        turn_instance_id=turn_instance_id,
    )


def _admission(identity: SettlementIdentity) -> dict[str, object]:
    return {
        "ok": True,
        "should_run": True,
        "selected_todo": {
            "todo_id": identity.todo_id,
            "role": "agent",
            "status": "open",
            "action_kind": "fixture_material_delivery",
            "target_key": "fixture-material:delivery-1",
        },
        "heartbeat_receipt": {"settlement_identity": identity.as_dict()},
    }


def _start_arguments(
    tmp_path: Path, *, proposal_kinds: tuple[str, ...] = _MONITOR_PROPOSAL_KINDS
) -> dict[str, object]:
    state_file, registry, _call_log = _installed_material_extension(
        tmp_path, proposal_kinds=proposal_kinds
    )
    identity = _identity()
    return {
        "state_file": state_file,
        "run_dir": tmp_path / "runs",
        "registry_path": registry,
        "goal_id": identity.goal_id,
        "agent_id": identity.agent_id,
        "todo_id": identity.todo_id,
        "turn_instance_id": identity.turn_instance_id,
        "capability_id": "fixture-material-delivery",
        "operation": "publish",
        "provider_input": {
            "context_refs": [
                {
                    "kind": "synthetic-requirement",
                    "ref": "REQ-1",
                    "digest": "sha256:synthetic-context",
                }
            ],
            "input": {
                "requirement_key": "REQ-1",
                "confidence": 1.0,
                "label": "材料",
            },
        },
        "admission": _admission(identity),
    }


def _record_runtime_operations(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    operations: list[str] = []
    runtime_result = governed_execution.effect_runtime_result

    def record(
        operation: str,
        payload: Mapping[str, object],
    ) -> object:
        operations.append(operation)
        return runtime_result(operation, payload)

    monkeypatch.setattr(governed_execution, "effect_runtime_result", record)
    return operations


def test_material_start_is_previewable_and_provider_idempotent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _start_arguments(tmp_path)
    call_log = tmp_path / "provider-calls.txt"
    runtime_operations = _record_runtime_operations(monkeypatch)

    preview = start_governed_external_capability(**arguments)
    assert runtime_operations == ["governed_capability.validate_result"]
    runtime_operations.clear()
    started = start_governed_external_capability(**arguments, execute=True)
    assert runtime_operations == [
        "governed_capability.validate_result",
        "governed_capability.validate_result",
    ]
    runtime_operations.clear()
    replay = start_governed_external_capability(**arguments, execute=True)
    assert runtime_operations == ["governed_capability.validate_result"]

    assert preview["status"] == "ready"
    assert preview["executed"] is False
    assert started["status"] == "running"
    assert started["effects"]["loopx_transitions_written"] is True
    assert started["transition_receipts"][0]["action"] == "created"
    assert replay["invocation_id"] == started["invocation_id"]
    assert replay["transition_receipts"] == started["transition_receipts"]
    assert call_log.read_text(encoding="utf-8").splitlines() == ["start"]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert len(monitors) == 1
    assert monitors[0]["capability_binding_ref"] == "fixture:" + started["invocation_id"]
    assert monitors[0]["status"] == "open"
    journal = Path(arguments["run_dir"]) / f"{started['invocation_id']}.json"
    assert stat.S_IMODE(journal.stat().st_mode) == 0o600
    journal_value = json.loads(journal.read_text(encoding="utf-8"))
    assert started["provider_result_digest"] == governed_execution._canonical_digest(
        journal_value["provider_result"]
    )


def test_lost_external_start_result_cannot_dispatch_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _start_arguments(tmp_path)
    write_journal = governed_execution._write_journal

    def lose_result(path: Path, journal: Mapping[str, object]) -> None:
        if journal.get("provider_result") is not None:
            raise OSError("result checkpoint unavailable")
        write_journal(path, journal)

    monkeypatch.setattr(governed_execution, "_write_journal", lose_result)
    with pytest.raises(OSError, match="result checkpoint unavailable"):
        start_governed_external_capability(**arguments, execute=True)
    monkeypatch.setattr(governed_execution, "_write_journal", write_journal)

    with pytest.raises(ValueError, match="external write outcome unknown"):
        start_governed_external_capability(**arguments, execute=True)
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start"]
    journal, = Path(arguments["run_dir"]).glob("*.json")
    saved = json.loads(journal.read_text())
    assert saved["status"] == "starting"
    assert saved["writeback"] is None and saved["quota_spend"] is None
    next_turn = _identity(turn_instance_id="later-turn")
    with pytest.raises(ValueError, match=saved["invocation_id"]):
        start_governed_external_capability(
            **{**arguments, "turn_instance_id": next_turn.turn_instance_id, "admission": _admission(next_turn)},
            execute=True,
        )

    external_record = tmp_path / (saved["invocation_id"] + ".remote.json")
    remote = json.loads(external_record.read_text())
    with pytest.raises(ValueError, match="unknown after provider readback"):
        start_governed_external_capability(**arguments, execute=True, read_start_result=lambda _: None)
    with pytest.raises(EffectRuntimeRejected, match="invocation_id"):
        start_governed_external_capability(
            **arguments, execute=True,
            read_start_result=lambda _: {**remote, "invocation_id": "another-operation"},
        )
    assert json.loads(journal.read_text()) == saved

    def read_original(identity):
        assert identity["idempotency_key"] == saved["effect_id"]
        assert identity["request_digest"] == saved["request_digest"]
        assert identity["provider"] == saved["request"]["provider"]
        return json.loads((tmp_path / (identity["invocation_id"] + ".remote.json")).read_text())

    with pytest.raises(ValueError, match="should_run=true"):
        start_governed_external_capability(
            **{**arguments, "admission": {**arguments["admission"], "should_run": False}},
            execute=True, read_start_result=read_original,
        )
    receiver = SettlementIdentity(goal_id=arguments["goal_id"], agent_id="receiving-agent",
                                  todo_id=arguments["todo_id"], turn_instance_id="successor")
    current = _admission(receiver)
    with pytest.raises(ValueError, match="current Todo target"):
        start_governed_external_capability(**{**arguments, "admission": {
            **current, "selected_todo": {**current["selected_todo"], "target_key": "fixture-material:other"},
        }}, execute=True, read_start_result=read_original)
    recovered = start_governed_external_capability(
        **{**arguments, "admission": current}, execute=True, read_start_result=read_original,
    )
    assert recovered["status"] == "running"
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start"]


@pytest.mark.parametrize("legacy_journal", [False, True])
def test_handoff_cannot_start_an_unsettled_external_write_on_another_turn(
    tmp_path: Path, legacy_journal: bool,
) -> None:
    args = _start_arguments(tmp_path)
    original = start_governed_external_capability(**args, execute=True)
    if legacy_journal:
        # Older versions persisted the journal without a cross-Turn reservation.
        runs = Path(args["run_dir"])
        shutil.rmtree(runs / ".start-reservations-v1")
        (runs / (original["invocation_id"] + ".json.lock.holder.json")).write_text("{}")
    next_owner = SettlementIdentity(
        goal_id=args["goal_id"], agent_id="receiving-agent", todo_id=args["todo_id"],
        turn_instance_id="receiving-agent-turn",
    )
    with pytest.raises(ValueError, match=original["invocation_id"]):
        start_governed_external_capability(
            **{**args, "agent_id": next_owner.agent_id, "turn_instance_id": next_owner.turn_instance_id,
               "admission": _admission(next_owner)}, execute=True,
        )
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start"]


def test_competing_handoffs_dispatch_at_most_one_provider_start(tmp_path: Path) -> None:
    args = _start_arguments(tmp_path)
    barrier = Barrier(2)

    def attempt(turn: str) -> str:
        identity = _identity(turn_instance_id=turn)
        barrier.wait(timeout=10)
        try:
            response = start_governed_external_capability(
                **{**args, "turn_instance_id": turn, "admission": _admission(identity)}, execute=True,
            )
        except ValueError as exc:
            assert "reconcile original invocation" in str(exc)
            return "held"
        return response["status"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ["concurrent-one", "concurrent-two"]))
    assert sorted(results) == ["held", "running"]
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start"]


@pytest.mark.parametrize(("binding", "provider_request"), [
    ({"operation": {"effect_class": "external_write"}}, {}),
    ({"integration_profile_digest": "stored-profile"}, {}),
    ({}, {"provider": {"profile_digest": "stored-profile"}}),
])
def test_generic_transport_refuses_profiled_operations_before_dispatch(binding, provider_request):
    from loopx.extensions.runtime import execute_extension_runtime_binding

    with pytest.raises(ValueError, match="require capability admission"):
        execute_extension_runtime_binding(binding, request=provider_request)


def test_readback_only_request_cannot_create_a_new_invocation(tmp_path: Path) -> None:
    args = _start_arguments(tmp_path)
    with pytest.raises(ValueError, match="no original external write invocation"):
        start_governed_external_capability(**args, execute=True, read_start_result=lambda _: None)
    assert not (tmp_path / "provider-calls.txt").exists()


@pytest.mark.parametrize("crash_at", ["before_journal", "before_arm"])
def test_process_exit_before_dispatch_allows_one_handoff(tmp_path, crash_at):
    args = _start_arguments(tmp_path)
    child = """
import json, os, sys
import loopx.extensions.governed_capability_execution as g
write = g._write_journal
def crash(path, journal):
    if sys.argv[1] == "before_journal" or journal.get("dispatch_armed") is True:
        os._exit(73)
    write(path, journal)
g._write_journal = crash
g.start_governed_external_capability(**json.load(sys.stdin), execute=True)
"""
    child_result = subprocess.run([sys.executable, "-c", child, crash_at], input=json.dumps(args, default=str),
                                  text=True, timeout=30, check=False)
    assert child_result.returncode == 73
    assert not (tmp_path / "provider-calls.txt").exists()
    next_owner = _identity(turn_instance_id="handoff") if crash_at == "before_journal" else _identity()
    result = start_governed_external_capability(
        **{**args, "turn_instance_id": next_owner.turn_instance_id, "admission": _admission(next_owner)}, execute=True,
    )
    assert result["status"] == "running"
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start"]


def _service_reservation(query):
    fields = ("challenge", "operation_key", "intent_digest", "request_digest", "invocation_id")
    return {**{field: query[field] for field in fields},
            "status": "reserved_after_terminal_no_effect", "reservation_ref": "service-grant-1"}


@pytest.mark.parametrize("receiver", ["original", "successor"])
@pytest.mark.parametrize("crash_at", ["before_lookup", "grant_reply_lost", "after_delivery"])
def test_restored_process_exit_preserves_safe_retry_boundary(tmp_path, receiver, crash_at):
    args = _start_arguments(tmp_path)
    (tmp_path / "runtime" / paths.RESTORED_RUNTIME_MARKER).touch()
    child = """
import json, os, sys
from pathlib import Path
from loopx.extensions import governed_capability_execution as governed
from tests.extensions.test_governed_capability_execution import _service_reservation

checkpoint, service = sys.argv[1], Path(sys.argv[2])
def reserve(query):
    if checkpoint == "before_lookup":
        os._exit(73)
    proof = _service_reservation(query)
    (service / "provider-reservation.json").write_text(json.dumps(proof))
    if checkpoint == "grant_reply_lost":
        os._exit(73)
    return proof

persist = governed._write_journal
def write(path, journal):
    if checkpoint == "after_delivery" and journal.get("provider_result") is not None:
        os._exit(73)
    persist(path, journal)

governed._write_journal = write
governed.start_governed_external_capability(**json.load(sys.stdin), execute=True, reserve_restored_start=reserve)
"""
    exited = subprocess.run([sys.executable, "-c", child, crash_at, str(tmp_path)],
                            input=json.dumps(args, default=str), text=True, timeout=30, check=False)
    assert exited.returncode == 73
    pending = tmp_path / "provider-reservation.json"
    calls = tmp_path / "provider-calls.txt"
    assert calls.exists() == (crash_at == "after_delivery")
    assert pending.exists() == (crash_at == "grant_reply_lost")
    journal_path, = Path(args["run_dir"]).glob("capability-*.json")
    checkpoint = json.loads(journal_path.read_text())
    assert checkpoint["dispatch_armed"] is (crash_at == "after_delivery")
    if crash_at == "after_delivery":
        consumed = json.loads((tmp_path / "consumed-reservation.json").read_text())
        assert checkpoint["restored_start_reservation"] == consumed
    else:
        assert "restored_start_reservation" not in checkpoint
    retry = args
    if receiver == "successor":
        identity = SettlementIdentity(goal_id=args["goal_id"], todo_id=args["todo_id"],
                                      agent_id="receiving-agent", turn_instance_id="successor")
        retry = {**args, "agent_id": identity.agent_id, "turn_instance_id": identity.turn_instance_id,
                 "admission": _admission(identity)}

    if crash_at == "after_delivery":
        def forbidden(_query):
            pytest.fail("an attempt that may have delivered must use original-result readback")
        with pytest.raises(ValueError, match="unknown|unsettled"):
            start_governed_external_capability(**retry, execute=True, reserve_restored_start=forbidden)
        def read_effect(query):
            ref = query["invocation_id"]
            return {"request_digest": (tmp_path / f"{ref}.digest").read_text(), "target_key": query["target_key"],
                    "result": json.loads((tmp_path / f"{ref}.remote.json").read_text())}
        received = start_governed_external_capability(**{**args, "admission": retry["admission"]},
                                                      execute=True, read_start_result=read_effect)
    else:
        if pending.exists():
            # Until the service accounts for its unconsumed grant, no second grant is available.
            with pytest.raises(ValueError, match="lacks a current provider reservation"):
                start_governed_external_capability(**retry, execute=True, reserve_restored_start=lambda _: None)
            assert not calls.exists()
        def reserve_again(query):
            if pending.exists():
                old = json.loads(pending.read_text())
                assert old["operation_key"] == query["operation_key"] and old["intent_digest"] == query["intent_digest"]
                assert old["challenge"] != query["challenge"]
                pending.rename(tmp_path / "revoked-unconsumed-grant.json")
            proof = _service_reservation(query)
            with pending.open("x") as grant:
                json.dump(proof, grant)
            return proof
        received = start_governed_external_capability(**retry, execute=True, reserve_restored_start=reserve_again)
    assert received["status"] == "running"
    assert calls.read_text().splitlines() == ["start"]


def test_restored_grant_lookup_does_not_hold_unrelated_todos(tmp_path):
    args = _start_arguments(tmp_path)
    (tmp_path / "runtime" / paths.RESTORED_RUNTIME_MARKER).touch()
    both_at_service = Barrier(2)

    def unavailable(_query):
        both_at_service.wait(timeout=10)
        return None

    def attempt(todo_id):
        owner = SettlementIdentity(goal_id=args["goal_id"], todo_id=todo_id, agent_id=args["agent_id"],
                                   turn_instance_id=todo_id)
        admission = _admission(owner)
        admission["selected_todo"]["target_key"] = f"fixture-material:{todo_id}"
        with pytest.raises(ValueError, match="lacks a current provider reservation"):
            start_governed_external_capability(
                **{**args, "todo_id": todo_id, "turn_instance_id": owner.turn_instance_id, "admission": admission},
                execute=True, reserve_restored_start=unavailable,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(attempt, ("todo_first", "todo_second")))
    assert not (tmp_path / "provider-calls.txt").exists()


@pytest.mark.parametrize("original_delivered", [True, False])
def test_verified_pre_request_restore_requires_external_delivery_evidence(tmp_path, original_delivered):
    from loopx.control_plane.state_recovery_io import verify_state_backup
    from loopx.state_backup import build_state_backup_plan, execute_state_backup_plan

    args = _start_arguments(tmp_path)
    runtime = tmp_path / "runtime"
    args["run_dir"] = runtime / "extensions" / "governed-capability-runs"
    backup = execute_state_backup_plan(build_state_backup_plan(project=tmp_path, runtime_root=runtime,
        registry_path=args["registry_path"], output_dir=tmp_path / "backup", include_registry_projects=False,
        include_skills=False, include_automations=False))
    calls = tmp_path / "provider-calls.txt"
    if original_delivered:
        original = start_governed_external_capability(**args, execute=True)
    else:
        (tmp_path / "reject-before-delivery").touch()
        with pytest.raises(RuntimeError, match="provider reported failure"):
            start_governed_external_capability(**args, execute=True)
    # The independent service remains live when the control plane returns to its earlier snapshot.
    inert = tmp_path / "inert"
    audit = verify_state_backup(archive=Path(backup["archive_path"]), manifest=Path(backup["manifest_path"]),
                                destination=inert, execute=True)
    assert audit["execution_authority_granted"] is False
    assert not (runtime / paths.RESTORED_RUNTIME_MARKER).exists()
    runtime.rename(tmp_path / "retired-runtime")
    shutil.copytree(inert / "data" / "runtime-root", runtime)
    receiving = SettlementIdentity(goal_id=args["goal_id"], agent_id="receiving-agent", todo_id=args["todo_id"],
                                  turn_instance_id="restore-turn")
    handoff = {**args, "agent_id": receiving.agent_id, "turn_instance_id": receiving.turn_instance_id,
               "admission": _admission(receiving), "run_dir": tmp_path / "another-journal-dir"}
    for execute in (False, True):
        with pytest.raises(ValueError, match="restored runtime requires provider reconciliation"):
            start_governed_external_capability(**handoff, execute=execute)
    saved_challenge = {}
    def unavailable(query):
        saved_challenge.update(query)
        return None
    with pytest.raises(ValueError, match="lacks a current provider reservation"):
        start_governed_external_capability(**handoff, reserve_restored_start=unavailable, execute=True)
    with pytest.raises(ValueError, match="lacks a current provider reservation"):
        start_governed_external_capability(**handoff, reserve_restored_start=lambda _: _service_reservation(saved_challenge),
                                           execute=True)
    if original_delivered:
        invocation = original["invocation_id"]
        stored_result = json.loads((tmp_path / f"{invocation}.remote.json").read_text())
        digest = (tmp_path / f"{invocation}.digest").read_text()
        original_args = {**args, "admission": _admission(receiving)}
        with pytest.raises(ValueError, match="does not attest"):
            start_governed_external_capability(**original_args, execute=True,
                read_start_result=lambda _: {"request_digest": "wrong", "result": stored_result})
        recovered = start_governed_external_capability(**original_args, execute=True,
            read_start_result=lambda _: {"request_digest": digest, "target_key": "fixture-material:delivery-1", "result": stored_result})
        assert recovered["invocation_id"] == invocation
        assert recovered["effect_id"] == original["effect_id"]
        with pytest.raises(ValueError, match="requires provider readback"):
            reconcile_governed_external_capability(run_dir=args["run_dir"], invocation_id=invocation,
                                                   writeback=lambda _: {}, spend=lambda _: {})
        terminal = {**stored_result, "status": "succeeded", "transition_proposals": [],
                    "effect_receipt": {"schema_version": "loopx_external_effect_receipt_v0",
                    "invocation_id": invocation, "idempotency_key": original["effect_id"], "status": "committed",
                    "external_ref": "provider-delivery-1", "evidence_digest": digest}}
        settlements = []
        def settle(context):
            settlements.append(context["settlement_identity"]["effect_id"])
            return {"ok": True, "appended": True, "settlement_identity": context["settlement_identity"],
                    "effect_receipt_digest": context["effect_receipt_digest"]}
        for _ in range(2):
            committed = reconcile_governed_external_capability(run_dir=args["run_dir"], invocation_id=invocation,
                writeback=settle, spend=settle, read_running_result=lambda _: terminal)
            assert committed["status"] == "committed"
        assert settlements == [original["effect_id"], original["effect_id"]]
    else:
        # A fenced synchronous service issues one exclusive grant, and its actual dispatch consumes it.
        def reserve(query):
            closed_input = json.loads((tmp_path / "closed-without-delivery.json").read_text())
            if closed_input != query["request"]["input"]:
                return None
            if calls.exists() or (tmp_path / "consumed-reservation.json").exists():
                return None
            permit = _service_reservation(query)
            with (tmp_path / "provider-reservation.json").open("x") as file:
                json.dump(permit, file)
            return permit
        recovered = start_governed_external_capability(**handoff, execute=True, reserve_restored_start=reserve)
        assert (tmp_path / "consumed-reservation.json").is_file()
        # A second cold copy with no local journal still cannot obtain another service grant.
        second = {**args, "run_dir": tmp_path / "second-cold-copy"}
        with pytest.raises(ValueError, match="lacks a current provider reservation"):
            start_governed_external_capability(**second, execute=True, reserve_restored_start=reserve)
    assert recovered["status"] == "running"
    assert calls.read_text().splitlines() == ["start"]


def test_legacy_provider_result_adapter_remains_available() -> None:
    result = {
        "schema_version": "fixture_material_capability_result_v0",
        "invocation_id": "capability-legacy",
        "status": "no_change",
        "observations": [],
        "domain_state_mutations": [],
        "domain_transition_receipts": [],
        "transition_proposals": [],
        "effect_receipt": {
            "schema_version": "loopx_external_effect_receipt_v0",
            "invocation_id": "capability-legacy",
            "idempotency_key": "legacy-effect",
            "status": "no_change",
            "external_ref": "legacy-ref",
            "evidence_digest": "sha256:legacy-evidence",
        },
        "follow_up": {},
    }

    assert (
        validate_governed_capability_result(
            result,
            invocation_id="capability-legacy",
            effect_id="legacy-effect",
            operation={
                "result_schema": "fixture_material_capability_result_v0",
                "effect_class": "external_write",
            },
        )
        == result
    )


def test_material_start_recovers_monitor_after_pre_receipt_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _start_arguments(tmp_path)
    original_write_journal = governed_execution._write_journal

    def crash_before_transition_receipt(
        path: Path,
        payload: Mapping[str, object],
    ) -> None:
        if payload.get("transition_receipts"):
            raise RuntimeError("synthetic checkpoint crash")
        original_write_journal(path, payload)

    monkeypatch.setattr(
        governed_execution,
        "_write_journal",
        crash_before_transition_receipt,
    )
    with pytest.raises(RuntimeError, match="synthetic checkpoint crash"):
        start_governed_external_capability(**arguments, execute=True)

    monkeypatch.setattr(
        governed_execution,
        "_write_journal",
        original_write_journal,
    )
    replay = start_governed_external_capability(**arguments, execute=True)

    assert replay["status"] == "running"
    assert replay["transition_receipts"][0]["action"] in {
        "unchanged",
        "updated",
    }
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start"]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert len(monitors) == 1


def test_material_operation_remains_unavailable_through_direct_invoke(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)

    with pytest.raises(ValueError, match="requires a governed Turn adapter"):
        invoke_external_capability(
            state_file=arguments["state_file"],
            registry_path=arguments["registry_path"],
            goal_id="fixture-goal",
            capability_id="fixture-material-delivery",
            operation="publish",
            provider_input=arguments["provider_input"],
            execute=True,
        )


def test_material_reconcile_writes_receipt_before_spending_and_replays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    identity = _identity()
    calls: list[str] = []
    runtime_operations = _record_runtime_operations(monkeypatch)

    def writeback(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("writeback")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
            "effect_receipt_digest": context["effect_receipt_digest"],
        }

    def spend(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("spend")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
        }

    committed = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=writeback,
        spend=spend,
    )
    assert runtime_operations == [
        "governed_capability.validate_result",
        "governed_capability.validate_result",
        "governed_capability.validate_settlement_callback",
        "governed_capability.validate_settlement_callback",
    ]
    runtime_operations.clear()
    replay = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=writeback,
        spend=spend,
    )
    assert runtime_operations == ["governed_capability.validate_result"]

    assert committed["status"] == "committed"
    assert committed["effect_id"] == identity.effect_id
    assert committed["effects"] == {
        "provider_invoked": True,
        "external_write_observed": True,
        "loopx_transitions_written": True,
        "loopx_state_written": True,
        "quota_spent": True,
    }
    assert [item["kind"] for item in committed["transition_receipts"]] == [
        "continuous_monitor_upsert",
        "continuous_monitor_complete",
    ]
    assert calls == ["writeback", "spend"]
    assert replay["status"] == "committed"
    assert calls == ["writeback", "spend"]
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start", "reconcile"]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert len(monitors) == 1
    assert monitors[0]["status"] == "done"


def test_new_admitted_turn_can_start_after_previous_operation_settles(tmp_path: Path) -> None:
    args = _start_arguments(tmp_path)
    original = start_governed_external_capability(**args, execute=True)
    committed = reconcile_governed_external_capability(
        run_dir=args["run_dir"], invocation_id=original["invocation_id"],
        writeback=lambda ctx: {"ok": True, "appended": True, "settlement_identity": ctx["settlement_identity"],
                               "effect_receipt_digest": ctx["effect_receipt_digest"]},
        spend=lambda ctx: {"ok": True, "appended": True, "settlement_identity": ctx["settlement_identity"]},
    )
    assert committed["status"] == "committed"
    another = _identity(turn_instance_id="separately-admitted-turn")
    started = start_governed_external_capability(
        **{**args, "turn_instance_id": another.turn_instance_id, "admission": _admission(another)}, execute=True,
    )
    assert started["invocation_id"] != original["invocation_id"]
    assert (tmp_path / "provider-calls.txt").read_text().splitlines() == ["start", "reconcile", "start"]


def test_material_start_rejects_a_different_selected_turn(tmp_path: Path) -> None:
    arguments = _start_arguments(tmp_path)
    arguments["admission"] = _admission(
        _identity(turn_instance_id="different-material-turn")
    )

    with pytest.raises(ValueError, match="does not match the invocation"):
        start_governed_external_capability(**arguments, execute=True)


def test_material_start_rejects_an_unrelated_selected_todo_action(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)
    admission = _admission(_identity())
    selected_todo = admission["selected_todo"]
    assert isinstance(selected_todo, dict)
    selected_todo["action_kind"] = "different_material_action"
    arguments["admission"] = admission

    with pytest.raises(
        EffectRuntimeRejected,
        match="not authorized by selected_todo",
    ):
        start_governed_external_capability(**arguments, execute=True)

    assert not (tmp_path / "provider-calls.txt").exists()


def test_material_start_requires_a_runnable_admission(tmp_path: Path) -> None:
    arguments = _start_arguments(tmp_path)
    arguments["admission"] = {
        **arguments["admission"],
        "should_run": False,
    }

    with pytest.raises(ValueError, match="requires should_run=true"):
        start_governed_external_capability(**arguments, execute=True)

    assert not (tmp_path / "provider-calls.txt").exists()


def test_material_start_recovers_an_existing_journal_without_new_run_authority(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    arguments["admission"] = {
        **arguments["admission"],
        "should_run": False,
    }
    arguments["admission"].pop("selected_todo")

    replay = start_governed_external_capability(**arguments, execute=True)

    assert replay["invocation_id"] == started["invocation_id"]
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start"]


@pytest.mark.parametrize(
    "admission_update, error",
    [
        ({"should_run": False}, "requires should_run=true"),
        ({"selected_todo": None}, "selected_todo must be an object"),
        (
            {
                "selected_todo": {
                    "todo_id": "todo_fixturematerial1",
                    "role": "agent",
                    "status": "open",
                    "action_kind": "different_material_action",
                    "target_key": "fixture-material:delivery-1",
                }
            },
            "not authorized by selected_todo action_kind",
        ),
    ],
)
def test_material_start_requires_current_authority_before_recovering_transitions(
    tmp_path: Path,
    admission_update: dict[str, object],
    error: str,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    journal_path = tmp_path / "runs" / f"{started['invocation_id']}.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["transition_receipts"] = []
    journal_path.write_text(json.dumps(journal), encoding="utf-8")
    arguments["admission"] = {
        **arguments["admission"],
        **admission_update,
    }
    before = journal_path.read_bytes()

    with pytest.raises((ValueError, EffectRuntimeRejected), match=error):
        start_governed_external_capability(**arguments, execute=True)

    assert journal_path.read_bytes() == before
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start"]


def test_material_start_recovers_unsettled_transitions_with_current_authority(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    journal_path = tmp_path / "runs" / f"{started['invocation_id']}.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["transition_receipts"] = []
    journal_path.write_text(json.dumps(journal), encoding="utf-8")

    replay = start_governed_external_capability(**arguments, execute=True)

    assert len(replay["transition_receipts"]) == 1
    assert replay["transition_receipts"][0]["proposal_id"] == (
        "fixture_monitor_upsert_1"
    )
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start"]


def test_material_turn_rejects_a_second_distinct_invocation(tmp_path: Path) -> None:
    arguments = _start_arguments(tmp_path)
    first = start_governed_external_capability(**arguments, execute=True)
    second_arguments = {
        **arguments,
        "provider_input": {
            "context_refs": [
                {
                    "kind": "synthetic-requirement",
                    "ref": "REQ-2",
                    "digest": "sha256:synthetic-context-2",
                }
            ],
            "input": {"requirement_key": "REQ-2"},
        },
    }
    second_preview = start_governed_external_capability(**second_arguments)

    assert second_preview["invocation_id"] == first["invocation_id"]
    assert second_preview["request_digest"] != first["request_digest"]
    with pytest.raises(ValueError, match="replay does not match"):
        start_governed_external_capability(**second_arguments, execute=True)
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start"]


def test_material_settlement_fails_closed_without_effect_receipt_writeback(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    calls: list[str] = []

    def incomplete_writeback(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("writeback")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
        }

    def spend(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("spend")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
        }

    failed = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=incomplete_writeback,
        spend=spend,
    )

    assert failed["ok"] is False
    assert failed["status"] == "settlement_failed"
    assert calls == ["writeback"]
    assert [item["kind"] for item in failed["transition_receipts"]] == [
        "continuous_monitor_upsert"
    ]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert len(monitors) == 1
    assert monitors[0]["status"] == "open"

    def complete_writeback(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("writeback")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
            "effect_receipt_digest": context["effect_receipt_digest"],
        }

    committed = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=complete_writeback,
        spend=spend,
    )

    assert committed["status"] == "committed"
    assert calls == ["writeback", "writeback", "spend"]
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start", "reconcile"]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert monitors[0]["status"] == "done"


def test_material_reconcile_rejects_tampered_journal_request(tmp_path: Path) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    journal_path = Path(arguments["run_dir"]) / f"{started['invocation_id']}.json"
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    journal["request"]["input"]["requirement_key"] = "tampered"
    journal_path.write_text(
        json.dumps(journal, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="request digest is invalid"):
        reconcile_governed_external_capability(
            run_dir=arguments["run_dir"],
            invocation_id=str(started["invocation_id"]),
            writeback=lambda _context: {},
            spend=lambda _context: {},
        )


def test_material_reconcile_resumes_at_spend_without_repeating_writeback(
    tmp_path: Path,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    calls: list[str] = []
    spend_attempts = 0

    def writeback(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("writeback")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
            "effect_receipt_digest": context["effect_receipt_digest"],
        }

    def spend(context: Mapping[str, object]) -> dict[str, object]:
        nonlocal spend_attempts
        calls.append("spend")
        spend_attempts += 1
        return {
            "ok": spend_attempts > 1,
            "appended": spend_attempts > 1,
            "settlement_identity": context["settlement_identity"],
            "reason": "synthetic first-attempt failure",
        }

    first = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=writeback,
        spend=spend,
    )
    monitors_after_failure = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    second = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=writeback,
        spend=spend,
    )

    assert first["status"] == "settlement_failed"
    assert monitors_after_failure[0]["status"] == "open"
    assert second["status"] == "committed"
    assert calls == ["writeback", "spend", "spend"]
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start", "reconcile"]


def test_material_reconcile_recovers_completion_after_pre_receipt_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    arguments = _start_arguments(tmp_path)
    started = start_governed_external_capability(**arguments, execute=True)
    original_write_journal = governed_execution._write_journal
    calls: list[str] = []
    crashed = False

    def writeback(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("writeback")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
            "effect_receipt_digest": context["effect_receipt_digest"],
        }

    def spend(context: Mapping[str, object]) -> dict[str, object]:
        calls.append("spend")
        return {
            "ok": True,
            "appended": True,
            "settlement_identity": context["settlement_identity"],
        }

    def crash_before_completion_receipt(
        path: Path,
        payload: Mapping[str, object],
    ) -> None:
        nonlocal crashed
        raw_receipts = payload.get("transition_receipts")
        receipts = raw_receipts if isinstance(raw_receipts, list) else []
        if not crashed and any(
            isinstance(item, Mapping)
            and item.get("kind") == "continuous_monitor_complete"
            for item in receipts
        ):
            crashed = True
            raise RuntimeError("synthetic completion checkpoint crash")
        original_write_journal(path, payload)

    monkeypatch.setattr(
        governed_execution,
        "_write_journal",
        crash_before_completion_receipt,
    )
    with pytest.raises(RuntimeError, match="synthetic completion checkpoint crash"):
        reconcile_governed_external_capability(
            run_dir=arguments["run_dir"],
            invocation_id=str(started["invocation_id"]),
            writeback=writeback,
            spend=spend,
        )

    monkeypatch.setattr(
        governed_execution,
        "_write_journal",
        original_write_journal,
    )
    replay = reconcile_governed_external_capability(
        run_dir=arguments["run_dir"],
        invocation_id=str(started["invocation_id"]),
        writeback=writeback,
        spend=spend,
    )

    assert replay["status"] == "committed"
    assert calls == ["writeback", "spend"]
    assert replay["transition_receipts"][-1]["action"] == "replayed"
    assert (tmp_path / "provider-calls.txt").read_text(
        encoding="utf-8"
    ).splitlines() == ["start", "reconcile"]
    monitors = list_goal_todos(
        registry_path=Path(arguments["registry_path"]),
        goal_id="fixture-goal",
        role="agent",
    )["todos"]
    assert len(monitors) == 1
    assert monitors[0]["status"] == "done"


def _journal(tmp_path: Path, invocation_id: str) -> dict:
    return json.loads(
        (tmp_path / "runs" / f"{invocation_id}.json").read_text(encoding="utf-8")
    )


def test_an_operation_that_cannot_propose_a_team_plan_reads_no_plan_basis(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A monitor-only operation starts exactly as before.

    Its provider cannot return a team plan, so the start neither reads a plan
    basis nor stores one: no extra runtime read, no new way to fail before the
    provider runs.
    """

    reads: list[dict] = []
    monkeypatch.setattr(
        governed_execution,
        "team_plan_state_fingerprint",
        lambda **kwargs: reads.append(kwargs) or "sha256:unexpected",
    )

    started = start_governed_external_capability(
        **_start_arguments(tmp_path), execute=True
    )

    assert reads == []
    assert "team_plan_state_basis" not in _journal(tmp_path, started["invocation_id"])
    assert [item["status"] for item in started["transition_receipts"]] == ["committed"]


def test_an_operation_that_may_propose_a_team_plan_binds_the_basis_before_its_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The stored basis is the state the agent saw before its provider ran.

    No shipped contract admits a team plan yet, so this widens the manifest's
    admitted kinds in-test to stand in for that future contract. State moves
    while the provider runs; the journal keeps the earlier basis, and a replay
    never re-binds it from the current state.
    """

    from loopx.control_plane.work_items.team_plan_adapter import (
        team_plan_state_fingerprint,
    )
    from loopx.extensions import manifest

    team_plan_kind = "steward_team_plan_preview"
    monkeypatch.setattr(
        manifest,
        "_EXTERNAL_CAPABILITY_TRANSITION_PROPOSAL_KINDS",
        {*manifest._EXTERNAL_CAPABILITY_TRANSITION_PROPOSAL_KINDS, team_plan_kind},
    )
    arguments = _start_arguments(
        tmp_path, proposal_kinds=(*_MONITOR_PROPOSAL_KINDS, team_plan_kind)
    )

    def basis() -> str:
        return team_plan_state_fingerprint(
            registry_path=Path(str(arguments["registry_path"])),
            goal_id="fixture-goal",
            basis_agent_id="fixture-agent",
        )

    before = basis()
    active_state = tmp_path / "ACTIVE_GOAL_STATE.md"
    run_provider = governed_execution._execute_extension_runtime_binding

    def provider_while_state_moves(*args, **kwargs):
        active_state.write_text(
            active_state.read_text(encoding="utf-8").replace(
                "# Active Goal State", "# Active Goal State, revised"
            ),
            encoding="utf-8",
        )
        return run_provider(*args, **kwargs)

    monkeypatch.setattr(
        governed_execution,
        "_execute_extension_runtime_binding",
        provider_while_state_moves,
    )

    started = start_governed_external_capability(**arguments, execute=True)

    assert _journal(tmp_path, started["invocation_id"])["team_plan_state_basis"] == before
    assert basis() != before
    replay = start_governed_external_capability(**arguments, execute=True)
    assert replay["transition_receipts"] == started["transition_receipts"]
    assert _journal(tmp_path, started["invocation_id"])["team_plan_state_basis"] == before


def test_governed_capability_execution_shares_single_effect_runtime_request_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    start_revisions: list[str | None] = []
    reconcile_revisions: list[str | None] = []
    active: list[str | None] = start_revisions

    reduce_orig = governed_execution._reduce_governed_capability_journal
    settle_orig = governed_execution._settle_journal_transition_proposals

    def spy_reduce(*args, **kwargs):
        active.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return reduce_orig(*args, **kwargs)

    def spy_settle(*args, **kwargs):
        active.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return settle_orig(*args, **kwargs)

    monkeypatch.setattr(governed_execution, "_reduce_governed_capability_journal", spy_reduce)
    monkeypatch.setattr(governed_execution, "_settle_journal_transition_proposals", spy_settle)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    args = _start_arguments(tmp_path)
    started = start_governed_external_capability(**args, execute=True)
    assert len(start_revisions) >= 2
    assert start_revisions[0] is not None and len(set(start_revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    active = reconcile_revisions
    reconciled = reconcile_governed_external_capability(
        run_dir=args["run_dir"],
        invocation_id=started["invocation_id"],
        writeback=lambda ctx: {
            "ok": True,
            "appended": True,
            "settlement_identity": ctx["settlement_identity"],
            "effect_receipt_digest": ctx["effect_receipt_digest"],
        },
        spend=lambda ctx: {
            "ok": True,
            "appended": True,
            "settlement_identity": ctx["settlement_identity"],
        },
    )
    assert reconciled["status"] == "committed"
    assert len(reconcile_revisions) >= 2
    assert reconcile_revisions[0] is not None and len(set(reconcile_revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
