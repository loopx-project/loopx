"""End-to-end File and SQLite managed continuation tests via loop_controller."""

from __future__ import annotations

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
from test_original_task_entry import (
    cart_host as cart_host,
    create_cart,
    environment as environment,
)


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_real_idle_advance_chains_validated_progress_across_file_and_sqlite(
    environment, cart_host, storage_provider, monkeypatch
):
    """Real advance_idle_session + native admission chains .progress.1 after committed validated_progress."""
    import json

    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, _capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    assert request(f"/api/chat/sessions/{sid}/native-turn", {"agent_id": "codex", "continue_goal": True})[0] == 200
    import subprocess
    import sys

    approved = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(controller.registry_path),
            "--runtime-root",
            str(runtime),
            "configure-goal",
            "--goal-id",
            "cart-repair",
            "--write-scope",
            "**",
            "--boundary-authority-scope",
            "**",
            "--boundary-authority-source",
            "owner-approved-exercise",
            "--boundary-authority-decision-id",
            "cart-workspace",
            "--execute",
        ],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert approved.returncode == 0, approved.stdout + approved.stderr

    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    monitor = StewardMonitor(controller)
    todo_id = ids["todo_ids"][0]
    cart_path = project / "cart.py"
    cart_path.write_text(
        cart_path.read_text(encoding="utf-8").replace(
            "    if subtotal > 10_000:", "    if not prices or subtotal >= 10_000:"
        ),
        encoding="utf-8",
    )
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    monkeypatch.setattr(
        CodexAppServerAdapter,
        "start_native_task_turn",
        lambda _self, _prompt, *_args, **_kwargs: {
            "message": json.dumps(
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
        },
    )

    # Turn 1: real advance_idle_session launches initial advancement Turn and commits validated_progress.
    first = continuation.advance_idle_session(employee, monitor, actor)
    assert first is not None
    assert first["loopx_request"]["todo_id"] == todo_id
    first_done = controller.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=20)
    assert first_done["status"] == "completed", first_done.get("error")
    first_native = first_done["response"]["native_loopx"]
    assert first_native["status"] == "committed", first_native
    assert first_native["result_kind"] == "validated_progress", first_native
    assert first_native["effects"]["quota_spent"] is True

    # Turn 2: real advance_idle_session chains .progress.1 via loop_controller + bound native admission.
    second = continuation.advance_idle_session(employee, monitor, actor)
    assert second is not None, f"expected .progress.1 continuation on {storage_provider}"
    assert second["loopx_request"]["todo_id"] == todo_id
    assert second["client_turn_id"] == f"{first['client_turn_id']}.progress.1"
    second_done = controller.wait_for_turn(session_id=sid, turn_id=second["turn_id"], timeout_sec=20)
    assert second_done["status"] == "completed", second_done.get("error")
    second_native = second_done["response"]["native_loopx"]
    assert second_native["status"] == "committed", second_native
    assert second_native["result_kind"] == "validated_progress", second_native
    assert second_native["effects"]["quota_spent"] is True
