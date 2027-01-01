"""Real managed decisions and provider storage with a synthetic Codex app server."""
from datetime import datetime
import json
from pathlib import Path
import sys

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_retry
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("phase", ["worker", "chooser", "chosen_worker"])
def test_codex_usage_limit_holds_automatic_work(steward, tmp_path, monkeypatch, provider, phase):
    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    if phase != "worker":
        cli(runtime, "todo", "add", "--goal-id", owner["goal_id"], "--role", "agent", "--claimed-by", agent,
            "--text", "Compare retained artifact", "--action-kind", "validate", "--validation-command-json",
            json.dumps([sys.executable, "-c", "pass"]), "--execute")
    fake = Path(runtime.codex_bin)
    marker = 'if "typed terminal failure" in json.dumps(request.get("params") or {}):'
    source = fake.read_text()
    assert marker in source and '"codexErrorInfo": "cyberPolicy"' in source
    fake.write_text(source.replace(marker, "if True:").replace(
        '"codexErrorInfo": "cyberPolicy"', '"codexErrorInfo": "usageLimitExceeded"',
    ))
    if phase == "chosen_worker":
        from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
        launch = CodexAppServerAdapter.start_native_task_turn

        def select(adapter, prompt, sink, policy, **kwargs):
            if policy["type"] == "readOnly":
                with adapter.session._launch_guard():
                    return {"message": json.dumps({"todo_id": task})}
            return launch(adapter, prompt, sink, policy, **kwargs)

        monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", select)

    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    pending = continuation.advance_idle_session(service, actor)
    done = finish(runtime, pending)
    native = done["response"]["native_loopx"]
    assert native["effects"]["host_invoked"] is True
    assert native["ok"] is False and native["effects"]["quota_spent"] is False
    assert native["error_code"] == "quota_exhausted"
    if phase == "chooser":
        assert native["agent_selection"]["todo_id"] is None
    else:
        if phase == "chosen_worker":
            assert native["agent_selection"]["todo_id"] == task
        assert native["host_failure"]["kind"] == "quota_exhausted"
        assert native["host_failure"]["retryable"] is False
    completed = datetime.fromisoformat(done["completed_at"]).timestamp()
    deadline = int((completed + 600) * 1000)
    assert managed_retry.quota_cooldown_due_ms(done) == deadline
    if phase == "worker":
        from loopx.capabilities.native_chat.steward_monitor_turns import _is_precommit_retryable_advancement_turn

        assert not _is_precommit_retryable_advancement_turn(done, now=completed + 180)
        # A clock can open the quota probe, never the generic precommit retry.
        assert not _is_precommit_retryable_advancement_turn(done, now=completed + 601)
    before = capture.read_bytes()
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before
    assert continuation.continuation_status(service.controller, session).get("next_eligible_at_ms") == deadline
