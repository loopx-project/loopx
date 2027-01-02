"""First-party Controller/Worker preview through the governed Turn CLI."""
from __future__ import annotations

from contextlib import contextmanager
from io import BytesIO, TextIOWrapper
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path

import pytest

from loopx.cli_commands import turn_controller_input
from loopx.cli_commands.turn_rendering import (
    render_loopx_turn_execution_markdown, render_loopx_turn_journal_inspection_markdown,
)
from loopx.control_plane.goals.activation_service import set_goal_activation_state
from loopx.control_plane.turn_driver import executor
from loopx.control_plane.turn_driver.journal_store import turn_journal_path
from loopx.file_lock import exclusive_file_lock
from tests.control_plane.host_process_fixture import write_python_host_fixture


def test_codex_role_fingerprint_resolves_default_home_before_reading_config(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.codex_sessions import codex_session_profile_digest

    default_home = Path("~/.codex")
    native_home = tmp_path / "profile"
    native_home.mkdir()
    config = native_home / "config.toml"
    config.write_text('approval_policy = "never"\n')
    expanduser = Path.expanduser

    def expand_home(path):
        return native_home if path == default_home else expanduser(path)

    monkeypatch.setattr(Path, "expanduser", expand_home)
    options = {"project": tmp_path, "codex_bin": "/fixture/codex", "sandbox": "workspace_only"}
    admitted = codex_session_profile_digest(home=native_home, **options)

    assert codex_session_profile_digest(home=default_home, **options) == admitted

    config.write_text('approval_policy = "on-request"\n')
    assert codex_session_profile_digest(home=default_home, **options) != admitted


def _codex_fixture(root: Path, *, marker: str, expected: str, collide: bool, reset_usage: bool,
                   queue_probe: Path | None = None, complete: bool = False,
                   correction: str | None = None) -> Path:
    source = r'''
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

args = sys.argv[1:]
if args[:2] == ["mcp", "list"]:
    print("[]")
    raise SystemExit(0)

prompt = sys.stdin.read()
worker = prompt.startswith("Prepare the artifact")
controller_session = "controller-session"
worker_session = "controller-session" if __COLLIDE__ else "worker-session"
session = worker_session if worker else controller_session
probe = Path(__QUEUE_PROBE__) if __QUEUE_PROBE__ else None

def wait_for_release(signal):
    limit = time.monotonic() + 18
    while not (probe / signal).exists():
        assert time.monotonic() < limit, signal
        time.sleep(0.02)

with Path(__ACTIVITY__).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps([session, "resume" in args]) + "\n")
print(json.dumps({"type": "thread.started", "thread_id": session}), flush=True)
print(json.dumps({"type": "turn.started"}), flush=True)
if worker:
    tokens = {"input_tokens": 30, "output_tokens": 12}
    assert "turn_key" not in prompt and "Worker return:" not in prompt
    if probe and (probe / "armed").exists():
        (probe / "worker-started").touch()
        wait_for_release("release-worker")
    marker = Path(__MARKER__)
    marker.write_text(__EXPECTED__, encoding="utf-8")
    result = {"finding": "The artifact is ready", "artifacts": [marker.as_posix()]}
elif prompt.startswith("The project owner supplied the following input"):
    assert probe and args[-2] == controller_session and "Read the draft status" in prompt
    (probe / "reply-started").touch()
    wait_for_release("release-reply")
    tokens = {"input_tokens": 72, "output_tokens": 26, "cached_input_tokens": 3}
    result = {"answer": "The original draft is under review."}
elif prompt.startswith(("Worker return:", "Correct the original Turn receipt.")):
    correcting = prompt.startswith("Correct the original Turn receipt.")
    tokens = {"input_tokens": 20 if __RESET_USAGE__ else 120, "output_tokens": 45, "cached_input_tokens": 5}
    assert "resume" in args and args[-2] == controller_session
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_bytes())
    fields = schema["properties"]["result"]
    if correcting:
        assert __CORRECTION__
        assert 'default_permissions="loopx_workspace_only_read"' in args
        assert schema["properties"]["instruction"] == {"type": "null"}
        assert "unchanged goal_path_delta_v0 outcome must be continue or no_change" in prompt
        assert "agent_vision.path_delta.retained has 4 items; limit is 3" in prompt
        assert Path(__MARKER__).read_text(encoding="utf-8") == __EXPECTED__
        tokens = {"input_tokens": 150, "output_tokens": 54, "cached_input_tokens": 6}
    else:
        packet = json.loads(prompt.rsplit("\n", 1)[1])
        assert Path(packet["artifacts"][0]).read_text(encoding="utf-8") == __EXPECTED__
        Path(__CONTROLLER_SCHEMA_DIR__, "assessment.json").write_text(json.dumps(schema))
        assert "validated_completion requires all selected Todo requirements met" in prompt
        assert "validated_progress with remaining check or iteration in next_action" in prompt
        assert "prior_assumption" in prompt and "observed_reality" in prompt
        fields = fields["anyOf"][0]
    final = {key: "" for key in fields["properties"]}
    final.update(schema_version="loopx_turn_result_v0", turn_key=Path(__TURN_KEY__).read_text(),
        result_kind="validated_completion" if __COMPLETE__ else "validated_progress",
        completed_phases=["host_execute", "typed_result"],
        classification="role_preview_fixture", summary="Read the artifact", recommended_action="Continue",
        next_action="Read the accepted artifact", path_delta_mode="unchanged",
        delivery_batch_scale="single_surface", delivery_outcome="outcome_progress",
        vision_unchanged_reason="The original fixture objective remains",
        work_evidence=["artifact:marker"], validation_evidence=["check:independent-marker"])
    if __CORRECTION__ and (not correcting or __CORRECTION__ == "rejected"):
        final["vision_unchanged_reason"] = ""
        final["agent_vision_json"] = json.dumps({
            "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "The Worker delivered the independently checked fixture result."},
            "path_delta": {
                "schema_version": "goal_path_delta_v0", "outcome": "replan",
                "prior_assumption": "The fixture can deliver the marker",
                "observed_reality": "The Worker delivered the marker",
                "retained": ["Keep the admitted fixture scope"] if correcting else
                    ["Keep the admitted fixture scope", "Keep the owner context", "Keep the independent check", "Keep the receipt"],
            },
        })
    result = {"instruction": None, "result": final}
else:
    tokens = {"input_tokens": 60, "output_tokens": 15, "cached_input_tokens": 3}
    turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
    Path(__TURN_KEY__).write_text(turn_key)
    assert "You are the Controller" in prompt
    assert "Execute exactly one bounded LoopX Turn" not in prompt
    assert "validated_completion requires" not in prompt
    schema = json.loads(Path(args[args.index("--output-schema") + 1]).read_bytes())
    Path(__CONTROLLER_SCHEMA_DIR__, "initial.json").write_text(json.dumps(schema))
    result = {"instruction": "Prepare the artifact in the shared workspace.", "result": None}

home = Path(os.environ["CODEX_HOME"])
path = home / "sessions" / f"rollout-{session}.jsonl"
path.parent.mkdir(parents=True, exist_ok=True)
records = [
    ("session_meta", {"id": session, "cwd": str(Path.cwd()), "source": "exec"}),
    ("event_msg", {"type": "task_started", "turn_id": "provider-finish", "root_turn_id": "provider-finish",
        "turn_attribution": {"turn_id": "provider-finish", "root_turn_id": "provider-finish", "turn_trigger": "exec"}}),
    ("response_item", {"type": "message", "role": "user", "content": [{"type": "input_text", "text": prompt}]}),
    ("event_msg", {"type": "task_complete", "turn_id": "provider-finish", "root_turn_id": "provider-finish",
        "last_agent_message": json.dumps(result)}),
]
path.write_text("".join(json.dumps({"type": kind, "payload": data}) + "\n" for kind, data in records), encoding="utf-8")
with sqlite3.connect(home / "state_5.sqlite") as store:
    store.execute("CREATE TABLE IF NOT EXISTS threads (id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER)")
    store.execute("INSERT OR REPLACE INTO threads VALUES (?, ?, 0)", (session, str(path)))

output = Path(args[args.index("--output-last-message") + 1])
output.write_text(json.dumps(result), encoding="utf-8")
print(json.dumps({"type": "turn.completed", "usage": tokens}), flush=True)
'''
    replacements = {
        "__COLLIDE__": collide,
        "__RESET_USAGE__": reset_usage,
        "__COMPLETE__": complete,
        "__CORRECTION__": correction,
        "__ACTIVITY__": str(root / "native-actions.jsonl"),
        "__MARKER__": marker,
        "__QUEUE_PROBE__": str(queue_probe) if queue_probe else "",
        "__EXPECTED__": expected,
        "__TURN_KEY__": str(root / "fixture-turn-key.txt"),
        "__CONTROLLER_SCHEMA_DIR__": str(root),
    }
    for name, value in replacements.items():
        source = source.replace(name, repr(value))
    return write_python_host_fixture(root / "codex-fixture", f"#!{sys.executable}\n" + source)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("case", [
    "accepted", "rejected", "aliased_session", "scope_mismatch", "recovered", "usage_reset",
    "no_selected_work", "validator_workspace", "invalid_before_preparation", "canonical_validator", "canonical_validator_interrupted",
    "corrected", "correction_rejected", "recover_correction",
])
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
    if case == "no_selected_work":
        goal_state.write_text(goal_state.read_text().replace("- [ ] [P0]", "- [x] [P0]").replace("status=open", "status=done"))
    registry.write_text(registry.read_text().replace('"docs/**"', '"work/**"'))
    smoke["initialize_canonical_source_fixture"](runtime, goal, state_path=goal_state, provider=provider)
    native_marker = smoke["_marker_value"](1)
    correction = {"corrected": "accepted", "correction_rejected": "rejected",
                  "recover_correction": "accepted"}.get(case)
    executable = _codex_fixture(tmp_path, marker=marker, expected=native_marker, collide=case == "aliased_session",
        reset_usage=case == "usage_reset", complete=case.startswith("canonical_validator"), correction=correction)
    validator_marker = smoke["_marker_value"](2) if case == "rejected" else native_marker
    argv = smoke["_base_argv"](registry=registry, runtime=runtime, workspace=workspace, codex_bin=executable,
        model=None, timeout_seconds=25, expected_marker=validator_marker, turn_instance_id="first-party-roles")
    index = argv.index("--validation-command-json") + 1
    argv[index] = argv[index].replace(marker, "work/" + marker)
    preview = ["--codex-controller-worker-preview", "work"]
    if case.startswith("canonical_validator"):
        from loopx.control_plane.goals.acceptance import inspect_goal_acceptance
        from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo

        evidence = tmp_path / "owned-validation.txt"
        checker = write_python_host_fixture(tmp_path / "owned-checker",
            f"#!{sys.executable}\nfrom pathlib import Path\n"
            f"assert Path({'work/' + marker!r}).read_text() == {native_marker!r}\n"
            f"Path({str(evidence)!r}).write_text('checked')\n")
        todo = add_goal_todo(registry_path=registry, runtime_root_arg=str(runtime), goal_id=goal,
            role="agent", text="Write the independently checked marker.", agent_id=smoke["AGENT_ID"],
            claimed_by=smoke["AGENT_ID"], task_class="advancement_task", action_kind="advance",
            required_write_scopes=["work/**"], validation_command_json=json.dumps([str(checker)]),
            operation_id="fixture-role-verified-task")
        assert todo["ok"], todo
        base = [*argv[:index - 1], *argv[index + 1:], *preview]
        code, invalid = smoke["_run_cli"]([*base, "--validation-from-task", "--execute"])
        assert code == 1 and "requires an exact Todo" in invalid["error"]
        code, invalid = smoke["_run_cli"]([*base, "--validation-from-task", "--todo-id", smoke["TODO_ID"], "--execute"])
        assert code == 1 and "existing independent argv validation declaration" in invalid["error"]
        assert all(value is False for value in invalid["effects"].values())
        assert not (tmp_path / "native-actions.jsonl").exists() and not evidence.exists()
        selected = [*base, "--todo-id", todo["todo_id"], "--validation-from-task"]
        code, profile = smoke["_run_cli"](selected)
        assert code == 0 and profile["route"]["selected_todo_id"] == todo["todo_id"], profile
        assert all(value is False for value in profile["effects"].values())
        assert not (tmp_path / "native-actions.jsonl").exists() and not evidence.exists()
        fingerprint = profile["role_launch_fingerprint"]
        assert len(fingerprint) == 64
        confirm = [*selected, "--execute", "--expect-role-launch-fingerprint"]
        code, stale = smoke["_run_cli"]([*confirm, "0" * 64])
        assert code == 1 and stale["error_code"] == "codex_role_review_changed", stale
        assert not any(stale["effects"].values())
        assert not (tmp_path / "native-actions.jsonl").exists() and not evidence.exists()
        assert smoke["_quota_spend_count"](runtime) == 0

        registry_before_review = registry.read_bytes()
        changed_registry = json.loads(registry_before_review)
        changed_registry["goals"][0].setdefault("policy", {})["context_strategy"] = {"mode": "auto"}
        registry.write_text(json.dumps(changed_registry))
        code, rejected = smoke["_run_cli"]([*confirm, fingerprint])
        assert code == 1 and rejected["error_code"] == "codex_role_review_changed", rejected
        assert "automatic context strategy" in rejected["error"]
        assert rejected["effects_scope"] == "current_invocation"
        assert all(value is False for value in rejected["effects"].values())
        registry.write_bytes(registry_before_review)

        saved_checker = checker.with_suffix(".saved")
        checker.rename(saved_checker)
        code, rejected = smoke["_run_cli"]([*confirm, fingerprint])
        assert code == 1 and rejected["error_code"] == "codex_role_review_changed", rejected
        assert "validator executable is unavailable" in rejected["error"]
        assert rejected["effects_scope"] == "current_invocation"
        assert all(value is False for value in rejected["effects"].values())
        assert not (tmp_path / "native-actions.jsonl").exists() and not evidence.exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        saved_checker.rename(checker)

        def revise_validator(operation_id, **declaration):
            basis = inspect_goal_acceptance(registry_path=registry, runtime_root=str(runtime),
                goal_id=goal, agent_id=smoke["AGENT_ID"], todo_id=todo["todo_id"])
            result = update_goal_todo(registry_path=registry, runtime_root_arg=str(runtime),
                goal_id=goal, todo_id=todo["todo_id"], role="agent", agent_id=smoke["AGENT_ID"],
                update_expected_provider_revision=basis["provider_revision"],
                update_operation_id=operation_id, **declaration)
            assert result["status"] == "applied", result

        revise_validator("fixture-legacy-validator", validation_command=str(checker))
        code, rejected = smoke["_run_cli"]([*confirm, fingerprint])
        assert code == 1 and rejected.get("error_code") == "codex_role_review_changed", rejected
        assert "independent executable without arguments" in rejected["error"]
        assert rejected["effects_scope"] == "current_invocation"
        assert all(value is False for value in rejected["effects"].values())
        assert not (tmp_path / "native-actions.jsonl").exists() and not evidence.exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        code, invalid = smoke["_run_cli"](selected)
        assert code == 1 and "independent executable without arguments" in invalid["error"], invalid
        assert invalid.get("error_code") != "codex_role_review_changed"

        revise_validator("fixture-restore-argv-validator", validation_command_json=json.dumps([str(checker)]),
            validation_timeout_seconds=15)
        code, profile = smoke["_run_cli"](selected)
        assert code == 0 and profile["role_launch_fingerprint"] != fingerprint, profile
        fingerprint = profile["role_launch_fingerprint"]
        if case == "canonical_validator_interrupted":
            from loopx.control_plane.turn_driver import recovery

            run_host = executor._run_host_runner

            def interrupt_after_host(*args, **kwargs):
                assert run_host(*args, **kwargs)["ok"]
                raise SystemExit("Interrupted before the original result checkpoint")

            with monkeypatch.context() as interrupted:
                interrupted.setattr(executor, "_run_host_runner", interrupt_after_host)
                with pytest.raises(SystemExit, match="before the original result checkpoint"):
                    smoke["_run_cli"]([*confirm, fingerprint])
            unfinished_path, = (runtime / "goals" / goal / "turns").glob("*.json")
            unfinished = unfinished_path.read_bytes()
            assert json.loads(unfinished)["status"] == "in_progress" and not evidence.exists()
            activity_path = tmp_path / "native-actions.jsonl"
            unfinished_calls = activity_path.read_bytes()
            index = base.index("--turn-instance-id")
            resume = [*base[:index], *base[index+2:], "--resume-turn-instance-id", "first-party-roles",
                      "--validation-from-task", "--execute"]
            checker.rename(saved_checker)
            code, unavailable = smoke["_run_cli"](resume)
            assert code == 1 and "validator executable is unavailable" in unavailable.get("error", ""), unavailable
            with monkeypatch.context() as stale:
                stale.setattr(recovery, "inspect_loopx_turn_journal", lambda *args, **kwargs: {
                    "recovery_decision": {"action": "return_existing", "reason": "terminal_result_retained"},
                })
                code, declined = smoke["_run_cli"](resume)
                assert code == 1 and "no valid terminal receipt" in declined.get("error", ""), declined
            assert activity_path.read_bytes() == unfinished_calls and unfinished_path.read_bytes() == unfinished
            assert not evidence.exists() and smoke["_quota_spend_count"](runtime) == 0
            saved_checker.rename(checker)
            code, completed = smoke["_run_cli"](resume)
        else:
            code, completed = smoke["_run_cli"]([*confirm, fingerprint])
        assert code == 0 and completed["status"] == "committed", completed.get("error", completed)
        assert completed["validation"]["status"] == "passed" and evidence.read_text() == "checked"
        activity = tmp_path / "native-actions.jsonl"
        before = activity.read_bytes()
        index = base.index("--turn-instance-id")
        retry = [*base[:index], *base[index + 2:], "--resume-turn-key", completed["resume_turn_key"], "--execute"]
        code, rejected = smoke["_run_cli"]([*retry, "--validation-command-json", json.dumps([str(checker)])])
        assert code == 1 and "differ from the original Turn" in rejected["error"], rejected
        code, returned = smoke["_run_cli"]([*retry, "--validation-from-task"])
        assert code == 0 and returned["replayed"] and not any(returned["effects"].values()), returned
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 1
        instance_at = retry.index("--resume-turn-key")
        by_instance = [*retry[:instance_at], "--resume-turn-instance-id", "first-party-roles", "--execute"]
        journal = turn_journal_path(runtime, goal_id=goal, turn_key=completed["resume_turn_key"])
        original = journal.read_bytes()
        for address in (retry, by_instance):
            preview_code, original_preview = smoke["_run_cli"]([
                *(word for word in address if word != "--execute"), "--validation-from-task",
            ])
            assert preview_code == 0, original_preview.get("error")
            assert original_preview["status"] == "preview" and original_preview["dry_run"]
            assert original_preview["codex_role_configuration"] == {
                "host": "codex-cli", "execution_mode": "isolated-headless",
                "iteration_context": "fresh", "operator_input": False,
            }
            assert original_preview["route"]["selected_todo_id"] == todo["todo_id"]
            assert not any(original_preview["effects"].values())
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 1
        assert journal.read_bytes() == original
        checker.unlink()
        inspect_code, inspection = smoke["_run_cli"]([
            *base[:6], "turn", "inspect-journal", "--goal-id", goal,
            "--agent-id", smoke["AGENT_ID"], "--turn-instance-id", "first-party-roles",
        ])
        assert inspect_code == 0 and inspection["journal_consistent"] and inspection["recorded_effects"]["quota_spent"]
        receipt_code, receipt = smoke["_run_cli"](
            [*retry[:retry.index("--codex-controller-worker-preview")], "--resume-turn-instance-id",
             "first-party-roles", "--execute"]
        )
        assert receipt_code == 0, receipt.get("error")
        assert receipt["replayed"] and not any(receipt["effects"].values())
        assert receipt["resume_turn_key"] == completed["resume_turn_key"]
        by_key_code, by_key = smoke["_run_cli"]([*retry, "--validation-from-task"])
        by_id_code, by_id = smoke["_run_cli"]([*by_instance, "--validation-from-task"])
        for address in (retry, by_instance):
            directory_at = address.index("--codex-controller-worker-preview") + 1
            different_workspace = [*address[:directory_at], "work/docs", *address[directory_at + 1:]]
            code, rejected = smoke["_run_cli"]([*different_workspace, "--validation-from-task"])
            assert code == 1 and "differ from the original Turn" in rejected.get("error", ""), rejected
            assert not any(rejected["effects"].values()), rejected
        with monkeypatch.context() as missing:
            missing.setattr(executor, "_load_journal", lambda _path: None)
            missing_code, missing_result = smoke["_run_cli"]([*retry, "--validation-from-task"])
        assert missing_code == 1 and "no terminal receipt" in missing_result.get("error", ""), missing_result
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 1
        assert journal.read_bytes() == original
        assert (by_key_code, by_id_code) == (0, 0), (
            by_key.get("error"), by_id.get("error"), inspection["turn_address"]["turn_key"],
        )
        assert all(item["replayed"] and not any(item["effects"].values()) for item in (by_key, by_id))
        return
    if case == "invalid_before_preparation":
        from loopx.control_plane.turn_driver import replan_successor_publication

        preparation = []
        monkeypatch.setattr(replan_successor_publication, "reconcile_settled_replan_successors",
                            lambda **_: preparation.append("turn-start"))
        checker = write_python_host_fixture(workspace / "work/checker", f"#!{sys.executable}\nprint('checked')\n")
        for invalid, expected in (
            (["--timeout-seconds", "0"], "positive deadline"),
            (["--codex-sandbox", "read-only"], "workspace-write"),
            (["--quiet-turn"], "another native tool or context strategy"),
            (["--codex-controller-worker-preview", "missing"], "must exist outside"),
            (["--codex-bin", str(tmp_path / "missing-codex")], "executable is unavailable"),
            (["--validation-command-json", json.dumps([str(checker)])], "outside the role workspace"),
        ):
            code, result = smoke["_run_cli"]([*argv, *preview, *invalid, "--execute"])
            assert code == 1 and expected in result.get("error", ""), result.get("error")
            assert all(value is False for value in result["effects"].values())
            assert not preparation
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        return
    if case == "validator_workspace":
        checker = write_python_host_fixture(workspace / "work/checker", f"#!{sys.executable}\nprint('checked')\n")
        validator_link = workspace / "checker-link"
        try:
            validator_link.symlink_to(checker)
        except OSError:
            validator_link = None
        candidates = [str(checker), f"./{checker.relative_to(workspace).as_posix()}"]
        if validator_link is not None:
            candidates.append(str(validator_link))
        monkeypatch.setenv("PATH", str(checker.parent) + os.pathsep + os.environ["PATH"])
        candidates.append(checker.name)
        for command in candidates:
            argv[index] = json.dumps([command])
            preview_code, refused = smoke["_run_cli"]([*argv, *preview])
            assert preview_code == 1, refused.get("status")
            assert "validator executable must be outside the role workspace" in refused.get("error", "")
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        return
    if case == "no_selected_work":
        instance_flag = argv.index("--turn-instance-id")
        read_args = [*argv[:instance_flag], *argv[instance_flag + 2:], *preview]
        preview_code, planned = smoke["_run_cli"](read_args)
        assert preview_code == 0, planned.get("error")
        assert planned["status"] == "preview" and planned["dry_run"] is True
        assert planned["route"] == {"kind": "blocked", "selected_todo_id": None, "would_invoke_host": False}
        assert planned["codex_role_configuration"]["iteration_context"] == "fresh"
        assert all(value is False for value in planned["effects"].values())
        execute_code, refused = smoke["_run_cli"]([*read_args, "--execute"])
        assert execute_code == 1 and "route is not host executable" in refused.get("error", ""), refused.get("error")
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        return
    if case == "accepted":
        bad_code, invalid = smoke["_run_cli"]([*argv, *preview, "--iteration-context", "resume", "--execute"])
        assert bad_code == 1 and "requires fresh context" in invalid["error"]
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        ordinary_code, ordinary = smoke["_run_cli"](argv)
        assert ordinary_code == 0 and ordinary["dry_run"] is True, ordinary
        assert "codex_role_configuration" not in ordinary
        preview_code, planned = smoke["_run_cli"]([*argv, *preview])
        assert preview_code == 0 and planned["status"] == "preview", planned
        assert planned["dry_run"] is True
        assert planned["codex_role_configuration"] == {
            "host": "codex-cli", "execution_mode": "isolated-headless",
            "iteration_context": "fresh", "operator_input": False,
        }
        assert all(value is False for value in planned["effects"].values())
        assert "- native_iteration_context: fresh" in render_loopx_turn_execution_markdown(planned)
        assert "- native_roles_observed: none" in render_loopx_turn_execution_markdown(planned)
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
    if case == "scope_mismatch":
        preview_code, invalid = smoke["_run_cli"]([*argv, *preview])
        assert preview_code == 1 and "must match the admitted task and goal scope" in invalid["error"]
        assert not (tmp_path / "native-actions.jsonl").exists()
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
    if case == "rejected":
        preview += ["--iteration-context", "fresh"]
    if case in {"recovered", "recover_correction"}:
        run_host = executor._run_host_runner

        def interrupt_after_host(*args, **kwargs):
            assert run_host(*args, **kwargs)["ok"]
            raise SystemExit("Core lost before the original result checkpoint")

        with monkeypatch.context() as interrupted:
            interrupted.setattr(executor, "_run_host_runner", interrupt_after_host)
            with pytest.raises(SystemExit, match="before the original result checkpoint"):
                smoke["_run_cli"]([*argv, *preview, "--execute"])
        interrupted_journal, = (runtime / "goals" / goal / "turns").glob("*.json")
        before = json.loads(interrupted_journal.read_bytes())
        assert before["completed_phases"] == [] and before["host_attempt_count"] == 1
        assert smoke["_quota_spend_count"](runtime) == 0
        index = argv.index("--turn-instance-id")
        code, completed = smoke["_run_cli"]([*argv[:index], *argv[index+2:], *preview,
            "--resume-turn-key", before["turn_key"], "--execute"])
        assert completed["recovery"]["planned"]["resume_from"] == "validation"
        assert not completed["effects"]["host_invoked"]
    else:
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
    scenarios = {"accepted": ("committed", 0, 1), "rejected": ("failed", 1, 0),
        "aliased_session": ("failed", 1, 0), "recovered": ("committed", 0, 1), "usage_reset": ("committed", 0, 1),
        "corrected": ("committed", 0, 1), "recover_correction": ("committed", 0, 1),
        "correction_rejected": ("failed", 1, 0)}
    status, exit_code, spent = scenarios[case]
    assert code == exit_code and completed["status"] == status, completed
    assert observed["attempt"] == 1 and smoke["_quota_spend_count"](runtime) == spent
    assert all(native_id not in json.dumps(completed) for native_id in observed["sessions"].values())
    inspect_code, inspection = smoke["_run_cli"]([*argv[:6], "turn", "inspect-journal", "--goal-id", goal,
        "--agent-id", smoke["AGENT_ID"], "--turn-key", key, "--retry-failed-turn"])
    assert inspect_code == 0 and inspection["codex_role_preview"] == completed["codex_role_preview"]
    assert inspection["codex_role_configuration"] == {
        "host": "codex-cli", "execution_mode": "isolated-headless",
        "iteration_context": "fresh", "operator_input": False,
    }
    if case == "accepted":
        assert planned["codex_role_configuration"] == inspection["codex_role_configuration"]
    assert "host_attempt_usage" not in inspection and "host_attempt_usage" not in json.loads(first)
    calls = [json.loads(line) for line in activity.read_text().splitlines()]
    if case == "aliased_session":
        assert completed["reason"] == "codex_role_session_identity_changed"
        assert observed["sessions"] == {"controller": "controller-session"}
        assert len(calls) == 2
        assert inspection["recovery_decision"]["reason"] == "native_role_attempt_reconciliation_required"
    else:
        assert observed["sessions"] == {"controller": "controller-session", "worker": "worker-session"}
        assert completed["codex_role_preview"]["observed_roles"] == ["controller", "worker"]
        expected_usage = {"worker": {"input_tokens": 30, "output_tokens": 12}}
        if correction:
            expected_usage["controller"] = {"input_tokens": 150, "output_tokens": 54, "cached_input_tokens": 6}
        elif case != "usage_reset":
            expected_usage["controller"] = {"input_tokens": 120, "output_tokens": 45, "cached_input_tokens": 5}
        assert observed["token_usage"] == completed["codex_role_preview"]["token_usage"] == expected_usage
        assert completed["codex_role_preview"]["unobserved_usage_roles"] == (["controller"] if case == "usage_reset" else [])
        for rendered in (render_loopx_turn_execution_markdown(completed),
                         render_loopx_turn_journal_inspection_markdown(inspection)):
            assert "- native_roles_observed: controller, worker" in rendered
            assert '- worker_token_usage: {"input_tokens": 30, "output_tokens": 12}' in rendered
            if case == "usage_reset":
                assert "- unobserved_usage_roles: controller" in rendered
            assert all(native_id not in rendered for native_id in observed["sessions"].values())
        expected_calls = [["controller-session", False], ["worker-session", False], ["controller-session", True]]
        if correction:
            expected_calls.append(["controller-session", True])
            assert observed["native_calls"]["worker"]["sequence"] == 1
            assert observed["native_calls"]["controller"]["sequence"] == 3
            assert observed["native_calls"]["controller"]["receipt_correction"] is True
            assert inspection["codex_role_preview"]["native_calls"]["controller"]["receipt_correction"] is True
            assert "(returned, receipt correction)" in render_loopx_turn_journal_inspection_markdown(inspection)
        assert calls == expected_calls
        if correction == "rejected":
            assert completed["validation_stage"] == "host_result_contract"
            assert not completed["effects"]["quota_spent"]
    index = argv.index("--turn-instance-id")
    replay_code, replay = smoke["_run_cli"]([*argv[:index], *argv[index+2:], "--resume-turn-key", key, "--execute"])
    assert replay_code == exit_code and replay["status"] == status, replay
    assert not replay["effects"]["host_invoked"] and journal.read_bytes() == first
    assert [json.loads(line) for line in activity.read_text().splitlines()] == calls
    if case == "accepted":
        from loopx.control_plane.turn_driver.executor import MATERIAL_HOST_RESULT_KINDS, STOP_HOST_RESULT_KINDS

        def kinds(phase):
            schema = json.loads((tmp_path / (phase + ".json")).read_bytes())
            return set(schema["properties"]["result"]["anyOf"][0]["properties"]["result_kind"]["enum"])

        assert kinds("initial") == STOP_HOST_RESULT_KINDS
        assert kinds("assessment") == STOP_HOST_RESULT_KINDS | MATERIAL_HOST_RESULT_KINDS
        identical_code, identical = smoke["_run_cli"]([
            *argv, *preview, "--iteration-context", "fresh", "--execute",
        ])
        assert identical_code == 1 and "already settled" in identical["error"], identical
        assert key in identical["error"]
        assert journal.read_bytes() == first
        assert [json.loads(line) for line in activity.read_text().splitlines()] == calls
        assert smoke["_quota_spend_count"](runtime) == 1


@pytest.mark.parametrize("policy_source", ["cli", "goal"])
def test_codex_role_context_strategy_preflight_avoids_turn_start(tmp_path, monkeypatch, policy_source):
    from loopx.cli_commands import lark_inbox

    smoke = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    project, runtime, workspace, registry = smoke["_write_fixture"](tmp_path, turn_count=1)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "native-profile"))
    (workspace / "work/docs").mkdir(parents=True)
    goal, marker = smoke["GOAL_ID"], smoke["MARKER_NAME"]
    goal_state = project / ".codex/goals" / goal / "ACTIVE_GOAL_STATE.md"
    goal_state.write_text(
        goal_state.read_text().replace(marker, "work/" + marker)
        .replace(" priority=P0 -->", " priority=P0 required_write_scopes=work/** -->")
    )
    config = json.loads(registry.read_text().replace('"docs/**"', '"work/**"'))
    strategy = ["--context-strategy-mode", "auto"]
    if policy_source == "goal":
        config["goals"][0].setdefault("policy", {})["context_strategy"] = {"mode": "auto"}
        strategy = []
    registry.write_text(json.dumps(config))
    smoke["initialize_canonical_source_fixture"](runtime, goal, state_path=goal_state, provider="file")
    expected = smoke["_marker_value"](1)
    codex_bin = _codex_fixture(tmp_path, marker=marker, expected=expected, collide=False, reset_usage=False)
    argv = smoke["_base_argv"](registry=registry, runtime=runtime, workspace=workspace, codex_bin=codex_bin,
        model=None, timeout_seconds=25, expected_marker=expected, turn_instance_id="role-strategy-preflight")
    index = argv.index("--validation-command-json") + 1
    argv[index] = argv[index].replace(marker, "work/" + marker)
    starts = []
    dispatch = lark_inbox.dispatch_goal_lark_turn_start_hooks

    def record_start(**kwargs):
        starts.append(kwargs["goal_id"])
        return dispatch(**kwargs)

    monkeypatch.setattr(lark_inbox, "dispatch_goal_lark_turn_start_hooks", record_start)
    preview = [*argv, "--iteration-context", "fresh", "--codex-controller-worker-preview", "work", "--execute"]
    code, rejected = smoke["_run_cli"]([*preview, *strategy])
    assert code == 1 and "cannot adopt an automatic context strategy" in rejected["error"]
    assert rejected.get("error_code") == "codex_role_context_strategy_incompatible"
    assert starts == []
    assert not (tmp_path / "native-actions.jsonl").exists()
    assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
    assert smoke["_quota_spend_count"](runtime) == 0

    before_retry = registry.read_bytes()
    code, previewed = smoke["_run_cli"]([*preview[:-1], "--context-strategy-mode", "off"])
    assert code == 0 and previewed["status"] == "preview", previewed
    assert all(value is False for value in previewed["effects"].values())
    assert registry.read_bytes() == before_retry

    code, accepted = smoke["_run_cli"]([*preview, "--context-strategy-mode", "off"])
    assert code == 0 and accepted["status"] == "committed", accepted
    assert starts == [goal]
    assert smoke["_quota_spend_count"](runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("recover_first", [False, True], ids=["settled", "recovered"])
def test_new_turn_continues_only_the_latest_pair_from_the_original_goal_creation(
    tmp_path, monkeypatch, provider, recover_first,
):
    smoke = runpy.run_path(str(Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"))
    workspace, runtime = tmp_path / "project", tmp_path / "runtime"
    registry = workspace / ".loopx/registry.json"
    (workspace / "work/docs").mkdir(parents=True)
    config = runtime / "machine/configuration.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1", "new_goal_provider": provider,
            "canonical_creation": True, "new_goal_handoff_mode": "soft_claim"},
    }}))
    native_profile = tmp_path / "native-profile"
    monkeypatch.setenv("CODEX_HOME", str(native_profile))
    goal, agent, marker = (smoke[key] for key in ("GOAL_ID", "AGENT_ID", "MARKER_NAME"))
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]

    def setup(*args):
        code, result = smoke["_run_cli"]([*prefix, *args])
        assert code == 0, result
        return result

    created = setup("connect", "--project", str(workspace), "--goal-id", goal,
        "--objective", "Preserve the original native role pair", "--write-scope", "work/**", "--no-global-sync")
    assert created["storage_selection"]["provider"] == provider
    setup("configure-goal", "--goal-id", goal, "--registered-agent", agent, "--agent-model", "peer_v1", "--execute")
    shared = tmp_path / "shared"
    shared.mkdir()
    shared_registry = shared / "registry.global.json"
    source = json.loads(registry.read_bytes())
    assert Path(source["common_runtime_root"]) == runtime
    shared_registry.write_text(json.dumps({
        **source, "registry_role": "global-local", "common_runtime_root": str(shared),
        "goals": [{**row, "source_registry": str(registry)} for row in source["goals"]],
    }))
    setup("todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
        "--text", "Independently check the shared artifact", "--task-class", "advancement_task",
        "--required-write-scope", "work/**", "--operation-id", "native-role-work")
    expected = smoke["_marker_value"](1)
    probe = tmp_path / "native-queue-probe"
    probe.mkdir()
    executable = _codex_fixture(tmp_path, marker=marker, expected=expected, collide=False, reset_usage=False,
        queue_probe=probe)

    def arguments(instance, context, *extra, resume_key=None):
        argv = smoke["_base_argv"](registry=registry, runtime=runtime, workspace=workspace, codex_bin=executable,
            model=None, timeout_seconds=30, expected_marker=expected, turn_instance_id=instance)
        index = argv.index("--validation-command-json") + 1
        argv[index] = argv[index].replace(marker, "work/" + marker)
        if resume_key is not None:
            index = argv.index("--turn-instance-id")
            argv[index:index + 2] = ["--resume-turn-key", resume_key]
        if context is not None:
            argv += ["--iteration-context", context]
        return [*argv, "--codex-controller-worker-preview", "work", "--execute", *extra]

    def run(instance, context, *extra, resume_key=None):
        return smoke["_run_cli"](arguments(instance, context, *extra, resume_key=resume_key))

    if not recover_first:
        preview = arguments("initial-role-pair", "fresh", "--codex-controller-input")
        preview.remove("--execute")
        code, plan = smoke["_run_cli"](preview)
        assert code == 0 and plan["status"] == "preview", plan
        assert not list((runtime / "goals" / goal / "turns").glob("*.json"))
        assert smoke["_quota_spend_count"](runtime) == 0
        assert not list(probe.iterdir())

    if recover_first:
        from loopx.control_plane.turn_driver import codex_roles

        run_roles = codex_roles.run_codex_roles

        def lose_core_before_usage(request, *, record_observation, **kwargs):
            def record(fields):
                if "token_usage" in fields:
                    raise SystemExit("Core lost before final role usage")
                record_observation(fields)

            return run_roles(request, record_observation=record, **kwargs)

        with monkeypatch.context() as interrupted:
            interrupted.setattr(codex_roles, "run_codex_roles", lose_core_before_usage)
            with pytest.raises(SystemExit, match="before final role usage"):
                run("initial-role-pair", "fresh")
        pending, = (runtime / "goals" / goal / "turns").glob("*.json")
        journal = json.loads(pending.read_bytes())
        assert journal["completed_phases"] == [] and smoke["_quota_spend_count"](runtime) == 0
        code, first = run("initial-role-pair", "fresh", resume_key=journal["turn_key"])
        assert first["recovery"]["planned"]["resume_from"] == "validation"
        assert not first["effects"]["host_invoked"]
        assert "token_usage" not in first["codex_role_preview"]
    else:
        code, first = run("initial-role-pair", "fresh")
    assert code == 0 and first["status"] == "committed", first
    first_key = first["resume_turn_key"]
    original = turn_journal_path(runtime, goal_id=goal, turn_key=first_key)
    snapshot = original.read_bytes()
    continuation = ("--codex-controller-worker-continue-from", first_key)
    activity = tmp_path / "native-actions.jsonl"
    before = activity.read_bytes()
    code, profile_changed = run("changed-role-profile", "resume", *continuation, "--codex-reasoning-effort", "high")
    assert code == 1 and "differs in Goal creation, profile or binding scope" in profile_changed["error"]

    registration = registry.read_bytes()
    different_creation = json.loads(registration)
    different_creation["goals"][0]["creation_operation_id"] = "goal-create:replacement"
    registry.write_text(json.dumps(different_creation))
    try:
        preview = arguments("changed-role-creation", "fresh", "--codex-controller-input")
        preview.remove("--execute")
        code, rejected = smoke["_run_cli"](preview)
        assert code == 1 and "requires the original canonical Goal creation" in rejected["error"]
        code, creation_changed = run("changed-role-creation", "resume", *continuation)
        assert code == 1 and "requires the original canonical Goal creation" in creation_changed["error"]
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 1
    finally:
        registry.write_bytes(registration)

    def wait_for(condition, message):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(0.04)
        pytest.fail(message)

    (probe / "armed").touch()
    invoker = [sys.executable, "-m", "loopx.entrypoint"]

    def controller_arguments(action, turn_key, *options):
        return [*prefix, "turn", action, "--goal-id", goal,
            "--agent-id", agent, "--turn-key", turn_key, "--match-codex-controller-session",
            "controller-session", *options]

    def controller_command(action, turn_key, *options, text=None):
        return subprocess.run([*invoker, *controller_arguments(action, turn_key, *options)],
            input=text, text=True, capture_output=True, timeout=18)

    def submit_followup(turn_key, operation):
        return controller_command("submit-controller-input", turn_key, "--worker-sequence", "1",
            "--operation-id", operation, "--execute", text="Read the draft status")

    def read_by_session(session, entry_registry=shared_registry):
        return smoke["_run_cli"]([
            "--registry", str(entry_registry), "--format", "json", "turn", "inspect-journal",
            "--match-codex-controller-session", session,
        ])

    with subprocess.Popen([*invoker, *arguments("continued-role-pair", None, *continuation,
            "--codex-controller-input")], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
        try:
            wait_for((probe / "worker-started").exists, "The original Worker never started")
            current, = [path for path in original.parent.glob("*.json") if path != original]
            turn_key = f"sha256:{current.stem}"

            def role_observation():
                return json.loads(current.read_bytes()).get("codex_role_observation", {})

            def original_worker_returned():
                return role_observation().get("native_calls", {}).get("worker", {}).get("returned")

            wait_for(lambda: role_observation().get("sessions", {}).get("worker") == "worker-session",
                "The original Worker identity was unavailable")
            code, discovered = read_by_session("controller-session")
            assert code == 0, discovered
            assert discovered["controller_turn"] == {"goal_id": goal, "agent_id": agent, "turn_key": turn_key}
            assert discovered["controller_goal_activation"]["state"] == "active"
            assert discovered["codex_role_configuration"] == {
                "host": "codex-cli", "execution_mode": "isolated-headless",
                "iteration_context": "resume", "operator_input": True,
            }
            code, worker_readback = read_by_session("worker-session")
            assert code == 0 and worker_readback["controller_turn"] is None, worker_readback
            assert not (shared / "controller-sessions").exists()
            assert len(list((native_profile / "loopx" / "controller-sessions").glob("*.json"))) == 1
            pending_journal = current.read_bytes()
            submit = submit_followup(turn_key, "original-user-followup")
            assert submit.returncode == 0, submit.stdout
            wait_for((probe / "reply-started").exists, "The original Controller never started its reply")
            (probe / "release-worker").touch()
            wait_for(original_worker_returned, "Worker return is blocked by the original Controller reply")
            assert process.poll() is None and smoke["_quota_spend_count"](runtime) == 1
            (probe / "release-reply").touch()
            stdout, stderr = process.communicate(timeout=18)
        finally:
            (probe / "release-worker").touch()
            (probe / "release-reply").touch()
            if process.poll() is None:
                process.kill()
    code, second = process.returncode, json.loads(stdout)
    assert code == 0 and second["status"] == "committed" and second["resume_turn_key"] != first_key, second
    observed = [json.loads(line) for line in activity.read_bytes()[len(before):].splitlines()]
    assert observed == [["controller-session", True], ["worker-session", True],
        ["controller-session", True], ["controller-session", True]]
    assert original.read_bytes() == snapshot and smoke["_quota_spend_count"](runtime) == 2
    disconnected = shared / "disconnected.json"
    missing = json.loads(shared_registry.read_bytes())
    missing["goals"][0]["source_registry"] = str(tmp_path / "unavailable.json")
    disconnected.write_text(json.dumps(missing))
    code, ordinary = read_by_session("ordinary-codex-session", disconnected)
    assert code == 0 and ordinary["controller_turn"] is None, ordinary
    code, unavailable = read_by_session("controller-session", disconnected)
    assert code == 1 and "source_registry is unavailable" in unavailable["error"], unavailable
    code, restored = read_by_session("controller-session")
    assert code == 0 and restored["controller_turn"]["turn_key"] == turn_key, restored
    assert restored["journal_status"] == "committed"
    with monkeypatch.context() as other_profile:
        other_profile.setenv("CODEX_HOME", str(tmp_path / "other-native-profile"))
        code, unbound = read_by_session("controller-session")
        assert code == 0 and unbound["controller_turn"] is None, unbound
    before = activity.read_bytes()
    code, stale = run("stale-role-pair", "resume", *continuation)
    assert code == 1 and "latest completion" in stale["error"]
    assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 2

    # Reuse the real pending snapshot in this isolated fixture after its
    # executor has released the lock. The original inbox is still durable.
    settled_journal = current.read_bytes()
    inbox = current.parent / "controller-input" / current.name
    retained_input = inbox.read_bytes()
    try:
        current.write_bytes(pending_journal)
        inspection = controller_command("inspect-journal", turn_key)
        assert inspection.returncode == 0, inspection.stdout
        assert json.loads(inspection.stdout)["controller_execution_lost"] is True
        replay = submit_followup(turn_key, "original-user-followup")
        assert replay.returncode == 0 and json.loads(replay.stdout)["replayed"] is True, replay.stdout
        refused = submit_followup(turn_key, "new-after-executor-exit")
        assert refused.returncode == 1, refused.stdout
        assert json.loads(refused.stdout)["error_code"] == "controller_input_worker_changed", refused.stdout
        assert inbox.read_bytes() == retained_input
        assert current.read_bytes() == pending_journal
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 2

        # Put Stop between the active attachment read and the inbox write.
        artifact_mutation = turn_controller_input.turn_runtime_artifact_mutation

        @contextmanager
        def stop_before_mutation(path):
            stopped = set_goal_activation_state(registry_path=registry, goal_id=goal,
                state="stopped", actor_kind="owner", runtime_root_override=str(runtime), execute=True)
            assert stopped["ok"] and stopped["written"], stopped
            with artifact_mutation(path):
                yield

        with exclusive_file_lock(current), monkeypatch.context() as racing:
            active = controller_command("inspect-journal", turn_key)
            assert active.returncode == 0, active.stdout
            projected = json.loads(active.stdout)
            assert projected["controller_goal_activation"]["state"] == "active"
            assert not projected.get("controller_execution_lost")
            racing.setattr(turn_controller_input, "turn_runtime_artifact_mutation", stop_before_mutation)
            with TextIOWrapper(BytesIO(b"Continue after the stale read"), encoding="utf-8") as stdin:
                racing.setattr(sys, "stdin", stdin)
                code, refused_after_stop = smoke["_run_cli"](controller_arguments(
                    "submit-controller-input", turn_key, "--worker-sequence", "1",
                    "--operation-id", "new-after-committed-stop", "--execute"))
        assert code == 1 and not refused_after_stop["ok"], refused_after_stop
        assert refused_after_stop["error_code"] == "controller_input_unavailable"
        after_stop = controller_command("inspect-journal", turn_key)
        assert after_stop.returncode == 0, after_stop.stdout
        stopped_projection = json.loads(after_stop.stdout)
        assert stopped_projection["controller_goal_activation"]["state"] == "stopped"
        assert [row["operation_id"] for row in stopped_projection["controller_inputs"]] == ["original-user-followup"]
        assert inbox.read_bytes() == retained_input and current.read_bytes() == pending_journal
        assert activity.read_bytes() == before and smoke["_quota_spend_count"](runtime) == 2
    finally:
        current.write_bytes(settled_journal)


@pytest.mark.parametrize(("scope", "next_todo", "allowed"), [
    ("todo", "first", True),
    ("todo", "second", False),
    ("agent", "second", True),
])
def test_codex_role_predecessor_respects_projected_session_binding_scope(
    tmp_path, monkeypatch, scope, next_todo, allowed,
):
    from loopx.control_plane.turn_driver import codex_role_continuity as continuity
    from loopx.control_plane.turn_driver.driver import LoopXTurnRoute, _session_plan

    def source(todo, mode):
        lineage = {"goal_id": "goal", "agent_id": "agent", "todo_id": todo, "action_hash": "action"}
        session, error = _session_plan(
            route=LoopXTurnRoute.READY_FOR_HOST, lineage=lineage,
            session_binding=None, iteration_context_policy=mode, session_scope=scope,
        )
        assert error is None
        assert ("binding_scope" in session["context_policy"]) is (scope == "agent")
        return {"lineage": lineage, "session": session, "goal_ref": {"goal_id": "goal"},
                "host": {"codex_role_native_profile": "profile"}}

    roles = {"controller": "controller-session", "worker": "worker-session"}
    original = {"status": "committed", "plan": source("first", "fresh"),
                "codex_role_observation": {"sessions": roles, "controller_input_sha256": "controller-input",
                                           "worker_input_sha256": "worker-input"}}
    reads = []
    monkeypatch.setattr(continuity, "turn_host_lineage", lambda source: source["lineage"])
    monkeypatch.setattr(continuity, "load_turn_journal", lambda _path: original)
    monkeypatch.setattr(continuity, "interpret_turn_journal_projection", lambda *_args, **_kwargs: {"journal_consistent": True})

    def native_rollout(_home, session):
        reads.append(session)
        return tmp_path / session

    monkeypatch.setattr(continuity, "indexed_active_codex_rollout", native_rollout)
    monkeypatch.setattr(continuity, "read_completed_exec_turn_message", lambda *_args, **_kwargs: "return")

    def continue_from_original():
        return continuity.resolve_role_predecessor(
            source(next_todo, "resume"), runtime_root=tmp_path, turn_key="sha256:" + "0" * 64,
            workspace=tmp_path, home=tmp_path, profile="profile", creation_binding=None,
        )

    if allowed:
        assert continue_from_original() == roles
        assert reads == list(roles.values())
    else:
        with pytest.raises(ValueError, match="differs in Goal creation, profile or binding scope"):
            continue_from_original()
        assert reads == []


def test_effective_launch_config_projects_fold_keep_raw_and_git_vs_non_git_markdown():
    from loopx.capabilities.turn_execution_config import project_effective_launch_configuration

    fp = "a" * 64
    git_keep_raw = project_effective_launch_configuration(
        role_launch_fingerprint=fp,
        host_capabilities={
            "host_id": "codex-cli",
            "integration_tier": "boundary_cli",
            "supported_capabilities": ["fold_and_prefetch", "session_fork"],
        },
        turn_execution_config={"fold": {"enabled": False, "mode": "off", "source": "default"}},
        workspace_is_git_repo=True,
    )
    assert git_keep_raw["schema_version"] == "loopx_effective_launch_config_v0"
    assert git_keep_raw["startup_fingerprint"] == fp
    assert git_keep_raw["startup_fingerprint_short"] == "a" * 12
    assert git_keep_raw["fold"]["effective_mode"] == "keep_raw"
    assert git_keep_raw["fold"]["keep_raw_fallback"] is True
    assert git_keep_raw["fold"]["fallback_reason"] == "fold_disabled"
    assert git_keep_raw["workspace_isolation"] == {
        "mode": "git_worktree",
        "rollback_safe": True,
        "non_git_degraded": False,
    }

    non_git_unsupported = project_effective_launch_configuration(
        role_launch_fingerprint=fp,
        host_capabilities={
            "host_id": "generic-cli",
            "integration_tier": "boundary_cli",
            "supported_capabilities": [],
        },
        turn_execution_config={"fold": {"enabled": True, "mode": "high_watermark", "source": "cli"}},
        workspace_is_git_repo=False,
    )
    assert non_git_unsupported["fold"]["effective_mode"] == "keep_raw"
    assert non_git_unsupported["fold"]["keep_raw_fallback"] is True
    assert non_git_unsupported["fold"]["fallback_reason"] == "host_unsupported"
    assert non_git_unsupported["workspace_isolation"] == {
        "mode": "non_git_degraded",
        "rollback_safe": False,
        "non_git_degraded": True,
    }

    rendered = render_loopx_turn_execution_markdown({
        "status": "preview",
        "effective_launch_config": non_git_unsupported,
    })
    assert f"- startup_fingerprint: {'a' * 12} ({fp})" in rendered
    assert "effective_fold_mode: keep_raw" in rendered
    assert "reason=host_unsupported" in rendered
    assert "workspace_isolation: non_git_degraded (rollback_safe=False, non_git_degraded=True)" in rendered

    with pytest.raises(ValueError, match="64-character lowercase hex"):
        project_effective_launch_configuration(
            role_launch_fingerprint="not-a-sha",
            host_capabilities=None,
            turn_execution_config=None,
            workspace_is_git_repo=True,
        )
