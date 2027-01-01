"""End-to-end File and SQLite managed continuation tests via loop_controller."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.control_plane.canonical_authority_fixture import run_json_cli_inprocess
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors, pump_steward_monitors
from test_original_task_entry import (
    cart_host as cart_host,
    create_cart,
    environment as environment,
)


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", [
    "bound-contract", "legacy-contract", "persistent-contract",
    "delayed", "delayed-choice", "delayed-auth", "delayed-auth-choice", "plain-quota", "observed-quota", "repeated-quota",
    "selected-quota", "reserved-quota", "reserved-contract", "selected-contract", "selected-timeout", "rejected-retry", "retry-contract",
    "single", "repaired", "alternate", "peer-log", "ambiguous", "stale", "selection-race", "retained", "independent", "new-wait", "manual", "resume-choice", "resume-one",
    "choose-after-wait", "choose-after-limit", "recovered-limit", "choose-after-gate", "all-waits", "single-after-wait", "single-after-gate",
    "selection-gap", "selection-gap-intervening", "legacy-choice-gate", "resume-changed", "resume-reselected", "resume-agent",
])
def test_real_idle_advance_chains_validated_progress_across_file_and_sqlite(
    environment, cart_host, storage_provider, monkeypatch, mode
):
    """The next idle tick chains .progress.1 without waiting for the 60-second watch poll."""
    import json

    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, _capture, project, runtime = cart_host
    reserved = mode.startswith("reserved-")
    mode = mode.replace("reserved-", "selected-")
    agent_chosen = mode == "resume-agent"
    if agent_chosen:
        mode = "resume-choice"
    reselected = mode == "resume-reselected"
    changed = reselected or mode == "resume-changed"
    if changed:
        mode = "resume-choice"
    legacy_gate = mode == "legacy-choice-gate"
    if legacy_gate:
        mode = "single-after-gate"
    delayed = mode in ("delayed", "delayed-choice", "delayed-auth", "delayed-auth-choice")
    preparation_error = "model_auth_unavailable" if mode in ("delayed-auth", "delayed-auth-choice") else "resume_failed"
    if delayed:
        mode = "alternate" if mode.endswith("-choice") else "single"
    plain = mode == "plain-quota"
    if plain:
        mode = "observed-quota"
    bound_contract = mode in ("bound-contract", "legacy-contract", "persistent-contract")
    single = bound_contract or mode in ("observed-quota", "repeated-quota", "single", "resume-one", "repaired")
    waited = mode in ("resume-one", "resume-choice", "choose-after-wait")
    selection_gap = mode in ("selection-gap", "selection-gap-intervening")
    resume = waited or mode == "repaired" or selection_gap
    extra = () if single else ("Verify the free shipping threshold.",)
    if changed or mode in ("retained", "independent", "new-wait", "manual"):
        extra += ("Verify discounts with two line items.",)
    if mode in ("choose-after-wait", "choose-after-limit", "recovered-limit", "choose-after-gate", "all-waits"):
        extra += ("Verify the same cart with a coupon.",)
    if mode == "independent":
        extra += ("Verify the rounding rule.",)
    _, ids, _ = create_cart(cart_host, extra_todos=extra)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    # An idle tick between session creation and enable must not cost the first minute.
    assert not pump_managed_session_monitors(controller)
    assert f"session.{sid}" in controller._steward_monitor_next_check
    assert request(f"/api/chat/sessions/{sid}/native-turn", {"agent_id": "codex", "continue_goal": True})[0] == 200
    code, approved = run_json_cli_inprocess(
        "configure-goal", "--goal-id", "cart-repair", "--write-scope", "**",
        "--boundary-authority-scope", "**", "--boundary-authority-source", "owner-approved-exercise",
        "--boundary-authority-decision-id", "cart-workspace", "--execute",
        registry_path=controller.registry_path, runtime_root=runtime,
    )
    assert code == 0 and approved["ok"], approved

    def cadence(*args):
        code, result = run_json_cli_inprocess(
            "automation-cadence", "--goal-id", "cart-repair", "--agent-id", "codex", *args,
            registry_path=controller.registry_path, runtime_root=runtime,
        )
        assert code == 0 and result["ok"], result
        return result

    if reserved:
        cadence("--min-interval-minutes", "120", "--expected-revision", "0", "--owner-reference", "owner", "--execute")

    todo_id = ids["todo_ids"][0]
    cart_path = project / "cart.py"
    cart_path.write_text(
        cart_path.read_text(encoding="utf-8").replace(
            "    if subtotal > 10_000:", "    if not prices or subtotal >= 10_000:"
        ),
        encoding="utf-8",
    )
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    progress = json.dumps(
        {
            "result_kind": "validated_progress",
            "classification": "implementation",
            "summary": "Verified incremental cart progress.",
            "recommended_action": "Continue next incremental check.",
            "next_action": "Continue next incremental check.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(
                {
                    "schema_version": "goal_vision_replan_contract_v0",
                    "state": "vision_patch_proposed",
                    "vision_patch": {
                        "vision_summary": "Incremental cart repair progress verified.",
                        "acceptance_summary": "Checks pass on current increment; follow-up remains.",
                    },
                    "path_delta": {
                        "schema_version": "goal_path_delta_v0",
                        "outcome": "continue",
                        "prior_assumption": "Cart repair needs incremental verification.",
                        "observed_reality": "Checks pass on current increment.",
                        "retained": ["Continue bounded cart verification"],
                        "evidence_refs": ["cart.py"],
                    },
                }
            ),
            "work_evidence": ["cart.py"],
            "validation_evidence": ["checks.py passed"],
        }
    )

    choices = [ids["todo_ids"][-1], todo_id]
    if mode == "choose-after-gate":
        choices.insert(0, ids["todo_ids"][1])
    dispatches = []
    offers = []
    if resume:
        choices.append(choices[0])
    if mode in ("retained", "independent", "new-wait", "manual"):
        from loopx.capabilities.native_chat.steward_commands import native_agent_todos
        from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id

        actor = {"schema_version": "loopx_managed_session_actor_v0", "agent_id": "codex",
                 "goal_id": "cart-repair", "session_id": sid}
        retained_id = ids["todo_ids"][2]
        row = next(t for t in native_agent_todos(controller, actor) if t["todo_id"] == retained_id)
        prior = controller.store.accept_managed_turn(
            sid, client_turn_id="managed." + advancement_turn_id(row), message="Wait for inventory.",
            display_message="Wait for inventory.", origin="native_loopx", loopx_execution=True,
            loopx_request={"actor": actor, "todo_id": retained_id},
        )
        controller.store.update_turn(sid, prior.turn["turn_id"], status="completed")
        controller.store.update_session(sid, active_turn_id=None)
        if mode == "manual":
            choices[0] = ids["todo_ids"][1]
        if mode == "new-wait":
            # Simulate the retained attempt first becoming visible during observation.
            lookup = controller.store.turn_for_client

            def visible_after_choice(session_id, client_turn_id):
                if not dispatches and client_turn_id == prior.turn["client_turn_id"]:
                    return None
                return lookup(session_id, client_turn_id)

            monkeypatch.setattr(controller.store, "turn_for_client", visible_after_choice)

    def complete_sibling(sibling, selected):
        from loopx.capabilities.native_chat.steward_commands import native_command
        from loopx.todos import complete_goal_todo

        target = ["--goal-id", "cart-repair", "--todo-id", sibling]
        native_command(controller, ["todo", "claim", *target, "--agent-id", "codex", "--claimed-by", "codex"])
        lease = native_command(controller, ["task-lease", "inspect", *target])["lease"]
        complete_goal_todo(
            task_lease_idempotency_key=lease["idempotency_key"], task_lease_expected_version=lease["version"],
            successor_todo_ids=[selected], registry_path=controller.registry_path, runtime_root_arg=str(runtime),
            goal_id="cart-repair", todo_id=sibling, agent_id="codex", evidence="The subtotal passed separately.",
        )

    if not plain and mode in ("observed-quota", "repeated-quota", "rejected-retry"):
        from loopx.capabilities import turn_start

        attach = turn_start.attach_turn_start_effects

        def observe(payload, dispatch):
            if payload.get("error_code") == ("quota_exhausted" if single else "action_selection_required"):
                row = {"schema_version": "loopx_turn_start_capability_hook_result_v0", "phase": "turn_start",
                       "status": "observed", "local_private_state_mutated": True, "external_writes_performed": False,
                       "readback": {"ok": True, "state_written": True, "todo_write_performed": False}}
                dispatch = {**dispatch, "results": [*dispatch["results"], row],
                            "registered_count": dispatch["registered_count"] + 1, "invoked_count": dispatch["invoked_count"] + 1}
            attach(payload, dispatch)

        monkeypatch.setattr(turn_start, "attach_turn_start_effects", observe)

    wait_detail = "The cart has no verified subtotal. " * 15 + "Do not submit the order."
    corrections = []

    def answer(adapter, prompt, sink, policy, **kwargs):
        with adapter.session._launch_guard():
            dispatches.append((adapter.upstream_thread_id, policy["type"]))
        if policy["type"] == "workspaceWrite":
            if bound_contract:
                assert "A rejected reply does not undo work" in prompt
            if mode == "selected-timeout" and len(dispatches) == 2:
                raise TimeoutError("Worker timed out")
            writes = sum(s == "workspaceWrite" for _, s in dispatches)
            if (bound_contract and (mode == "persistent-contract" or writes <= (2 if mode == "legacy-contract" else 1))
                    or (mode, len(dispatches)) in (("selected-contract", 2), ("retry-contract", 4))):
                invalid = json.loads(progress)
                invalid.pop("agent_vision_json")
                invalid["vision_unchanged_reason"] = "x" * 241
                return {"message": json.dumps(invalid)}
            if ((mode in ("selected-quota", "rejected-retry", "retry-contract") and len(dispatches) == 2)
                    or (mode == "observed-quota" and len(dispatches) == 1)
                    or (mode == "repeated-quota" and len(dispatches) <= 2)):
                from loopx.hosts.errors import CodexChatAgentError

                raise CodexChatAgentError("Individual quota reached. Resets in 2h0m0s.", gate=None, error_code="quota_exhausted")
            if (reselected and sum(scope == "workspaceWrite" for _, scope in dispatches) == 5
                    or mode == "single-after-gate") or (
                mode == "choose-after-gate" and sum(scope == "workspaceWrite" for _, scope in dispatches) == 2
            ):
                return {"message": json.dumps({"result_kind": "user_action_required", "classification": "missing_input",
                    "summary": "Coupon terms unavailable.", "next_action": "Supply the coupon terms."})}
            if mode == "all-waits":
                answer = {"result_kind": "wait", "next_action": "Resume when a verified subtotal arrives."}
                if sum(scope == "workspaceWrite" for _, scope in dispatches) == 1:
                    assert "optional for wait" in prompt and "reason and resume condition" in prompt
                    answer["summary"] = wait_detail
                return {"message": json.dumps(answer)}
            if mode == "single-after-wait" or waited and sum(scope == "workspaceWrite" for _, scope in dispatches) == 1:
                return {"message": json.dumps({"result_kind": "wait", "classification": "observation",
                    "summary": "Waiting for a verified subtotal.", "next_action": "Check the subtotal."})}
            return {"message": progress}
        if (bound_contract or mode in ("selected-contract", "retry-contract")) and "host_result_contract validation" in prompt:
            # The optional in-Turn correction is unavailable. It must not be
            # mistaken for another selection or another writable dispatch.
            corrections.append(policy["type"])
            raise OSError("read-only correction unavailable")
        assert "action_portfolio" in prompt and "planning_horizon" in prompt
        if mode in ("retained", "independent", "manual"):
            assert "automatic_todo_ids" in prompt
            data = json.loads(prompt.split("\n", 1)[1])
            assert set(data["automatic_todo_ids"]) == set(ids["todo_ids"]) - {retained_id}
            offers.append({item["todo_id"]: item["text"] for item in data["action_portfolio"]["suggested_actions"]})
            assert retained_id not in offers[-1]
        index = sum(scope == "readOnly" for _, scope in dispatches) - 1
        # The explicit Turn selects the same Todo as the failed first admission.
        chosen = choices[max(0, index - 1) if selection_gap or agent_chosen else index]
        if mode == "rejected-retry" and index == 1:
            return {"message": "{}"}
        if mode == "ambiguous":
            return {"message": '{"todo_id":"%s","todo_id":"%s"}' % tuple(choices)}
        if mode == "stale":
            from loopx.capabilities.native_chat.steward_commands import native_command
            from loopx.todos import complete_goal_todo

            target = ["--goal-id", "cart-repair", "--todo-id", chosen]
            native_command(controller, ["todo", "claim", *target, "--agent-id", "codex", "--claimed-by", "codex"])
            held = native_command(controller, ["task-lease", "inspect", *target])["lease"]
            complete_goal_todo(
                task_lease_idempotency_key=held["idempotency_key"], task_lease_expected_version=held["version"],
                successor_todo_ids=[todo_id],
                registry_path=controller.registry_path, runtime_root_arg=str(runtime),
                goal_id="cart-repair", todo_id=chosen, agent_id="codex", evidence="Completed by the other client.",
            )
        return {"message": json.dumps({"todo_id": chosen})}

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", answer)

    if mode == "peer-log":
        from loopx.control_plane import effect_runtime
        from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path

        send = effect_runtime.effect_runtime_request
        observations = []

        def race(method, params, **kwargs):
            if method == "todo.quota_planning.project" and dispatches and dispatches[-1][1] == "readOnly":
                # Every guarded read after selection races a real, unrelated append.
                # Retrying the whole read cannot reach the writable dispatch.
                observations.append(len(dispatches))
                append_rollout_event(rollout_event_log_path(runtime, "cart-repair"), build_rollout_event(
                    goal_id="cart-repair", agent_id="peer", event_kind="evidence_log_read",
                    status="completed", summary=f"Independent observation {len(observations)}.",
                ))
            return send(method, params, **kwargs)

        monkeypatch.setattr(effect_runtime, "effect_runtime_request", race)

    if mode == "selection-race":
        from loopx.cli_commands import turn_action_selection
        from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

        original_read = turn_action_selection.resolve_turn_read

        def lose_snapshot(read_owner):
            if len(dispatches) == 1:
                raise StaleCanonicalQuotaSourceError("Concurrent update after selection")
            return original_read(read_owner)

        monkeypatch.setattr(turn_action_selection, "resolve_turn_read", lose_snapshot)

    if mode == "manual":
        status, accepted = request(f"/api/chat/sessions/{sid}/native-turn", {"agent_id": "codex", "operation_id": "manual"})
        assert status == 202
        done = controller.wait_for_turn(session_id=sid, turn_id=accepted["turn"]["turn_id"], timeout_sec=20)
        result = done["response"]["native_loopx"]
        assert result["receipt"]["lineage"]["todo_id"] == choices[0] != retained_id
        assert result["effects"]["quota_spent"] is True
        endpoint = f"/api/chat/sessions/{sid}/native-turn"
        status, again = request(endpoint, {"agent_id": "codex", "operation_id": "manual"})
        assert status == 202 and not again["created"] and again["turn"]["turn_id"] == done["turn_id"]
        status, inspected = request(endpoint + "?agent_id=codex&operation_id=manual")
        assert status == 200 and inspected["turn"]["turn_id"] == done["turn_id"]
        assert "_managed_wake_id" not in again["turn"]
        return

    # Launch through the same idle-session path as the service.
    if selection_gap:
        from loopx.control_plane.turn_driver import host_candidate

        if mode == "selection-gap":
            # Start with a persisted pre-cutover opening for the legacy
            # compaction case below. All successors use the current path.
            from loopx.chat import coordination

            prepare = coordination.prepare_turn_context

            def historical_opening(controller, adapter, session, turn_id, event_sink, **kwargs):
                monkeypatch.setattr(coordination, "prepare_turn_context", prepare)
                event_sink("agent.phase", {"phase": "manager_context"})
                controller.store.append_event(sid, turn_id, kind="manager.context", payload={})
                return adapter, {}

            monkeypatch.setattr(coordination, "prepare_turn_context", historical_opening)

        assemble = host_candidate._assemble_loopx_turn_host_request

        def unavailable_route(plan):
            # The choice completed, but admission changed before the work host started.
            monkeypatch.setattr(host_candidate, "_assemble_loopx_turn_host_request", assemble)
            return assemble({**plan, "route": {**plan["route"], "would_invoke_host": False}})

        monkeypatch.setattr(host_candidate, "_assemble_loopx_turn_host_request", unavailable_route)
    if mode == "repaired" or delayed:
        from loopx.capabilities.native_chat import steward_monitor_turns
        from loopx.hosts.errors import CodexChatAgentError

        # Fail both preparations before any host turn. No immediate third attempt.
        rejected = []
        monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)

        def unavailable(*args, accepted_turn_id, **kwargs):
            rejected.append(accepted_turn_id)
            raise CodexChatAgentError("session unavailable", error_code=preparation_error, gate=None)

        with monkeypatch.context() as patch:
            patch.setattr(controller, "_ensure_adapter_locked", unavailable)
            for _ in range(2):
                controller._steward_monitor_next_check.clear()
                assert not pump_managed_session_monitors(controller)
        first, retry = (controller.store.load_turn(sid, key) for key in rejected)
        assert retry["client_turn_id"] == first["client_turn_id"] + ".precommit-retry"
        assert all(t["status"] == "failed" and not t["response"] for t in (first, retry))
        assert dispatches == []
        if delayed:
            from datetime import datetime
            from loopx.capabilities.native_chat import managed_retry

            due = int(datetime.fromisoformat(retry["completed_at"]).timestamp() * 1000) + 120_000
            now = due - 1
            monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: now * 1_000_000))
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            assert dispatches == []
            now = due
            # Missing event history or a nonmatching tail cannot open another attempt.
            for method, value in (("recovery_events", []), ("previous_reply_turns", iter(()))):
                with monkeypatch.context() as patch:
                    patch.setattr(controller.store, method, lambda *a, **kw: value)
                    controller._steward_monitor_next_check.clear()
                    assert not pump_managed_session_monitors(controller)
            failures = [first, retry]
            if not single:
                # Another cold start remains on the same backoff sequence.
                with monkeypatch.context() as patch:
                    patch.setattr(controller, "_ensure_adapter_locked", unavailable)
                    controller._steward_monitor_next_check.clear()
                    assert not pump_managed_session_monitors(controller)
                third = controller.store.load_turn(sid, rejected[2])
                assert third["client_turn_id"] == first["client_turn_id"] + ".quota-retry.1"
                failures.append(third)
                now = int(datetime.fromisoformat(third["completed_at"]).timestamp() * 1000) + 240_000
            controller._steward_monitor_next_check.clear()
            first, = pump_managed_session_monitors(controller)
            assert first["client_turn_id"] == failures[0]["client_turn_id"] + (".quota-retry.1" if single else ".quota-retry.2")
            assert all(controller.store.load_turn(sid, t["turn_id"]) == t for t in failures)
    elif mode == "recovered-limit":
        from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
        from loopx.control_plane.quota import spend_commit

        # Commit the first charge, then interrupt both its response and its
        # immediate verification. The idle worker must recover it from Quota.
        commit = spend_commit.effect_runtime_result

        def interrupt(method, payload, **kwargs):
            if method != "quota.spend.commit" or payload.get("execute") is not True:
                return commit(method, payload, **kwargs)
            if payload.get("operation") == "verify_committed":
                raise OSError("verification temporarily unavailable")
            commit(method, payload, **kwargs)
            raise EffectRuntimeResponseAmbiguous(method, timeout=10)

        with monkeypatch.context() as patch:
            patch.setattr(spend_commit, "effect_runtime_result", interrupt)
            first, = pump_managed_session_monitors(controller)
            controller.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=30)
    elif legacy_gate:
        # Simulate the original submitter before Chat persisted provenance.
        submit = controller.store.accept_managed_turn

        def historical_submit(*args, **kwargs):
            kwargs.pop("automatic_continuation", None)
            return submit(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(controller.store, "accept_managed_turn", historical_submit)
            first, = pump_managed_session_monitors(controller)
        assert "_automatic_continuation" not in first
    else:
        first, = pump_managed_session_monitors(controller)
    expected_bound = todo_id if single else None
    assert first["loopx_request"]["todo_id"] == expected_bound
    first_done = controller.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=20)
    if mode == "selection-race":
        failed = first_done["response"]["native_loopx"]
        assert failed["error_code"] == "quota_canonical_source_changed"
        assert "重选" in first_done["response"]["message"]
        assert failed["agent_selection"]["todo_id"] == choices[0]
        assert failed["effects"] == dict(host_invoked=True, state_written=False,
                                         quota_spent=False, scheduler_acknowledged=False)
        assert not list((runtime / "goals/cart-repair/turns").glob("*.json"))
        monkeypatch.setattr(turn_action_selection, "resolve_turn_read", original_read)
        retry, = pump_managed_session_monitors(controller)
        assert retry["client_turn_id"] == first["client_turn_id"] + ".precommit-retry"
        assert retry["loopx_request"]["advancement_choices"] == first["loopx_request"]["advancement_choices"]
        done = controller.wait_for_turn(session_id=sid, turn_id=retry["turn_id"], timeout_sec=20)
        result = done["response"]["native_loopx"]
        assert result["receipt"]["lineage"]["todo_id"] == choices[1] != choices[0]
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
        assert [scope for _, scope in dispatches] == ["readOnly", "readOnly", "workspaceWrite"]
        return
    if mode == "independent":
        # A retained third attempt must leave space for the fourth sibling.
        assert set(offers[0]) == set(ids["todo_ids"]) - {retained_id}, offers
        assert "rounding rule" in offers[0][choices[0]]
    if bound_contract:
        from datetime import datetime

        from loopx.capabilities.native_chat import managed_goal_continuation, managed_retry, steward_monitor_turns

        def wake():
            controller._steward_monitor_next_check.clear()
            return pump_managed_session_monitors(controller)

        def after(turn):
            failed = turn["response"]["native_loopx"]
            assert failed["validation_stage"] == "host_result_contract" and failed["quota_slot_spend_count"] == 0
            return int(datetime.fromisoformat(turn["completed_at"]).timestamp() * 1000) + 60_000

        def finish(turn):
            return controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=30)

        now = after(first_done)
        clock = SimpleNamespace(time_ns=lambda: now * 1_000_000, time=lambda: now / 1000)
        for module in (managed_retry, managed_goal_continuation, steward_monitor_turns):
            monkeypatch.setattr(module, "time", clock)
        if mode == "legacy-contract":
            # Persist the second attempt made by the old idle pump.
            with monkeypatch.context() as patch:
                patch.setattr(steward_monitor_turns, "_is_precommit_retryable_advancement_turn", lambda *_a, **_k: True)
                retry, = wake()
            assert retry["client_turn_id"] == first["client_turn_id"] + ".precommit-retry"
            now = after(finish(retry))
        now -= 1
        assert not wake()
        now += 1
        fresh, = wake()
        assert fresh["loopx_request"]["todo_id"] == todo_id
        assert fresh["client_turn_id"] == first["client_turn_id"] + ".progress.1"
        done = finish(fresh)
        if mode == "persistent-contract":
            now = after(done) + 3_600_000
            assert not wake()
            assert sum(s == "workspaceWrite" for _, s in dispatches) == 2
        else:
            result = done["response"]["native_loopx"]
            assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
            assert result["receipt"]["turn_key"] != first_done["response"]["native_loopx"]["receipt"]["turn_key"]
            later, = wake()
            assert later["client_turn_id"] == first["client_turn_id"] + ".progress.2"
            assert finish(later)["response"]["native_loopx"]["result_kind"] == "validated_progress"
        return
    if mode in ("rejected-retry", "retry-contract"):
        choices.append(choices[0])
        _check_choice_retry(controller, first_done, dispatches, monkeypatch, mode)
        return
    if mode in ("observed-quota", "repeated-quota", "selected-quota", "selected-contract", "selected-timeout"):
        from datetime import datetime

        from loopx.capabilities.native_chat import managed_goal_continuation, managed_retry
        from loopx.capabilities.native_chat.managed_history import managed_history

        failed = first_done["response"]["native_loopx"]
        assert failed["quota_slot_spend_count"] == 0
        if mode == "selected-contract":
            assert failed["validation_stage"] == "host_result_contract"
            assert "vision_unchanged_reason exceeds" in failed["reason"]
        elif mode == "selected-timeout":
            assert failed["host_failure"]["kind"] == "executor_timeout"
        else:
            assert failed["error_code"] == "quota_exhausted"
        selected = ids["todo_ids"][-1]
        assert failed["receipt"]["lineage"]["todo_id"] == selected
        if single:
            assert failed["effects"]["state_written"] is (not plain)
        else:
            complete_sibling(ids["todo_ids"][0], selected)
        if reserved:
            assert failed["admission"]["reserved"] and failed["effects"]["state_written"] is True
            held = cadence()
            assert held["eligibility"]["eligible_now"] is False
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            cadence("--min-interval-minutes", "0", "--expected-revision", str(held["configuration_revision"]),
                    "--owner-reference", "owner", "--approve-reduction", "--execute")
        quota = mode in ("observed-quota", "repeated-quota", "selected-quota")
        delay = 7_200_000 if quota else 60_000
        due = int(datetime.fromisoformat(first_done["completed_at"]).timestamp() * 1000) + delay
        assert managed_retry.quota_cooldown_due_ms(first_done) == (due if quota else None)
        now = due - 1
        clock = SimpleNamespace(time_ns=lambda: now * 1_000_000)
        monkeypatch.setattr(managed_retry, "time", clock)
        monkeypatch.setattr(managed_goal_continuation, "time", clock)
        controller._steward_monitor_next_check.clear()
        assert not pump_managed_session_monitors(controller)
        now = due
        controller._steward_monitor_next_check.clear()
        fresh, = pump_managed_session_monitors(controller)
        assert fresh["loopx_request"]["todo_id"] == selected
        expected = (first["client_turn_id"] + ".precommit-retry" if single else
                    "managed." + first["loopx_request"]["advancement_choices"][selected])
        assert fresh["client_turn_id"] == expected
        done = controller.wait_for_turn(session_id=sid, turn_id=fresh["turn_id"], timeout_sec=20)
        if mode == "repeated-quota":
            # The hook saved an observation, but no work was committed. The
            # second refusal belongs to the same task and its own reset window.
            refusal = done["response"]["native_loopx"]
            assert refusal["error_code"] == "quota_exhausted"
            assert refusal["quota_slot_spend_count"] == 0 and refusal["effects"]["state_written"]
            due = managed_retry.quota_cooldown_due_ms(done)
            now = due - 1
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            now = due
            controller._steward_monitor_next_check.clear()
            fresh, = pump_managed_session_monitors(controller)
            assert fresh["loopx_request"]["todo_id"] == selected
            assert fresh["client_turn_id"] == first["client_turn_id"] + ".quota-retry.1"
            done = controller.wait_for_turn(session_id=sid, turn_id=fresh["turn_id"], timeout_sec=20)
        result = done["response"]["native_loopx"]
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
        assert result["receipt"]["turn_key"] != failed["receipt"]["turn_key"]
        if single:
            assert len(dispatches) == (3 if mode == "repeated-quota" else 2)
            # A selector must see the same committed retry as the idle pump,
            # even though a read-only recheck cannot initiate a retry.
            actor = first["loopx_request"]["actor"]
            session = controller.store.load_session(sid)
            decision = managed_goal_continuation._bound_continuation_decision(
                controller, actor=actor, session=session, todo_id=selected,
                turn_instance_id="managed-session.selection",
                allowed_reply_routes=managed_goal_continuation.authorized_continuation_reply_routes(session),
            )
            revision = first["client_turn_id"].removeprefix("managed.")
            assert managed_goal_continuation.current_advancement_choice(
                controller.store, controller, actor, {selected: revision}, selected, decision,
            )
            assert len(dispatches) == (3 if mode == "repeated-quota" else 2)
            return
        # Later progress consumes this recovery opportunity, not a permanent preference.
        request_row = first["loopx_request"]
        revision = request_row["advancement_choices"][selected]
        history = managed_history(controller.store, sid, {selected: revision})
        assert managed_retry.progress_after_failed_choice(
            controller, controller.store, request_row["actor"], request_row["advancement_choices"],
            first["client_turn_id"].removeprefix("managed."), first_done, None, index=history,
        )
        assert corrections == (["readOnly"] if mode == "selected-contract" else [])
        assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite", *corrections, "workspaceWrite"]
        return
    if mode in ("single-after-wait", "single-after-gate"):
        from loopx.capabilities.native_chat.steward_commands import native_agent_todos
        from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id

        # Another client completes the sibling. Changing the portfolio must
        # not turn an unchanged stopped choice into a fresh single-task start.
        sibling, selected = ids["todo_ids"]
        stop = first_done["response"]["native_loopx"]
        assert stop["receipt"]["lineage"]["todo_id"] == selected
        expected = "wait" if mode == "single-after-wait" else "user_action_required"
        assert (stop["status"], stop["result_kind"], stop["quota_slot_spend_count"]) == ("stopped", expected, 0)
        source = first["loopx_request"]
        complete_sibling(sibling, selected)
        row = next(t for t in native_agent_todos(controller, source["actor"]) if t["todo_id"] == selected)
        assert advancement_turn_id(row) == source["advancement_choices"][selected]
        if legacy_gate:
            store = controller.store
            store.append_message(sid, role="agent", origin="native_loopx",
                                 turn_id=first_done["turn_id"], text="x" * (512 * 1024))
            assert store.previous_reply_turn(sid) is None
        controller._steward_monitor_next_check.clear()
        assert not pump_managed_session_monitors(controller)
        assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite"]
        return
    if mode == "all-waits":
        stop = first_done["response"]["native_loopx"]
        assert (stop["status"], stop["result_kind"], stop["quota_slot_spend_count"]) == ("stopped", "wait", 0)
        captures = [json.loads(path.read_bytes()) for path in (runtime / "context-delivery").glob("recovery-*/required-context.json")]
        assert [x["evidence"]["summary"] for x in captures if x.get("turn_key") == stop["receipt"]["turn_key"]] == [[wait_detail]]
        for remaining in (2, 1):
            controller._steward_monitor_next_check.clear()
            next_turn, = pump_managed_session_monitors(controller)
            pending = controller.wait_for_turn(session_id=sid, turn_id=next_turn["turn_id"], timeout_sec=20)
            result = pending["response"]["native_loopx"]
            assert result["receipt"]["lineage"]["todo_id"] == ids["todo_ids"][2 - remaining]
            assert result["result_kind"] == "wait" and result["quota_slot_spend_count"] == 0
        # The poll still reads the fresh lane, but a stopped receipt cannot
        # benefit from another full, per-candidate Quota decision.
        from unittest.mock import patch
        from loopx.capabilities.native_chat import managed_goal_continuation as continuation

        controller._steward_monitor_next_check.clear()
        with patch.object(continuation, "_bound_continuation_decision",
                          wraps=continuation._bound_continuation_decision) as bound:
            assert not pump_managed_session_monitors(controller)
            bound.assert_not_called()
        assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite"] * 2 + ["workspaceWrite"]
        from loopx.capabilities.native_chat.managed_retry import held_choice_ids
        from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

        source = first["loopx_request"]
        row = controller.store.load_session(sid)
        actor, guard = continuation.check_continuation(ManagedSessionTurn(controller), source["actor"], (), session=row)
        revisions = dict(source["advancement_choices"])
        assert held_choice_ids(controller.store, row, actor, guard, revisions) == set(choices)
        revisions[choices[0]] = "advancement." + "f" * 40
        assert held_choice_ids(controller.store, row, actor, guard, revisions) == {choices[1]}
        return
    if mode == "choose-after-gate":
        assert first_done["response"]["native_loopx"]["status"] == "committed"
        controller._steward_monitor_next_check.clear()
        held, = pump_managed_session_monitors(controller)
        done = controller.wait_for_turn(session_id=sid, turn_id=held["turn_id"], timeout_sec=20)
        blocked = done["response"]["native_loopx"]
        assert (blocked["status"], blocked["result_kind"], blocked["quota_slot_spend_count"]) == (
            "stopped", "user_action_required", 0)
        assert blocked["receipt"]["lineage"]["todo_id"] == choices[1]
        assert "Supply the coupon terms." in done["response"]["message"]
    if mode in ("choose-after-limit", "recovered-limit"):
        from loopx.capabilities.native_chat import managed_goal_continuation as continuation

        # Use one real committed step as the entire budget. Neither the
        # candidate that consumed it nor an invented extra step can be offered.
        progress_result = first_done["response"]["native_loopx"]
        if mode == "recovered-limit":
            from loopx.capabilities.native_chat.managed_progress import recovered_progress

            assert progress_result["ok"] is False
            assert progress_result["agent_selection"]["todo_id"] == choices[0]
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            progress_result = recovered_progress(controller.store, first_done)
            assert progress_result and progress_result["effects"]["host_invoked"] is False
            _check_final_recovery(controller, first_done, progress_result, choices, monkeypatch)
            assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite"]
        assert progress_result["status"] == "committed" and progress_result["quota_slot_spend_count"] == 1
        assert progress_result["receipt"]["lineage"]["todo_id"] == choices[0]
        advance = continuation._next_advancement

        def one_slot(*args, **kwargs):
            return advance(*args, **{**kwargs, "max_turns": 1})

        monkeypatch.setattr(continuation, "_next_advancement", one_slot)
    if waited:
        wait = first_done["response"]["native_loopx"]
        assert (wait["status"], wait["result_kind"], wait["effects"]["state_written"]) == ("stopped", "wait", False)
        assert wait["receipt"]["lineage"]["todo_id"] == choices[0]
        assert not wait["effects"]["quota_spent"]
    if mode in ("choose-after-wait", "choose-after-limit", "recovered-limit", "choose-after-gate"):
        controller._steward_monitor_next_check.clear()
        independent, = pump_managed_session_monitors(controller)
        assert independent["session_id"] == sid
        assert independent["loopx_request"]["todo_id"] is None
        assert set(independent["loopx_request"]["advancement_choices"]) == set(ids["todo_ids"][:-1])
        assert not pump_managed_session_monitors(controller)
        settled = controller.wait_for_turn(session_id=sid, turn_id=independent["turn_id"], timeout_sec=20)
        actual = settled["response"]["native_loopx"]
        assert actual["receipt"]["lineage"]["todo_id"] == todo_id
        assert actual["status"] == "committed" and actual["quota_slot_spend_count"] == 1
        starts = 3 if mode == "choose-after-gate" else 2
        assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite"] * starts
        return
    if resume:
        if single:
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
        operation = "advancement.manual-progress" if single else "explicit-progress"
        body = {"agent_id": "codex", "todo_id": choices[0], "operation_id": operation}
        if agent_chosen:
            body.pop("todo_id")
        if selection_gap:
            failed = first_done["response"]["native_loopx"]
            assert failed["ok"] is False and failed["agent_selection"]["todo_id"] == choices[0]
            assert failed["journal_observation"] == {"scope": "original_turn", "status": "unavailable"}
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            assert [scope for _, scope in dispatches] == ["readOnly"]
            if mode == "selection-gap-intervening":
                status, middle = request(f"/api/chat/sessions/{sid}/native-turn", {
                    "agent_id": "codex", "operation_id": "intervening-work", "todo_id": choices[1],
                })
                assert status == 202
                other = controller.wait_for_turn(session_id=sid, turn_id=middle["turn"]["turn_id"], timeout_sec=20)
                assert other["response"]["native_loopx"]["status"] == "committed"
                assert other["response"]["native_loopx"]["receipt"]["lineage"]["todo_id"] == choices[1]
            body.pop("todo_id")
        url = f"/api/chat/sessions/{sid}/native-turn"
        if selection_gap:
            # The same missing execution proof holds a button wake and a timer tick.
            assert request(url, body)[0] == 409
        if agent_chosen or selection_gap:
            # An explicit one-off selection is still available on a paused Loop.
            assert request(url, {"agent_id": "codex", "continue_goal": False})[0] == 200
        status, accepted = request(url, body)
        assert status == 202
        direct = controller.wait_for_turn(session_id=sid, turn_id=accepted["turn"]["turn_id"], timeout_sec=20)
        if agent_chosen or selection_gap:
            assert request(url, {"agent_id": "codex", "continue_goal": True})[0] == 200
        fresh = direct["response"]["native_loopx"]
        assert fresh["result_kind"] == "validated_progress" and fresh["status"] == "committed"
        assert fresh["receipt"]["lineage"]["todo_id"] == choices[0]
        if agent_chosen:
            _check_agent_advance(controller, first_done, direct, choices[0], monkeypatch)
            assert direct["loopx_request"]["todo_id"] is None
            assert fresh["agent_selection"]["todo_id"] == choices[0]
        if waited:
            assert fresh["receipt"]["lineage"] == wait["receipt"]["lineage"]
        elif selection_gap:
            assert fresh["agent_selection"]["todo_id"] == choices[0]
            if mode == "selection-gap-intervening":
                controller._steward_monitor_next_check.clear()
                assert not pump_managed_session_monitors(controller)
                assert [scope for _, scope in dispatches] == ["readOnly", "workspaceWrite", "readOnly", "workspaceWrite"]
                return
            assert [scope for _, scope in dispatches] == ["readOnly", "readOnly", "workspaceWrite"]
            _check_selection_gap_evidence(controller, first_done, direct, monkeypatch)
        else:
            from loopx.capabilities.native_chat.managed_goal_continuation import _next_advancement

            # Qualification only. The manual receipt cannot override Quota or reset the budget.
            attempts = []

            def deny(tid, key):
                attempts.append((tid, key))
                return None

            base = first["client_turn_id"].removeprefix("managed.")
            for limit in (1, 3):
                assert _next_advancement(
                    controller.store, direct["loopx_request"]["actor"], base=base, todo_ids={todo_id},
                    max_turns=limit, decision_for=deny,
                ) is None
            assert attempts == [(todo_id, "managed-session." + base + ".progress.1")]
        assert fresh["effects"]["quota_spent"] is True
        assert first_done["_automatic_continuation"] is True
        assert direct["_automatic_continuation"] is False
        assert "_automatic_continuation" not in accepted["turn"]
        status, replay = request(url, body)
        assert status == 202 and replay["created"] is False
        assert replay["turn"]["turn_id"] == direct["turn_id"]
        assert request(url, {**body, "_automatic_continuation": False})[0] == 409
        from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

        with pytest.raises(ValueError, match="advanced during admission"):
            ManagedSessionTurn(controller).submit(
                sid, agent_id="codex", operation_id="outdated", _automatic=True,
                _observed_activity_at=first_done["completed_at"],
            )
        assert controller.store.turn_for_client(sid, "managed.outdated") is None
        expected_choices = first["loopx_request"].get("advancement_choices")
        expected_client = first["client_turn_id"]
        if changed:
            # A manual recovery stays valid after the third task closes and
            # the next automatic selection belongs to a different portfolio.
            from loopx.capabilities.native_chat.managed_retry import choice_operation

            third = ids["todo_ids"][1]
            complete_sibling(third, choices[0])
            expected_choices = {key: value for key, value in expected_choices.items() if key != third}
            assert set(expected_choices) == set(choices)
            expected_client = "managed." + choice_operation(expected_choices)
        for step, selected in enumerate(choices[1:], 1):
            controller._steward_monitor_next_check.clear()
            resumed, = pump_managed_session_monitors(controller)
            slot = step - 1 if changed else step
            assert resumed["loopx_request"].get("advancement_choices") == expected_choices
            assert resumed["client_turn_id"] == expected_client + (f".progress.{slot}" if slot else "")
            assert resumed["loopx_request"]["todo_id"] == expected_bound
            done = controller.wait_for_turn(session_id=sid, turn_id=resumed["turn_id"], timeout_sec=20)
            result = done["response"]["native_loopx"]
            assert result["status"] == "committed" and result["receipt"]["lineage"]["todo_id"] == selected
            if mode == "selection-gap" and step == 1:
                from loopx.capabilities.native_chat.managed_goal_continuation import continuation_status

                # Preserve the original phase in new histories. Reproduce the
                # old startup cleanup only after a later slot actually settled.
                store = controller.store
                store.compact_completed_events(older_than_hours=0)
                history = store.events_after(sid, first["turn_id"], None)
                assert [e["sequence"] for e in history] == [1, 2, 3, 4, 5]
                legacy = store._tx("event.compact_completed", {
                    "older_than_hours": 0, "preserve_native_preparation": False,
                })
                assert legacy["compacted"] == 1
                history = store.events_after(sid, first["turn_id"], None)
                assert [(e["kind"], e["sequence"]) for e in history] == [
                    ("turn.queued", 1), ("manager.context", 3), ("native_loopx.result", 4), ("turn.completed", 5),
                ]
                # A changed stream cannot authorize another attempt or hide
                # the broken evidence behind an unrelated wait.
                with monkeypatch.context() as stale:
                    stale.setattr(store, "recovery_events", lambda *a, **kw: [])
                    controller._steward_monitor_next_check.clear()
                    assert not pump_managed_session_monitors(controller)
                    assert continuation_status(controller, store.load_session(sid))["state"] == "admission_failed"
            if mode == "resume-choice" and step == 1:
                # A second explicit advance on B cannot hide the manual
                # progress on A immediately preceding this automatic slot.
                status, later = request(url, {"agent_id": "codex", "todo_id": selected,
                                               "operation_id": "explicit-sibling-progress"})
                assert status == 202
                fresh_turn = controller.wait_for_turn(session_id=sid, turn_id=later["turn"]["turn_id"], timeout_sec=20)
                sibling = fresh_turn["response"]["native_loopx"]
                assert sibling["result_kind"] == "validated_progress" and sibling["status"] == "committed"
                assert sibling["receipt"]["lineage"]["todo_id"] == selected
                if reselected:
                    # The user left selection to the agent. Its actual stop
                    # on A must shadow the older explicit success on A.
                    status, gated = request(url, {"agent_id": "codex", "operation_id": "need-terms"})
                    assert status == 202
                    locked = controller.wait_for_turn(session_id=sid, turn_id=gated["turn"]["turn_id"], timeout_sec=20)
                    gate = locked["response"]["native_loopx"]
                    assert locked["loopx_request"].get("todo_id") is None
                    assert gate["agent_selection"]["todo_id"] == gate["receipt"]["lineage"]["todo_id"] == choices[0]
                    assert gate["result_kind"] == "user_action_required"
                    controller._steward_monitor_next_check.clear()
                    independent, = pump_managed_session_monitors(controller)
                    owner = controller.wait_for_turn(session_id=sid, turn_id=independent["turn_id"], timeout_sec=20)
                    assert owner["loopx_request"]["todo_id"] == selected
                    assert owner["response"]["native_loopx"]["receipt"]["lineage"]["todo_id"] == selected
                    return
                # The same proof must survive paging in both a continuing
                # segment and a replacement with a smaller portfolio.
                controller.store.append_message(sid, role="agent", origin="native_loopx",
                                                turn_id=later["turn"]["turn_id"], text="x" * (512 * 1024))
                assert controller.store.previous_reply_turn(sid) is None
        assert len({thread for thread, _ in dispatches}) == 1
        return
    if mode in ("ambiguous", "stale", "retained", "new-wait"):
        assert len(dispatches) == 1 and dispatches[0][1] == "readOnly"
        outcome = first_done["response"]["native_loopx"]
        assert not outcome["ok"]
        assert outcome["effects"] == {
            "host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False,
        }
        if mode == "stale":
            assert outcome["agent_selection"]["todo_id"] == choices[0]
            assert outcome["error_code"] == "turn_todo_selection_rejected"
        else:
            assert outcome["error_code"] == "action_selection_required"
            # An automatic retry needs a fresh offer. The global primary may
            # already be retained, even if it was available at prompt time.
            assert outcome["selection_required"] is True
            assert "action_portfolio" not in outcome
            assert "--todo-id" not in outcome["error"]
            assert outcome["agent_selection"]["todo_id"] is None
            if mode in ("retained", "new-wait"):
                assert not list((runtime / "goals/cart-repair/turns").glob("*.json"))
                from loopx.capabilities.native_chat.steward_commands import native_command

                snapshot = native_command(controller, ["task-lease", "inspect", "--goal-id", "cart-repair",
                                                       "--todo-id", retained_id])
                assert not snapshot.get("lease")
                return
            from loopx.capabilities.native_chat import steward_monitor_turns

            # Exercise the real retry classification independently of the outer poll clock.
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
            controller._steward_monitor_next_check.clear()
            retry, = pump_managed_session_monitors(controller)
            assert retry["client_turn_id"] == first["client_turn_id"] + ".precommit-retry"
            retried = controller.wait_for_turn(session_id=sid, turn_id=retry["turn_id"], timeout_sec=20)
            assert retried["response"]["native_loopx"]["error_code"] == "action_selection_required"
            controller._steward_monitor_next_check.clear()
            assert not pump_managed_session_monitors(controller)
            assert [scope for _, scope in dispatches] == ["readOnly", "readOnly"]
        assert not list((runtime / "goals/cart-repair/turns").glob("*.json"))
        return
    assert first_done["status"] == "completed", first_done.get("error")
    first_native = first_done["response"]["native_loopx"]
    assert first_native.get("status") == "committed", first_native
    assert first_native["result_kind"] == "validated_progress", first_native
    assert first_native["effects"]["quota_spent"] is True

    # Turn 2: real advance_idle_session chains .progress.1 via loop_controller + bound native admission.
    # A failed optional binding read cannot prevent the host from advancing the employee.
    def unavailable():
        raise OSError("unavailable monitor bindings")

    monkeypatch.setattr(controller.project_contexts, "conversation_bindings", SimpleNamespace(read=unavailable))
    second, = pump_steward_monitors(controller)
    assert second["loopx_request"]["todo_id"] == expected_bound
    slot = failures[0]["client_turn_id"] if delayed else first["client_turn_id"]
    assert second["client_turn_id"] == f"{slot}.progress.1"
    second_done = controller.wait_for_turn(session_id=sid, turn_id=second["turn_id"], timeout_sec=20)
    assert second_done["status"] == "completed", second_done.get("error")
    second_native = second_done["response"]["native_loopx"]
    assert second_native["status"] == "committed", second_native
    assert second_native["result_kind"] == "validated_progress", second_native
    assert second_native["effects"]["quota_spent"] is True

    assert [r["receipt"]["lineage"]["todo_id"] for r in (first_native, second_native)] == choices
    assert dispatches[0][0] and len({thread for thread, _ in dispatches}) == 1
    expected = ["workspaceWrite"] if mode == "single" else ["readOnly", "workspaceWrite"]
    assert [scope for _, scope in dispatches] == expected * 2
    if mode == "peer-log":
        assert set(observations) == {1, 3}


def _check_selection_gap_evidence(controller, failed, direct, monkeypatch):
    """A recovered direct receipt may bridge a gap. Missing history alone cannot."""
    from loopx.capabilities.native_chat import managed_retry as retry

    req, store = failed["loopx_request"], controller.store
    ids = req["advancement_choices"]
    base = failed["client_turn_id"].removeprefix("managed.")
    fresh = direct["response"]["native_loopx"]

    def evidence(prior=failed, choices=ids):
        return retry.progress_after_failed_choice(controller, store, req["actor"], choices, base, prior, None)

    # Keep the committed event and replay the stored response as observed
    # before its acknowledgement was recovered. No Chat records are edited.
    interrupted = {"ok": False, "error_code": "refresh_task_lease_unavailable",
                   "resume_turn_key": fresh["resume_turn_key"], "agent_selection": fresh["agent_selection"]}
    with monkeypatch.context() as patch:
        observed = {**direct, "response": {"native_loopx": interrupted}}
        patch.setattr(store, "previous_reply_turns", lambda *a, **kw: iter([observed]))
        assert evidence() is None
        patch.setattr(store, "previous_reply_turns", lambda *a, **kw: iter([observed, failed]))
        assert evidence() == fresh
        observed["_automatic_continuation"] = True
        assert evidence() is None
        observed["_automatic_continuation"] = False
        interrupted["resume_turn_key"] = "sha256:" + "0" * 64
        assert evidence() is None
    assert evidence({**failed, "delta_count": 1}) is None
    assert evidence({**failed, "upstream_turn_id": "started"}) is None
    assert evidence({**failed, "_automatic_continuation": False}) is None
    assert evidence(choices={tid: "updated" for tid in ids}) is None
    native = failed["response"]["native_loopx"]
    foreign = next(tid for tid in ids if tid != fresh["agent_selection"]["todo_id"])
    for change in ({"agent_selection": {**native["agent_selection"], "todo_id": foreign}},
                   {"effects": {**native["effects"], "quota_spent": True}}, {"receipt": {}},
                   {"journal_observation": {"scope": "original_turn", "status": "unknown"}}):
        assert evidence({**failed, "response": {"native_loopx": {**native, **change}}}) is None
    with monkeypatch.context() as patch:
        patch.setattr(retry, "_inspect_turn_native_journals", lambda *a, **kw: "unknown")
        assert evidence() is None


def _check_final_recovery(controller, failed, recovered, choices, monkeypatch):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups

    store = controller.store
    row = store.load_session(failed["session_id"])
    source = failed["loopx_request"]
    actor, guard = continuation.check_continuation(ManagedSessionTurn(controller), source["actor"], (), session=row)
    revisions = source["advancement_choices"]
    original = failed["response"]["native_loopx"]
    chosen = choices[0]
    assert recovered["replayed"] is True
    # Recovery has already settled this progress. It is not a retained
    # stop, even when this is the sole completed step in the conversation.
    assert not managed_retry.held_choice_ids(store, row, actor, guard, revisions)
    changed = {**revisions, chosen: "advancement." + "e" * 40}
    assert not managed_retry.held_choice_ids(store, row, actor, guard, changed)

    # Explicit finite budgets still require the original matching proof.
    check = ScheduledTurnCheck(original, exhausted=True, recovered_progress=recovered)
    invalid = [
        check._replace(exhausted=False), check._replace(recovered_progress=None),
        check._replace(execution={**original, "resume_turn_key": "unrelated"}),
        check._replace(execution={**original, "agent_selection": {"host_invoked": True, "todo_id": choices[1]}}),
        check._replace(execution={**original, "effects": {"host_invoked": False}}),
        check._replace(execution={**original, "status": "committed"}),
        check._replace(recovered_progress={**recovered, "quota_slot_spend_count": 2}),
        check._replace(recovered_progress={**recovered, "effects": {**recovered["effects"], "host_invoked": True}}),
    ]
    assert scheduled_turn_followups(guard, [check, *invalid], actor=actor) == [
        {"exclude_todo_id": chosen}, *({} for _ in invalid)
    ]


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_a_refused_model_is_named_in_the_managed_reply_and_stops_the_chain(
    environment, cart_host, storage_provider, monkeypatch,
):
    """The executor refuses the session's model: the reply names the cause, and the chain stays bounded."""
    import json

    from loopx.chat import agent as chat_agent
    from loopx.capabilities.native_chat import steward_monitor_turns
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, _capture, _project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    assert request(f"/api/chat/sessions/{sid}/native-turn", {"agent_id": "codex", "continue_goal": True})[0] == 200
    code, approved = run_json_cli_inprocess(
        "configure-goal", "--goal-id", "cart-repair", "--write-scope", "**",
        "--boundary-authority-scope", "**", "--boundary-authority-source", "owner-approved-exercise",
        "--boundary-authority-decision-id", "cart-workspace", "--execute",
        registry_path=controller.registry_path, runtime_root=runtime,
    )
    assert code == 0 and approved["ok"], approved

    dispatches = []

    def refused(self, prompt, sink, *args, **kwargs):
        # What the adapter raises when the app-server answers turn/start with this typed error.
        dispatches.append(prompt)
        raise chat_agent._terminal_turn_error({
            "codexErrorInfo": "modelNotFound",
            "message": "The 'private-account-model' model is not supported when using Codex with a ChatGPT account.",
        }, "generic fallback")

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", refused)
    monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)
    expected_reply = (
        "本轮执行失败。执行器当前不支持会话所选的模型。本次调用已调用执行器，未写回任务状态。"
        "请为该执行器换一个当前账户可用的模型，或修正它的默认模型后再继续。"
    )
    effects = {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False}

    def refused_turn(turn):
        done = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)
        result = done["response"]["native_loopx"]
        assert (result["ok"], result["status"], result["result_kind"]) == (False, "failed", "host_failure")
        assert result["error_code"] == chat_agent.UNSUPPORTED_MODEL_ERROR_CODE
        assert result["reason"] == "CodexChatAgentError:" + chat_agent.UNSUPPORTED_MODEL_ERROR_CODE
        assert result["effects"] == effects
        assert done["response"]["message"] == expected_reply
        # The provider's own text stays behind the executor boundary.
        assert "private-account-model" not in json.dumps(done)
        # The event the conversation stream receives carries the same reply.
        completed = [e for e in controller.store.events_after(sid, turn["turn_id"], None) if e["kind"] == "turn.completed"]
        assert completed[-1]["payload"]["response"] == done["response"]
        return done

    first, = pump_managed_session_monitors(controller)
    first_done = refused_turn(first)

    # The chain allows one pre-commit retry. It meets the same refusal, and nothing is dispatched after it.
    controller._steward_monitor_next_check.clear()
    retry, = pump_managed_session_monitors(controller)
    retry_done = refused_turn(retry)
    assert retry_done["client_turn_id"] == first_done["client_turn_id"] + ".precommit-retry"
    for _ in range(3):
        controller._steward_monitor_next_check.clear()
        assert pump_managed_session_monitors(controller) == []
    assert len(dispatches) == 2

