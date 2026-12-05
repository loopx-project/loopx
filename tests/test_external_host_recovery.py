"""GH-C35 design qualification. Exercise real ACP transport and Turn journaling with fixture settlement callbacks."""

import json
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


@pytest.mark.parametrize(
    "mode",
    [
        "clean",
        "reply-only",
        "matching-receipt",
        "replay-only",
        "foreign-attempt",
        "foreign-turn",
        "foreign-session",
        "bad-output",
    ],
)
def test_original_dispatch_settlement_after_external_host_disconnect(tmp_path, mode):
    plan = _plan()
    calls = {"writeback": 0, "spend": 0, "scheduler": 0}
    writeback, spend, scheduler = _callbacks(calls)
    validations = []

    bindings = {}

    def send_prompt(turn):
        # An opaque fixture-side binding, allocated before any external effect.
        attempt = uuid4().hex
        command = (sys.executable, str(PEER), mode, turn, attempt)
        options = dict(command=command, work_dir=tmp_path, hard_timeout_sec=5)
        peer = ACPStdioAdapter.start(**options)
        session = peer.upstream_thread_id
        bindings[turn] = {"turn": turn, "attempt": attempt, "session": session}
        try:
            peer.start_turn("Append one accepted record.", lambda *_: None)
        except CodexChatAgentError as exc:
            if exc.error_code != "transport_disconnected":
                raise
            recovered = ACPStdioAdapter.start(**options, resume_thread_id=session)
            recovered.close_session()
        finally:
            peer.close_session()

    def dispatch(request):
        turn = request["turn_key"]
        if turn not in bindings:
            send_prompt(turn)

        # This read-only side channel belongs to the synthetic host, outside ACP.
        path = tmp_path / "receipt.json"
        receipt = json.loads(path.read_text()) if path.exists() else None
        if receipt != bindings[turn]:
            raise BuiltInHostError("Original dispatch receipt unavailable.")
        return _host_result(plan)

    def validate(_plan, result):
        validations.append(result["turn_key"])
        valid = (tmp_path / "operations").read_text().splitlines() == ["accepted"]
        return {
            "status": "passed" if valid else "failed",
            "validator_kind": "fixture",
            "summary": "Checked the downstream record.",
        }

    runtime = tmp_path / "runtime"
    options = dict(
        host_runner=dispatch,
        project=tmp_path,
        runtime_root=runtime,
        goal_id="fixture-goal",
        execute=True,
        timeout_seconds=10,
        task_validator=validate,
        writeback=writeback,
        spend=spend,
        scheduler=scheduler,
    )
    first = run_loopx_turn_once(plan, **options)
    replay = run_loopx_turn_once(plan, **options)
    committed = mode in {"clean", "matching-receipt"}
    assert first["status"] == ("committed" if committed else "failed"), first
    assert replay["replayed"] and not any(replay["effects"].values())
    journal = _journal(runtime)
    assert "The operation completed." not in json.dumps(journal)
    assert journal["host_attempt_count"] == 1
    assert calls == dict.fromkeys(calls, int(committed))
    assert validations == (
        [journal["turn_key"]] if committed or mode == "bad-output" else []
    )
    if not committed:
        if mode != "bad-output":
            assert journal["reason"] == "Original dispatch receipt unavailable."
        assert journal["receipt"]["failed_phase"] == (
            "validation" if mode == "bad-output" else "host_execute"
        )
    if mode == "replay-only":
        retry = run_loopx_turn_once(plan, retry_failed=True, **options)
        assert retry["status"] == "failed"
        assert retry["reason"] == "Original dispatch receipt unavailable."
        assert _journal(runtime)["host_attempt_count"] == 2
        assert calls == dict.fromkeys(calls, 0)
        assert validations == []
    methods = (tmp_path / "methods").read_text().splitlines()
    assert methods.count("session/prompt") == 1
    assert methods.count("session/load") == int(mode not in {"clean", "reply-only"})
    assert (tmp_path / "operations").read_text().splitlines() == [
        "incorrect" if mode == "bad-output" else "accepted"
    ]
