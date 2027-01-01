"""Actual help entrypoints expose one grammar, without touching Goal state."""
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.cli import build_parser
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from tests.control_plane.canonical_authority_fixture import promoted_create_fixture

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("command,expected,absent", [
    (["task-lease", "inspect"], ["--goal-id", "--todo-id"], ["--owner", "--expected-version"]),
    (["task-lease", "renew"], ["--owner", "--expected-version", "--ttl-seconds"], ["--new-owner", "--write-scope"]),
    (["task-lease", "transfer"], ["--new-owner", "--transfer-claim"], ["--write-worktree"]),
    (["task-lease", "acquire"], ["--write-worktree", "--write-scope"], ["--new-owner"]),
    (["task-lease", "release"], ["--expected-version"], ["--ttl-seconds"]),
    (["todo", "list"], ["--todo-id", "--thin", "--limit"], ["--claimed-by", "--next-agent-todo"]),
    (["todo", "claim"], ["--claimed-by", "--claim-operation-id"],
     ["--note", "--next-agent-todo", "--task-lease-expected-version", "--task-lease-idempotency-key"]),
    (["todo", "update"], ["--note", "--update-operation-id", "--validation-command", "--resume-when"],
     ["--next-agent-todo", "--decision-outcome", "--result-file", "--task-lease-expected-version"]),
    (["todo", "add"],
     ["--role", "--text", "--operation-id", "--agent-id", "--replan-obligation-id",
      "--turn-instance-id", "--validation-command", "--resume-when",
      "--capability-gap-status", "--cadence"],
     ["--clear-claim", "--self-merged", "--next-agent-todo", "--result-file", "--execute", "--evidence"]),
    (["todo", "complete"],
     ["--todo-id", "--note", "--evidence", "--result-file", "--completion-identity-key",
      "--no-follow-up", "--next-agent-todo", "--successor-todo-id", "--capability-gap-status"],
     ["--resume-when", "--cadence", "--excluded-agent", "--operation-id", "--text"]),
    (["todo", "supersede"],
     ["--todo-id", "--reason", "--claim-operation-id", "--next-agent-todo",
      "--next-user-todo", "--successor-todo-id"],
     ["--no-follow-up", "--decision-outcome", "--claimed-by", "--result-file", "--cadence"]),
    (["todo", "archive-completed"],
     ["--role", "--project", "--state-file", "--max-active-done", "--execute"],
     ["--todo-id", "--next-agent-todo", "--decision-outcome", "--evidence", "--cadence", "--dry-run"]),
    (["todo", "receipt"], ["--operation-id"], ["--todo-id", "--claimed-by"]),
    (["todo", "result-read"], ["--todo-id"], ["--text", "--claimed-by"]),
    (["todo", "plan"], ["--agent-id", "--text"], ["--claimed-by", "--todo-id"]),
    (["todo", "project-markdown"], ["--provider-revision", "--execute"], ["--claimed-by"]),
])
def test_action_help_from_real_cli_with_unavailable_registry(tmp_path, command, expected, absent):
    registry = tmp_path / "does-not-exist.json"
    result = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(registry),
                             *command, "--help"], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert " ".join(command) in result.stdout.splitlines()[0]
    # Check option declarations, not mentions inside conditional guidance.
    declared = [line.strip().split()[0] for line in result.stdout.splitlines()
                if line.startswith("  --")]
    assert all(flag in declared for flag in expected)
    assert all(flag not in declared for flag in absent)
    assert not registry.exists()


def test_supersede_help_explains_the_retained_claim_reference(capsys):
    with pytest.raises(SystemExit) as exited:
        build_parser().parse_args(["todo", "supersede", "--help"])
    assert exited.value.code == 0
    output = capsys.readouterr().out
    declared = [line.strip().split()[0] for line in output.splitlines() if line.startswith("  --")]
    assert "--claim-operation-id" in declared
    assert "update/complete/supersede" in output
    assert "--task-lease-idempotency-key" not in declared
    assert "--task-lease-expected-version" not in declared


def test_action_help_keeps_required_usage_and_lists_optional_grammar_once(capsys):
    parser = build_parser()
    command = ["todo", "update", "--goal-id", "fixture", "--todo-id", "todo_a", "--note", "progress"]
    before = vars(parser.parse_args(command))
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "update", "--help"])
    assert exited.value.code == 0
    output = capsys.readouterr().out
    usage = output.split("\n\n", 1)[0]
    assert "--goal-id" in usage and "[options]" in usage
    assert "--note" not in usage and "--note NOTE" in output
    assert vars(parser.parse_args(command)) == before


def test_help_does_not_mutate_reused_parser_or_change_claim_input(capsys):
    parser = build_parser()
    command = ["todo", "claim", "--goal-id", "fixture", "--todo-id", "todo_a",
               "--claimed-by", "peer", "--task-lease-expected-version", "0"]
    before = vars(parser.parse_args(command))
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "list", "--help"])
    assert exited.value.code == 0
    assert vars(parser.parse_args(command)) == before
    with pytest.raises(SystemExit):
        parser.parse_args(["todo", "--help"])
    assert "--next-agent-todo" in capsys.readouterr().out