def _check_agent_advance(controller, stopped, direct, task, monkeypatch):
    """Keep a real committed receipt. Vary only the observed handoff and request evidence."""
    from loopx.capabilities.native_chat.managed_history import managed_history
    from loopx.capabilities.native_chat.managed_retry import _progress_after_wait, _retry_across_executors
    from loopx.chat.session_open import rotated_thread_history_changes

    store = controller.store
    sid = direct["session_id"]
    actor = direct["loopx_request"]["actor"]
    index = managed_history(store, sid, stopped["loopx_request"]["advancement_choices"])
    session = store.load_session(sid)
    wait = {**stopped, "loopx_request": {**stopped["loopx_request"], "host": "oar"}}
    cutover = {"agent_id": "agy-cli", "handoff_at": direct["created_at"]}

    def qualifies(history, reply=direct):
        with monkeypatch.context() as patch:
            patch.setattr(store, "load_session", lambda _: {**session, "upstream_context_history": history})
            patch.setattr(store, "load_turn", lambda *_: reply)
            return _progress_after_wait(store, actor, task, wait, None, controller=controller, index=index)

    assert qualifies([cutover]) == direct["response"]["native_loopx"]
    # A context rotation changes the thread, not the executor that received the task.
    row = {**session, "upstream_context_history": [cutover], "upstream_thread_id": "old-thread"}
    for target in ("middle-thread", session["upstream_thread_id"]):
        row.update(rotated_thread_history_changes(row, target))
        assert qualifies(row["upstream_context_history"]) == direct["response"]["native_loopx"]
    history = row["upstream_context_history"]
    with monkeypatch.context() as patch:
        patch.setattr(store, "load_session", lambda _: row)
        assert not _retry_across_executors(store, actor, wait["loopx_request"], None)
    assert not qualifies(history[1:])
    assert not qualifies([{**cutover, "handoff_at": stopped["completed_at"]}, *history[1:]])
    for change in ({"agent_id": "unknown"}, {"handoff_at": None}, {"manager_context_version": True},
                   {"thread_id": ""}, {"thread_id": session["upstream_thread_id"]}, {"thread_id": "old-thread"}):
        assert not qualifies([*history[:-1], {**history[-1], **change}])
    assert not qualifies([])
    assert not qualifies([{**cutover, "agent_id": "codex"}])
    assert not qualifies([{**cutover, "handoff_at": stopped["completed_at"]}])
    assert not qualifies([{**cutover, "handoff_at": direct["completed_at"]}])
    assert not qualifies([cutover], {**direct, "_automatic_continuation": True})
    progress = direct["response"]["native_loopx"]
    for bad in ({"agent_selection": {"host_invoked": True, "todo_id": "other"}},
                {"receipt": {**progress["receipt"], "settlement_effect_id": "other"}},
                {"replayed": True}):
        assert not qualifies([cutover], {**direct, "response": {"native_loopx": {**progress, **bad}}})

