"""Core HTTP, hot-apply, capability-degradation, and stagnation-reset tests for Managed Session operators."""
from __future__ import annotations

import http.client
import json
from pathlib import Path
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.bootstrap import build_goal_entry
from loopx.capabilities.managed_operator_config import (
    adopt_session_managed_operators_for_turn,
    configure_session_managed_operators,
    record_session_managed_turn_outcome,
    resolve_goal_managed_stride_override,
)
from loopx.capabilities.todo_replan_cadence.machine_defaults import (
    apply_todo_replan_cadence_machine_default,
)
from loopx.capabilities.turn_context import attach_turn_context, configured_post_settlement
import loopx.chat.server as chat_server
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.projects.registry_codec import mutate_project_registry
from tests.test_native_steward_private import steward as steward_fixture
from tests.test_native_steward_turn_host import managed_fixture

steward = steward_fixture


@pytest.fixture
def managed_operator_http_env(tmp_path: Path):
    from loopx.chat.runtime import ChatRuntimeController

    runtime_root = tmp_path / "runtime-root"
    runtime_root.mkdir()
    workspace = tmp_path / "project-repo"
    workspace.mkdir()
    (workspace / ".git").mkdir()
    registry_path = workspace / ".loopx" / "registry.json"

    state_file = workspace / ".loopx" / "goals" / "goal-operators" / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text("# Active Goal State\n\n## Objective\n\nManaged Operators Goal\n", encoding="utf-8")
    registry_path.parent.mkdir(parents=True, exist_ok=True)

    goal_entry = build_goal_entry(
        project=workspace,
        goal_id="goal-operators",
        domain="engineering",
        role="primary",
        parent_goal_id=None,
        state_file=state_file,
        goal_doc=None,
        adapter_kind="generic_project_goal_v0",
        adapter_status="connected",
        next_probe=None,
        spawn_allowed=False,
        max_children=0,
        allowed_domains=[],
        write_scope=[],
        execution_profile=None,
        display_name="Managed Operators Goal",
    )
    goal_instance_id = "inst-001"
    goal_entry["goal_instance_id"] = goal_instance_id
    goal_entry.setdefault("coordination", {})["registered_agents"] = ["builder"]
    goal_entry["coordination"]["agent_model"] = "peer_v1"

    mutate_project_registry(
        registry_path,
        operation="create_test_managed_goal_registry",
        create=lambda: {
            "schema_version": "loopx_project_registry_v0",
            "runtime_root": str(runtime_root),
            "goals": [goal_entry],
        },
        reducer=lambda _payload: goal_instance_id,
    )

    store = ChatSessionStore(tmp_path / "chat-store")
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    controller.registry_path = registry_path
    controller.coordination_runtime_root = runtime_root

    session = store.create_session(
        goal_id="goal-operators",
        agent_id="codex",
        adapter_kind="codex_app_server",
        session_mode="managed_runtime",
        channel_id="agent.builder",
        managed_agent_id="builder",
        goal_instance_id=goal_instance_id,
        managed_workspace_path=str(workspace),
        upstream_thread_id="thread-initial",
        agent_model_id="gpt-5.4",
        agent_reasoning_effort="high",
        upstream_mode="chat",
    )

    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.chat_store = store
    server.runtime_controller = controller
    server.registry_path = registry_path
    server.runtime_root = runtime_root
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request_json(
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
        try:
            headers = {
                "Origin": f"http://127.0.0.1:{server.server_port}",
                **(extra_headers or {}),
            }
            encoded = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                encoded = json.dumps(body)
            conn.request(method, path, body=encoded, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        yield {
            "store": store,
            "controller": controller,
            "registry_path": registry_path,
            "runtime_root": runtime_root,
            "workspace": workspace,
            "session": session,
            "request_json": request_json,
        }
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        controller.close()


def test_goal_and_session_structured_api_hot_apply_and_off_parity(managed_operator_http_env):
    env = managed_operator_http_env
    request_json = env["request_json"]
    store = env["store"]
    sid = env["session"]["session_id"]

    # 1. Default Goal and Session readback starts cleanly in `configured` baseline `off`.
    status, goal_initial = request_json("GET", "/api/chat/goal-managed-operators?goal_id=goal-operators")
    assert status == 200
    assert goal_initial["configured"]["preset"] == "off"
    assert goal_initial["configured"]["autoFold"] == "off"
    assert "catalog" in goal_initial

    status, sess_initial = request_json("GET", f"/api/chat/sessions/{sid}/managed-operators")
    assert status == 200
    assert sess_initial["state"] == "configured"
    assert sess_initial["pending_next_turn"] is None
    assert sess_initial["effective"]["adopted"] is False

    # Untouched default-off Goal/Session leaves dispatch byte-for-byte isolated (no sidecar or hook).
    untouched_adopt = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_untouched_0",
        turn_instance_id="managed-session.turn_untouched_0",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert untouched_adopt is None
    assert not (store._session_dir(sid) / "managed_operators.json").exists()

    # 2. Apply Goal-level `interactive` preset without raw JSON or CLI flags.
    status, goal_updated = request_json(
        "POST",
        "/api/chat/goal-managed-operators",
        {"goal_id": "goal-operators", "preset": "interactive"},
    )
    assert status == 200 and goal_updated["applied"] is True
    assert goal_updated["configured"]["autoFold"] == "interactive"

    # Session immediately sees Goal preset as `pending_next_turn` before next turn runs.
    status, sess_after_goal = request_json("GET", f"/api/chat/sessions/{sid}/managed-operators")
    assert status == 200
    assert sess_after_goal["state"] == "pending_next_turn"
    assert sess_after_goal["pending_next_turn"]["reason"] == "awaiting_next_turn_dispatch"

    # 3. Turn 1 dispatches and hot-applies `interactive` without restarting Core/Daemon.
    adopted_t1 = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_001",
        turn_instance_id="managed-session.turn_001",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_t1 is not None
    assert adopted_t1["fold_mode"] == "high_watermark"
    assert adopted_t1["semantic_unit_fold_json"]["high_watermark_ratio"] == 0.85

    status, sess_effective_t1 = request_json("GET", f"/api/chat/sessions/{sid}/managed-operators")
    assert status == 200
    assert sess_effective_t1["state"] == "effective"
    assert sess_effective_t1["pending_next_turn"] is None
    assert sess_effective_t1["effective"]["adopted_turn_id"] == "turn_001"
    fp_t1 = sess_effective_t1["launch_fingerprint"]["launch_fingerprint"]
    assert len(fp_t1) == 64
    pub_t1 = store.public_session(store.load_session(sid))["managed_operators"]
    assert pub_t1["state"] == "effective"
    assert pub_t1["preset"] == "interactive"

    # 4. While Turn 1 is actively running (`busy`), operator switches session to `long_horizon_bench`.
    store.update_session(sid, status="busy", active_turn_id="turn_001")
    status, hot_staged = request_json(
        "POST",
        f"/api/chat/sessions/{sid}/managed-operators",
        {"preset": "long_horizon_bench"},
    )
    assert status == 200 and hot_staged["applied"] is True
    assert hot_staged["state"] == "pending_next_turn"
    assert hot_staged["pending_next_turn"]["reason"] == "active_turn_in_flight"
    # Active Turn 1's effective readback remains `interactive` until Turn 2 dispatches!
    assert hot_staged["effective"]["autoFold"]["effectiveMode"] == "interactive"
    assert store.public_session(store.load_session(sid))["managed_operators"]["state"] == "pending_next_turn"

    # 5. Turn 2 dispatches -> hot-applies `long_horizon_bench` (`long_horizon_cache_safe` 0.75).
    store.update_session(sid, status="busy", active_turn_id="turn_002")
    adopted_t2 = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_002",
        turn_instance_id="managed-session.turn_002",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_t2 is not None
    assert adopted_t2["semantic_unit_fold_json"]["high_watermark_ratio"] == 0.75
    assert adopted_t2["semantic_unit_fold_json"]["cold_prefill_amortization_tokens"] == 8192

    status, fp_view = request_json("GET", f"/api/chat/sessions/{sid}/launch-fingerprint")
    assert status == 200
    assert fp_view["state"] == "effective"
    assert fp_view["launch_fingerprint"] != fp_t1
    assert fp_view["effective"]["autoFold"]["effectiveMode"] == "long_horizon_cache_safe"

    # 6. Turning session explicitly back `off` restores baseline `off` parity on Turn 3.
    store.update_session(sid, status="ready", active_turn_id=None)
    status, staged_off = request_json(
        "POST",
        f"/api/chat/sessions/{sid}/managed-operators",
        {"preset": "off"},
    )
    assert status == 200 and staged_off["state"] == "pending_next_turn"

    adopted_t3 = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_003",
        turn_instance_id="managed-session.turn_003",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_t3 is not None
    assert adopted_t3["fold_mode"] == "off"
    assert adopted_t3["semantic_unit_fold_json"] is None
    assert adopted_t3["research_mode"] is False
    assert adopted_t3["turn_memory_enabled"] is False


def test_capability_unavailable_and_permission_refusal_never_implicitly_grant_access(
    managed_operator_http_env,
    monkeypatch: pytest.MonkeyPatch,
):
    env = managed_operator_http_env
    request_json = env["request_json"]
    store = env["store"]
    sid = env["session"]["session_id"]

    status, _ = request_json(
        "POST",
        f"/api/chat/sessions/{sid}/managed-operators",
        {"preset": "long_horizon_bench"},
    )
    assert status == 200

    # Case A: turn_memory provider uninstalled -> capability_unavailable; read_only session -> ratchetGate permission_denied
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.catalog_entry.agent_turn_recall_installed",
        lambda: False,
    )
    adopted_missing_cap = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_cap_1",
        turn_instance_id="managed-session.cap_1",
        workspace_path=env["workspace"],
        permission_mode="read_only",
        local_reader=False,
    )
    assert adopted_missing_cap is not None
    meta = adopted_missing_cap["effective"]["metaDecisionOperators"]
    assert meta["turnMemory"]["active"] is False
    assert meta["turnMemory"]["status"] == "capability_unavailable"
    assert meta["ratchetGate"]["active"] is False
    assert meta["ratchetGate"]["status"] == "permission_denied"
    assert meta["ratchetGate"]["reason"] == "read_only_session_ratchet_denied"
    assert meta["sessionRetrievalGated"]["active"] is False
    assert meta["sessionRetrievalGated"]["status"] == "permission_denied"

    # Case B: turn_memory provider IS installed, but machine-config consent is absent -> permission_denied
    monkeypatch.setattr(
        "loopx.capabilities.agent_turn_recall.catalog_entry.agent_turn_recall_installed",
        lambda: True,
    )
    adopted_no_consent = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="turn_cap_2",
        turn_instance_id="managed-session.cap_2",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_no_consent is not None
    tm = adopted_no_consent["effective"]["metaDecisionOperators"]["turnMemory"]
    assert tm["active"] is False
    assert tm["status"] == "permission_denied"
    assert tm["reason"] == "turn_memory_consent_required"
    assert tm["autoPromotesTeamPreferences"] is False
    assert adopted_no_consent["turn_memory_enabled"] is False

    # Case C: even if machine-config consent exists, setting turnMemory=False suppresses turn_memory hooks (`off` parity)
    from loopx.capabilities.turn_memory.contract import Binding

    monkeypatch.setattr(
        "loopx.capabilities.turn_memory.hooks.configured_binding",
        lambda *_a, **_kw: Binding(
            env["runtime_root"], "goal-operators", "inst-001", "builder", "ext.recall", "recall", env["registry_path"]
        ),
    )
    payload_off: dict[str, Any] = {}
    attach_turn_context(
        payload_off,
        registry_path=env["registry_path"],
        goal_id="goal-operators",
        agent_id="builder",
        decision={},
        turn_instance_id="managed-session.off",
        runtime_root=env["runtime_root"],
        turn_memory_enabled=False,
    )
    assert "turn_memory" not in payload_off
    settlement_off = configured_post_settlement(
        {},
        registry_path=env["registry_path"],
        goal_id="goal-operators",
        agent_id="builder",
        runtime_root=env["runtime_root"],
        turn_memory_enabled=False,
    )
    assert settlement_off is None