@pytest.mark.parametrize("action,limit", [
    ("add", 15_000),
    ("complete", 10_000),
    ("supersede", 7_000),
    ("archive-completed", 2_000),
])
def test_todo_lifecycle_help_is_bounded_without_changing_parser(capsys, monkeypatch, action, limit):
    monkeypatch.setenv("COLUMNS", "80")
    parser = build_parser()
    # Action-scoped help is a projection of the common parser, not a new
    # validation or state-mutation path.
    argv = ["todo", action, "--goal-id", "fixture"]
    before = vars(parser.parse_args(argv))
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", action, "--help"])
    assert exited.value.code == 0
    output = capsys.readouterr().out
    usage = output.split("\n\n", 1)[0]
    assert f"todo {action}" in usage
    assert "--goal-id" in usage and "[options]" in usage
    assert len(output.encode("utf-8")) <= limit
    assert vars(parser.parse_args(argv)) == before

    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "--help"])
    assert exited.value.code == 0
    assert "--next-agent-todo" in capsys.readouterr().out


def test_archive_help_preview_matches_real_state_readback(tmp_path, capsys):
    registry, runtime, state = promoted_create_fixture(tmp_path, provider="sqlite")

    def cli(*args):
        code, payload = run_json_cli_result(
            "todo", *args, "--goal-id", "goal-a",
            registry_path=registry, runtime_root=runtime,
        )
        assert code == 0, payload
        return payload

    todo_id = cli("add", "--role", "user", "--text", "Completed fixture",
                  "--task-class", "user_action", "--operation-id", "archive-help")["todo_id"]
    cli("complete", "--todo-id", todo_id, "--agent-id", "agent-a",
        "--no-follow-up", "--note", "Accepted fixture")
    parser = build_parser()
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "archive-completed", "--help"])
    assert exited.value.code == 0
    output = " ".join(capsys.readouterr().out.split())
    assert "omit --execute to preview without writing" in output
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "--help"])
    assert exited.value.code == 0
    parent = capsys.readouterr().out
    assert "--dry-run" in parent and "--evidence" in parent

    before = state.read_bytes()
    args = ("archive-completed", "--role", "user", "--max-active-done", "0")
    preview = cli(*args)
    assert preview["dry_run"] is True
    assert state.read_bytes() == before
    code, conflict = run_json_cli_result(
        "todo", *args, "--goal-id", "goal-a", "--dry-run", "--execute",
        registry_path=registry, runtime_root=runtime,
    )
    assert code == 1 and conflict["ok"] is False, conflict
    assert "--dry-run" in conflict["error"] and "--execute" in conflict["error"]
    assert state.read_bytes() == before
    archived = cli(*args, "--execute")
    assert archived["dry_run"] is False
    assert archived["moved_todo_ids"] == [todo_id]
    assert state.read_bytes() != before


def test_todo_index_routes_to_action_grammar_without_expanding_every_description(capsys):
    parser = build_parser()
    with pytest.raises(SystemExit) as exited:
        parser.parse_args(["todo", "--help"])
    assert exited.value.code == 0
    parent = capsys.readouterr().out
    assert len(parent.encode()) < 5_000
    assert "todo <action> --help" in parent
    assert "supersede" in parent and "--reason" in parent
    assert "--task-lease-idempotency-key" not in parent
    for action, present, absent in [
        ("update", "--text", "--next-agent-todo"),
        ("supersede", "--reason", "--text"),
        ("complete", "--evidence", "--reason"),
        ("supervise", "--execute", "--evidence"),
    ]:
        with pytest.raises(SystemExit):
            parser.parse_args(["todo", action, "--help"])
        flags = {line.strip().split()[0] for line in capsys.readouterr().out.splitlines()
                 if line.startswith("  --")}
        assert present in flags and absent not in flags


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_wrong_outcome_fields_cannot_close_a_todo(tmp_path, provider):
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)

    def cli(*args, expected=0):
        code, result = run_json_cli_result(
            "todo", *args, "--goal-id", "goal-a", registry_path=registry, runtime_root=runtime,
        )
        assert code == expected, result
        return result

    tid = cli("add", "--role", "agent", "--text", "Check A", "--claimed-by", "agent-a",
              "--task-class", "advancement_task", "--action-kind", "test")["todo_id"]
    target = ("--todo-id", tid, "--agent-id", "agent-a")
    for action, option, value in [
        ("complete", "--reason", "Removed"), ("complete", "--reason", ""),
        ("complete", "--text", "Check B"), ("supersede", "--text", "Check B"),
        ("supersede", "--evidence", "Passed"),
    ]:
        failure = cli(action, *target, option, value, expected=1)
        assert option in failure["error"] and f"todo {action} --help" in failure["error"]
        row = cli("list", "--todo-id", tid)["todo"]
        assert row["todo_id"] == tid and row["status"] == "open" and not row["done"]
    cli("update", *target, "--text", "Check B")
    row = cli("list", "--todo-id", tid)["todo"]
    assert row["todo_id"] == tid and row["text"].endswith("Check B") and not row["done"]
    cli("supersede", *target, "--reason", "Removed from scope")
    row = cli("list", "--todo-id", tid)["todo"]
    assert row["done"] and row["todo_id"] == tid
