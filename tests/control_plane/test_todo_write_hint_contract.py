"""Authoring examples use structured arguments, without promising eligibility."""
import shlex

from loopx.control_plane.todos.write_hint import build_todo_write_hint


def test_agent_template_separates_priority_from_text():
    hint = build_todo_write_hint("fixture-goal")
    argv = shlex.split(hint["agent_todo_command_template"])
    assert argv[argv.index("--priority") + 1] == "P1"
    assert argv[argv.index("--text") + 1] == "<agent action>"
    assert "--priority" not in hint["user_gate_command_template"]
    assert "--priority" not in hint["user_action_command_template"]


def test_plan_todo_priority_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos import text as todo_text

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"priority": "P1"}

    monkeypatch.setattr(todo_text, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    result = todo_text.plan_todo_priority({"text": "Ship fix"}, {"priority": "P1"})
    assert result == {"priority": "P1"}
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