def test_stagnation_selective_reset_rotates_prefix_and_arms_t_gated_retrieval(managed_operator_http_env):
    env = managed_operator_http_env
    request_json = env["request_json"]
    store = env["store"]
    sid = env["session"]["session_id"]

    status, _ = request_json(
        "POST",
        f"/api/chat/sessions/{sid}/managed-operators",
        {
            "preset": "off",
            "metaDecisionOperators": {
                "stagnationSelectiveReset": True,
                "sessionRetrievalGated": True,
            },
        },
    )
    assert status == 200

    # Record 1 advancing turn followed by 2 consecutive no-progress turns (including a local path to verify redaction).
    record_session_managed_turn_outcome(
        store=store,
        registry_path=env["registry_path"],
        session_id=sid,
        turn_id="t_good",
        turn_instance_id="managed-session.t_good",
        result={
            "todo_id": "todo_1",
            "result_kind": "validated_progress",
            "delivery_outcome": "outcome_progress",
            "summary": "Implemented verified schema v0",
        },
    )
    record_session_managed_turn_outcome(
        store=store,
        registry_path=env["registry_path"],
        session_id=sid,
        turn_id="t_fail_1",
        turn_instance_id="managed-session.t_fail_1",
        result={
            "todo_id": "todo_1",
            "result_kind": "repair_required",
            "summary": "Failed reading " + "/" + "Users/alice/secret/repo.py during test",
        },
    )
    record_session_managed_turn_outcome(
        store=store,
        registry_path=env["registry_path"],
        session_id=sid,
        turn_id="t_fail_2",
        turn_instance_id="managed-session.t_fail_2",
        result={
            "todo_id": "todo_1",
            "result_kind": "validation_failed",
            "validation": {"status": "failed", "summary": "Assertion mismatch on state"},
        },
    )

    fake_adapter = SimpleNamespace(
        session=SimpleNamespace(context_generation="gen_before", _primed_turn_prompt_mode="primed")
    )
    adopted = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="t_reset_3",
        turn_instance_id="managed-session.t_reset_3",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
        adapter=fake_adapter,
    )
    assert adopted is not None
    first_rotated_gen = fake_adapter.session.context_generation
    assert first_rotated_gen != "gen_before"
    assert fake_adapter.session._primed_turn_prompt_mode is None
    assert adopted["session_retrieval_gated_triggered"] is True
    refresh = adopted["checkpoint_context_refresh"]
    assert refresh is not None
    assert refresh["preserved_best_artifact"]["turn_id"] == "t_good"
    assert len(refresh["failed_facts"]) == 2
    assert all(("/" + "Users/") not in fact for fact in refresh["failed_facts"])

    # Same-turn re-entry (e.g. post-inline-replan primary execution) preserves refresh context without rotating twice.
    reentered = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=env["registry_path"],
        runtime_root=env["runtime_root"],
        session_id=sid,
        turn_id="t_reset_3",
        turn_instance_id="managed-session.t_reset_3",
        workspace_path=env["workspace"],
        permission_mode="workspace_write",
        local_reader=True,
        adapter=fake_adapter,
    )
    assert reentered is not None
    assert fake_adapter.session.context_generation == first_rotated_gen
    assert reentered["checkpoint_context_refresh"] == refresh

    from loopx.control_plane.hook_runtime.turn_context import (
        host_context_projection,
        project_turn_context,
    )

    turn_payload: dict[str, Any] = {"goal_id": "goal-operators", "agent_id": "builder"}
    attach_turn_context(
        turn_payload,
        registry_path=env["registry_path"],
        goal_id="goal-operators",
        agent_id="builder",
        decision={},
        turn_instance_id="managed-session.t_reset_3",
        runtime_root=env["runtime_root"],
        turn_memory_enabled=False,
        managed_operator_context=adopted,
    )
    assert turn_payload["managed_operators"]["checkpoint_context_refresh_triggered"] is True
    assert turn_payload["managed_operators"]["session_retrieval_gated_triggered"] is True
    projected_ctx = project_turn_context(turn_payload)
    host_ctx = host_context_projection(projected_ctx)
    assert "checkpoint_context_refresh" in host_ctx
    assert "session_retrieval_gated" in host_ctx


