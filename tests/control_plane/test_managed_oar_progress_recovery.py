"""Managed OAR settlement must survive the loss of the adapter and the spend response."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.native_chat import managed_progress
from loopx.capabilities.native_chat.steward_commands import native_goal_source
from loopx.cli_commands import turn as turn_command, turn_settlement_probes as probes
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from loopx.control_plane.quota import spend_commit
from test_managed_progress_recovery import _managed_progress
from test_managed_turn_oar_agy import _FakeOarClient, _install_fake_cli
from test_native_steward_private import finish, steward as steward_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider,endpoint,runtime_id", [
    ("file", "pi", "pi"), ("sqlite", "pi", "pi"),
    ("file", "agy-cli", "antigravity"), ("sqlite", "agy-cli", "antigravity"),
    ("sqlite", "opencode", "opencode"),
])
def test_oar_progress_confirms_a_lost_debit_reply_after_adapter_eviction(
    steward, tmp_path, monkeypatch, provider, endpoint, runtime_id,
):
    service, original_sid, owner, task, _ = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    store.update_session(original_sid, continue_goal=False)
    goal, agent = owner["goal_id"], owner["agent_id"]
    workspace = Path(load_goal_from_registry(runtime.registry_path, goal)["repo"])
    _install_fake_cli(tmp_path, "agy" if endpoint == "agy-cli" else endpoint, monkeypatch)
    answer = {
        "result_kind": "validated_progress", "classification": "implementation",
        "summary": "Checked readiness.", "next_action": "Verify another signal.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The same validation remains in scope.",
        "work_evidence": ["managed-source.txt contains ready"],
        "validation_evidence": ["Checked the readiness signal."],
    }
    client = _FakeOarClient(responses=["Ready.", json.dumps(answer)])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    session, _ = runtime.open_session(
        goal_id=goal, agent_id=endpoint, work_dir=workspace, channel_id=f"goal.{goal}",
        mode="new", managed_agent_id=agent, objective="Check readiness.",
    )
    sid = session["session_id"]
    initial, _ = runtime.submit_turn(session_id=sid, client_turn_id="initial", message="Check the workspace.",
                                     work_dir=workspace, objective="Check readiness.")
    assert finish(runtime, initial)["status"] == "completed"
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    commit = spend_commit.effect_runtime_result
    debits = []

    def lose_reply(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if request.get("operation") == "verify_committed":
            raise OSError("Temporary readback failure")
        debits.append(method)
        commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    with monkeypatch.context() as patch:
        patch.setattr(spend_commit, "effect_runtime_result", lose_reply)
        pending, created = service.submit(sid, agent_id=agent, operation_id="lost-reply", todo_id=task)
        assert created
        turn = finish(runtime, pending)
    failed = turn["response"]["native_loopx"]
    assert failed["journal_observation"]["recovery_decision"]["resume_from"] == "quota_spend"
    assert debits == ["quota.spend.commit"]
    runtime.adapters.pop(sid).close_session()
    before = (len(client.opens), len(client.prompts))
    actor = turn["loopx_request"]["actor"]
    _, root = native_goal_source(runtime, goal)
    ledger = root / "goals" / goal / "runs" / "index.jsonl"
    saved = ledger.read_bytes()
    charges = [row["effect_ref"] for row in map(json.loads, saved.splitlines())
               if row["classification"] == "quota_slot_spent"]
    # A lost response alone does not prove the debit. Withhold the record
    # from the native reader, then restore it without changing the Turn.
    probe = probes.read_original_settlement
    with monkeypatch.context() as patch:
        patch.setattr(probes, "read_original_settlement",
                      lambda **kw: replace(probe(**kw), spend_run=None, spend_event=None))
        assert not managed_progress.settle_idle_progress(service, actor)
        assert not managed_progress.recovered_progress(store, turn)
    routes = []
    handle = turn_command.handle_turn_command

    def record(args, **kwargs):
        routes.append((args.host, args.oar_runtime, args.resume_turn_key))
        return handle(args, **kwargs)

    monkeypatch.setattr(turn_command, "handle_turn_command", record)
    assert managed_progress.settle_idle_progress(service, actor)
    result = managed_progress.recovered_progress(store, turn)
    assert result and result["status"] == "committed" and not result["effects"]["host_invoked"]
    assert charges == [result["receipt"]["settlement_effect_id"] + "#quota_spend"]
    assert routes == [("oar", runtime_id, failed["resume_turn_key"])]
    assert not managed_progress.settle_idle_progress(service, actor)
    assert ledger.read_bytes() == saved
    assert (len(client.opens), len(client.prompts)) == before
