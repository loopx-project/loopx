"""``publish-goal-route`` gives Goals held only by the shared registry a project route.

A Goal registered through the shared registry alone has no ``source_registry``: host
threads cannot bind to it and ``/loopx`` reads it as orphaned. The command appends each
such Goal to the registry of its project, and the ordinary sync records the route.
"""
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import loopx.bootstrap
from loopx.bootstrap import bootstrap_project
from loopx.configure_goal import configure_goal
from tests.control_plane.canonical_authority_fixture import (
    isolate_sqlite_runtime,
    run_json_cli_inprocess,
)

OBJECTIVE = "Deliver the report."


@pytest.fixture
def served(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    return runtime / "registry.global.json", project, runtime


def legacy(served_registry: Path, project: Path, runtime: Path, goal_id: str) -> dict:
    """Register a Goal the way the shared registry held it before it published project routes."""
    receipt = bootstrap_project(
        project=project, registry_path=served_registry, runtime_root=runtime, goal_id=goal_id,
        objective=OBJECTIVE, domain="project-goal-control-plane", role="primary", parent_goal_id=None,
        state_file=None, goal_doc=None, adapter_kind="generic_project_goal_v0", adapter_status="connected",
        next_probe=None, spawn_allowed=False, max_children=0, allowed_domains=[], write_scope=[],
        preserve_todos=True, force=False, dry_run=False, sync_global=False,
        creation_operation_id=f"operation-{goal_id}",
    )
    assert receipt["ok"], receipt
    # Chat registered the creating Agent on the Goal it held in the shared registry.
    configured = configure_goal(
        registry_path=served_registry, goal_id=goal_id, registered_agents=["claude-code"], execute=True,
    )
    assert configured.get("ok", True), configured
    return entry(served_registry, goal_id)


def entry(registry: Path, goal_id: str) -> dict:
    return next(row for row in json.loads(registry.read_text())["goals"] if row["id"] == goal_id)


def declare_source(served_registry: Path, goal_id: str, project_registry: Path) -> None:
    registry = json.loads(served_registry.read_text())
    row = next(row for row in registry["goals"] if row["id"] == goal_id)
    row["source_registry"] = str(project_registry.resolve())
    served_registry.write_text(json.dumps(registry))


def publish(*args: str, served_registry: Path, runtime: Path) -> tuple[int, dict]:
    return run_json_cli_inprocess(
        "publish-goal-route", *args, registry_path=served_registry, runtime_root=runtime,
    )


def test_publishing_a_goal_lets_a_host_thread_bind(served):
    served_registry, project, runtime = served
    assert "source_registry" not in legacy(served_registry, project, runtime, "legacy")
    project_registry = project / ".loopx" / "registry.json"

    code, refused = run_json_cli_inprocess(
        "register-agent", "--goal-id", "legacy", "--agent-id", "reviewer",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 1 and "publish-goal-route" in refused["error"]

    code, preview = publish("--goal-id", "legacy", served_registry=served_registry, runtime=runtime)
    assert code == 0 and preview["ok"] is True and preview["dry_run"] is True
    assert preview["routed_goal_ids"] == ["legacy"] and preview["written"] is False
    assert preview["results"][0]["action"] == "appended"
    assert not project_registry.exists() and "source_registry" not in entry(served_registry, "legacy")

    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 0 and published["ok"] is True and published["written"] is True, published
    published_entry = entry(project_registry, "legacy")
    assert published_entry["repo"] == str(project)
    assert published_entry["creation_operation_id"] == "operation-legacy"
    assert "source_registry" not in published_entry
    assert entry(served_registry, "legacy")["source_registry"] == str(project_registry.resolve())

    code, bound = run_json_cli_inprocess(
        "bind-agent-thread", "--goal-id", "legacy", "--thread-id", "thread-1",
        "--host-surface", "workbench", "--agent-id", "claude-code", "--execute",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 0 and bound["ok"] is True, bound
    code, pack = run_json_cli_inprocess(
        "bootstrap-command-pack", "--project", str(project), "--goal-id", "legacy",
        "--host-surface", "claude-code", "--thread-id", "thread-1",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 0 and pack["ok"] is True, pack
    assert pack["project_connection"]["connection_state"] == "connected"
    assert pack["safety_contract"].get("orphaned_goal_state_blocks_continuation") is not True

    code, repeated = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 0 and repeated["results"][0]["action"] == "already-routed"
    assert repeated["written"] is False


def test_the_register_agent_refusal_names_a_repair_command_the_cli_accepts(served):
    """A person copies the hint into a shell: the global ``--registry`` comes before the subcommand."""
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "hinted")
    code, refused = run_json_cli_inprocess(
        "register-agent", "--goal-id", "hinted", "--agent-id", "reviewer",
        registry_path=served_registry, runtime_root=runtime,
    )
    assert code == 1, refused
    program, *tokens = shlex.split(re.search(r"`(loopx [^`]+)`", refused["error"]).group(1))
    assert program == "loopx"
    assert tokens[:5] == [
        "--registry", str(served_registry), "--runtime-root", str(runtime), "publish-goal-route",
    ]
    # Execute the hint itself. No test-only registry/runtime arguments are added,
    # so a non-default runtime cannot silently fall back to the host default.
    repo_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=str(repo_root), LOOPX_USAGE_PING="0")
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *tokens, "--execute"],
        cwd=repo_root, env=env, text=True, capture_output=True, timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "Goal Routes" in completed.stdout and "hinted" in completed.stdout
    assert entry(served_registry, "hinted")["source_registry"] == str(
        (project / ".loopx" / "registry.json").resolve()
    )


@pytest.mark.skipif(sys.platform == "win32", reason="the Workbench session shim is a POSIX shell script")
def test_shim_bare_global_registry_pins_status_and_writes_to_its_cwd(served, tmp_path):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "shimmed")
    repo_root = Path(__file__).resolve().parents[1]
    shim = repo_root / "apps/workbench/packages/daemon/bin/loopx"
    home = tmp_path / "shim-home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), PYTHONPATH=str(repo_root), LOOPX_USAGE_PING="0",
               LOOPX_WORKBENCH_LOOPX_CMD=f"{sys.executable} -m loopx.cli",
               LOOPX_WORKBENCH_LOOPX_CWD=str(runtime),
               LOOPX_WORKBENCH_LOOPX_REGISTRY="registry.global.json")

    def run(*args: str):
        return subprocess.run([str(shim), *args], cwd=project, env=env, text=True,
                              capture_output=True, timeout=120)

    status = run("--format", "json", "status", "--goal-id", "shimmed")
    assert status.returncode == 0, status.stdout + status.stderr
    assert "shimmed" in status.stdout
    published = run("--format", "json", "publish-goal-route", "--goal-id", "shimmed", "--execute")
    assert published.returncode == 0, published.stdout + published.stderr
    payload = json.loads(published.stdout[published.stdout.index("{"):])
    assert payload["ok"] is True and payload["routed_goal_ids"] == ["shimmed"], payload
    assert entry(served_registry, "shimmed")["source_registry"] == str(
        (project / ".loopx" / "registry.json").resolve()
    )


