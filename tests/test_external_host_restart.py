"""Qualify ACP adapter process loss independently of the surviving Turn driver."""

import json
import multiprocessing
import os
from pathlib import Path
import sys
from uuid import uuid4

import pytest

from loopx.chat.acp import ACPStdioAdapter
from loopx.chat_agent import CodexChatAgentError
from loopx.control_plane.turn_driver import run_loopx_turn_once
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from tests.test_loopx_turn_executor import _callbacks, _host_result, _journal, _plan

PEER = Path(__file__).parent / "fixtures" / "acp" / "recoverable_peer.py"
LOST_ADAPTER = 73
UNVERIFIED = 74


def _adapter(directory, turn, mode):
    """Fixture-owned binding survives a process exit. ACP history is not a receipt."""
    binding_path = directory / "dispatch.json"
    prior = binding_path.exists()
    binding = (
        json.loads(binding_path.read_text())
        if prior
        else {
            "turn": turn,
            "attempt": uuid4().hex,
        }
    )
    assert binding["turn"] == turn
    peer = ACPStdioAdapter.start(
        command=(sys.executable, str(PEER), mode, turn, binding["attempt"]),
        work_dir=directory,
        hard_timeout_sec=5,
        resume_thread_id=binding.get("session"),
    )
    try:
        if prior:
            receipt = directory / "receipt.json"
            if not receipt.exists() or json.loads(receipt.read_text()) != binding:
                raise SystemExit(UNVERIFIED)
            return
        binding["session"] = peer.upstream_thread_id
        with binding_path.open("x") as stream:
            json.dump(binding, stream)
        try:
            peer.start_turn("Append one accepted record.", lambda *_: None)
        except CodexChatAgentError as exc:
            assert exc.error_code == "transport_disconnected"
            # The peer has exited after writing. Lose the adapter before it can
            # read the receipt or report any result to the driver.
            os._exit(LOST_ADAPTER)
        pytest.fail("the fixture peer unexpectedly replied")
    finally:
        peer.close_session()


@pytest.mark.parametrize("mode", ["matching-receipt", "replay-only", "foreign-attempt"])
def test_explicit_retry_after_adapter_process_loss(tmp_path, mode):
    plan = _plan()
    calls = dict.fromkeys(("writeback", "spend", "scheduler"), 0)
    writeback, spend, scheduler = _callbacks(calls)
    exits = []

    def dispatch(request):
        proc = multiprocessing.get_context("spawn").Process(
            target=_adapter, args=(tmp_path, request["turn_key"], mode)
        )
        proc.start()
        try:
            proc.join(20)
            assert not proc.is_alive(), "ACP fixture adapter timed out"
            exits.append(proc.exitcode)
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()
        if exits[-1] == LOST_ADAPTER:
            raise BuiltInHostError("Adapter exited before returning the result.")
        if exits[-1] == UNVERIFIED:
            raise BuiltInHostError("Original dispatch receipt unavailable.")
        assert exits[-1] == 0, exits
        return _host_result(plan)

    def validate(_plan, _result):
        assert (tmp_path / "operations").read_text().splitlines() == ["accepted"]
        return {
            "status": "passed",
            "validator_kind": "fixture",
            "summary": "Verified append.",
        }

    options = dict(
        host_runner=dispatch,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="fixture-goal",
        execute=True,
        timeout_seconds=10,
        task_validator=validate,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    assert run_loopx_turn_once(plan, **options)["status"] == "failed"
    assert exits == [LOST_ADAPTER]
    assert (tmp_path / "operations").read_text().splitlines() == ["accepted"]
    assert calls == dict.fromkeys(calls, 0)

    retry = run_loopx_turn_once(plan, retry_failed=True, **options)
    verified = mode == "matching-receipt"
    assert retry["status"] == ("committed" if verified else "failed")
    replay = run_loopx_turn_once(plan, **options)
    assert replay["replayed"] and not any(replay["effects"].values())
    assert exits == [LOST_ADAPTER, 0 if verified else UNVERIFIED]
    assert calls == dict.fromkeys(calls, int(verified))
    assert _journal(tmp_path / "runtime")["host_attempt_count"] == 2
    methods = (tmp_path / "methods").read_text().splitlines()
    assert methods.count("session/prompt") == methods.count("session/load") == 1
    assert (tmp_path / "operations").read_text().splitlines() == ["accepted"]