def test_goal_stride_cadence_integration_preserves_untouched_defaults():
    untouched = {"id": "g-default"}
    assert resolve_goal_managed_stride_override(untouched) == (False, None, None)
    projected_default = apply_todo_replan_cadence_machine_default(untouched, None)
    assert projected_default["execution_profile"]["replan_after_effective_turns"] == 6

    explicit_off = {"id": "g-off", "policy": {"managed_operators": {"preset": "off"}}}
    assert resolve_goal_managed_stride_override(explicit_off) == (True, None, False)
    projected_off = apply_todo_replan_cadence_machine_default(explicit_off, None)
    assert "replan_after_effective_turns" not in (projected_off.get("execution_profile") or {})

    bench_custom = {
        "id": "g-bench",
        "policy": {
            "managed_operators": {
                "preset": "long_horizon_bench",
                "strideParameters": {"replanCadenceCount": 4},
            }
        },
    }
    assert resolve_goal_managed_stride_override(bench_custom) == (True, 4, True)
    projected_bench = apply_todo_replan_cadence_machine_default(bench_custom, None)
    assert projected_bench["execution_profile"]["replan_after_effective_turns"] == 4
    assert projected_bench["execution_profile"]["yardstick_enabled"] is True


def test_live_managed_session_turn_executes_with_hot_applied_operators(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    service, session, actor, todo_id, _obs, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, "sqlite"
    )
    store, controller, *_ = steward
    sid = session["session_id"]

    # Hot-configure `long_horizon_bench` (disabling ratchetGate on non-git fixture workspace to verify custom override)
    staged = configure_session_managed_operators(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=Path(controller.coordination_runtime_root),
        session_id=sid,
        body={
            "preset": "long_horizon_bench",
            "metaDecisionOperators": {"ratchetGate": False},
        },
    )
    assert staged["state"] == "pending_next_turn"
    assert service.inspect(sid, agent_id=actor["agent_id"])["managed_operators"]["state"] == "pending_next_turn"

    # Submit a real `managed_runtime` Turn without restarting controller/daemon!
    accepted, created = service.submit(
        sid,
        agent_id=actor["agent_id"],
        operation_id="op-hot-apply-1",
        todo_id=todo_id,
    )
    assert created is True
    settled_turn = controller.wait_for_turn(
        session_id=accepted["session_id"],
        turn_id=accepted["turn_id"],
        timeout_sec=45,
    )
    assert settled_turn["status"] == "completed"
    native_res = settled_turn["response"]["native_loopx"]
    assert native_res["status"] == "committed"
    assert native_res["turn_execution_config"]["fold"]["enabled"] is True
    assert native_res["turn_execution_config"]["fold"]["high_watermark_ratio"] == 0.75
    assert native_res["managed_operators"]["adopted"] is True
    assert native_res["managed_operators"]["autoFold"]["effectiveMode"] == "long_horizon_cache_safe"
    assert len(native_res["launch_fingerprint"]["launch_fingerprint"]) == 64

    # Post-turn `native-turn` inspection reads back `effective` and matching `launch_fingerprint`!
    inspected = service.inspect(sid, agent_id=actor["agent_id"])
    assert inspected["managed_operators"]["state"] == "effective"
    assert inspected["managed_operators"]["pending_next_turn"] is None
    assert (
        inspected["launch_fingerprint"]["launch_fingerprint"]
        == native_res["launch_fingerprint"]["launch_fingerprint"]
    )