def test_without_goal_ids_every_unrouted_goal_is_selected_once(served):
    served_registry, project, runtime = served
    for goal_id in ("first", "second"):
        legacy(served_registry, project, runtime, goal_id)

    code, published = publish("--execute", served_registry=served_registry, runtime=runtime)
    assert code == 0 and sorted(published["routed_goal_ids"]) == ["first", "second"]
    assert [row["id"] for row in json.loads((project / ".loopx" / "registry.json").read_text())["goals"]] == [
        "first", "second",
    ]

    code, again = publish(served_registry=served_registry, runtime=runtime)
    assert code == 0 and again["ok"] is True and again["selected_goal_ids"] == []


def test_a_goal_whose_project_is_gone_is_refused_and_the_rest_are_published(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "kept")
    gone = legacy(served_registry, project, runtime, "gone")
    registry = json.loads(served_registry.read_text())
    registry["goals"] = [gone | {"repo": str(project.parent / "removed")} if row["id"] == "gone" else row for row in registry["goals"]]
    served_registry.write_text(json.dumps(registry))

    code, preview = publish(served_registry=served_registry, runtime=runtime)
    assert code == 1 and preview["ok"] is False
    assert preview["routed_goal_ids"] == ["kept"] and preview["unrouted_goal_ids"] == ["gone"]
    assert "project directory does not exist" in preview["results"][1]["error"]

    code, published = publish("--execute", served_registry=served_registry, runtime=runtime)
    assert code == 1 and published["written"] is True
    assert [row["id"] for row in json.loads((project / ".loopx" / "registry.json").read_text())["goals"]] == ["kept"]
    assert "source_registry" not in entry(served_registry, "gone")


