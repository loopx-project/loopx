"""A changed, registered smoke can use spare capacity without displacing coverage."""

from loopx.canary.planner import build_catalog_canary_plan
from loopx.canary.premerge import build_premerge_validation_gate
from loopx.canary.runner import build_canary_smoke_suite_run


CLI = "examples/control_plane/todo-cli-smoke.py"
WRITE = "examples/control_plane/todo-write-correctness-smoke.py"


def test_standard_premerge_adds_only_the_changed_todo_checks_after_existing_checks() -> None:
    gate = build_premerge_validation_gate(
        changed_files=[WRITE, CLI, WRITE], tier="standard", execute=False
    )
    commands = [check["command"] for check in gate["catalog_run"]["selected_checks"]]
    assert commands[-2:] == ["python3 " + CLI, "python3 " + WRITE]
    assert len(commands) == len(set(commands)) <= 10
    assert "python3 examples/control_plane/todo-contract-smoke.py" in commands[:-2]
    assert "python3 examples/control_plane/task-lease-runtime-smoke.py" not in commands
    limited = build_canary_smoke_suite_run(
        suite="catalog-plan", changed_files=[CLI, WRITE], limit=3, execute=False
    )
    assert [check["command"] for check in limited["selected_checks"]] == commands[:3]


def test_changed_script_respects_tier_scope_and_exact_path() -> None:
    deep = "examples/control_plane/todo-concurrent-write-lock-smoke.py"
    unknown = "examples/control_plane/todo-unknown-smoke.py"
    plan = build_catalog_canary_plan(
        changed_files=[CLI + ".bak", "docs/" + WRITE, deep, unknown], surfaces=[CLI]
    )
    for path in (CLI, WRITE, deep, unknown):
        assert "python3 " + path not in plan["commands"]
    scoped = build_catalog_canary_plan(changed_files=[WRITE], profiles=["todo-lifecycle"])
    assert "python3 " + WRITE not in scoped["commands"]
    family = build_catalog_canary_plan(changed_files=[WRITE], families=["State And Boundary"])
    assert "python3 " + WRITE not in family["commands"]


def test_script_match_precedes_the_per_profile_cutoff_only_in_an_unmatched_domain() -> None:
    plan = build_catalog_canary_plan(changed_files=["./" + WRITE], max_checks_per_profile=1)
    assert "python3 " + WRITE in plan["commands"]
    assert "python3 examples/control_plane/task-lease-runtime-smoke.py" not in plan["commands"]


def test_changed_script_already_selected_by_owner_runs_once() -> None:
    plan = build_catalog_canary_plan(changed_files=[CLI, "loopx/cli_commands/todo.py"])
    assert plan["commands"].count("python3 " + CLI) == 1
    assert "python3 examples/control_plane/todo-lifecycle-cli-smoke.py" in plan["commands"]