def _replace_todo_placeholder(codex_bin: Path, todo_id: str) -> None:
    source = codex_bin.read_text(encoding="utf-8")
    assert "__TODO_ID__" in source
    codex_bin.write_text(source.replace("__TODO_ID__", todo_id), encoding="utf-8")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_session_stride_cadence_triggers_replan_with_goal_precedence_and_sibling_isolation(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
):
    from loopx.agent_registry import load_goal_from_registry
    from loopx.capabilities.managed_operator_config import inspect_session_managed_operators
    from loopx.control_plane.status.autonomous_replan_projection import (
        derive_open_replan_obligation_inventory,
    )
    from loopx.control_plane.turn_driver.managed_operator_policy import (
        managed_session_stride_scope,
    )

    service, session, actor, todo_id, _obs, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider
    )
    store, controller, *_ = steward
    sid = session["session_id"]

    configure_session_managed_operators(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=Path(controller.coordination_runtime_root),
        session_id=sid,
        body={
            "preset": "long_horizon_bench",
            "metaDecisionOperators": {"ratchetGate": False, "stride": True},
            "strideParameters": {"replanCadenceCount": 1},
        },
    )

    accepted, created = service.submit(
        sid,
        agent_id=actor["agent_id"],
        operation_id=f"op-stride-cadence-{provider}-1",
        todo_id=todo_id,
    )
    assert created is True
    settled_turn = controller.wait_for_turn(
        session_id=accepted["session_id"],
        turn_id=accepted["turn_id"],
        timeout_sec=45,
    )
    assert settled_turn["status"] == "completed"
    native_res = settled_turn["response"]["native_loopx"]
    assert native_res["status"] == "committed"
    assert native_res["managed_operators"]["metaDecisionOperators"]["stride"]["replanCadenceCount"] == 1

    goal = load_goal_from_registry(controller.registry_path, actor["goal_id"])
    assert goal is not None
    session_stride = {
        "explicit": True,
        "active": True,
        "replan_cadence_count": 1,
        "yardstick_enabled": True,
    }
    runtime_root = Path(controller.coordination_runtime_root)

    # 1. With this session's replanCadenceCount=1 (explicit arg and scoped turn context), periodic_review_due triggers after 1 settled turn.
    derived_with_session = derive_open_replan_obligation_inventory(
        runtime_root=runtime_root,
        goal_id=actor["goal_id"],
        goal=goal,
        registry_path=controller.registry_path,
        session_stride=session_stride,
    )
    agent_obligation = (derived_with_session.get("autonomous_replan_obligations_by_agent") or {}).get(actor["agent_id"])
    assert agent_obligation is not None
    assert any(t.get("kind") == "periodic_review_due" and t.get("threshold") == 1 for t in agent_obligation.get("triggers", []))

    with managed_session_stride_scope(goal_id=actor["goal_id"], agent_id=actor["agent_id"], stride=session_stride):
        derived_scoped = derive_open_replan_obligation_inventory(
            runtime_root=runtime_root,
            goal_id=actor["goal_id"],
            goal=goal,
            registry_path=controller.registry_path,
        )
    scoped_obligation = (derived_scoped.get("autonomous_replan_obligations_by_agent") or {}).get(actor["agent_id"])
    assert scoped_obligation is not None
    assert any(t.get("kind") == "periodic_review_due" and t.get("threshold") == 1 for t in scoped_obligation.get("triggers", []))

    # 2. Sibling session isolation: a sibling session with no override (or a different scoped agent) still uses default cadence (6) and does not trigger after 1 turn.
    from loopx.control_plane.turn_driver.managed_operator_policy import managed_session_stride_scope

    derived_sibling = derive_open_replan_obligation_inventory(
        runtime_root=runtime_root,
        goal_id=actor["goal_id"],
        goal=goal,
        registry_path=controller.registry_path,
    )
    sibling_obligation = (derived_sibling.get("autonomous_replan_obligations_by_agent") or {}).get(actor["agent_id"])
    assert not (
        sibling_obligation
        and any(t.get("kind") == "periodic_review_due" for t in sibling_obligation.get("triggers", []))
    )

    with managed_session_stride_scope(
        goal_id=actor["goal_id"],
        agent_id="other-sibling-agent",
        stride=session_stride,
    ):
        derived_other_agent = derive_open_replan_obligation_inventory(
            runtime_root=runtime_root,
            goal_id=actor["goal_id"],
            goal=goal,
            registry_path=controller.registry_path,
        )
    other_agent_obligation = (derived_other_agent.get("autonomous_replan_obligations_by_agent") or {}).get(actor["agent_id"])
    assert not (
        other_agent_obligation
        and any(t.get("kind") == "periodic_review_due" for t in other_agent_obligation.get("triggers", []))
    )
    goal_level_obligation = derived_other_agent.get("autonomous_replan_obligation")
    assert not (
        goal_level_obligation
        and any(t.get("kind") == "periodic_review_due" for t in goal_level_obligation.get("triggers", []))
    )

    # 3. Goal explicit execution_profile precedence: explicit Goal cadence (6) wins over session override (1) and readback stays truthful.
    goal_pinned_6 = {**goal, "execution_profile": {"replan_after_effective_turns": 6}}
    derived_goal_pinned = derive_open_replan_obligation_inventory(
        runtime_root=runtime_root,
        goal_id=actor["goal_id"],
        goal=goal_pinned_6,
        registry_path=controller.registry_path,
        session_stride=session_stride,
    )
    pinned_obligation = (derived_goal_pinned.get("autonomous_replan_obligations_by_agent") or {}).get(actor["agent_id"])
    assert not (
        pinned_obligation
        and any(t.get("kind") == "periodic_review_due" for t in pinned_obligation.get("triggers", []))
    )

    mutate_project_registry(
        controller.registry_path,
        operation="pin_goal_replan_cadence",
        reducer=lambda reg: next(g for g in reg["goals"] if g["id"] == actor["goal_id"]).setdefault(
            "execution_profile", {}
        ).__setitem__("replan_after_effective_turns", 6),
    )
    pinned_inspect = inspect_session_managed_operators(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=runtime_root,
        session_id=sid,
        include_catalog=False,
    )
    assert pinned_inspect["effective"]["metaDecisionOperators"]["stride"]["replanCadenceCount"] == 6
    assert pinned_inspect["effective"]["metaDecisionOperators"]["stride"]["reason"] == "goal_execution_profile_precedence"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("result_kind", ["validated_progress", "replan_required"])