def project_registry_of(project: Path, runtime_root: Path, goals: list[dict]) -> Path:
    project_registry = project / ".loopx" / "registry.json"
    project_registry.parent.mkdir(parents=True, exist_ok=True)
    project_registry.write_text(json.dumps({
        "schema_version": "0.1", "common_runtime_root": str(runtime_root), "goals": goals,
    }))
    return project_registry


# The same checkout can be connected to another Core runtime root. With the same
# Goal id, that registry's entry carries that runtime's members.
@pytest.mark.parametrize("goals", [
    [{"id": "earlier", "repo": "{project}"}],
    [{"id": "legacy", "repo": "{project}", "coordination": {"registered_agents": ["reviewer"]}}],
], ids=["another-goal", "the-same-goal"])
def test_a_project_registry_under_another_runtime_root_is_left_alone(served, tmp_path, goals):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    project_registry = project_registry_of(
        project, tmp_path / "other-runtime", [goal | {"repo": str(project)} for goal in goals],
    )
    before = project_registry.read_text()
    served_before = entry(served_registry, "legacy")

    code, preview = publish("--goal-id", "legacy", served_registry=served_registry, runtime=runtime)
    assert code == 1 and "routes its Goals to" in preview["results"][0]["error"]
    # A refused preview is never published: the other runtime's entry is not copied here.
    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and published["written"] is False
    assert "routes its Goals to" in published["results"][0]["error"]
    assert project_registry.read_text() == before
    assert entry(served_registry, "legacy") == served_before


def test_preview_and_execute_report_the_same_conflict_when_repo_and_runtime_both_differ(served, tmp_path):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    conflicting = {"id": "legacy", "repo": str(tmp_path / "another-project")}
    project_registry = project_registry_of(project, tmp_path / "other-runtime", [conflicting])
    before = project_registry.read_bytes()
    served_before = served_registry.read_bytes()

    code, preview = publish("--goal-id", "legacy", served_registry=served_registry, runtime=runtime)
    assert code == 1 and preview["results"][0]["written"] is False
    code, executed = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and executed["results"][0]["written"] is False
    assert preview["results"][0]["error"] == executed["results"][0]["error"]
    assert "routes its Goals to" in preview["results"][0]["error"]
    assert project_registry.read_bytes() == before
    assert served_registry.read_bytes() == served_before


def test_a_previewed_route_is_refused_once_its_project_registry_moves_to_another_runtime_root(served, tmp_path):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    project_registry = project_registry_of(project, runtime, [
        {"id": "legacy", "repo": str(project), "coordination": {"registered_agents": ["claude-code"]}},
    ])
    code, preview = publish("--goal-id", "legacy", served_registry=served_registry, runtime=runtime)
    assert code == 0 and preview["ok"] is True and preview["results"][0]["action"] == "kept-existing"

    # The checkout is then served by a Core under another runtime root.
    project_registry.write_text(json.dumps(
        json.loads(project_registry.read_text()) | {"common_runtime_root": str(tmp_path / "other-runtime")}
    ))
    before = project_registry.read_text()
    served_before = entry(served_registry, "legacy")

    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and published["written"] is False
    assert "routes its Goals to" in published["results"][0]["error"]
    assert project_registry.read_text() == before
    assert entry(served_registry, "legacy") == served_before


