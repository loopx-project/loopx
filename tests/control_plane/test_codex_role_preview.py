"""First-party Controller/Worker preview through the governed Turn CLI."""
from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest

from loopx.cli_commands.turn_rendering import (
    render_loopx_turn_execution_markdown, render_loopx_turn_journal_inspection_markdown,
)
from loopx.control_plane.turn_driver.journal_store import turn_journal_path
from tests.control_plane.host_process_fixture import write_python_host_fixture


def _codex_fixture(root: Path, *, marker: str, expected: str, collide: bool) -> Path:
    source = r'''
import json
from pathlib import Path
import re
import sys

args = sys.argv[1:]
if args[:2] == ["mcp", "list"]:
    print("[]")
    raise SystemExit(0)

prompt = sys.stdin.read()
worker = prompt.startswith("Prepare the artifact")
controller_session = "controller-session"
worker_session = "controller-session" if __COLLIDE__ else "worker-session"
session = worker_session if worker else controller_session
with Path(__ACTIVITY__).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps([session, "resume" in args]) + "\n")
print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
if worker:
    assert "turn_key" not in prompt and "Worker return:" not in prompt
    marker = Path(__MARKER__)
    marker.write_text(__EXPECTED__, encoding="utf-8")
    result = {"finding": "The artifact is ready", "artifacts": [marker.as_posix()]}
elif prompt.startswith("Worker return:"):
    assert "resume" in args and args[-2] == controller_session
    packet = json.loads(prompt.split("\n", 1)[1])
    assert Path(packet["artifacts"][0]).read_text(encoding="utf-8") == __EXPECTED__
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_bytes())
    final = {key: "" for key in schema["properties"]["result"]["anyOf"][0]["properties"]}
    final.update(schema_version="loopx_turn_result_v0", turn_key=Path(__TURN_KEY__).read_text(),
        result_kind="validated_progress", completed_phases=["host_execute", "typed_result"],
        classification="role_preview_fixture", summary="Read the artifact", recommended_action="Continue",
        next_action="Read the accepted artifact", path_delta_mode="unchanged",
        delivery_batch_scale="single_surface", delivery_outcome="outcome_progress",
        vision_unchanged_reason="The original fixture objective remains",
        work_evidence=["artifact:marker"], validation_evidence=["check:independent-marker"])
    result = {"instruction": None, "result": final}
else:
    turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
    Path(__TURN_KEY__).write_text(turn_key)
    assert "You are the Controller" in prompt
    result = {"instruction": "Prepare the artifact in the shared workspace.", "result": None}

output = Path(args[args.index("--output-last-message") + 1])
output.write_text(json.dumps(result), encoding="utf-8")
print(json.dumps({"type": "turn.completed"}), flush=True)
'''
    replacements = {
        "__COLLIDE__": collide,
        "__ACTIVITY__": str(root / "native-actions.jsonl"),
        "__MARKER__": marker,
        "__EXPECTED__": expected,
        "__TURN_KEY__": str(root / "fixture-turn-key.txt"),
    }
    for name, value in replacements.items():
        source = source.replace(name, repr(value))
    return write_python_host_fixture(root / "codex-fixture", f"#!{sys.executable}\n" + source)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("case", ["accepted", "rejected", "aliased_session", "scope_mismatch"])
def test_c3_uses_first_party_codex_role_preview(tmp_path, monkeypatch, provider, case):
    smoke = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, workspace, registry = smoke["_write_fixture"](tmp_path, turn_count=1)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "native-profile"))
    (workspace / "work/docs").mkdir(parents=True)
    goal, marker = smoke["GOAL_ID"], smoke["MARKER_NAME"]
    goal_state = project / ".codex/goals" / goal / "ACTIVE_GOAL_STATE.md"
    todo_scope = "work/docs/**" if case == "scope_mismatch" else "work/**"
    goal_state.write_text(
        goal_state.read_text().replace(marker, "work/" + marker)
        .replace(" priority=P0 -->", f" priority=P0 required_write_scopes={todo_scope} -->")
    )
    registry.write_text(registry.read_text().replace('"docs/**"', '"work/**"'))
    smoke["initialize_canonical_source_fixture"](runtime, goal, state_path=goal_state, provider=provider)
    native_marker = smoke["_marker_value"](1)
    executable = _codex_fixture(tmp_path, marker=marker, expected=native_marker, collide=case == "aliased_session")
    validator_marker = smoke["_marker_value"](2) if case == "rejected" else native_marker
    argv = smoke["_base_argv"](registry=registry, runtime=runtime, workspace=workspace, codex_bin=executable,
        model=None, timeout_seconds=25, expected_marker=validator_marker, turn_instance_id="first-party-roles")
    index = argv.index("--validation-command-json") + 1
    argv[index] = argv[index].replace(marker, "work/" + marker)
    preview = ["--iteration-context", "fresh", "--codex-controller-worker-preview", "work"]
    code, completed = smoke["_run_cli"]([*argv, *preview, "--execute"])
    activity = tmp_path / "native-actions.jsonl"
    if case == "scope_mismatch":
        assert code == 1 and "must match the admitted task and goal scope" in completed["error"]
        assert not activity.exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        return

    key = completed["resume_turn_key"]
    journal = turn_journal_path(runtime, goal_id=goal, turn_key=key)
    first = journal.read_bytes()
    assert "codex_role_observation" in json.loads(first), completed
    observed = json.loads(first)["codex_role_observation"]
    scenarios = {"accepted": ("committed", 0, 1), "rejected": ("failed", 1, 0), "aliased_session": ("failed", 1, 0)}
    status, exit_code, spent = scenarios[case]
    assert code == exit_code and completed["status"] == status, completed
    assert observed["attempt"] == 1 and smoke["_quota_spend_count"](runtime) == spent
    assert all(native_id not in json.dumps(completed) for native_id in observed["sessions"].values())
    inspect_code, inspection = smoke["_run_cli"]([*argv[:6], "turn", "inspect-journal", "--goal-id", goal,
        "--agent-id", smoke["AGENT_ID"], "--turn-key", key, "--retry-failed-turn"])
    assert inspect_code == 0 and inspection["codex_role_preview"] == completed["codex_role_preview"]
    calls = [json.loads(line) for line in activity.read_text().splitlines()]
    if case == "aliased_session":
        assert completed["reason"] == "codex_role_session_identity_changed"
        assert observed["sessions"] == {"controller": "controller-session"}
        assert len(calls) == 2
        assert inspection["recovery_decision"]["reason"] == "native_role_attempt_reconciliation_required"
    else:
        assert observed["sessions"] == {"controller": "controller-session", "worker": "worker-session"}
        assert completed["codex_role_preview"]["observed_roles"] == ["controller", "worker"]
        for rendered in (render_loopx_turn_execution_markdown(completed),
                         render_loopx_turn_journal_inspection_markdown(inspection)):
            assert "- native_roles_observed: controller, worker" in rendered
            assert all(native_id not in rendered for native_id in observed["sessions"].values())
        assert calls == [["controller-session", False], ["worker-session", False], ["controller-session", True]]
    index = argv.index("--turn-instance-id")
    replay_code, replay = smoke["_run_cli"]([*argv[:index], *argv[index+2:], "--resume-turn-key", key, "--execute"])
    assert replay_code == exit_code and replay["status"] == status, replay
    assert not replay["effects"]["host_invoked"] and journal.read_bytes() == first
    assert [json.loads(line) for line in activity.read_text().splitlines()] == calls
