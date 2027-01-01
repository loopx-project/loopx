"""Tests for Todo-less scoped work-lane settlement and lineage.

Covers blocking inbox work lanes (``lark_inbox_reply_due`` and
``operator_inbox_material_review_due``) across Turn planning, session scope
resolution, OAR host execution/resume, fail-closed tampering checks, #10461
unbound material preview parity, and CLI ``turn plan`` / ``turn run-once``.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

import pytest

from loopx.control_plane.effect_program import SettlementBindingKind, SettlementIdentity
from loopx.control_plane.quota.effect_program import build_turn_scoped_cli_settlement_plan
from loopx.control_plane.quota.turn_envelope import (
    compose_turn_decision,
    work_lane_obligation_id_for_decision,
)
from loopx.control_plane.turn_driver.driver import (
    build_loopx_turn_plan,
    resolve_turn_session_scope,
)
from loopx.control_plane.turn_driver.executor import (
    build_loopx_turn_host_request,
    validate_loopx_turn_host_result,
)
from loopx.control_plane.turn_driver.oar_turn_host import (
    oar_turn_session_binding,
    run_oar_turn_host,
)
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
from loopx.hosts.oar_client import OarSessionClient
from tests.control_plane.test_turn_host_decision_capture import (
    complete_host_request as complete_host_request,
)
from tests.test_turn_envelope import _full_decision


def _scripted_client(tmp_path: Path) -> OarSessionClient:
    return OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )


def _work_lane_decision(
    *,
    effective_action: str,
    material_review_page_ref: str | None = None,
    with_settlement_plan: bool = True,
    turn_instance_id: str = "turn-wl-fixture-01",
    override_obligation_id: str | None = None,
) -> dict[str, Any]:
    source = _full_decision()
    del source["selected_todo"]
    source["effective_action"] = effective_action
    source["requires_user_action"] = False
    source["normal_delivery_allowed"] = True
    source["should_run"] = True
    source["agent_identity"]["registered"] = True
    if effective_action == "lark_inbox_reply_due":
        source["work_lane_contract"].update(
            schema_version="work_lane_contract_v1",
            lane="lark_event_inbox",
            obligation="drain_lark_inbox_reply_due",
            must_attempt_work=True,
            pending_count=1,
        )
        urgency: dict[str, Any] = {
            "reply_due": True,
            "material_review_due": False,
            "pending_count": 1,
        }
    else:
        page = material_review_page_ref or ("sha256:" + "a" * 64)
        source["work_lane_contract"].update(
            schema_version="work_lane_contract_v1",
            lane="operator_inbox_material_review",
            obligation="drain_operator_inbox_material_review_due",
            must_attempt_work=True,
            material_review_page_ref=page,
            material_review_count=2,
        )
        urgency = {
            "reply_due": False,
            "material_review_due": True,
            "material_review_count": 2,
            "material_review_page_ref": page,
        }
    source["goal_source"] = {
        "schema_version": "goal_source_v0",
        "goal_id": source["goal_id"],
        "objective": "Verify scoped work lane execution.",
        "status": "active",
    }
    source["goal_boundary"]["capabilities"] = {
        "lark_event_inbox": {
            "enabled": True,
            "binding": {
                "status": "verified",
                "binding_verified": True,
                "config_available": True,
                "digest_recorded": True,
            },
            "urgency": urgency,
        }
    }
    if with_settlement_plan:
        obligation_id = override_obligation_id or work_lane_obligation_id_for_decision(source)
        assert obligation_id is not None
        source["interaction_contract"]["cli_channel"]["settlement_plan"] = (
            build_turn_scoped_cli_settlement_plan(
                goal_id=source["goal_id"],
                agent_id=source["agent_identity"]["agent_id"],
                work_lane_obligation_id=obligation_id,
                turn_instance_id=turn_instance_id,
                scoped_cli_args="",
                lifecycle_actor_args="",
            ).as_dict()
        )
    return source


@pytest.mark.parametrize("effective_action", ["lark_inbox_reply_due", "operator_inbox_material_review_due"])
@pytest.mark.parametrize("host,execution_mode", [
    ("oar", "isolated-headless"),
    ("codex-cli", "interactive-visible"),
    ("dsh", "isolated-headless"),
])
def test_signed_work_lane_turn_plans_with_agent_scope_across_hosts(
    effective_action: str, host: str, execution_mode: str,
) -> None:
    source = _work_lane_decision(effective_action=effective_action)
    decision = compose_turn_decision(source)

    session_scope = resolve_turn_session_scope(
        host=host,
        requested_session_scope=None,
        decision=decision,
    )
    assert session_scope == "agent"

    plan = build_loopx_turn_plan(
        decision,
        host=host,
        execution_mode=execution_mode,
        session_scope=session_scope,
    )
    assert plan["ok"] is True, plan
    assert plan["route"]["kind"] == "ready_for_host"
    assert plan["route"]["effective_action"] == effective_action
    assert plan["route"]["would_invoke_host"] is True
    assert plan["route"]["selected_todo"] is None
    assert plan["session"]["action"] == "start_new"
    assert plan["session"]["context_policy"]["binding_scope"] == "agent"

    tx = plan["transaction"]
    identity = tx["settlement_plan"]["identity"]
    assert identity["binding_kind"] == SettlementBindingKind.WORK_LANE.value
    assert identity["work_lane_obligation_id"].startswith("work_lane-")
    assert tx["turn_instance_id"] == "turn-wl-fixture-01"
    parsed = SettlementIdentity.from_runtime_payload(identity)
    assert parsed.binding_kind is SettlementBindingKind.WORK_LANE
    assert parsed.todo_id is None


def test_inherited_property_is_not_a_work_lane_action() -> None:
    source = _work_lane_decision(effective_action="lark_inbox_reply_due", with_settlement_plan=False)
    source["effective_action"] = "constructor"
    del source["work_lane_contract"]["lane"], source["work_lane_contract"]["obligation"]
    assert work_lane_obligation_id_for_decision(source) is None


def test_work_lane_launch_scope_requires_the_same_turn_and_obligation() -> None:
    source = _work_lane_decision(effective_action="lark_inbox_reply_due")
    decision = compose_turn_decision(source)
    obligation = work_lane_obligation_id_for_decision(source)
    assert obligation
    args = dict(host="oar", requested_session_scope=None, decision=decision,
                expected_turn_instance_id="turn-wl-fixture-01", expected_work_lane_obligation_id=obligation)
    assert resolve_turn_session_scope(**args) == "agent"
    for mismatch in (
        {"expected_turn_instance_id": "another-turn"},
        {"expected_work_lane_obligation_id": obligation + "-other"},
        {"requested_session_scope": "todo"},
    ):
        assert resolve_turn_session_scope(**(args | mismatch)) == "todo"


def test_tampered_or_unbound_work_lane_decisions_fail_closed() -> None:
    tampered = _work_lane_decision(
        effective_action="lark_inbox_reply_due",
        override_obligation_id="work_lane-0123456789abcdef",
    )
    with pytest.raises(RuntimeError, match="work lane settlement identity does not match"):
        build_loopx_turn_plan(
            compose_turn_decision(tampered),
            host="codex-cli",
            execution_mode="interactive-visible",
            session_scope="agent",
        )

    mismatched_turn = _work_lane_decision(
        effective_action="lark_inbox_reply_due",
        turn_instance_id="turn-wl-fixture-01",
    )
    mismatched_plan = build_loopx_turn_plan(
        compose_turn_decision(mismatched_turn),
        host="codex-cli",
        execution_mode="interactive-visible",
        session_scope="agent",
        turn_instance_id="turn-wl-different",
    )
    assert mismatched_plan["ok"] is False
    assert mismatched_plan["route"]["would_invoke_host"] is False
    assert "work lane settlement identity does not match" in str(mismatched_plan["error"])

    # Bare unsigned material-review decision preserves #10461 preview-only semantics.
    page = "sha256:" + "d" * 64
    bare = _work_lane_decision(
        effective_action="operator_inbox_material_review_due",
        material_review_page_ref=page,
        with_settlement_plan=False,
    )
    composed_bare = compose_turn_decision(bare)
    assert resolve_turn_session_scope(host="oar", requested_session_scope=None, decision=composed_bare) == "todo"
    preview = build_loopx_turn_plan(
        composed_bare,
        host="codex-cli",
        execution_mode="isolated-headless",
        session_scope="agent",
        inspect_material=True,
    )
    assert preview["route"]["kind"] == "blocked"
    assert preview["route"]["would_invoke_host"] is False
    assert preview["route"]["material_review_source"]["material_review_page_ref"] == page


def test_oar_turn_host_executes_and_resumes_todoless_work_lane_turn(
    complete_host_request, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module

    _, source = complete_host_request
    fixture = _fixture_module()
    runtime_root = Path(source["runtime_root"])
    registry_path = Path(source["registry"])
    goal_id = str(source["goal_id"])
    project_dir = Path(json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]["repo"])

    ext_code, ext_out = fixture._run_cli([
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "extension", "install", "--bundled", "loopx-lark", "--execute",
    ])
    assert ext_code == 0, ext_out
    _configure_lark_inbox(
        project_dir,
        registry_path=registry_path,
        goal_id=goal_id,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_resume_1",
                "message_id": "om_resume_1",
                "create_time": "2026-08-26T00:02:00Z",
                "content": "@Context Bot check resume",
                "mentions": [{"name": "Context Bot"}],
            },
        ],
    )

    client = _scripted_client(tmp_path)
    open_params: list[dict[str, Any]] = []
    real_open = client.open_session

    def scripted_open(params, **kwargs):
        open_params.append(dict(params))
        return real_open(
            {
                **params,
                "runtimeId": "scripted",
                "scriptedTurns": [
                    {"text": json.dumps({"result_kind": "wait", "summary": "Drained inbox."})}
                ],
            },
            **kwargs,
        )

    monkeypatch.setattr(client, "open_session", scripted_open)
    argv = [
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "turn", "plan",
        "--goal-id", goal_id,
        "--agent-id", fixture.AGENT_ID,
        "--host", "oar",
        "--oar-runtime", "codex",
        "--include-transaction-detail",
    ]
    try:
        first_request: dict[str, Any] | None = None
        for index, expected_action in enumerate(("start_new", "resume")):
            code, plan = fixture._run_cli([*argv, "--turn-instance-id", f"oar-wl-resume-{index}"])
            assert code == 0, plan
            assert plan["route"]["effective_action"] == "lark_inbox_reply_due"
            assert plan["route"]["selected_todo"] is None
            assert plan["session"]["context_policy"]["binding_scope"] == "agent"
            assert plan["session"]["action"] == expected_action
            request = build_loopx_turn_host_request(plan)
            if first_request is None:
                first_request = request
            result = run_oar_turn_host(
                request,
                runtime_id="codex",
                runtime_root=runtime_root,
                project=project_dir,
                oar_client=client,
            )
            checked = validate_loopx_turn_host_result(plan, result)
            assert checked["ok"], checked["errors"]

        assert "resume" not in open_params[0]
        assert open_params[1]["resume"]
        binding = oar_turn_session_binding(
            runtime_root,
            runtime_id="codex",
            work_contract=plan["work_contract"],
            session_scope="agent",
            read_only=True,
        )
        assert binding is not None
        assert binding["goal_id"] == goal_id
        assert binding["agent_id"] == fixture.AGENT_ID

        # Todo-scoped OAR requests without todo_id still fail closed.
        assert first_request is not None
        broken_todo_request = {
            **first_request,
            "session": {
                **first_request["session"],
                "context_policy": {
                    "schema_version": "loopx_iteration_context_policy_v0",
                    "mode": "resume",
                    "scope": "iteration",
                },
            },
        }
        with pytest.raises(ValueError, match="incomplete session lineage"):
            run_oar_turn_host(
                broken_todo_request,
                runtime_id="codex",
                runtime_root=runtime_root,
                project=project_dir,
                oar_client=client,
            )
    finally:
        client.shutdown()
        client.close_transport()


def _configure_lark_inbox(project: Path, *, registry_path: Path, goal_id: str, events: list[dict[str, Any]]) -> Path:
    config = project / ".loopx" / "config" / "lark" / "event-inbox.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/lark/work-lane",
                "capture_scope": "configured_chat_all",
                "reply": {
                    "enabled": True,
                    "sender_profile": "fixture-bot",
                    "sender_identity": "bot",
                    "bot_display_name": "Context Bot",
                    "chat_id": "oc_public_fixture",
                },
                "material_review": {"enabled": True, "drain_limit": 3},
            }
        ),
        encoding="utf-8",
    )
    ingest = ingest_lark_event_inbox(
        project=project,
        config_path=config,
        events=events,
        execute=True,
    )
    assert ingest["accepted_count"] == len(events)
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    for goal in registry.get("goals", []):
        if goal.get("id") == goal_id:
            goal.setdefault("control_plane", {})["lark_event_inbox"] = {
                "enabled": True,
                "config_path": str(config),
            }
    registry_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    return config


@pytest.fixture(params=["file", "sqlite"])
def work_lane_cli_goal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest):
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_authority,
        isolate_sqlite_runtime,
    )
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider=request.param,
    )
    return {
        "fixture": fixture,
        "project": project,
        "runtime_root": runtime,
        "registry_path": registry,
        "goal_id": fixture.GOAL_ID,
    }


def test_cli_turn_plan_and_run_once_settle_lark_inbox_work_lane_end_to_end(
    work_lane_cli_goal: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.cli_commands import turn_run_once_host_wiring as host_wiring
    from loopx.control_plane.turn_driver import oar_turn_host

    fixture = work_lane_cli_goal["fixture"]
    runtime_root = work_lane_cli_goal["runtime_root"]
    registry_path = work_lane_cli_goal["registry_path"]
    goal_id = str(work_lane_cli_goal["goal_id"])
    project_dir = work_lane_cli_goal["project"]

    # Install bundled loopx-lark extension into this fixture runtime so the inbox projector activates.
    ext_code, ext_out = fixture._run_cli([
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "extension", "install", "--bundled", "loopx-lark", "--execute",
    ])
    assert ext_code == 0, ext_out

    # 1. Ordinary Todo-bound work stays Todo-scoped on --host oar (non-regression).
    base_plan_code, base_plan = fixture._run_cli([
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "turn", "plan",
        "--goal-id", goal_id,
        "--agent-id", fixture.AGENT_ID,
        "--host", "oar",
        "--oar-runtime", "antigravity",
        "--include-transaction-detail",
    ])
    assert base_plan_code == 0, base_plan
    assert base_plan["route"]["kind"] == "ready_for_host"
    assert base_plan["route"]["selected_todo"] is not None
    assert base_plan["route"]["selected_todo"]["todo_id"]
    assert base_plan["session"]["context_policy"].get("binding_scope") is None

    # 2. Configure Lark inbox with a direct @mention -> lark_inbox_reply_due.
    _configure_lark_inbox(
        project_dir,
        registry_path=registry_path,
        goal_id=goal_id,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_direct_1",
                "message_id": "om_direct_1",
                "create_time": "2026-08-26T00:02:00Z",
                "content": "@Context Bot please confirm status",
                "mentions": [{"name": "Context Bot"}],
            },
        ],
    )

    # Without --turn-instance-id, `turn plan --host oar --oar-runtime antigravity` must succeed!
    plan_code, reply_plan = fixture._run_cli([
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "turn", "plan",
        "--goal-id", goal_id,
        "--agent-id", fixture.AGENT_ID,
        "--host", "oar",
        "--oar-runtime", "antigravity",
        "--include-transaction-detail",
    ])
    assert plan_code == 0, reply_plan
    assert reply_plan["ok"] is True
    assert reply_plan["route"]["kind"] == "ready_for_host"
    assert reply_plan["route"]["effective_action"] == "lark_inbox_reply_due"
    assert reply_plan["route"]["would_invoke_host"] is True
    assert reply_plan["route"]["selected_todo"] is None
    assert reply_plan["session"]["context_policy"]["binding_scope"] == "agent"
    assert reply_plan["work_contract"]["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]["binding_kind"] == "work_lane"

    # 3. Execute `loopx turn run-once --host oar --oar-runtime antigravity --execute`
    # WITHOUT --turn-instance-id using a real scripted OAR client!
    client = _scripted_client(tmp_path)
    real_open = client.open_session

    def scripted_open(params, **kwargs):
        return real_open(
            {
                **params,
                "runtimeId": "scripted",
                "scriptedTurns": [
                    {
                        "text": json.dumps(
                            {
                                "result_kind": "validated_progress",
                                "classification": "work_lane_inbox_reply",
                                "recommended_action": "Drained direct Lark mention and replied.",
                                "delivery_batch_scale": "single_surface",
                                "delivery_outcome": "outcome_progress",
                                "work_evidence": ["Drained direct mention om_direct_1"],
                                "validation_evidence": ["Verified inbox reply readback"],
                                "vision_unchanged_reason": "Inbox reply did not change Goal path.",
                                "summary": "Handled pending Lark mention cleanly.",
                            }
                        )
                    }
                ],
            },
            **kwargs,
        )

    monkeypatch.setattr(client, "open_session", scripted_open)
    real_run_oar = oar_turn_host.run_oar_turn_host

    def patched_run_oar(request, **kwargs):
        return real_run_oar(request, **{**kwargs, "oar_client": client})

    monkeypatch.setattr(oar_turn_host, "run_oar_turn_host", patched_run_oar)
    assert host_wiring is not None
    try:
        run_code, execution = fixture._run_cli([
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "--format", "json",
            "turn", "run-once",
            "--goal-id", goal_id,
            "--agent-id", fixture.AGENT_ID,
            "--project", str(project_dir),
            "--host", "oar",
            "--oar-runtime", "antigravity",
            "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]),
            "--execute",
        ])
    finally:
        client.shutdown()
        client.close_transport()

    assert run_code == 0, json.dumps(execution, indent=2)
    assert execution["ok"] is True
    assert execution["status"] == "committed", json.dumps(execution, indent=2)
    assert execution["effects"]["state_written"] is True
    assert execution["effects"]["quota_spent"] is True
    assert execution["receipt"]["lineage"]["work_lane_obligation_id"].startswith("work_lane-")
    index_rows = [
        json.loads(line)
        for line in (runtime_root / "goals" / goal_id / "runs" / "index.jsonl").read_text().splitlines()
        if line.strip()
    ]
    lane_work_rows = [
        row for row in index_rows
        if row.get("work_lane_obligation_id") == execution["receipt"]["lineage"]["work_lane_obligation_id"]
        and row.get("classification") != "quota_slot_spent"
    ]
    assert len(lane_work_rows) == 1
    assert lane_work_rows[0]["turn_journal_key"] == execution["receipt"]["turn_key"]

    # 4. Unaddressed material stays visible without taking the Todo or creating a reply obligation.
    inbox_dir = project_dir / ".loopx" / "inbox" / "lark" / "work-lane"
    (inbox_dir / "om_direct_1.json").unlink()
    ingest_lark_event_inbox(
        project=project_dir,
        config_path=project_dir / ".loopx" / "config" / "lark" / "event-inbox.json",
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_material_1",
                "message_id": "om_material_1",
                "create_time": "2026-08-26T00:05:00Z",
                "content": "Shared reference note for review.",
            },
        ],
        execute=True,
    )
    mat_code, mat_plan = fixture._run_cli([
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "--format", "json",
        "turn", "plan",
        "--goal-id", goal_id,
        "--agent-id", fixture.AGENT_ID,
        "--host", "codex-cli",
        "--include-transaction-detail",
    ])
    assert mat_code == 0, mat_plan
    assert mat_plan["ok"] is True
    assert mat_plan["route"]["kind"] == "ready_for_host"
    assert mat_plan["route"]["effective_action"] == "normal_run"
    assert mat_plan["route"]["selected_todo"]["todo_id"] == base_plan["route"]["selected_todo"]["todo_id"]
    assert mat_plan["route"]["would_invoke_host"] is True
    assert mat_plan["session"]["context_policy"]["binding_scope"] == "agent"
    work = mat_plan["work_contract"]
    urgency = work["goal_boundary"]["capabilities"]["lark_event_inbox"]["urgency"]
    assert urgency["material_review_due"] is True
    assert urgency["material_review_count"] == 1
    assert urgency["reply_due"] is False
    assert work["work_lane_contract"]["lane"] == "advancement_task"
    assert work["work_lane_contract"].get("priority_preemption") is not True
    assert work_lane_obligation_id_for_decision(work) is None
    assert mat_plan["effects"]["host_invoked"] is False
    assert mat_plan["effects"]["quota_spent"] is False
    assert mat_plan["effects"]["state_written"] is False