def test_live_managed_outcome_gap_vs_progress_drives_retrieval_gate_and_refresh_preservation(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    result_kind: str,
):
    from loopx.capabilities.managed_operator_config import read_session_managed_operator_record

    # Submit a real managed turn whose host reports validated_progress or replan_required with outcome_gap (blocked).
    gap_candidate = {
        "result_kind": result_kind,
        "classification": "blocked_gap_probe",
        "summary": "Blocked by external prerequisite during real managed turn.",
        "next_action": "Await prerequisite verification.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_gap",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Blocked on the same route.",
        "progress_observation_json": json.dumps({
            "schema_version": "typed_progress_observation_v0",
            "result_class": "blocked",
            "work_item_id": "__TODO_ID__",
            "blocker_id": "blocked:external-prereq",
            "evidence_ids": ["evidence:gap-probe-1"],
        }),
        "work_evidence": ["Observed unmet external prerequisite in managed turn"],
        "validation_evidence": ["Verified blocked gap payload through real managed execution"],
    }
    service, session, actor, todo_id, obs, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, candidate=gap_candidate
    )
    store, controller, *_ = steward
    sid = session["session_id"]
    runtime_root = Path(controller.coordination_runtime_root)
    _replace_todo_placeholder(Path(controller.codex_bin), todo_id)
    if sid in controller.adapters:
        controller.adapters.pop(sid).close_session()

    configure_session_managed_operators(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=runtime_root,
        session_id=sid,
        body={
            "preset": "long_horizon_bench",
            "metaDecisionOperators": {
                "ratchetGate": False,
                "stagnationSelectiveReset": True,
                "sessionRetrievalGated": True,
            },
            "stagnationParameters": {"noProgressTurnThreshold": 2},
        },
    )

    accepted, created = service.submit(
        sid,
        agent_id=actor["agent_id"],
        operation_id=f"op-gap-probe-{provider}-{result_kind}-1",
        todo_id=todo_id,
    )
    assert created is True
    settled = controller.wait_for_turn(
        session_id=accepted["session_id"],
        turn_id=accepted["turn_id"],
        timeout_sec=45,
    )
    assert settled["status"] == "completed"
    native_res = settled["response"]["native_loopx"]
    assert native_res["status"] == "committed", native_res
    assert native_res["result_kind"] == result_kind
    assert native_res["delivery_outcome"] == "outcome_gap"
    assert native_res["todo_id"] == todo_id

    # Persisted sidecar history carries verified result_kind + delivery_outcome + todo_id; first gap opens T_gated and counts stall=1 without refreshing yet.
    record = read_session_managed_operator_record(
        store._session_dir(sid),
        store.load_session(sid),
        current_goal_instance_id=session.get("goal_instance_id"),
    )
    assert record["recent_turns"][-1]["result_kind"] == result_kind
    assert record["recent_turns"][-1]["delivery_outcome"] == "outcome_gap"
    assert record["recent_turns"][-1]["todo_id"] == todo_id

    inspected = service.inspect(sid, agent_id=actor["agent_id"])
    eff_ops = inspected["managed_operators"]["effective"]["metaDecisionOperators"]
    assert eff_ops["sessionRetrievalGated"]["gateTriggered"] is True
    assert eff_ops["stagnationSelectiveReset"]["consecutiveNoProgressTurns"] == 1
    assert eff_ops["stagnationSelectiveReset"]["resetTriggeredOnTurn"] is False

    # A second consecutive blocked outcome_gap of the same result_kind hits threshold=2, triggers selective refresh, and NEVER promotes the gap turn into preserved_best_artifact.
    record_session_managed_turn_outcome(
        store=store,
        registry_path=controller.registry_path,
        session_id=sid,
        turn_id="t_gap_second_consecutive",
        turn_instance_id="managed-session.t_gap_second_consecutive",
        result={
            "todo_id": todo_id,
            "result_kind": result_kind,
            "delivery_outcome": "outcome_gap",
            "validation": {"status": "passed", "summary": f"Second consecutive {result_kind} outcome_gap"},
        },
    )
    adopted_after_gap = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=runtime_root,
        session_id=sid,
        turn_id="t_gap_refresh",
        turn_instance_id="managed-session.t_gap_refresh",
        workspace_path=obs.parent,
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_after_gap is not None
    refresh = adopted_after_gap["checkpoint_context_refresh"]
    assert refresh is not None
    assert refresh["consecutive_no_progress_turns"] == 2
    assert refresh["preserved_best_artifact"] is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("result_kind", ["validated_progress", "replan_required"])
