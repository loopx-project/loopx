"""Built-in endpoints name what is missing so the owner can repair it in place."""

from __future__ import annotations

from contextlib import closing
import shutil
import sys
from pathlib import Path

import pytest

from loopx.chat.endpoint_catalog import builtin_chat_endpoints
from loopx.chat_agent import CodexChatAgentError
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore


def _rows(monkeypatch, tmp_path: Path, **bins: str) -> dict[str, dict]:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "set")
    rows = builtin_chat_endpoints(
        codex_bin=bins.get("codex_bin", "definitely-missing-codex"),
        claude_bin=bins.get("claude_bin", "definitely-missing-claude"),
        kiro_cli_bin=bins.get("kiro_cli_bin", "definitely-missing-kiro"),
        runtime_root=tmp_path,
    )
    return {row["agent_id"]: row for row in rows}


def test_missing_executables_and_keys_name_their_requirement(monkeypatch, tmp_path: Path) -> None:
    rows = _rows(monkeypatch, tmp_path)
    for agent_id, executable in (("codex", "definitely-missing-codex"), ("claude-code", "definitely-missing-claude")):
        assert rows[agent_id]["available"] is False
        assert rows[agent_id]["unavailable_reason"] == "executable_not_found"
        assert rows[agent_id]["executable"] == executable
    assert rows["anthropic-api"]["available"] is False
    assert rows["anthropic-api"]["unavailable_reason"] == "api_key_not_set"
    assert rows["anthropic-api"]["environment_variable"] == "ANTHROPIC_API_KEY"


def test_present_requirements_report_available_without_a_reason(monkeypatch, tmp_path: Path) -> None:
    rows = _rows(monkeypatch, tmp_path, codex_bin=sys.executable)
    assert rows["codex"]["available"] is True
    assert rows["codex"]["executable"] == sys.executable
    assert "unavailable_reason" not in rows["codex"]
    assert rows["openai-api"]["available"] is True
    assert rows["openai-api"]["environment_variable"] == "OPENAI_API_KEY"
    assert "unavailable_reason" not in rows["openai-api"]


def test_goal_chat_reports_installed_grok_permission_before_open(monkeypatch, tmp_path: Path) -> None:
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd, *args, **kwargs:
                        sys.executable if cmd == "grok" else which(cmd, *args, **kwargs))
    store = ChatSessionStore(tmp_path / "runtime")
    with closing(ChatRuntimeController(store=store, codex_bin="codex")) as controller:
        row = next(row for row in controller.capabilities() if row["agent_id"] == "grok")
        assert row["available"] is False
        assert row["unavailable_reason"] == "read_only_unsupported"
        monkeypatch.setattr(controller, "_start_adapter", lambda **kwargs: pytest.fail("unexpected runtime start"))
        with pytest.raises(CodexChatAgentError, match="read_only_unsupported") as caught:
            controller.open_session(goal_id="test-goal", agent_id="grok", mode="new",
                                    work_dir=tmp_path, objective="Inspect the Goal.")
        assert caught.value.error_code == "agent_endpoint_unavailable"
        assert not store.list_sessions()