def test_a_declared_source_missing_the_goal_is_not_reported_as_already_routed(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    project_registry = project_registry_of(project, runtime, [])
    declare_source(served_registry, "legacy", project_registry)
    project_before = project_registry.read_bytes()
    served_before = served_registry.read_bytes()

    for extra in ([], ["--execute"]):
        code, payload = publish(
            "--goal-id", "legacy", *extra, served_registry=served_registry, runtime=runtime,
        )
        assert code == 1 and payload["ok"] is False
        assert "declared source registry has no entry" in payload["results"][0]["error"]
        assert payload["results"][0]["written"] is False

    assert project_registry.read_bytes() == project_before
    assert served_registry.read_bytes() == served_before


def test_already_routed_requires_each_goal_to_remain_in_the_project_registry(served):
    served_registry, project, runtime = served
    for goal_id in ("one", "two"):
        legacy(served_registry, project, runtime, goal_id)
    code, published = publish(
        "--goal-id", "one", "--goal-id", "two", "--execute",
        served_registry=served_registry, runtime=runtime,
    )
    assert code == 0 and published["ok"] is True

    # Paired case 1: both entries stay in the project registry.
    for extra in ([], ["--execute"]):
        code, checked = publish(
            "--goal-id", "one", "--goal-id", "two", *extra,
            served_registry=served_registry, runtime=runtime,
        )
        assert code == 0 and checked["ok"] is True and checked["written"] is False
        assert checked["routed_goal_ids"] == ["one", "two"]
        assert [row["action"] for row in checked["results"]] == ["already-routed", "already-routed"]

    # Paired case 2: partial backup restore drops `one` while keeping `two`.
    project_registry = project / ".loopx" / "registry.json"
    restored = json.loads(project_registry.read_text())
    restored["goals"] = [row for row in restored["goals"] if row["id"] == "two"]
    project_registry.write_text(json.dumps(restored))
    project_before = project_registry.read_bytes()
    served_before = served_registry.read_bytes()

    for extra in ([], ["--execute"]):
        code, checked = publish(
            "--goal-id", "one", "--goal-id", "two", *extra,
            served_registry=served_registry, runtime=runtime,
        )
        assert code == 1 and checked["ok"] is False and checked["written"] is False
        assert checked["routed_goal_ids"] == ["two"]
        assert checked["unrouted_goal_ids"] == ["one"]
        by_id = {row["goal_id"]: row for row in checked["results"]}
        assert "declared source registry has no entry" in by_id["one"]["error"]
        assert by_id["two"]["action"] == "already-routed"

    assert project_registry.read_bytes() == project_before
    assert served_registry.read_bytes() == served_before


def test_a_distinct_global_local_registry_is_refused_before_any_write(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    alternate = runtime / "alternate.json"
    payload = json.loads(served_registry.read_text()) | {"registry_role": "global-local"}
    alternate.write_text(json.dumps(payload))
    served_registry.unlink()
    alternate_before = alternate.read_bytes()
    project_registry = project / ".loopx" / "registry.json"

    for extra in ([], ["--execute"]):
        code, refused = publish(
            "--goal-id", "legacy", *extra, served_registry=alternate, runtime=runtime,
        )
        assert code == 1 and refused["ok"] is False
        assert "canonical shared registry" in refused["error"]

    assert alternate.read_bytes() == alternate_before
    assert not project_registry.exists()
    assert not served_registry.exists()


def test_a_symlink_alias_to_the_canonical_shared_registry_publishes_and_clears_preview(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    alias = runtime / "global-alias.json"
    alias.symlink_to(served_registry)
    project_registry = project / ".loopx" / "registry.json"

    code, preview = publish("--goal-id", "legacy", served_registry=alias, runtime=runtime)
    assert code == 0 and preview["ok"] is True and preview["dry_run"] is True
    assert not project_registry.exists()

    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=alias, runtime=runtime,
    )
    assert code == 0 and published["ok"] is True and published["written"] is True
    expected = str(project_registry.resolve())
    assert entry(alias, "legacy")["source_registry"] == expected
    assert entry(served_registry, "legacy")["source_registry"] == expected

    code, after = publish(served_registry=alias, runtime=runtime)
    assert code == 0 and after["ok"] is True and after["selected_goal_ids"] == []


def test_a_declared_source_under_another_runtime_is_refused_before_its_existing_entry_is_kept(served, tmp_path):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    foreign = {"id": "legacy", "repo": str(project),
               "coordination": {"registered_agents": ["reviewer"]}}
    project_registry = project_registry_of(project, tmp_path / "other-runtime", [foreign])
    declare_source(served_registry, "legacy", project_registry)
    project_before = project_registry.read_bytes()
    served_before = served_registry.read_bytes()

    for extra in ([], ["--execute"]):
        code, payload = publish(
            "--goal-id", "legacy", *extra, served_registry=served_registry, runtime=runtime,
        )
        assert code == 1 and payload["ok"] is False
        assert "routes its Goals to" in payload["results"][0]["error"]
        assert payload["results"][0]["written"] is False

    assert project_registry.read_bytes() == project_before
    assert served_registry.read_bytes() == served_before


def test_a_sync_exception_keeps_the_durable_project_write_and_is_retryable(served, monkeypatch):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    project_registry = project / ".loopx" / "registry.json"
    sync = loopx.bootstrap.sync_project_registry_to_global

    def fail_sync(**options):
        raise OSError("shared registry sync failed")

    monkeypatch.setattr(loopx.bootstrap, "sync_project_registry_to_global", fail_sync)
    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and published["ok"] is False
    assert published["written"] is True
    row = published["results"][0]
    assert row["action"] == "appended"
    assert row["written"] is True
    assert row["project_written"] is True
    assert row["partial_write"] is True
    assert row["write_uncertain"] is True
    assert "shared registry sync failed" in row["error"]
    assert str(served_registry) in row["recommended_action"]
    assert f"--runtime-root {runtime}" in row["recommended_action"]
    assert "@host-global" not in row["recommended_action"]
    assert entry(project_registry, "legacy")["id"] == "legacy"
    assert "source_registry" not in entry(served_registry, "legacy")

    # A retry finds the durable entry and reports the same uncertain sync boundary.
    code, repeated = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and repeated["results"][0]["action"] == "kept-existing"
    assert repeated["results"][0]["project_written"] is False
    assert repeated["results"][0]["write_uncertain"] is True

    monkeypatch.setattr(loopx.bootstrap, "sync_project_registry_to_global", sync)
    code, retried = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 0 and retried["ok"] is True
    assert entry(served_registry, "legacy")["source_registry"] == str(project_registry.resolve())


def test_sync_revalidates_the_snapshot_after_the_project_lock_is_released(served, tmp_path, monkeypatch):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    project_registry = project / ".loopx" / "registry.json"
    served_before = served_registry.read_bytes()
    sync = loopx.bootstrap.sync_project_registry_to_global

    def switch_runtime_and_roster(**options):
        payload = json.loads(project_registry.read_text())
        payload["common_runtime_root"] = str(tmp_path / "other-runtime")
        for row in payload["goals"]:
            if row["id"] == "legacy":
                row["coordination"] = {"registered_agents": ["reviewer"]}
        project_registry.write_text(json.dumps(payload))
        return sync(**options)

    monkeypatch.setattr(loopx.bootstrap, "sync_project_registry_to_global", switch_runtime_and_roster)
    code, published = publish(
        "--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and published["ok"] is False
    assert "project registry now routes its Goals to" in published["results"][0]["error"]
    assert served_registry.read_bytes() == served_before
    global_goal = entry(served_registry, "legacy")
    assert global_goal["coordination"]["registered_agents"] == ["claude-code"]
    assert "source_registry" not in global_goal


def test_one_project_directory_must_own_every_named_goal(served, tmp_path):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "here")
    legacy(served_registry, project, runtime, "elsewhere")
    registry = json.loads(served_registry.read_text())
    other_project = tmp_path / "other-project"
    other_project.mkdir()
    registry["goals"] = [row | {"repo": str(other_project)} if row["id"] == "elsewhere" else row for row in registry["goals"]]
    served_registry.write_text(json.dumps(registry))

    code, published = publish(
        "--goal-id", "here", "--goal-id", "elsewhere", "--project", str(project), "--execute",
        served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and published["routed_goal_ids"] == ["here"]
    assert "is not registered in this project" in published["results"][1]["error"]
    assert not (other_project / ".loopx").exists()


def test_a_project_registry_is_not_the_shared_read_model(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")
    publish("--goal-id", "legacy", "--execute", served_registry=served_registry, runtime=runtime)

    code, refused = run_json_cli_inprocess(
        "publish-goal-route", "--goal-id", "legacy",
        registry_path=project / ".loopx" / "registry.json", runtime_root=runtime,
    )
    assert code == 1 and refused["ok"] is False
    assert "is a project registry" in refused["error"]


def test_an_unknown_goal_id_is_reported_before_any_write(served):
    served_registry, project, runtime = served
    legacy(served_registry, project, runtime, "legacy")

    code, refused = publish(
        "--goal-id", "missing", "--execute", served_registry=served_registry, runtime=runtime,
    )
    assert code == 1 and refused["ok"] is False
    assert refused["error"] == "shared registry does not contain: missing"
    assert not (project / ".loopx" / "registry.json").exists()