def _check_choice_retry(controller, first, dispatches, monkeypatch, mode):
    """An unbound selector and a retry that reached validation require different evidence."""
    from loopx.capabilities.native_chat import managed_goal_continuation as mc, managed_retry as retry, steward_monitor_turns
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

    sid, request = first["session_id"], first["loopx_request"]
    actor, revisions = request["actor"], request["advancement_choices"]
    service = ManagedSessionTurn(controller)
    assert first["response"]["native_loopx"]["error_code"] == "quota_exhausted"
    operation = retry.choice_operation(revisions)
    monkeypatch.setattr(retry, "time", SimpleNamespace(time_ns=lambda: retry.quota_cooldown_due_ms(first) * 1_000_000))
    monkeypatch.setattr(steward_monitor_turns, "time", SimpleNamespace(time=lambda: retry.quota_cooldown_due_ms(first) / 1000))
    monkeypatch.setattr(steward_monitor_turns, "ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS", 0)

    def submit(op, todo=None):
        turn, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=op, _automatic=True,
            todo_id=todo, _advancement_choices=None if todo else revisions,
            _observed_activity_at=controller.store.load_session(sid)["last_activity_at"],
        )
        assert created
        return controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)

    def decision(tid, instance):
        session = controller.store.load_session(sid)
        return mc._bound_continuation_decision(
            controller, actor=actor, session=session, todo_id=tid, turn_instance_id=instance,
            allowed_reply_routes=mc.authorized_continuation_reply_routes(session),
        )

    def resolve():
        return mc._next_advancement(
            controller.store, actor, base=operation, todo_ids=set(revisions), choices=revisions,
            recover=retry.recovery_probe(service, actor, choices=revisions),
            controller=controller, decision_for=decision,
        )

    assert resolve() == operation + ".precommit-retry"
    rejected = submit(resolve())["response"]["native_loopx"]
    if mode == "retry-contract":
        assert rejected["result_kind"] == "validation_failed" and rejected["quota_slot_spend_count"] == 0
        selected = rejected["agent_selection"]["todo_id"]
        sibling, = set(revisions) - {selected}
        for task in (sibling, selected):
            assert resolve() is None
            direct = submit(revisions[task], task)["response"]["native_loopx"]
            assert direct["result_kind"] == "validated_progress" and direct["quota_slot_spend_count"] == 1
        assert resolve() == operation + ".progress.1"
        return
    assert rejected["error_code"] == "action_selection_required" and rejected["agent_selection"]["todo_id"] is None
    assert rejected["effects"]["state_written"] and not rejected["effects"]["quota_spent"]
    with monkeypatch.context() as patch:
        patch.setattr(retry, "_attempt_journal", lambda *_: "unknown")
        assert resolve() is None
    recovered = operation + ".precommit-retry.admission-retry"
    assert resolve() == recovered == resolve()
    result = submit(recovered)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert resolve() == operation + ".progress.1"
    assert [scope for _, scope in dispatches].count("workspaceWrite") == 2
