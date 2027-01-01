"""Native snapshot reads preserve current facts and the incumbent off path."""
from copy import deepcopy
import json
from pathlib import Path
import shlex
import subprocess

import pytest

from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
from loopx.capabilities.native_chat.manager_context import native_manager_context


def _context():
    return {"schema_version": "manager_turn_context_v1", "snapshot_id": "original",
        "coverage": {"complete": False}, "warnings": ["unread_remote"],
        "context_delegation": {"source_id": "original-request", "targets": []},
        "goals": [{"goal_id": "goal/with~characters", "attention": {"items": ["STOP"]},
            "current_todos": {"todos": [{"text": "完整要求", "tail_constraint": "KEEP"}]},
            "future_field": {"unclassified": "keep inline"},
            "recent_delivery_history": {"status": "read", "source_revision": "original-history",
                "coverage": {"complete": False},
                "deliveries": [{"recorded_details": {"negative_evidence": "失败原文\n" * 15000},
                                "last_constraint": "DO NOT MERGE"}]}}]}


def _adapter(profile="trusted_owner"):
    adapter = object.__new__(AntigravityAdapter)
    adapter.runtime_profile = profile
    return adapter


def _read(command):
    """Execute the emitted CLI, including its independent integrity/page checks."""
    fragments = []
    while command:
        result = subprocess.run(shlex.split(command), text=True, capture_output=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
        page = json.loads(result.stdout)
        assert page["ok"] is True and page["offset"] == len("".join(fragments).encode())
        fragments.append(page["content"])
        command = page.get("next_command")
        assert bool(command) != page["eof"]
    return json.loads("".join(fragments))


def test_native_history_reader_and_full_recovery_keep_the_same_complete_source(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    context = _context()
    original = deepcopy(context)
    result = native_manager_context(context, _adapter(), runtime_root=tmp_path, capture_root=tmp_path)
    assert context == original
    for key in ("coverage", "warnings", "context_delegation", "snapshot_id"):
        assert result[key] == original[key]
    goal = result["goals"][0]
    assert {k: v for k, v in goal.items() if k != "recent_delivery_history"} == {
        k: v for k, v in original["goals"][0].items() if k != "recent_delivery_history"}
    history = goal["recent_delivery_history"]
    assert history["status"] == "not_read" and history["deliveries"] == []
    assert history["coverage"] == original["goals"][0]["recent_delivery_history"]["coverage"]
    selected = _read(history["read_reference"]["command"])
    assert selected["selections"] == [{"pointer": "/goals/0/recent_delivery_history",
                                     "value": original["goals"][0]["recent_delivery_history"]}]
    # A lost model context can recover the whole exact source; no admission or
    # native send is part of this CLI. Repeated reads remain read-only.
    assert _read(result["context_read"]["recovery_command"]) == original
    assert _read(result["context_read"]["recovery_command"]) == original
    reference = Path(result["context_read"]["reference_file"])
    source = Path(json.loads(reference.read_text())["path"])
    assert reference.stat().st_mode & 0o077 == source.stat().st_mode & 0o077 == 0
    assert reference.parent.stat().st_mode & 0o077 == 0
    source.write_text(source.read_text() + " ")
    rejected = subprocess.run(shlex.split(history["read_reference"]["command"]), text=True,
                              capture_output=True, timeout=30)
    assert rejected.returncode != 0 and "digest mismatch" in rejected.stdout + rejected.stderr


@pytest.mark.parametrize("reason", ["restricted", "other_host", "review", "off", "invalid", "environment_off",
                                   "unavailable", "empty", "unknown_field", "capture_failure", "platform"])
def test_unqualified_or_disabled_native_capture_keeps_full_inline_parity(tmp_path, monkeypatch, reason):
    from loopx.control_plane.turn_driver import decision_capture

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    adapter = _adapter()
    context = _context()
    if reason == "restricted":
        adapter.runtime_profile = "restricted"
    elif reason == "other_host":
        adapter = object()
    elif reason == "review":
        adapter._read_only_review = True
    elif reason in {"off", "invalid"}:
        from loopx.capabilities.machine_configuration.store import configure_machine_configuration
        from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry

        configuration = {"schema_version": "loopx_machine_configuration_v0", "namespaces": {
            "context_delivery": {
                "schema_version": "context_delivery_machine_defaults_v0",
                "mode": "on",
                "antigravity_mode": "off",
            }}}
        registry = build_builtin_machine_configuration_registry()
        plan = configure_machine_configuration(runtime_root=tmp_path, configuration=configuration,
                                                 registry=registry, execute=False)
        configure_machine_configuration(runtime_root=tmp_path, configuration=configuration, registry=registry,
                                          execute=True, expected_plan_revision=plan["plan_revision"])
        if reason == "invalid":
            (tmp_path / "machine/configuration.json").write_text("{")
    elif reason == "environment_off":
        monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    elif reason == "unavailable":
        context["goals"][0]["recent_delivery_history"]["status"] = "unavailable"
    elif reason == "empty":
        context["goals"][0]["recent_delivery_history"]["deliveries"] = []
    elif reason == "unknown_field":
        context["context_read"] = {"future_contract": "do not overwrite"}
    elif reason == "capture_failure":
        monkeypatch.setattr(decision_capture, "capture_context_projection",
                            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("synthetic capture failure")))
    elif reason == "platform":
        monkeypatch.setattr(decision_capture, "private_capture_uid",
                            lambda: (_ for _ in ()).throw(ValueError("unsupported platform")))
    original = deepcopy(context)
    assert native_manager_context(context, adapter, runtime_root=tmp_path, capture_root=tmp_path) is context
    assert context == original and not list(tmp_path.glob("manager-context-*"))


@pytest.mark.parametrize("codex_mode", ["on", "off"])
@pytest.mark.parametrize("antigravity_mode", [None, "on", "off"])
def test_codex_and_antigravity_context_preferences_operate_independently(
    tmp_path, monkeypatch, codex_mode, antigravity_mode,
):
    import argparse
    import os

    from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
    from loopx.capabilities.machine_configuration.store import (
        configure_machine_configuration, read_machine_configuration,
    )
    from loopx.cli_commands.context_machine import apply_context_machine_options

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.delenv("LOOPX_EXECUTION_MODE", raising=False)
    namespace = {"schema_version": "context_delivery_machine_defaults_v0", "mode": codex_mode}
    if antigravity_mode is not None:
        namespace["antigravity_mode"] = antigravity_mode
    expected_antigravity = "on" if antigravity_mode is None else antigravity_mode
    registry = build_builtin_machine_configuration_registry()
    configuration = {"schema_version": "loopx_machine_configuration_v0", "namespaces": {"context_delivery": namespace}}
    plan = configure_machine_configuration(
        runtime_root=tmp_path, configuration=configuration, registry=registry, execute=False,
    )
    applied = configure_machine_configuration(
        runtime_root=tmp_path, configuration=configuration, registry=registry,
        execute=True, expected_plan_revision=plan["plan_revision"],
    )
    assert applied["readback_verified"] is True
    stored = read_machine_configuration(tmp_path, registry=registry, namespace_ids=("context_delivery",))
    assert stored["namespaces"]["context_delivery"] == {
        "schema_version": "context_delivery_machine_defaults_v0",
        "mode": codex_mode,
        "delta_delivery": "auto",
        **({"antigravity_mode": antigravity_mode} if antigravity_mode is not None else {}),
    }

    args = argparse.Namespace(
        quota_command="context-config", context_delivery=None, codex_app=True, trae_app=False,
        runtime_profile=None, host_surface=None, scheduler_owner=None, execution_mode=None,
        format="json", codex_context_dir=None, codex_context_root=None,
        decision_handoff_socket=None, decision_output_dir=None, decision_output_root=None,
    )
    apply_context_machine_options(args, registry_path=tmp_path / "absent.json", runtime_root_arg=str(tmp_path))
    assert args.context_delivery == ("auto" if codex_mode == "on" else "off")
    if codex_mode == "on" and os.name != "posix":
        assert args.delta_delivery == "off"

    capture_root = tmp_path / "captures"
    capture_root.mkdir()
    context = _context()
    original = deepcopy(context)
    result = native_manager_context(context, _adapter(), runtime_root=tmp_path, capture_root=capture_root)
    if expected_antigravity == "off":
        assert result is context and result == original
        assert not list(capture_root.glob("manager-context-*"))
    else:
        assert result is not context
        assert result["goals"][0]["recent_delivery_history"]["status"] == "not_read"
        assert _read(result["context_read"]["recovery_command"]) == original

def test_short_history_stays_inline_and_mixed_history_keeps_cheap_rows(tmp_path):
    from loopx.capabilities.native_chat.manager_input import manager_turn_input

    adapter = _adapter()
    small = _context()
    small["goals"][0]["recent_delivery_history"]["deliveries"] = [{"summary": "Export accepted"}]
    assert native_manager_context(small, adapter, runtime_root=tmp_path, capture_root=tmp_path) is small
    assert not list(tmp_path.iterdir())
    prior = tmp_path / "previous-capture"
    prior.mkdir()
    medium = deepcopy(small)
    medium["goals"][0]["recent_delivery_history"]["deliveries"] = [{"summary": "history" * 170}]
    assert native_manager_context(medium, adapter, runtime_root=tmp_path, capture_root=tmp_path) is medium
    assert list(tmp_path.iterdir()) == [prior], "discard only this losing candidate"
    mixed = _context()
    mixed["goals"].extend(small["goals"])
    result = native_manager_context(mixed, adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert result["goals"][1] == small["goals"][0]
    assert result["goals"][0]["recent_delivery_history"]["status"] == "not_read"
    assert _read(result["context_read"]["recovery_command"]) == mixed
    def wire(context):
        return manager_turn_input(adapter, "Status?", json.dumps(context, ensure_ascii=False)).encode()
    assert len(wire(result)) < len(wire(mixed))


def test_oversized_todos_and_attention_offload_even_without_delivery_history(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    context = {
        "schema_version": "manager_turn_context_v1",
        "snapshot_id": "todo-heavy",
        "coverage": {"complete": True},
        "context_delegation": {"source_id": "req-todo-heavy", "targets": []},
        "goals": [
            {
                "goal_id": "heavy-goal",
                "attention": {
                    "status": "read",
                    "source": "sqlite_v0",
                    "authority_revision": "sqlite:rev:1",
                    "coverage": {"known": 6, "included": 6, "omitted": 0},
                    "items": [
                        {
                            "todo_id": f"todo_{idx}",
                            "owner_must_act": idx == 0,
                            "blocker": {
                                "task": {"todo_id": f"todo_{idx}", "priority": "P0"},
                                "cause": f"long blocker detail {idx} " + ("阻塞原因" * 120),
                            },
                        }
                        for idx in range(6)
                    ],
                },
                "current_todos": {
                    "status": "read",
                    "source": "sqlite_v0",
                    "source_revision": "sha256:" + ("a" * 64),
                    "observed_at": "2026-12-05T00:00:00Z",
                    "authority_revision": "sqlite:rev:1",
                    "coverage": {"active": 12, "included": 12, "omitted": 0},
                    "todos": [
                        {
                            "todo_id": f"todo_{idx}",
                            "priority": "P0" if idx < 2 else "P1",
                            "status": "open",
                            "task_class": "advancement_task",
                            "claimed_by": "worker-a",
                            "title": f"Task {idx}: " + ("详细验收标准与边界约束" * 40),
                        }
                        for idx in range(12)
                    ],
                },
                "recent_delivery_history": {
                    "status": "read",
                    "deliveries": [],
                    "coverage": {"matched": 0, "included": 0, "omitted": 0},
                },
            },
            {
                "goal_id": "tiny-goal",
                "attention": {"status": "read", "items": [{"todo_id": "tiny_1", "owner_must_act": False}]},
                "current_todos": {"status": "read", "todos": [{"todo_id": "tiny_1", "title": "short"}]},
                "recent_delivery_history": {"status": "read", "deliveries": []},
            },
        ],
    }
    original = deepcopy(context)
    result = native_manager_context(context, _adapter(), runtime_root=tmp_path, capture_root=tmp_path)
    assert context == original
    assert result is not context
    assert len(json.dumps(result, ensure_ascii=False).encode()) < len(json.dumps(original, ensure_ascii=False).encode()) // 3
    heavy = result["goals"][0]
    assert heavy["current_todos"]["status"] == "not_read"
    assert heavy["current_todos"]["todos"] == []
    assert len(heavy["current_todos"]["todo_preview"]) == 3
    assert heavy["current_todos"]["coverage"] == original["goals"][0]["current_todos"]["coverage"]
    assert heavy["attention"]["status"] == "not_read"
    assert heavy["attention"]["items"] == []
    assert heavy["attention"]["owner_must_act_count"] == 1
    assert len(heavy["attention"]["item_preview"]) == 3
    # Small Goal sections stay inline untouched.
    assert result["goals"][1] == original["goals"][1]
    assert _read(heavy["current_todos"]["read_reference"]["command"])["selections"] == [
        {"pointer": "/goals/0/current_todos", "value": original["goals"][0]["current_todos"]}
    ]
    assert _read(heavy["attention"]["read_reference"]["command"])["selections"] == [
        {"pointer": "/goals/0/attention", "value": original["goals"][0]["attention"]}
    ]
    assert _read(result["context_read"]["recovery_command"]) == original


@pytest.mark.parametrize("agent", ["codex", "antigravity"])
def test_native_manager_with_owner_instructions_keeps_objective_and_reads_installed_skill_on_demand(tmp_path, agent):
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.codex_adapter import native_runtime_context
    from loopx.chat.manager import MANAGER_AGENT_GOAL_ID, manager_skill_text, manager_workspace
    from loopx.chat.runtime import ChatRuntimeController

    ws = manager_workspace(tmp_path, runtime_profile="trusted_owner")
    instructions = ws / "AGENTS.md"
    instructions.write_text("Owner instructions")
    skill = ws / ".agents/skills/loopx-manager/SKILL.md"
    controller = SimpleNamespace(_session_objective=ChatRuntimeController._session_objective)

    def context(profile="trusted_owner", *, execution_mode=False, coordination=False):
        return native_runtime_context(
            controller, goal_id=MANAGER_AGENT_GOAL_ID, objective="Keep this objective.",
            manager_profile={"runtime_profile": profile}, project_coordination=coordination,
            execution_mode=execution_mode, work_dir=ws, agent_id=agent,
        )

    native = context()
    assert not native.get("workspace_instructions_loaded")
    assert native["objective"].startswith("Keep this objective.")
    assert ".agents/skills/loopx-manager/SKILL.md" in native["objective"]
    assert manager_skill_text() not in native["objective"]
    assert instructions.read_text() == "Owner instructions"
    full = "Keep this objective.\n" + manager_skill_text()
    assert context("restricted")["objective"] == full
    assert context(execution_mode=True)["objective"] == full
    assert manager_skill_text() in context(coordination=True)["objective"]
    skill.write_text(manager_skill_text() + "Owner change")
    assert context()["objective"] == full
    skill.unlink()
    assert context()["objective"] == full
    copy = tmp_path / "copy"
    copy.write_text(manager_skill_text())
    skill.symlink_to(copy)
    assert context()["objective"] == full


def test_managed_manager_workspace_deduplicates_instructions_and_primes_subsequent_turns(tmp_path):
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.codex_adapter import native_runtime_context
    from loopx.chat import (
        CHAT_RESPONSE_EXAMPLE_SUFFIX,
        CONVERSATION_INTENT_RESOLUTION_INSTRUCTION,
        TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION,
        _turn_prompt,
    )
    from loopx.chat.manager import (
        MANAGER_AGENT_GOAL_ID,
        manager_agent_objective,
        manager_skill_text,
        manager_workspace,
    )
    from loopx.chat.runtime import ChatRuntimeController

    ws = manager_workspace(tmp_path, runtime_profile="trusted_owner", private_global_scope=True)
    agents_bytes = (ws / "AGENTS.md").read_bytes()
    assert len(agents_bytes) <= 24_000
    assert b".agents/skills/loopx-manager/SKILL.md" in agents_bytes

    controller = SimpleNamespace(_session_objective=ChatRuntimeController._session_objective)
    objective = manager_agent_objective("trusted_owner", private_global_scope=True)

    trusted_ctx = native_runtime_context(
        controller,
        goal_id=MANAGER_AGENT_GOAL_ID,
        objective=objective,
        manager_profile={"runtime_profile": "trusted_owner"},
        project_coordination=False,
        execution_mode=False,
        work_dir=ws,
        agent_id="antigravity",
    )
    assert trusted_ctx == {
        "objective": "",
        "runtime_profile": "trusted_owner",
        "workspace_instructions_loaded": True,
    }

    restricted_ws = manager_workspace(tmp_path / "restricted", runtime_profile="restricted")
    restricted_ctx = native_runtime_context(
        controller,
        goal_id=MANAGER_AGENT_GOAL_ID,
        objective=manager_agent_objective("restricted"),
        manager_profile={"runtime_profile": "restricted"},
        project_coordination=False,
        execution_mode=False,
        work_dir=restricted_ws,
        agent_id="antigravity",
    )
    assert restricted_ctx["objective"] == manager_skill_text()
    assert restricted_ctx["workspace_instructions_loaded"] is True

    unmanaged_ctx = native_runtime_context(
        controller,
        goal_id=MANAGER_AGENT_GOAL_ID,
        objective=objective,
        manager_profile={"runtime_profile": "trusted_owner"},
        project_coordination=False,
        execution_mode=False,
        work_dir=tmp_path / "unmanaged",
        agent_id="codex",
    )
    assert unmanaged_ctx["objective"].startswith(objective)
    assert manager_skill_text() in unmanaged_ctx["objective"]
    assert "workspace_instructions_loaded" not in unmanaged_ctx

    turn0_dedup = _turn_prompt(
        "Hello",
        runtime_profile="trusted_owner",
        workspace_instructions_loaded=True,
        session_primed=False,
    )
    turn0_full = _turn_prompt(
        "Hello",
        runtime_profile="trusted_owner",
        workspace_instructions_loaded=False,
        session_primed=False,
    )
    assert CONVERSATION_INTENT_RESOLUTION_INSTRUCTION not in turn0_dedup
    assert TRUSTED_OWNER_DIRECT_WORK_INSTRUCTION not in turn0_dedup
    assert CONVERSATION_INTENT_RESOLUTION_INSTRUCTION in turn0_full
    assert len(turn0_dedup.encode()) + 7_000 < len(turn0_full.encode())

    turn1_primed = _turn_prompt(
        "Follow up",
        runtime_profile="trusted_owner",
        workspace_instructions_loaded=True,
        session_primed=True,
    )
    assert turn1_primed.endswith("Operator user message:\nFollow up" + CHAT_RESPONSE_EXAMPLE_SUFFIX)
    assert len(turn1_primed.encode()) < 1_200


@pytest.mark.parametrize("mode", ["trusted_ordinary", "trusted_loopx_request", "env_off", "config_off", "restricted", "review"])
def test_prepare_turn_context_slims_trusted_owner_antigravity_and_preserves_off_parity(
    tmp_path, monkeypatch, mode,
):
    from types import SimpleNamespace

    from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
    from loopx.capabilities.machine_configuration.store import configure_machine_configuration
    from loopx.capabilities.native_chat.manager_context import NATIVE_ON_DEMAND_MANAGER_GUIDANCE
    from loopx.chat import coordination
    from loopx.chat import manager_context as chat_manager_context

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    if mode == "env_off":
        monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    elif mode == "config_off":
        registry = build_builtin_machine_configuration_registry()
        configuration = {
            "schema_version": "loopx_machine_configuration_v0",
            "namespaces": {
                "context_delivery": {
                    "schema_version": "context_delivery_machine_defaults_v0",
                    "mode": "on",
                    "antigravity_mode": "off",
                },
            },
        }
        plan = configure_machine_configuration(
            runtime_root=tmp_path, configuration=configuration, registry=registry, execute=False,
        )
        configure_machine_configuration(
            runtime_root=tmp_path, configuration=configuration, registry=registry,
            execute=True, expected_plan_revision=plan["plan_revision"],
        )

    adapter = _adapter("restricted" if mode == "restricted" else "trusted_owner")
    if mode == "review":
        adapter._read_only_review = True

    captured_calls: list[dict[str, object]] = []

    def fake_collect(registry_path, session, runtime_root, scope_resolver, **kwargs):
        captured_calls.append(dict(kwargs))
        return {
            "schema_version": "manager_turn_context_v1",
            "snapshot_id": "snap-1",
            "coverage": {"complete": True},
            "goals": [],
            "context_delegation": {"source_id": "req-1", "targets": []},
        }

    monkeypatch.setattr(chat_manager_context, "collect_manager_turn_context", fake_collect)
    turn_payload = (
        {"message": "Run loopx request", "loopx_request": {"kind": "status"}}
        if mode == "trusted_loopx_request"
        else {"message": "Explain PR 10166"}
    )
    events: list[tuple[str, object]] = []
    store = SimpleNamespace(
        root=tmp_path / "chat",
        load_turn=lambda _sid, _tid: turn_payload,
        append_event=lambda _sid, _tid, *, kind, payload: events.append((kind, payload)),
        load_session=lambda _sid: {"session_id": "s1", "status": "ready", "goal_id": "loopx-manager", "channel_id": "manager"},
    )
    store.root.mkdir(parents=True, exist_ok=True)
    controller = SimpleNamespace(
        store=store,
        coordination_runtime_root=tmp_path,
        registry_path=tmp_path / "registry.json",
        manager_scope_resolver=None,
        project_contexts=SimpleNamespace(conversation_bindings=SimpleNamespace()),
    )
    session = {"session_id": "s1", "goal_id": "loopx-manager", "channel_id": "manager"}
    scope = {"kind": "owner_portfolio", "private_conversation": True, "bound_steward": True}

    _, result = coordination.prepare_turn_context(
        controller,
        adapter,
        session,
        "t1",
        lambda phase, payload: events.append((phase, payload)),
        scope=scope,
    )
    assert len(captured_calls) == 1
    call = captured_calls[0]
    assert result["schema_version"] == "manager_turn_context_v1"
    if mode == "trusted_ordinary":
        assert call == {"include_details": False, "read_goal_status": False, "remote_evidence": False}
        assert result["native_shell_read_guidance"] == NATIVE_ON_DEMAND_MANAGER_GUIDANCE
    elif mode == "trusted_loopx_request":
        assert call == {"include_details": False, "remote_evidence": False}
        assert result["native_shell_read_guidance"] == NATIVE_ON_DEMAND_MANAGER_GUIDANCE
    else:
        assert call == {"remote_evidence": True}
        assert "native_shell_read_guidance" not in result


def test_primed_turn_elides_unchanged_subsections_inside_changed_goal(tmp_path, monkeypatch):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.delenv("LOOPX_MANAGER_DELTA_DELIVERY", raising=False)

    def _build_snapshot(snapshot_id: str, delivery_summary: str) -> dict:
        return {
            "schema_version": "manager_turn_context_v1",
            "snapshot_id": snapshot_id,
            "authorization_scope_id": "scope-subdelta-1",
            "coverage": {"complete": True},
            "context_delegation": {
                "source_id": f"req-{snapshot_id}",
                "mode": "context_only",
                "targets": [{"goal_id": "active-goal", "agent_id": "worker-a"}],
            },
            "goals": [
                {
                    "goal_id": "active-goal",
                    "description": "Short",
                    "attention": {
                        "status": "read",
                        "source": "sqlite_v0",
                        "authority_revision": "sqlite:rev:1",
                        "coverage": {"known": 5, "included": 5, "omitted": 0},
                        "items": [
                            {
                                "todo_id": f"att_{i}",
                                "owner_must_act": i == 0,
                                "blocker": {"cause": f"Blocker {i} " + ("细节说明" * 80)},
                            }
                            for i in range(5)
                        ],
                    },
                    "current_todos": {
                        "status": "read",
                        "source": "sqlite_v0",
                        "source_revision": "sha256:" + ("a" * 64),
                        "observed_at": f"2026-12-08T00:0{0 if snapshot_id == 'snap-1' else 5}:00Z",
                        "authority_revision": "sqlite:rev:1",
                        "coverage": {"active": 8, "included": 8, "omitted": 0},
                        "todos": [
                            {
                                "todo_id": f"todo_{i}",
                                "priority": "P0" if i < 2 else "P1",
                                "status": "open",
                                "task_class": "advancement_task",
                                "claimed_by": "worker-a",
                                "title": f"Task {i}: " + ("详细验收标准与边界约束" * 30),
                            }
                            for i in range(8)
                        ],
                    },
                    "agents": [
                        {
                            "agent_id": f"worker-{i}",
                            "source_verified": True,
                            "waiting_on": None,
                            "todos": [
                                {"todo_id": f"t_{i}_{j}", "title": "Agent todo detail " + ("x" * 120)}
                                for j in range(4)
                            ],
                        }
                        for i in range(4)
                    ],
                    "goal_lifecycle": {
                        "schema_version": "goal_lifecycle_readback_v0",
                        "status": "ready",
                        "milestones": [
                            {"id": f"m{i}", "title": f"Milestone {i} " + ("里程碑描述" * 40), "status": "open"}
                            for i in range(4)
                        ],
                        "guards": [
                            {"id": f"g{i}", "blocking": i == 0, "summary": "Guard condition " + ("y" * 120)}
                            for i in range(3)
                        ],
                    },
                    "recent_delivery_history": {
                        "status": "read",
                        "observed_at": f"2026-12-08T00:0{0 if snapshot_id == 'snap-1' else 5}:00Z",
                        "deliveries": [
                            {"todo_id": "todo_0", "summary": delivery_summary + (" 详情" * 200)},
                        ],
                    },
                },
            ],
        }

    adapter = _adapter()
    adapter.cascade_id = "cascade-subdelta-1"
    adapter._system_primed = False
    adapter._manager_context_delta_baseline = None
    adapter._pending_context_delta_state = None

    snap1 = _build_snapshot("snap-1", "First delivery")
    turn1 = native_manager_context(snap1, adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert "context_delta" not in turn1
    assert adapter._pending_context_delta_state is not None

    # Simulate Turn 1 completion committing the delta baseline on the same cascade.
    adapter._manager_context_delta_baseline = adapter._pending_context_delta_state.baseline
    adapter._pending_context_delta_state = None
    adapter._system_primed = True

    # Turn 2: only recent_delivery_history changed; current_todos/attention/agents/goal_lifecycle
    # are semantically unchanged (even though current_todos.observed_at ticked).
    snap2 = _build_snapshot("snap-2", "Second newer delivery")
    turn2 = native_manager_context(snap2, adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert "context_delta" in turn2
    delta = turn2["context_delta"]
    assert delta["base_snapshot_id"] == "snap-1"
    assert delta["changed_goal_ids"] == ["active-goal"]
    elided = set(delta["unchanged_goal_subsections"]["active-goal"])
    assert {"current_todos", "attention", "agents", "goal_lifecycle"} <= elided
    assert "recent_delivery_history" not in elided
    # Tiny description stays inline rather than being inflated by a stub.
    assert turn2["goals"][0]["description"] == "Short"
    assert "description" not in elided

    goal2 = turn2["goals"][0]
    for subkey in ("current_todos", "attention", "agents", "goal_lifecycle"):
        assert goal2[subkey]["unchanged_since_snapshot"] == "snap-1"
        assert goal2[subkey]["read_reference"]["pointer"] == f"/goals/0/{subkey}"
    # Redundant agents_read_reference is removed when agents itself is elided.
    assert "agents_read_reference" not in goal2
    # Changed sub-section stays freshly projected (not marked unchanged).
    assert "unchanged_since_snapshot" not in goal2["recent_delivery_history"]

    # Sub-section delta meaningfully shrinks the changed active Goal vs full offloaded view.
    full_offloaded = adapter._pending_context_delta_state.full_offloaded_context
    assert len(json.dumps(turn2["goals"][0], ensure_ascii=False)) < len(
        json.dumps(full_offloaded["goals"][0], ensure_ascii=False)
    )
    # Rollover fallback retains the complete un-elided Turn-1 offloaded view.
    assert "unchanged_since_snapshot" not in full_offloaded["goals"][0]["current_todos"]
    # Exact snapshot & pointer readbacks still work losslessly.
    assert _read(goal2["current_todos"]["read_reference"]["command"])["selections"] == [
        {"pointer": "/goals/0/current_todos", "value": snap2["goals"][0]["current_todos"]}
    ]
    assert _read(turn2["context_read"]["recovery_command"]) == snap2

    # Negative case: when delta delivery is disabled or cascade_id changes, no sub-section elision occurs.
    adapter.cascade_id = "cascade-different"
    turn3 = native_manager_context(snap2, adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert "context_delta" not in turn3
    assert "unchanged_since_snapshot" not in turn3["goals"][0]["current_todos"]


def test_isolated_cascade_native_turn_preserves_delegation_targets_without_clobbering_foreground_baseline(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.delenv("LOOPX_MANAGER_DELTA_DELIVERY", raising=False)

    def _snapshot(snapshot_id: str) -> dict:
        return {
            "schema_version": "manager_turn_context_v1",
            "snapshot_id": snapshot_id,
            "authorization_scope_id": "scope-isolated-1",
            "coverage": {"complete": True},
            "context_delegation": {
                "source_id": "req-shared",
                "mode": "context_only",
                "targets": [{"goal_id": "active-goal", "agent_id": "worker-a"}],
                "instruction": "Delegate only within authorized targets. " * 40,
            },
            "goals": [
                {
                    "goal_id": "active-goal",
                    "recent_delivery_history": {
                        "status": "read",
                        "deliveries": [
                            {"todo_id": f"d_{i}", "summary": "Delivery detail " + ("y" * 180)}
                            for i in range(12)
                        ],
                    },
                }
            ],
        }

    adapter = _adapter("trusted_owner")
    adapter.cascade_id = "cascade-isolated-1"
    adapter._system_primed = False
    adapter._manager_context_delta_baseline = None
    adapter._pending_context_delta_state = None
    turn1 = native_manager_context(_snapshot("snap-1"), adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert "context_read" in turn1
    committed_baseline = adapter._pending_context_delta_state.baseline
    adapter._manager_context_delta_baseline = committed_baseline
    adapter._pending_context_delta_state = None
    adapter._system_primed = True

    # An isolated-cascade native Steward turn must offload heavy sections without emitting
    # a delta against the foreground chat cascade or stripping context_delegation.targets.
    isolated_turn = native_manager_context(
        _snapshot("snap-2"),
        adapter,
        runtime_root=tmp_path,
        capture_root=tmp_path,
        isolated_cascade=True,
    )
    assert "context_read" in isolated_turn
    assert "context_delta" not in isolated_turn
    assert isolated_turn["context_delegation"]["targets"] == [
        {"goal_id": "active-goal", "agent_id": "worker-a"}
    ]
    assert "unchanged_since_snapshot" not in isolated_turn["context_delegation"]
    assert adapter._pending_context_delta_state is None
    assert adapter._manager_context_delta_baseline is committed_baseline

    # Subsequent interactive foreground turn on the same cascade still gets its normal delta.
    fg_turn2 = native_manager_context(_snapshot("snap-3"), adapter, runtime_root=tmp_path, capture_root=tmp_path)
    assert "context_delta" in fg_turn2
    assert fg_turn2["context_delegation"]["unchanged_since_snapshot"] == "snap-1"
    assert fg_turn2["context_delegation"]["targets_count"] == 1


def test_steward_validation_context_recovers_delegation_targets_from_elided_delta_stub(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.capabilities.native_chat.steward_turn_context import resolve_steward_validation_context
    import loopx.capabilities.manager_context as manager_context_pkg

    elided_context = {
        "schema_version": "manager_turn_context_v1",
        "context_delegation": {
            "source_id": "req-delta-1",
            "mode": "context_only",
            "targets_count": 1,
            "unchanged_since_snapshot": "snap-1",
            "read_reference": {"pointer": "/context_delegation", "command": "loopx quota context-read"},
        },
    }
    full_delegation = {
        "source_id": "req-delta-1",
        "mode": "context_only",
        "targets": [{"goal_id": "goal-alpha", "agent_id": "worker-1"}],
    }
    valid_candidate = {
        "context_handoff": [
            {
                "goal_id": "goal-alpha",
                "agent_id": "worker-1",
                "brief": {
                    "schema_version": "collaboration_brief_v0",
                    "purpose": "Advance stalled PR #42",
                    "context": "Stalled after review.",
                    "constraints": ["Public-safe only"],
                    "inputs": [],
                    "acceptance": ["Updated branch and passing verification."],
                    "return_requirement": "Return the verified PR head and review summary.",
                },
            }
        ]
    }
    unauthorized_candidate = {
        "context_handoff": [
            {
                **valid_candidate["context_handoff"][0],
                "agent_id": "intruder",
            }
        ]
    }

    store = SimpleNamespace(
        load_session=lambda _sid: {"session_id": "s1", "goal_id": "loopx-manager"},
        load_turn=lambda _sid, _tid: {"turn_id": "t2"},
    )
    controller = SimpleNamespace(
        store=store,
        registry_path=tmp_path / "registry.json",
        coordination_runtime_root=tmp_path,
        project_contexts=SimpleNamespace(conversation_bindings=None),
    )
    host = StewardTurnHost(controller)

    # Path A: recover from adapter._pending_context_delta_state.full_offloaded_context
    adapter_with_pending = SimpleNamespace(
        _pending_context_delta_state=SimpleNamespace(
            full_offloaded_context={"context_delegation": full_delegation}
        )
    )
    host._validation_context = resolve_steward_validation_context(
        host, session_id="s1", turn_id="t2", adapter=adapter_with_pending, context=elided_context
    )
    normalized = host._normalize_steward_actions(valid_candidate, elided_context)
    assert normalized["validation_error"] is None
    assert normalized["context_handoff"][0]["agent_id"] == "worker-1"
    denied = host._normalize_steward_actions(unauthorized_candidate, elided_context)
    assert denied["validation_error"] == "unauthorized context_handoff recipient: goal-alpha/intruder"

    # Path B: recover via manager_context.authority when pending delta state was cleared,
    # while rejecting mismatched source_id.
    monkeypatch.setattr(
        manager_context_pkg,
        "authority",
        lambda _rt, _reg, _sess, _turn: dict(full_delegation),
    )
    host._validation_context = resolve_steward_validation_context(
        host, session_id="s1", turn_id="t2", adapter=SimpleNamespace(), context=elided_context
    )
    assert host._normalize_steward_actions(valid_candidate, elided_context)["validation_error"] is None

    mismatched_elided = {
        **elided_context,
        "context_delegation": {**elided_context["context_delegation"], "source_id": "foreign-source"},
    }
    host._validation_context = resolve_steward_validation_context(
        host, session_id="s1", turn_id="t2", adapter=SimpleNamespace(), context=mismatched_elided
    )
    assert (
        host._normalize_steward_actions(valid_candidate, mismatched_elided)["validation_error"]
        == "unauthorized context_handoff recipient: goal-alpha/worker-1"
    )