def test_live_managed_outcome_progress_control_keeps_gate_closed_and_preserves_artifact(
    steward,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    result_kind: str,
):
    progress_candidate: dict[str, Any] = {
        "result_kind": result_kind,
        "classification": "advancing_progress_control",
        "summary": "Delivered verified progress slice on managed turn.",
        "next_action": "Continue next slice.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "work_evidence": ["Delivered verified progress slice"],
        "validation_evidence": ["Independent validator passed"],
    }
    if result_kind == "replan_required":
        progress_candidate["path_delta_mode"] = "material_replan"
        progress_candidate["agent_vision_json"] = json.dumps({
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "vision_patch_proposed",
            "vision_patch": {
                "last_patch_summary": "Delivered verified slice and refined follow-up route.",
            },
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": "replan",
                "prior_assumption": "Single-pass delivery covers next slice.",
                "observed_reality": "Verified current slice and switched route for follow-up.",
                "retained": ["Keep verified slice artifact"],
                "changed": ["Refine next slice route after verified delivery"],
                "stopped": [],
            },
        })
    else:
        progress_candidate["path_delta_mode"] = "unchanged"
        progress_candidate["vision_unchanged_reason"] = "Advancing along current route."
    service, session, actor, todo_id, obs, _capture = managed_fixture(
        steward,
        tmp_path,
        monkeypatch,
        provider,
        validator=(result_kind == "replan_required"),
        candidate=progress_candidate,
    )
    store, controller, *_ = steward
    sid = session["session_id"]
    runtime_root = Path(controller.coordination_runtime_root)

    configure_session_managed_operators(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=runtime_root,
        session_id=sid,
        body={
            "preset": "long_horizon_bench",
            "metaDecisionOperators": {
                "ratchetGate": False,
                "stagnationSelectiveReset": True,
                "sessionRetrievalGated": True,
            },
            "stagnationParameters": {"noProgressTurnThreshold": 2},
        },
    )

    accepted, created = service.submit(
        sid,
        agent_id=actor["agent_id"],
        operation_id=f"op-progress-ctrl-{provider}-{result_kind}-1",
        todo_id=todo_id,
    )
    assert created is True
    settled = controller.wait_for_turn(
        session_id=accepted["session_id"],
        turn_id=accepted["turn_id"],
        timeout_sec=45,
    )
    assert settled["status"] == "completed"
    native_res = settled["response"]["native_loopx"]
    assert native_res["status"] == "committed", native_res
    assert native_res["result_kind"] == result_kind
    assert native_res["delivery_outcome"] == "outcome_progress"
    assert native_res["todo_id"] == todo_id

    inspected = service.inspect(sid, agent_id=actor["agent_id"])
    eff_ops = inspected["managed_operators"]["effective"]["metaDecisionOperators"]
    assert eff_ops["sessionRetrievalGated"]["gateTriggered"] is False
    assert eff_ops["stagnationSelectiveReset"]["consecutiveNoProgressTurns"] == 0

    # After 2 subsequent failures, selective refresh preserves this verified advancing turn as preserved_best_artifact.
    for idx in (1, 2):
        record_session_managed_turn_outcome(
            store=store,
            registry_path=controller.registry_path,
            session_id=sid,
            turn_id=f"t_prog_repair_{idx}",
            turn_instance_id=f"managed-session.t_prog_repair_{idx}",
            result={
                "todo_id": todo_id,
                "result_kind": "repair_required",
                "delivery_outcome": "outcome_gap",
                "validation": {"status": "failed", "summary": f"Follow-up repair {idx}"},
            },
        )
    adopted_after_prog = adopt_session_managed_operators_for_turn(
        store=store,
        registry_path=controller.registry_path,
        runtime_root=runtime_root,
        session_id=sid,
        turn_id="t_prog_refresh",
        turn_instance_id="managed-session.t_prog_refresh",
        workspace_path=obs.parent,
        permission_mode="workspace_write",
        local_reader=True,
    )
    assert adopted_after_prog is not None
    refresh = adopted_after_prog["checkpoint_context_refresh"]
    assert refresh is not None
    assert refresh["preserved_best_artifact"] is not None
    assert refresh["preserved_best_artifact"]["todo_id"] == todo_id
