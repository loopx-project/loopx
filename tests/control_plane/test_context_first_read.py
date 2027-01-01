"""Initial decision reading and progressive recovery share the original capture."""
from __future__ import annotations

from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess

import pytest

from loopx.cli_commands.quota_capture import model_context_reference, native_context_capture_view, read_context_capture
from loopx.cli_commands.quota_capture import handle_native_context_command
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.control_plane.turn_driver import codex_context
from loopx.control_plane.turn_driver.decision_capture import capture_page_range
from loopx.entrypoint import main as loopx_cli_main
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.codex_checkpoint_fixture import selected_context_rows, selected_context_values
from tests.managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    sqlite_runtime_tmp = tmp_path_factory.mktemp("context-first-read-sqlite-runtime")
    mp = pytest.MonkeyPatch()
    isolate_sqlite_runtime(sqlite_runtime_tmp, mp)
    mp.setenv("LOOPX_USAGE_PING", "0")
    try:
        yield sqlite_runtime_tmp
    finally:
        captured = capture_disposable_effect_runtimes(sqlite_runtime_tmp)
        mp.undo()
        stop_disposable_effect_runtimes(sqlite_runtime_tmp, captured)


def _run_cli_inprocess(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path | None = None,
    raw_guard: bool = True,
) -> tuple[int, dict]:
    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        *args,
    ]
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    previous_cwd = Path.cwd()
    target_cwd = REPO_ROOT if cwd is None else cwd
    try:
        os.chdir(target_cwd)
        with effect_runtime_request_scope(), redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
            try:
                code = int(loopx_cli_main(argv))
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else (1 if exc.code else 0)
    finally:
        os.chdir(previous_cwd)
    raw = stdout_buf.getvalue().strip()
    assert raw, f"CLI produced no JSON stdout (code={code}): {stderr_buf.getvalue()}"
    return code, json.loads(raw)


def test_cold_ready_reader_keeps_full_authoring_when_navigation_costs_more(tmp_path, monkeypatch):
    provider = "sqlite"
    from test_codex_context_lifecycle import setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_read_only_todo, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    project, runtime, registry = _write_fixture(tmp_path)
    _configure_read_only_todo(project)
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["explore_graph"] = {"enabled": True}
    registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    journal, captures = tmp_path / "journal", tmp_path / "captures"
    journal.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    setup(journal, monkeypatch)

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and result["ok"], result
        return result

    def writeback(document):
        plan = document["interaction_contract"]["cli_channel"]["settlement_plan"]
        return next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")

    lane = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    turn = "cold-authoring"
    cli("todo", "claim", *lane, "--todo-id", TODO_ID, "--claimed-by", AGENT_ID)
    saved = captures / "original"
    original = cli("quota", "should-run", "--codex-app", "--context-delivery", "off", *lane,
        "--todo-id", TODO_ID, "--turn-instance-id", turn, "--decision-output-dir", str(saved))
    path = saved / "decision.json"
    raw = path.read_bytes()
    step = writeback(original)
    assert step["optional_attachments"][0]["guidance"]
    view = cli("quota", "context-project", "--codex-app", "--context-delivery", "on", *lane,
        "--turn-instance-id", turn, "--codex-context-dir", str(journal), "--decision-output-root", str(captures),
        "--capture-file", str(path), "--capture-sha256", hashlib.sha256(raw).hexdigest())
    _, current = read_context_read_reference(view["recovery"]["reference_file"])
    required = json.loads(Path(current["path"]).read_bytes())
    assert writeback(required) == step
    assert "first_read_command" in view and path.read_bytes() == raw
    assert _heartbeat_receipt_count(runtime, turn) == 1
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize(
    ("provider", "journal_mode"),
    [("file", "absent"), ("sqlite", "initialized")],
)
def test_explicit_vision_detail_is_complete_in_the_initial_read(tmp_path, monkeypatch, provider, journal_mode):
    from test_codex_context_lifecycle import setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_read_only_todo, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_read_only_todo(project)
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["explore_graph"] = {"enabled": True}
    registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    captures, journal = tmp_path / "captures", tmp_path / "journal"
    if journal_mode != "absent":
        journal.mkdir(mode=0o700)
    if journal_mode == "initialized":
        setup(journal, monkeypatch)

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and result["ok"], result
        return result

    lane = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    turn = "explicit-vision-authoring"
    cli("todo", "claim", *lane, "--todo-id", TODO_ID, "--claimed-by", AGENT_ID)
    view = cli("quota", "should-run", "--codex-app", "--context-delivery", "on", "--include-detail", "vision",
        *lane, "--todo-id", TODO_ID, "--turn-instance-id", turn,
        "--decision-output-dir", str(captures),
        *(("--codex-context-dir", str(journal)) if journal_mode != "absent" else ()))
    original = json.loads((captures / "decision.json").read_bytes())
    interaction = original["interaction_contract"]
    steps = interaction["cli_channel"]["settlement_plan"]["ordered_steps"]
    step_index, = (i for i, step in enumerate(steps) if step["kind"] == "durable_writeback")
    step_path = f"/interaction_contract/cli_channel/settlement_plan/ordered_steps/{step_index}"
    writeback = steps[step_index]
    sources = interaction["agent_channel"]["work_context"]["sources"]
    explore_index, = (i for i, row in enumerate(sources) if row.get("kind") == "explore_turn_context")
    graph_path = f"/interaction_contract/agent_channel/work_context/sources/{explore_index}/content/graph"
    guidance_ref = sources[explore_index]["content"]["graph"]["result_writeback_guidance_ref"]
    assert guidance_ref.endswith(f"ordered_steps[{step_index}].optional_attachments[0].guidance")

    recovery = view["recovery"]
    _, reference = read_context_read_reference(recovery["reference_file"])
    values = {}
    pages = 0
    for route in ("first_read_command", "remaining_read_command"):
        command = view.get(route)
        parts = []
        while command:
            words = shlex.split(command)
            for option in ("--page-bytes", "--max-page-output-bytes"):
                words[words.index(option) + 1] = "6000"
            _, selected = read_context_read_reference(words[words.index("--reference-file") + 1])
            assert selected["sha256"] == reference["sha256"]
            page = cli(*words[words.index("quota"):])
            assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 6000
            parts.append(page["content"])
            pages += 1
            command = page.get("next_command")
        if parts:
            values.update(selected_context_values("".join(parts)))
    assert pages > 1
    assert values[step_path + "/vision_authoring"] == writeback["vision_authoring"]
    assert values[step_path + "/optional_attachments"] == writeback["optional_attachments"]
    assert values[graph_path + "/result_writeback_guidance_ref"] == guidance_ref
    assert values[step_path + "/optional_attachments/0/guidance"] == writeback["optional_attachments"][0]["guidance"]
    assert values["/heartbeat_receipt"] == original["heartbeat_receipt"]
    assert _heartbeat_receipt_count(runtime, turn) == 1 and _spend_run_count(runtime) == 0


@pytest.mark.parametrize(
    ("provider", "journal_mode", "request_route"),
    [
        ("file", "native", "deferred_guard"),
        ("sqlite", "stateless", "recovery_option"),
    ],
)
def test_saved_initial_read_retains_explicit_vision_detail(
    tmp_path, monkeypatch, provider, journal_mode, request_route,
):
    from test_codex_context_lifecycle import setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_read_only_todo, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_read_only_todo(project)
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["explore_graph"] = {"enabled": True}
    registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    captures, journal = tmp_path / "captures", tmp_path / "journal"
    if journal_mode == "native":
        journal.mkdir(mode=0o700)
        setup(journal, monkeypatch)

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and result["ok"], result
        return result

    lane = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    turn = f"saved-explicit-{request_route}"
    cli("todo", "claim", *lane, "--todo-id", TODO_ID, "--claimed-by", AGENT_ID)
    if request_route == "deferred_guard":
        cli("quota", "should-run", "--codex-app", "--context-delivery", "on", "--include-detail", "vision",
            "--defer-context-presentation", "--prepared-capture-reference",
            *lane, "--todo-id", TODO_ID, "--turn-instance-id", turn, "--decision-output-dir", str(captures))
    else:
        cli("quota", "should-run", "--codex-app", "--context-delivery", "off",
            *lane, "--todo-id", TODO_ID, "--turn-instance-id", turn, "--decision-output-dir", str(captures))
    capture_path = captures / "decision.json"
    raw = capture_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    original = json.loads(raw)
    assert original["contract_binding"].get("include_vision_detail") is (
        True if request_route == "deferred_guard" else None
    )

    project_args = (
        "quota", "context-project", "--initial-read",
        *(("--include-detail", "vision") if request_route == "recovery_option" else ()),
        *lane, "--turn-instance-id", turn, "--capture-file", str(capture_path),
        "--capture-sha256", digest, "--max-page-output-bytes", "6000",
        *(("--codex-app", "--context-delivery", "on", "--codex-context-dir", str(journal))
          if journal_mode == "native" else ("--context-delivery", "auto")),
    )
    view = cli(*project_args)
    assert view["schema_version"] == "context_capture_selection_page_v1"

    interaction = original["interaction_contract"]
    steps = interaction["cli_channel"]["settlement_plan"]["ordered_steps"]
    step_index, = (i for i, step in enumerate(steps) if step["kind"] == "durable_writeback")
    step_path = f"/interaction_contract/cli_channel/settlement_plan/ordered_steps/{step_index}"
    writeback = steps[step_index]
    sources = interaction["agent_channel"]["work_context"]["sources"]
    explore_index, = (i for i, row in enumerate(sources) if row.get("kind") == "explore_turn_context")
    graph_path = f"/interaction_contract/agent_channel/work_context/sources/{explore_index}/content/graph"
    guidance_ref = sources[explore_index]["content"]["graph"]["result_writeback_guidance_ref"]

    values: dict[str, object] = {}
    pages = 0

    def collect(page):
        nonlocal pages
        parts = []
        while True:
            assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 6000
            parts.append(page["content"])
            pages += 1
            command = page.get("next_command")
            if not command:
                assert page["eof"]
                break
            words = shlex.split(command)
            page = cli(*words[words.index("quota"):])
        values.update(selected_context_values("".join(parts)))

    collect(view)
    remaining = view.get("navigation", {}).get("remaining_read_command")
    if remaining:
        words = shlex.split(remaining)
        collect(cli(*words[words.index("quota"):]))

    assert pages > 1
    assert values[step_path + "/vision_authoring"] == writeback["vision_authoring"]
    assert values[step_path + "/optional_attachments"] == writeback["optional_attachments"]
    assert values[graph_path + "/result_writeback_guidance_ref"] == guidance_ref
    assert values[step_path + "/optional_attachments/0/guidance"] == writeback["optional_attachments"][0]["guidance"]
    assert values["/heartbeat_receipt"] == original["heartbeat_receipt"]
    assert capture_path.read_bytes() == raw

    bad_code, bad_digest = _run_cli_inprocess(
        registry, runtime,
        "quota", "context-project", "--initial-read", *lane, "--turn-instance-id", turn,
        "--capture-file", str(capture_path), "--capture-sha256", "0" * 64, "--context-delivery", "auto",
        cwd=project,
    )
    assert bad_code == 1 and not bad_digest["ok"]
    assert _heartbeat_receipt_count(runtime, turn) == 1 and _spend_run_count(runtime) == 0


@pytest.mark.parametrize(("journal_mode", "all_sidecars_unavailable"), [("native", False), ("stateless", True)])
def test_saved_explicit_vision_falls_back_to_bounded_full_capture_without_sidecar(
    tmp_path, monkeypatch, journal_mode, all_sidecars_unavailable,
):
    from loopx.cli import build_parser
    from loopx.cli_commands import quota_capture, quota_context_reader
    from loopx.control_plane.turn_driver import decision_capture
    from test_codex_context_lifecycle import setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_read_only_todo, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_read_only_todo(project)
    _initialize_fixture_authority(project, runtime, provider="sqlite", handoff_mode="hard_lease")
    captures, journal = tmp_path / "captures", tmp_path / "journal"
    if journal_mode == "native":
        journal.mkdir(mode=0o700)
        setup(journal, monkeypatch)

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and result["ok"], result
        return result

    lane = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    turn = "sidecar-fallback"
    cli("todo", "claim", *lane, "--todo-id", TODO_ID, "--claimed-by", AGENT_ID)
    cli("quota", "should-run", "--codex-app", "--context-delivery", "on", "--include-detail", "vision",
        "--defer-context-presentation", "--prepared-capture-reference",
        *lane, "--todo-id", TODO_ID, "--turn-instance-id", turn, "--decision-output-dir", str(captures))
    capture_path = captures / "decision.json"
    raw = capture_path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    original = json.loads(raw)

    def unavailable_sidecar(*_args, **_kwargs):
        raise OSError("read-only capture sidecar")

    monkeypatch.setattr(decision_capture, "write_initial_context_read_reference", unavailable_sidecar)
    monkeypatch.setattr(quota_capture, "write_initial_context_read_reference", unavailable_sidecar)
    monkeypatch.setattr(quota_context_reader, "write_initial_context_read_reference", unavailable_sidecar)
    if all_sidecars_unavailable:
        monkeypatch.setattr(quota_context_reader, "write_context_read_reference", unavailable_sidecar)

    budget = 8000 if all_sidecars_unavailable else 6000
    emitted: list[dict[str, object]] = []
    parsed = build_parser().parse_args([
        "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
        "quota", "context-project", "--initial-read", *lane, "--turn-instance-id", turn,
        "--capture-file", str(capture_path), "--capture-sha256", digest,
        *(("--codex-app", "--context-delivery", "on", "--codex-context-dir", str(journal))
          if journal_mode == "native" else ("--context-delivery", "auto")),
        "--max-page-output-bytes", str(budget),
    ])
    rc = handle_native_context_command(
        parsed,
        print_payload=lambda value, *_rest: emitted.append(value),
        registry_path=registry,
        runtime_root_arg=str(runtime),
    )
    assert rc == 0 and len(emitted) == 1, emitted
    page = emitted[0]
    assert page["schema_version"] == "context_capture_page_v1"
    parts = []
    while True:
        assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= budget
        parts.append(page["content"])
        command = page.get("next_command")
        if not command:
            assert page["eof"]
            break
        words = shlex.split(command)
        page = cli(*words[words.index("quota"):])
    recovered = json.loads("".join(parts))
    steps = recovered["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
    orig_steps = original["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
    step = next(item for item in steps if item["kind"] == "durable_writeback")
    orig_step = next(item for item in orig_steps if item["kind"] == "durable_writeback")
    assert step["vision_authoring"] == orig_step["vision_authoring"]
    assert _heartbeat_receipt_count(runtime, turn) == 1 and _spend_run_count(runtime) == 0


def test_small_native_navigation_keeps_both_reader_routes():
    from loopx.cli_commands.quota_context_reader import _native_context_reference, _native_output_bytes

    # Fixed reader paths isolate the caller's budget from checkout and temporary directory names.
    capture = {"path": f"/project/{'x' * 255}/required-context.json", "sha256": "a" * 64}
    view = _native_context_reference(
        {}, capture, mode="full", current=capture, current_document={"ok": True},
        total_bytes=2000, metadata=None, progressive_enabled=True, field_index=None,
        initial_read_pointers=None, initial_read_reference=None, page_bytes=3200,
        output_bytes=3200, first_read_budget=(3200, 3200),
        reader_argv=["/install/bin/loopx", "--cli-bin", "/install/bin/loopx"],
    )

    assert len(_native_output_bytes(view)) <= 3200
    recovery = shlex.split(view["recovery"]["command"])
    assert recovery[recovery.index("--capture-file") + 1] == capture["path"]
    assert recovery[recovery.index("--capture-sha256") + 1] == capture["sha256"]
    assert recovery[recovery.index("--max-page-output-bytes") + 1] == "3200"
    assert all(term in view["instruction"] for term in ("--select", "--list", "recovery.command", "context_details"))

@pytest.fixture
def decision():
    return {
        "ok": True,
        "goal_id": "fixture",
        "should_run": False,
        "normal_delivery_allowed": False,
        "workspace_repair_allowed": False,
        "execution_obligation": {"must_attempt_work": False},
        "goal_boundary": {"stop_condition": "No external write is authorized."},
        "selected_todo": {"todo_id": "todo_current", "text": "Compare the retained evidence."},
        "agent_lane_next_action": {"next_step": "Read the current criterion before judging completion.", "next_action_basis": "basis-current"},
        "interaction_contract": {
            "schema_version": "loopx_interaction_contract_v0",
            "user_channel": {"notify": "DONT_NOTIFY", "action_required": False},
            "agent_channel": {
                "required_reads": ["read the applicable criterion, including its final stop"],
                "work_context": {"instruction": "Sources remain mandatory when needed by the action.", "sources": [
                    {"source": "goal", "command": "read the accepted requirements", "content": {
                        "status": "unavailable", "revision": "current-revision", "recovery": "Restore this source before dependent work.",
                        "text": "完整目标；完整条件。" * 120 + "STOP at the original budget.",
                        "outcome_context": {"outcome_revision": 3},
                        "full_criteria": ["the independently accepted requirement"],
                    }},
                    {"source": "explore", "content": {"graph": {
                        "guidance": "Use existing evidence before repeating work.",
                        "writeback_results": [{"detail": "older-evidence-" * 20000}],
                    }}},
                    {"source": "selected_todo", "content": {"todo": {"note": "Preserve the original failed attempt."}}},
                ]},
            },
            "cli_channel": {"spend_allowed_now": False, "next_cli_actions": ["settle the original identity"],
                "settlement_plan": {"schema_version": "quota_settlement_plan_v1", "identity": {"turn_instance_id": "original"},
                    "ordered_steps": [{"kind": "durable_writeback", "precondition": "Validate first; preserve the original effect identity.",
                        "unknown_obligation": "This new obligation must remain visible.", "optional_attachments": [
                            {"required": False, "capability_id": "example", "option": "--example-json <file>",
                                "new_gate": "Preserve this future attachment constraint.", "guidance": "optional recipe " * 3000},
                            {"required": True, "guidance": "This attachment is required."},
                        ]}]},
            },
        },
    }


def read_selection(command):
    words = shlex.split(command)
    def option(name):
        return words[words.index(name) + 1] if name in words else None
    selectors = [words[index + 1] for index, word in enumerate(words) if word == "--select"]
    args = Namespace(capture_file=option("--capture-file"), capture_sha256=option("--capture-sha256"),
        reference_file=option("--reference-file"), format="json", select=selectors or None,
        initial_read="--initial-read" in words,
        offset=0, page_bytes=64000, max_page_output_bytes=64000)
    page = read_context_capture(args)
    assert page["ok"] and page["eof"]
    return page, selected_context_values(page["content"])


def test_saved_selection_projects_current_command_without_changing_capture(tmp_path):
    from loopx.cli_commands.quota_context_reader import _capture_selection_transport_template

    for flag in ("--turn-envelope", "--complete-turn"):
        original = {"schema_version": "loopx_turn_envelope_v1", "interaction_contract": {"cli_channel": {
            "selection_command": {"command_args_template": "quota should-run --todo-id <todo-id>"}}}}
        saved_command = original["interaction_contract"]["cli_channel"]["selection_command"]
        saved_command["command_args_template"] += " " + flag
        before = deepcopy(original)
        displayed = _capture_selection_transport_template(
            original, Namespace(decision_output_root=str(tmp_path)), capture_root=tmp_path,
        )
        assert shlex.split(displayed) == [
            "quota", "should-run", "--todo-id", "<todo-id>", "--decision-output-root", str(tmp_path.resolve()),
        ]
        assert original == before


def pinned_initial_view(payload, directory):
    base = native_context_capture_view(payload, directory)
    from loopx.control_plane.quota import turn_envelope

    plan = turn_envelope._turn_envelope_result("context_select", context=payload, initial_read=True)
    capture = {key: base["recovery"][key] for key in ("path", "sha256")}
    return native_context_capture_view(payload, directory, captured_recovery=base["recovery"],
        initial_read_plan={"initial": True, "plan": plan, "capture": capture})


def test_first_read_includes_current_caller_guidance(tmp_path, decision):
    guidance = {"agent_scopes": ["Read the sample."], "permission_rule": "Keep the report private."}
    decision["interaction_contract"]["agent_channel"]["work_context"]["caller_guidance"] = guidance
    view = pinned_initial_view(decision, tmp_path)
    page = read_context_capture(Namespace(
        capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", select=None, initial_read=True, offset=0,
        page_bytes=64000, max_page_output_bytes=64000,
    ))
    assert page["ok"] and page["eof"]
    values = selected_context_values(page["content"])
    assert values["/interaction_contract/agent_channel/work_context/caller_guidance"] == guidance


def test_first_read_keeps_goal_turn_binding_ahead_of_work_context(tmp_path, decision):
    interaction = decision["interaction_contract"]
    action = "loopx quota should-run --runtime-profile codex_cli --turn-instance-id fixture-turn"
    interaction["agent_channel"].update(primary_action=action, must_attempt=True, delivery_allowed=False)
    interaction["cli_channel"] = {
        "turn_binding_required": True,
        "next_cli_actions": [action],
        "spend_after_validation": False,
    }

    view = pinned_initial_view(decision, tmp_path)
    page = read_context_capture(Namespace(
        capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", select=None, initial_read=True, offset=0,
        page_bytes=64000, max_page_output_bytes=64000,
    ))
    assert page["ok"] and page["eof"]
    values = selected_context_values(page["content"])
    assert values["/interaction_contract/cli_channel/turn_binding_required"] is True
    assert values["/interaction_contract/cli_channel/next_cli_actions"] == [action]
    assert list(values).index("/interaction_contract/cli_channel/next_cli_actions") < list(values).index(
        "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    )


def test_initial_read_delivers_explicit_selection_only_at_its_gate(tmp_path, decision):
    route = {"schema_version": "action_selection_cli_command_v1", "route_prefix": "loopx --format json",
             "command_args_template": "quota should-run --todo-id <todo-id> --turn-instance-id fixture-turn",
             "candidate_discovery_args": "todo list --goal-id fixture --status open"}
    policy = {"decision_owner": "agent", "suggestions_exhaustive": False}
    candidates = [{"todo_id": "another", "text": "Verify a candidate."}]
    expected = {"/interaction_contract/cli_channel/selection_required": True,
                "/interaction_contract/cli_channel/selection_command": route,
                "/interaction_contract/cli_channel/selection_policy_ref": "$.action_portfolio.selection_policy",
                "/action_portfolio/selection_policy": policy, "/action_portfolio/suggested_actions": candidates}
    for required in (True, False):
        case = deepcopy(decision)
        cli = case["interaction_contract"]["cli_channel"]
        cli.update(selection_required=required, next_cli_actions=[], selection_command=route,
                   selection_policy_ref="$.action_portfolio.selection_policy")
        case["action_portfolio"] = {"selection_policy": policy, "suggested_actions": candidates}
        source = tmp_path / f"decision-{required}.json"
        source.write_bytes(json.dumps(case).encode())
        command = shlex.join(["loopx", "quota", "context-read", "--capture-file", str(source),
                              "--capture-sha256", hashlib.sha256(source.read_bytes()).hexdigest(), "--initial-read"])
        _, values = read_selection(command)
        for pointer, value in expected.items():
            if required:
                assert values[pointer] == value
            else:
                assert pointer not in values


def test_native_selection_opening_fits_before_candidate_scope(tmp_path, monkeypatch, decision):
    scope_count = 290
    from test_codex_context_lifecycle import setup
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    setup(tmp_path, monkeypatch)
    turn = "fixture-select-turn"
    decision.update(should_run=True, normal_delivery_allowed=True, effective_action="normal_run",
        agent_identity={"agent_id": "agent"}, execution_obligation={"must_attempt_work": True},
        heartbeat_receipt={"turn_instance_id": turn, "settlement_binding_owed": True})
    decision["selected_todo"]["required_write_scopes"] = [
        f"docs/fixture/area-{index:03d}/public-context-entrypoint/**" for index in range(scope_count)
    ]
    contract = decision["interaction_contract"]
    contract["agent_channel"].update(delivery_allowed=False, must_attempt=True)
    contract["cli_channel"] = {
        "selection_required": True, "next_cli_actions": [],
        "spend_allowed_now": False, "spend_after_validation": False,
        "selection_policy_ref": "$.action_portfolio.selection_policy",
        "selection_command": {"schema_version": "action_selection_cli_command_v1",
            "route_prefix": "loopx --format json",
            "command_args_template": f"quota should-run --todo-id '{{todo_id}}' --turn-instance-id {turn}",
            "candidate_discovery_args": "todo list --goal-id fixture --status open"},
    }
    decision["action_portfolio"] = {"selection_policy": {"mode": "explicit_turn_binding",
        "decision_owner": "agent", "suggestions_exhaustive": False, "requires_explicit_turn_binding": True},
        "suggested_actions": [{"todo_id": "todo_current"}, {"todo_id": "todo_alternative"}]}
    capture = tmp_path / "decision.json"
    raw = json.dumps(decision).encode()
    capture.write_bytes(raw)
    capture.chmod(0o600)
    registry = tmp_path / "absent-registry.json"
    runtime = tmp_path / "unused-runtime"

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=tmp_path)
        assert code == 0 and result["ok"]
        assert len((json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 12000
        return result

    def read(command):
        words = shlex.split(command)
        return cli(*words[words.index("quota"):])

    view = cli("quota", "context-project", "--codex-app", "--context-delivery", "on",
        "--goal-id", "fixture", "--agent-id", "agent", "--turn-instance-id", turn,
        "--capture-file", str(capture), "--capture-sha256", hashlib.sha256(raw).hexdigest(),
        "--decision-output-root", str(tmp_path / "captures"), "--codex-context-dir", str(tmp_path),
        "--max-page-output-bytes", "12000")
    page = read(view["first_read_command"])
    split = scope_count > 1
    assert ("remaining_read_command" in view) is split
    assert page["eof"]
    opening = selected_context_values(page["content"])
    _, reference = read_context_read_reference(view["recovery"]["reference_file"])
    saved = json.loads(Path(reference["path"]).read_bytes())
    saved_cli = saved["interaction_contract"]["cli_channel"]
    prefix = "/interaction_contract/cli_channel/"
    assert opening[prefix + "selection_required"] is True
    assert opening[prefix + "selection_command"] == saved_cli["selection_command"]
    assert opening[prefix + "next_cli_actions"] == []
    assert opening[prefix + "spend_allowed_now"] is False
    assert opening[prefix + "spend_after_validation"] is False
    assert opening["/interaction_contract/agent_channel/delivery_allowed"] is False
    assert opening["/interaction_contract/agent_channel/required_reads"] == contract["agent_channel"]["required_reads"]
    assert opening["/goal_boundary/stop_condition"] == decision["goal_boundary"]["stop_condition"]
    assert opening["/heartbeat_receipt/turn_instance_id"] == turn
    assert "/heartbeat_receipt/settlement_identity" not in opening
    assert opening["/action_portfolio/suggested_actions"] == decision["action_portfolio"]["suggested_actions"]
    if split:
        assert "/selected_todo" not in opening
        _, opening_ref = read_context_read_reference(page["reference_file"])
        body = bytearray()
        command = view["remaining_read_command"]
        while command:
            page = read(command)
            assert page["offset"] == len(body)
            body.extend(page["content"].encode())
            command = page.get("next_command")
        assert page["eof"] and page["total_bytes"] == len(body)
        _, remaining_ref = read_context_read_reference(page["reference_file"])
        assert opening_ref["sha256"] == remaining_ref["sha256"] == reference["sha256"]
        remaining = selected_context_values(body.decode())
        assert remaining["/selected_todo"] == decision["selected_todo"]
        assert "/action_portfolio/suggested_actions" not in remaining
    else:
        assert opening["/selected_todo"] == decision["selected_todo"]
    assert capture.read_bytes() == raw and not registry.exists() and not runtime.exists()


def test_initial_read_keeps_supporting_index_obligations_and_recovers_its_full_list(tmp_path, decision):
    # A complete address inventory is navigation, not the Goal/Task/stop text.
    # Exercise the native reader and exact cold path over the same capture.
    step = decision["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][0]
    step.pop("optional_attachments")
    evidence = decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][1]["content"]["graph"]
    evidence["writeback_results"] = [{"detail": f"Original evidence {i}"} for i in range(900)]
    prefix = "/interaction_contract/agent_channel/work_context/sources/1/content/graph/writeback_results"
    pointers = [f"{prefix}/{i}/detail" for i in range(900)]
    source = tmp_path / "complete-source.json"
    source.write_text(json.dumps(decision), encoding="utf-8")
    index = {"coverage_confirmed": False, "read_before_dependent_work": True,
        "source": {"path": str(source), "sha256": hashlib.sha256(source.read_bytes()).hexdigest()}, "pointers": pointers}
    instruction = "Unread supporting fields remain unconfirmed. Read the applicable source before dependent work."
    decision["context_details"] = {"unread_context_index": index, "instruction": instruction}
    capture = tmp_path / "capture"
    capture.mkdir()
    view = native_context_capture_view(decision, capture)
    raw = Path(view["recovery"]["path"]).read_bytes()

    page, values = read_selection(view["first_read_command"])
    base = "/context_details/unread_context_index"
    assert values[base + "/coverage_confirmed"] is False
    assert values[base + "/read_before_dependent_work"] is True
    assert values[base + "/source"] == index["source"]
    assert values["/context_details/instruction"] == instruction
    assert not any(key == base or key.startswith(base + "/pointers") for key in values)
    assert values["/goal_boundary"] == decision["goal_boundary"]
    assert values["/selected_todo"] == decision["selected_todo"]
    goal = "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    assert values[goal].endswith("STOP at the original budget.")
    assert values["/interaction_contract/cli_channel/settlement_plan/identity"]["turn_instance_id"] == "original"

    detail = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
        capture_sha256=view["recovery"]["sha256"], format="json", select=[base + "/pointers"],
        offset=0, page_bytes=200000, max_page_output_bytes=200000))
    assert detail["ok"] and detail["eof"]
    assert json.loads(detail["content"])["selections"][0]["value"] == pointers
    assert Path(view["recovery"]["path"]).read_bytes() == raw
    assert json.loads(raw) == decision


def test_cba_active_write_scope_stays_on_demand_while_summary_counts_stay_on_page_zero(tmp_path, monkeypatch, decision):
    workspace_repair = True
    from test_codex_context_lifecycle import setup

    setup(tmp_path, monkeypatch)
    active_scopes = [f"src/area-{index:03d}/implementation/entrypoints/**" for index in range(60)]
    turn = "workspace-selection-fixture"
    mode = "agent_workspace_repair" if workspace_repair else "normal_run"
    obligation = "agent_workspace_guard" if workspace_repair else "work_lane_contract"
    decision.update(should_run=True, effective_action=mode,
        normal_delivery_allowed=not workspace_repair, recovery_delivery_allowed=False,
        workspace_repair_allowed=workspace_repair,
        agent_identity={"agent_id": "agent"},
        heartbeat_receipt={"turn_instance_id": turn, "settlement_binding_owed": True},
        execution_obligation={"kind": mode if workspace_repair else obligation, "contract": obligation,
                              "must_attempt_work": True, "delivery_allowed": False})
    decision["selected_todo"].pop("required_write_scopes", None)
    decision["goal_boundary"]["checkpointed_boundary_authority"] = {
        "schema_version": "checkpointed_boundary_authority_v0",
        "active_count": 60,
        "inactive_count": 2,
        "active_write_scope": active_scopes,
        "entries": [{"status": "active", "decision": "approve", "write_scope": [s]} for s in active_scopes],
    }
    contract = decision["interaction_contract"]
    contract["mode"] = mode
    contract["agent_channel"].update(delivery_allowed=False, must_attempt=True,
        work_context={"instruction": "Relocate before delivering.",
            "sources": [{"source": "goal_state", "content": {"text": "Keep goal context readable. " * 250}}]})
    contract["cli_channel"] = {
        "selection_required": True, "next_cli_actions": [],
        "spend_allowed_now": False, "spend_after_validation": False,
        "selection_policy_ref": "$.action_portfolio.selection_policy",
        "selection_command": {"schema_version": "action_selection_cli_command_v1",
            "route_prefix": "loopx --format json",
            "command_args_template": f"quota should-run --todo-id '{{todo_id}}' --turn-instance-id {turn}",
            "candidate_discovery_args": "todo list --goal-id fixture --status open"},
    }
    policy = {"mode": "explicit_turn_binding", "decision_owner": "agent", "requires_explicit_turn_binding": True}
    candidates = [
        {"todo_id": "todo_current", "text": "Repair the source entrypoint."},
        {"todo_id": "todo_alternative", "text": "Verify the documentation."},
    ]
    decision["action_portfolio"] = {"selection_policy": policy, "suggested_actions": candidates}
    capture = tmp_path / "decision.json"
    original = json.dumps(decision).encode()
    capture.write_bytes(original)
    capture.chmod(0o600)
    registry = tmp_path / "absent-registry.json"
    runtime = tmp_path / "unused-runtime"
    run_code, view = _run_cli_inprocess(
        registry, runtime, "quota", "context-project", "--codex-app",
        "--context-delivery", "on", "--goal-id", "fixture", "--agent-id", "agent", "--turn-instance-id", turn,
        "--capture-file", str(capture), "--capture-sha256", hashlib.sha256(original).hexdigest(),
        "--decision-output-root", str(tmp_path / "captures"), "--codex-context-dir", str(tmp_path),
        cwd=tmp_path,
    )
    assert run_code == 0 and view["ok"], view
    page, opening = read_selection(view["first_read_command"])
    assert opening["/goal_boundary/stop_condition"] == decision["goal_boundary"]["stop_condition"]
    assert opening["/execution_obligation"] == decision["execution_obligation"]
    assert opening["/interaction_contract/agent_channel/delivery_allowed"] is False
    assert opening["/action_portfolio/selection_policy"] == policy
    assert opening["/action_portfolio/suggested_actions"] == candidates
    assert "/selected_todo" not in opening
    cba_prefix = "/goal_boundary/checkpointed_boundary_authority"
    assert opening[cba_prefix + "/active_count"] == 60
    assert opening[cba_prefix + "/inactive_count"] == 2
    assert cba_prefix + "/active_write_scope" not in opening
    assert cba_prefix + "/entries" not in opening
    assert page["total_bytes"] < len(json.dumps(active_scopes).encode()) + 5000
    assert "remaining_read_command" in view
    _, remaining = read_selection(view["remaining_read_command"])
    assert remaining[cba_prefix + "/entries"] == decision["goal_boundary"]["checkpointed_boundary_authority"]["entries"]
    assert remaining.get(cba_prefix + "/active_write_scope") == active_scopes or (
        "/context_details/command_template" in remaining and
        read_selection(remaining["/context_details/command_template"].replace("<pointer>", cba_prefix + "/active_write_scope"))[1][cba_prefix + "/active_write_scope"] == active_scopes
    )
    assert capture.read_bytes() == original
    assert not registry.exists() and not runtime.exists()


def test_claim_preparation_keeps_required_write_scopes_off_quota_surface(tmp_path, monkeypatch):
    provider = "sqlite"
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_repository_write_todo, _heartbeat_receipt_count,
        _initialize_fixture_authority, _initialize_git_checkout, _spend_run_count, _write_fixture,
    )

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    scopes = [f"src/area-{index:03d}/implementation/entrypoints/**" for index in range(355)]
    state = _configure_repository_write_todo(project)
    state.write_text(state.read_text().replace(
        "required_capabilities=filesystem_write -->",
        f"required_capabilities=filesystem_write required_write_scopes={','.join(scopes)} -->",
    ))
    config = json.loads(registry.read_text())
    config["goals"][0]["coordination"]["write_scope"] = ["src/**"]
    registry.write_text(json.dumps(config))
    _initialize_git_checkout(project)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--quiet", "--allow-empty", "-m", "fixture"], cwd=project, check=True)
    workspace = tmp_path / "work"
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(workspace)],
                   cwd=project, check=True)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=workspace)
        assert code == 0 and result["ok"], result
        return result

    turn = "same-turn-claim"
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID)
    guard = ("quota", "should-run", "--codex-app", *binding, "--turn-instance-id", turn,
             "--available-capability", "filesystem_write", "--available-capability", "shell")
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    native = ("--context-delivery", "on", "--delta-delivery", "off",
              "--decision-output-root", str(captures), "--codex-context-root", str(captures))
    raw = cli(*guard, "--context-delivery", "off")
    channel = raw["interaction_contract"]["cli_channel"]
    preparation = channel["execution_preparation"]
    assert preparation["state"] == "claim_required" and preparation["delivery_allowed"] is False
    assert preparation["claim"]["host_execution_allowed"]
    assert "required_write_scopes" not in raw["selected_todo"]
    assert cli("todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)["todo"]["required_write_scopes"] == scopes

    view = cli(*guard, *native)
    _, opening = read_selection(view["first_read_command"])
    state_pointer = "/interaction_contract/cli_channel/execution_preparation"
    assert opening[state_pointer] == preparation
    assert opening["/normal_delivery_allowed"] is False
    assert opening["/interaction_contract/cli_channel/spend_after_validation"] is False
    assert opening["/selected_todo"]["todo_id"] == TODO_ID
    assert "required_write_scopes" not in opening["/selected_todo"]
    assert _heartbeat_receipt_count(runtime, turn) == 1

    claim = cli(*preparation["claim"]["cli_args"])
    assert claim["execution_managed"] and claim["claim_operation_id"]
    ready = cli(*guard, *native)
    _, opening = read_selection(ready["first_read_command"])
    assert opening["/normal_delivery_allowed"] is True and opening[state_pointer]["state"] == "ready"
    assert "required_write_scopes" not in opening["/selected_todo"]
    assert opening["/heartbeat_receipt"]["settlement_identity"] == raw["heartbeat_receipt"]["settlement_identity"]
    assert _spend_run_count(runtime) == 0


def test_native_preparation_reuses_only_its_current_digest_bound_navigation(
    tmp_path, monkeypatch, decision,
):
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.quota.error_codes import QuotaDecisionTransportError
    from tests.control_plane.test_codex_context_lifecycle import setup

    for damage in (None, "foreign_plan", "changed_file"):
        sub = tmp_path / f"damage-{damage}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        setup(sub, monkeypatch)
        case["selected_todo"]["future_number"] = 10**45 + 17
        capture = sub / "current"
        capture.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(case, directory=str(sub), capture_directory=capture,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id="current")
        assert prepared.initial_read_plan is not None
        source = Path(prepared.delivery["recovery"]["path"])
        raw = source.read_bytes()
        journal = (sub / "session.json").read_bytes()
        if damage == "foreign_plan":
            prepared.initial_read_plan["capture"] = {"path": str(source), "sha256": "0" * 64}
        elif damage == "changed_file":
            source.write_bytes(raw + b" ")  # Decodes identically; original byte identity still changed.

        request = turn_envelope._turn_envelope_result

        def no_second_selection(operation, **kwargs):
            assert operation != "context_select", "The producer already planned this same capture"
            return request(operation, **kwargs)

        with monkeypatch.context() as publication:
            publication.setattr(turn_envelope, "_turn_envelope_result", no_second_selection)
            if damage is not None:
                with pytest.raises(QuotaDecisionTransportError):
                    native_context_capture_view(prepared.delivery, capture, context_directory=str(sub),
                        initial_read_plan=prepared.initial_read_plan)
                assert (sub / "session.json").read_bytes() == journal
                continue
            view = native_context_capture_view(prepared.delivery, capture, context_directory=str(sub),
                initial_read_plan=prepared.initial_read_plan)
        _, values = read_selection(model_context_reference(view)["first_read_command"])
        assert values["/selected_todo"]["future_number"] == 10**45 + 17
        assert values["/goal_boundary"] == case["goal_boundary"]
        assert source.read_bytes() == raw
        assert "initial_read_plan" not in json.loads(raw)


def test_prepared_initial_read_keeps_exact_body_without_retransmitting_unused_prose(
    tmp_path, monkeypatch, decision,
):
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference, write_context_read_reference

    for opaque in (False, True):
        sub = tmp_path / f"opaque-{opaque}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        case["unselected_evidence"] = "Historical evidence remains available. " * 10000
        case["unselected_structure"] = {f"unread_branch_{index}": {"detail": index} for index in range(500)}
        case["selected_todo"]["future_number"] = 10**45 + 17
        view = pinned_initial_view(case, sub)
        raw = Path(view["recovery"]["path"]).read_bytes()
        original = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
            capture_sha256=view["recovery"]["sha256"], format="json", initial_read=True,
            offset=0, page_bytes=64000, max_page_output_bytes=64000))
        assert original["ok"] and original["eof"]
        observed = []
        project = turn_envelope._turn_envelope_result

        def observe(operation, **params):
            if operation == "context_select":
                if opaque:
                    assert not params.get("initial_read"), "The prepared cursor must retain its resolved addresses"
                observed.append(json.dumps(params, ensure_ascii=False).encode())
            return project(operation, **params)

        with monkeypatch.context() as mp:
            mp.setattr(turn_envelope, "_turn_envelope_result", observe)
            navigation = model_context_reference(view) if opaque else view
            page, values = read_selection(navigation["first_read_command"])
            assert page["content"] == original["content"]
            assert values["/selected_todo"]["future_number"] == 10**45 + 17
            if opaque:
                assert observed == []
                words = shlex.split(navigation["first_read_command"])
                _, metadata = read_context_read_reference(words[words.index("--reference-file") + 1])
                legacy = write_context_read_reference(Path(metadata["path"]), metadata["sha256"], selection=metadata["selection"])
                words[words.index("--reference-file") + 1] = str(legacy)
                legacy_page, _ = read_selection(shlex.join(words))
                assert legacy_page["content"] == original["content"]
                assert len(observed) == 1
                assert b"Historical evidence remains available." not in observed[0]
                assert len(observed[0]) < len(raw) // 2
            else:
                assert len(observed) == 1
                assert b"Historical evidence remains available." in observed[0]
        assert Path(view["recovery"]["path"]).read_bytes() == raw


def test_initial_navigation_keeps_the_original_recipe_when_cursor_metadata_is_unwritable(
    tmp_path, monkeypatch, decision,
):
    import errno
    from loopx.control_plane.turn_driver import decision_capture

    decision.update(should_run=True, normal_delivery_allowed=True, effective_action="normal_run")
    decision["interaction_contract"]["agent_channel"]["delivery_allowed"] = True
    write_capture = decision_capture.write_decision_capture
    cursor_write_attempted = False

    def write_with_unavailable_cursor(path, payload, **kwargs):
        nonlocal cursor_write_attempted
        if payload.get("schema_version") == "context_capture_read_reference_v1" and "selection" in payload:
            cursor_write_attempted = True
            raise OSError(errno.ENOSPC, "synthetic cursor metadata unavailable")
        return write_capture(path, payload, **kwargs)

    monkeypatch.setattr(decision_capture, "write_decision_capture", write_with_unavailable_cursor)
    for include_vision_detail in (False, True):
        sub = tmp_path / f"vision-{include_vision_detail}"
        sub.mkdir(mode=0o700)
        view = native_context_capture_view(decision, sub, include_vision_detail=include_vision_detail)
        assert cursor_write_attempted
        assert "first_read_reference" not in view
        assert ("--initial-read" in view["first_read_command"]) is not include_vision_detail
        if include_vision_detail:
            view = model_context_reference(view)
            assert "--initial-read" not in view["first_read_command"]
            words = shlex.split(view["first_read_command"])
            args = Namespace(reference_file=words[words.index("--reference-file") + 1],
                offset=0, page_bytes=64000, max_page_output_bytes=64000, format="json")
            parts = []
            while True:
                page = read_context_capture(args)
                assert page["ok"]
                parts.append(page["content"])
                if page["eof"]:
                    break
                args.offset = page["next_offset"]
            assert json.loads("".join(parts)) == decision
            continue
        page, values = read_selection(view["first_read_command"])
        assert page["ok"] and page["eof"]
        assert values["/goal_boundary"] == decision["goal_boundary"]
        assert values["/selected_todo"] == decision["selected_todo"]


def test_cli_initial_pages_prioritize_required_facts_and_keep_the_complete_index(tmp_path, decision):
    output_limit = 8192
    goal = decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]
    goal["text"] = "Complete current Goal; retain the final stop."
    decision["context_details"] = {"unread_context_index": {
        "coverage_confirmed": False, "pointers": [f"/history/{i}" for i in range(6000)]}}
    view = native_context_capture_view(decision, tmp_path)
    raw = Path(view["recovery"]["path"]).read_bytes()
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"

    def invoke(command):
        words = shlex.split(command)
        return _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=tmp_path)

    words = shlex.split(view["first_read_command"])
    for option in ("--page-bytes", "--max-page-output-bytes"):
        words[words.index(option) + 1] = str(output_limit)
    command = shlex.join(words)
    content, pages = b"", []
    while True:
        code, page = invoke(command)
        assert code == 0 and page["ok"] and page["offset"] == len(content), page
        assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= output_limit
        assert capture_page_range(page, raw=raw, digest=view["recovery"]["sha256"]) is None
        pages.append(page)
        content += page["content"].encode()
        if page["eof"]:
            break
        command = page["next_command"]
    assert len(pages) > 1
    first = pages[0]["content"]
    for value in (decision["goal_boundary"]["stop_condition"], goal["text"],
            "This new obligation must remain visible.", "This attachment is required."):
        assert value in first
    rows = json.loads(content)["selections"]
    assert rows[-1] == {"pointer": "/context_details/unread_context_index",
        "value": decision["context_details"]["unread_context_index"]}
    values = selected_context_values(content)
    assert values["/goal_boundary"] == decision["goal_boundary"]
    assert values["/interaction_contract/agent_channel/work_context/sources/0/content/text"] == goal["text"]
    # The earlier canonical ordering is a different selection, never a cursor
    # that can be silently continued through a reordered view of this capture.
    legacy = json.dumps({"schema_version": "context_capture_selection_v1",
        "selections": sorted(rows, key=lambda row: row["pointer"])},
        ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    digest = hashlib.sha256(legacy).hexdigest()
    assert digest != pages[0]["selection_sha256"]
    original = view["recovery"]["command"]
    code, rejected = invoke(original + " --initial-read --selection-sha256 " + digest
        + " --offset " + str(pages[0]["next_offset"]))
    assert code != 0 and not rejected["ok"] and "digest changed" in rejected["reason"]
    assert "content" not in rejected
    recovery = shlex.split(rejected["recovery_command"])
    assert recovery[recovery.index("--offset") + 1] == "0"
    assert recovery[recovery.index("--capture-file") + 1] == view["recovery"]["path"]
    assert recovery[recovery.index("--capture-sha256") + 1] == view["recovery"]["sha256"]
    assert not {"--initial-read", "--select", "--selection-sha256"} & set(recovery)
    wrong_capture = recovery.copy()
    wrong_capture[wrong_capture.index("--capture-sha256") + 1] = "0" * 64
    code, invalid = invoke(shlex.join(wrong_capture))
    assert code != 0 and not invalid["ok"] and "recovery_command" not in invalid
    restored = b""
    command = rejected["recovery_command"]
    while True:
        code, page = invoke(command)
        assert code == 0 and page["offset"] == len(restored), page
        restored += page["content"].encode()
        if page["eof"]:
            break
        command = page["next_command"]
    assert restored == raw == Path(view["recovery"]["path"]).read_bytes()
    assert not registry.exists() and not runtime.exists()



def test_stale_selected_cursor_restarts_in_the_same_scope(tmp_path):
    from loopx.control_plane.turn_driver.decision_capture import write_context_read_reference

    receipt = {"event_id": "recorded", "turn_instance_id": "original-turn", "note": "原回执" * 90}
    marker = "This unselected work instruction must stay out of the recovery."
    for reader in ("explicit", "saved-recipe", "list"):
        sub = tmp_path / reader
        sub.mkdir(mode=0o700)
        capture = (sub / "capture.json").resolve()
        raw = json.dumps({"heartbeat_receipt": receipt, "interaction_contract": {"primary_action": marker}}).encode()
        capture.write_bytes(raw)
        digest = hashlib.sha256(raw).hexdigest()
        stale = "0" * 64
        flags = ["--capture-file", str(capture), "--capture-sha256", digest]
        registry, runtime = sub / "absent-registry.json", sub / "absent-runtime"
        command = ["quota", "context-read", "--offset", "256", "--page-bytes", "4096"]
        pointer = "/interaction_contract" if reader == "list" else "/heartbeat_receipt"
        if reader == "saved-recipe":
            ref = write_context_read_reference(capture, digest, selection={
                "select": [pointer], "initial_read": False, "list_fields": False,
                "list_depth": None, "sha256": stale,
            })
            reference_before = ref.read_bytes()
            command += ["--reference-file", str(ref)]
        else:
            command += [*flags, "--select", pointer, "--selection-sha256", stale]
            if reader == "list":
                command += ["--list", "--list-depth", "2"]

        def run(args, *, _reg=registry, _rt=runtime, _cwd=sub):
            return _run_cli_inprocess(_reg, _rt, *args, cwd=_cwd)

        code, failure = run(command)
        assert code != 0 and "digest changed" in failure["reason"] and "content" not in failure
        recovery = shlex.split(failure["recovery_command"])
        assert recovery[recovery.index("--offset") + 1] == "0"
        assert recovery[recovery.index("--capture-sha256") + 1] == digest
        assert recovery[recovery.index("--select") + 1] == pointer
        assert ("--list" in recovery) == (reader == "list")
        if reader == "list":
            assert recovery[recovery.index("--list-depth") + 1] == "2"
        code, page = run(recovery[recovery.index("quota"):])
        assert code == 0 and page["ok"] and page["eof"] and marker not in page["content"]
        selections = json.loads(page["content"])["selections"]
        assert [selection["pointer"] for selection in selections] == [pointer]
        if reader != "list":
            assert selections[0]["value"] == receipt
        if reader == "saved-recipe":
            assert ref.read_bytes() == reference_before
        assert capture.read_bytes() == raw and not registry.exists() and not runtime.exists()


def test_first_read_delivers_current_task_operation_with_its_continuation(tmp_path, decision):
    action = {"operation": "read_private_source", "target_ref": "fixture/private-source.json",
              "future_constraint": {"allowed": False, "measurement": 2**60 + 1}}
    commands = ["loopx quota should-run --goal-id example --agent-id worker"]
    for bound in (False, True):
        sub = tmp_path / f"bound-{bound}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        case["interaction_contract"]["agent_channel"]["next_task_action"] = action
        case["interaction_contract"]["cli_channel"].update(
            turn_binding_required=bound, next_cli_actions=commands)
        original = deepcopy(case)
        view = native_context_capture_view(case, sub)
        _page, values = read_selection(view["first_read_command"])

        def delivered(pointer, *, _vals=values):
            root = max((key for key in _vals if pointer == key or pointer.startswith(key + "/")), key=len)
            value = _vals[root]
            for key in pointer[len(root):].split("/")[1:]:
                value = value[key]
            return value

        assert delivered("/interaction_contract/agent_channel/next_task_action") == action
        assert delivered("/interaction_contract/cli_channel/next_cli_actions") == commands
        assert json.loads(Path(view["recovery"]["path"]).read_bytes()) == original
        assert case == original


def test_initial_read_coalesces_whole_contract_with_exact_values_and_unknown_obligations(tmp_path, decision):
    cli = decision["interaction_contract"]["cli_channel"]
    cli["settlement_plan"]["ordered_steps"] = [{
        "kind": "durable_writeback", "precondition": "Keep the original identity and final stop.",
        "unknown_obligation": {"allowed": False, "empty": [], "a/b~c": "Preserve this selected constraint."},
        "measurement": [2**60 + 1, 1.0, -0.0],
    }]
    view = native_context_capture_view(decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    assert values["/interaction_contract/cli_channel"] == cli
    pointers = [item["pointer"] for item in json.loads(page["content"])["selections"]]
    assert "/interaction_contract/cli_channel" in pointers
    assert not any(pointer.startswith("/interaction_contract/cli_channel/") for pointer in pointers)
    assert str(2**60 + 1) in page["content"] and "1.0,-0.0" in page["content"]
    # The complete source, including unrelated deferred evidence, is unchanged.
    raw = Path(view["recovery"]["path"]).read_bytes()
    assert json.loads(raw) == decision
    assert hashlib.sha256(raw).hexdigest() == page["sha256"]
    assert "older-evidence-" not in page["content"]


def test_cli_current_goal_and_action_precede_complete_scoped_preferences(tmp_path, decision):
    sources = decision["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    goal = sources[0]["content"]
    goal["text"] = "CURRENT GOAL: compare accepted outcomes; STOP at the original budget."
    preferences = {"source": "agent_preferences", "content": {
        "status": "loaded", "revision": "preference-current", "source_authority": "advisory_only",
        "current": {"items": ["complete scoped preference " * 2000], "future_constraint": False},
    }}
    sources.insert(0, preferences)
    # Even when the entire array is selected, merging it back into its
    # original order must not move the large preference ahead of the Goal.
    goal.pop("full_criteria")
    sources[2:] = []
    channel = decision["interaction_contract"]["agent_channel"]
    channel.update(primary_action="Read the current review before writing back.",
        delivery_allowed=False, must_attempt=False, quiet_noop_allowed=False)
    view = native_context_capture_view(decision, tmp_path)
    raw = Path(view["recovery"]["path"]).read_bytes()
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    command = view["first_read_command"]
    content, pages = b"", []
    while True:
        words = shlex.split(command)
        for option in ("--page-bytes", "--max-page-output-bytes"):
            words[words.index(option) + 1] = "8192"
        rc, page = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=tmp_path)
        assert rc == 0 and page["ok"] and page["offset"] == len(content), page
        assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 8192
        assert capture_page_range(page, raw=raw, digest=view["recovery"]["sha256"]) is None
        pages.append(page)
        content += page["content"].encode()
        if page["eof"]:
            break
        command = page["next_command"]
    first = pages[0]["content"]
    for value in (goal["text"], goal["status"], goal["revision"], goal["recovery"], channel["primary_action"]):
        assert value in first
    assert first.index(goal["text"]) < first.index("complete scoped preference")
    values = selected_context_values(content)
    assert values["/interaction_contract/agent_channel/work_context/sources/0"] == preferences
    assert values["/interaction_contract/agent_channel/primary_action"] == channel["primary_action"]
    assert values["/interaction_contract/agent_channel/delivery_allowed"] is False
    assert json.loads(raw) == decision and Path(view["recovery"]["path"]).read_bytes() == raw
    assert not registry.exists() and not runtime.exists()


@pytest.mark.parametrize(
    ("warm", "provider", "scope_count", "page_budget", "checkpoint_count", "requested_count"),
    [
        pytest.param(False, "file", 165, 12000, 0, 0, id="cold-file-split"),
        pytest.param(True, "sqlite", 290, 10000, 30, 0, id="warm-sqlite-packed-remainder"),
        pytest.param(True, "sqlite", 290, 12000, 30, 355, id="warm-sqlite-large-scopes-with-approvals"),
    ],
)
def test_ready_opening_keeps_controls_readable_with_a_large_write_scope(
    tmp_path, monkeypatch, provider, warm, scope_count, page_budget, checkpoint_count, requested_count,
):
    from test_codex_context_lifecycle import deliver, setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _configure_read_only_todo, _heartbeat_receipt_count, _initialize_fixture_authority,
        _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference
    from loopx.boundary_authority import build_checkpointed_boundary_authority_entry

    project, runtime, registry = _write_fixture(tmp_path)
    state = _configure_read_only_todo(project)
    narrative = "Keep the current verification requirements visible. " * 130
    state.write_text(state.read_text().replace("## Next Action", narrative + "\n\n## Next Action", 1))
    configuration = json.loads(registry.read_text())
    scopes = [f"docs/areas/{index:03d}/fixture-entrypoints/public/**" for index in range(scope_count)]
    requested_scopes = [
        f"{scopes[index % scope_count][:-2]}section-{index:03d}/**" for index in range(requested_count)
    ]
    if requested_scopes:
        state.write_text(state.read_text().replace(
            "required_capabilities=shell%2Cfilesystem_read -->",
            f"required_capabilities=shell%2Cfilesystem_read required_write_scopes={','.join(requested_scopes)} -->",
        ))
    if scope_count == 165:
        assert len(json.dumps(scopes, separators=(",", ":")).encode()) < 8192
    coordination = configuration["goals"][0]["coordination"]
    coordination.update(write_scope=scopes, requires_parent_approval=["publish"])
    if checkpoint_count:
        coordination["checkpointed_boundary_authority"] = [
            build_checkpointed_boundary_authority_entry(
                write_scopes=[scopes[0] if index % 2 == 0 else "docs/expired-approval/**"],
                source="public-fixture-scoped-approval",
                decision_id=f"fixture-approval-{index:02d}",
                recorded_at="2026-01-01T00:00:00Z",
                expires_at="2020-01-01T00:00:00Z" if index % 2 else None,
            )
            for index in range(checkpoint_count)
        ]
    configuration["goals"][0]["quota"]["allowed_slots"] = 3
    registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    journal, captures = tmp_path / "journal", tmp_path / "captures"
    journal.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    event = setup(journal, monkeypatch)

    def cli(*args):
        code, result = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and result["ok"], result
        return result

    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID)
    cli("todo", "claim", *binding, "--claimed-by", AGENT_ID)

    def capture(turn):
        if checkpoint_count:
            # The Host first saves a complete ready decision, then presents it.
            # This route retains the approval entries in the signed source.
            saved = captures / turn
            ready = cli("quota", "should-run", "--codex-app", "--context-delivery", "on",
                *binding, "--turn-instance-id", turn, "--decision-output-dir", str(saved),
                "--codex-context-dir", str(journal),
                "--defer-context-presentation", "--prepared-capture-reference")
            return cli("quota", "context-project", "--codex-app", "--context-delivery", "on",
                "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", turn,
                "--capture-file", str(saved / "decision.json"), "--capture-sha256", ready["capture_sha256"],
                "--decision-output-root", str(captures), "--codex-context-dir", str(journal),
                "--max-page-output-bytes", str(page_budget))
        return cli("quota", "should-run", "--codex-app", "--context-delivery", "on",
            *binding, "--turn-instance-id", turn, "--decision-output-root", str(captures),
            "--codex-context-dir", str(journal), "--max-page-output-bytes", str(page_budget))

    def read(command):
        pages, body = [], bytearray()
        while command:
            words = shlex.split(command)
            page = cli(*words[words.index("quota"):])
            assert page["offset"] == len(body)
            body.extend(page["content"].encode())
            pages.append(page)
            command = page.get("next_command")
        assert pages[-1]["eof"] and len(body) == pages[-1]["total_bytes"]
        return pages, selected_context_values(body.decode())

    body_pointer = None
    if warm:
        prior = capture("wide-prior")
        _, prior_ref = read_context_read_reference(prior["recovery"]["reference_file"])
        prior_decision = json.loads(Path(prior_ref["path"]).read_bytes())
        rows = prior_decision["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        index = next(i for i, source in enumerate(rows) if source["source"] == "goal_state")
        body_pointer = f"/interaction_contract/agent_channel/work_context/sources/{index}/content/text"
        prior_read = prior["recovery"]["command"] + " --select " + body_pointer
        if requested_scopes:
            prior_read += " --select /goal_boundary/write_scope"
        prior_pages, prior_facts = read(prior_read)
        assert narrative in prior_facts[body_pointer]
        if requested_scopes:
            assert prior_facts["/goal_boundary/write_scope"] == scopes
        deliver(journal, event, prior_pages)
        proof = prior_decision["interaction_contract"]["cli_channel"].get("execution_preparation", {}).get("lease_proof")
        proof_args = (["--task-lease-idempotency-key", proof["idempotency_key"],
                       "--task-lease-expected-version", str(proof["expected_version"])] if proof else [])
        cli("refresh-state", *binding, "--turn-instance-id", "wide-prior", "--classification", "fixture_verified",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks", *proof_args)
        cli("quota", "spend-slot", *binding, "--turn-instance-id", "wide-prior",
            "--slots", "1", "--source", "heartbeat", "--execute")
        if not requested_scopes:
            scopes = [*scopes[:-1], "docs/areas/current-fixture-scope/**"]
            configuration["goals"][0]["coordination"]["write_scope"] = scopes
            registry.write_text(json.dumps(configuration))

    view = capture("wide-ready")
    _, source_ref = read_context_read_reference(view["recovery"]["reference_file"])
    path = Path(source_ref["path"])
    raw = path.read_bytes()
    source = json.loads(raw)
    if requested_scopes:
        assert "required_write_scopes" not in source["selected_todo"]
    pages, opening = read(view["first_read_command"])
    if page_budget == 16000 or (warm and requested_scopes and "remaining_read_command" not in view):
        # A self-contained or warm-reused body whose first page already carries the
        # opening controls needs no second reader while keeping the selected Todo and controls.
        assert "remaining_read_command" not in view
        if page_budget == 16000:
            assert len(pages) > 1
            assert opening["/goal_boundary/write_scope"] == scopes
        else:
            assert len(pages) >= 1
            assert set(pages[0]["previously_delivered_fields"]) == {body_pointer, "/goal_boundary/write_scope"}
            assert "/goal_boundary/write_scope" not in opening
        assert opening["/selected_todo/todo_id"] == TODO_ID
        assert TODO_ID in pages[0]["content"] and "required_reads" in pages[0]["content"]
        assert "execution_preparation" in pages[0]["content"]
        assert opening["/interaction_contract/cli_channel/execution_preparation/state"] == "ready"
        assert path.read_bytes() == raw and hashlib.sha256(raw).hexdigest() == source_ref["sha256"]
        assert _heartbeat_receipt_count(runtime, "wide-ready") == 1
        assert _spend_run_count(runtime) == int(warm)
        return
    assert "Before work" in view["instruction"] and "remaining_read_command" in view
    assert len(pages) == 1 and pages[0]["eof"]
    assert not pages[0].get("previously_delivered_fields")
    _, opening_ref = read_context_read_reference(pages[0]["reference_file"])
    assert opening_ref["sha256"] == source_ref["sha256"]
    assert opening["/effective_action"] == "normal_run"
    assert opening["/heartbeat_receipt/turn_instance_id"] == "wide-ready"
    assert opening["/selected_todo/todo_id"] == TODO_ID
    assert opening["/interaction_contract/cli_channel/execution_preparation/state"] == "ready"
    assert "/goal_boundary/requires_parent_approval" not in opening
    assert opening["/goal_boundary/stop_condition"] == source["goal_boundary"]["stop_condition"]
    required_reads = "/interaction_contract/agent_channel/required_reads"
    assert opening[required_reads] == source["interaction_contract"]["agent_channel"]["required_reads"]
    assert "/goal_boundary/write_scope" not in opening
    if requested_scopes:
        assert "/selected_todo/required_write_scopes" not in opening
        assert opening["/selected_todo/text"] == source["selected_todo"]["text"]
    authority = "/goal_boundary/checkpointed_boundary_authority"
    if checkpoint_count:
        assert opening[authority + "/active_count"] == checkpoint_count // 2
        assert opening[authority + "/inactive_count"] == checkpoint_count // 2
        assert authority + "/active_write_scope" not in opening
        assert authority + "/entries" not in opening
    if warm:
        deliver(journal, event, pages)

    pages, remaining = read(view["remaining_read_command"])
    assert len(pages) > 1
    if not (warm and requested_scopes):
        assert remaining["/goal_boundary/write_scope"] == scopes
    if warm and not requested_scopes:
        packed = "".join(page["content"] for page in pages)
        assert json.loads(packed)["schema_version"] == "context_capture_selection_v2"
        flat = json.dumps({"schema_version": "context_capture_selection_v1",
                           "selections": selected_context_rows(packed)},
                          ensure_ascii=False, separators=(",", ":"))
        assert len(packed.encode()) < len(flat.encode())
    if checkpoint_count:
        entries = source["goal_boundary"]["checkpointed_boundary_authority"]["entries"]
        assert len(entries) == checkpoint_count
        assert remaining[authority + "/active_write_scope"] == [scopes[0]]
        assert remaining[authority + "/entries"] == entries
    _, remainder_ref = read_context_read_reference(pages[0]["reference_file"])
    assert remainder_ref["sha256"] == source_ref["sha256"]
    _, ordinary = read(view["recovery"]["command"] + " --initial-read")
    # The pinned split and historical one-view selector cover the same leaves.
    def leaves(values):
        return {pointer: value for pointer, value in values.items()
            if not isinstance(value, (dict, list)) or not value}
    assert not opening.keys() & remaining.keys()
    if warm:
        expected_reuse = {body_pointer}
        if requested_scopes:
            expected_reuse.add("/goal_boundary/write_scope")
        assert set(pages[0]["previously_delivered_fields"]) == expected_reuse
        assert leaves(opening | remaining) == {
            key: value for key, value in leaves(ordinary).items()
            if not any(key == reused or key.startswith(reused + "/") for reused in expected_reuse)
        }
        deliver(journal, event, pages)
        assert "/goal_boundary/write_scope" in codex_context._state(journal)["consumed_pointers"]
        codex_context.codex_context_hook(str(journal), {**event, "hook_event_name": "PostCompact"})
        recovery_pages, restored = read(view["remaining_read_command"])
        assert "previously_delivered_fields" not in recovery_pages[0]
        if not requested_scopes:
            fallback = json.loads("".join(page["content"] for page in recovery_pages))
            assert fallback["schema_version"] == "context_capture_selection_v2"
        assert not opening.keys() & restored.keys()
        assert leaves(opening | restored) == leaves(ordinary)
        assert restored["/goal_boundary/write_scope"] == scopes
    else:
        assert leaves(opening | remaining) == leaves(ordinary)
    assert path.read_bytes() == raw and hashlib.sha256(raw).hexdigest() == source_ref["sha256"]
    assert _heartbeat_receipt_count(runtime, "wide-ready") == 1
    assert _spend_run_count(runtime) == int(warm)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_advertised_native_reader_keeps_the_complete_current_contract_across_pages(tmp_path, monkeypatch, provider):
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _heartbeat_receipt_count, _initialize_fixture_authority,
        _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    code, claim = _run_cli_inprocess(registry, runtime, "todo", "claim", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--claimed-by", AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    original_state = state.read_bytes()
    turn_id = "native-first-read"
    code, view = _run_cli_inprocess(registry, runtime, "quota", "should-run", "--codex-app",
        "--context-delivery", "on", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", TODO_ID, "--turn-instance-id", turn_id, cwd=project)
    assert code == 0 and view["mode"] == "full", view
    _, reference = read_context_read_reference(view["recovery"]["reference_file"])
    raw = Path(reference["path"]).read_bytes()
    source = json.loads(raw)
    first = shlex.split(view["first_read_command"])
    _, first_ref = read_context_read_reference(first[first.index("--reference-file") + 1])
    assert first_ref["path"] == reference["path"] and first_ref["sha256"] == reference["sha256"]
    assert first_ref.get("selection_paths")

    def read_initial(command):
        words = shlex.split(command)
        for option in ("--page-bytes", "--max-page-output-bytes"):
            words[words.index(option) + 1] = "4500"
        content = []
        for _ in range(20):
            code, page = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=project)
            assert code == 0 and page["ok"], page
            assert len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode()) <= 4500
            assert capture_page_range(page, raw=raw, digest=reference["sha256"]) is None
            content.append(page["content"])
            if page["eof"]:
                break
            words = shlex.split(page["next_command"])
        assert page["eof"] and len(content) > 1
        return "".join(content)

    content = read_initial(view["first_read_command"])
    # An independent dynamic read of the same source has identical ordered facts.
    assert content == read_initial(view["recovery"]["command"] + " --initial-read")
    values = selected_context_values(content)
    cli_path = "/interaction_contract/cli_channel"
    expected_cli = selected_context_values(json.dumps({"selections": [
        {"pointer": cli_path, "value": source["interaction_contract"]["cli_channel"]}]}))
    vision_path = next(path for path in expected_cli if path.endswith("/vision_authoring"))
    actions_path = cli_path + "/next_cli_actions"
    current_cli = source["interaction_contract"]["cli_channel"]
    plan = current_cli["settlement_plan"]
    assert plan["schema_version"] == "quota_settlement_plan_v2"
    writeback, spend = (step for step in plan["ordered_steps"]
                        if step["kind"] in ("durable_writeback", "quota_spend"))
    assert writeback["kind"] == "durable_writeback" and writeback["owner"] == "agent"
    assert spend["kind"] == "quota_spend" and spend["owner"] == "runtime"
    assert spend["expected_receipt"] == "quota_spend_receipt" and "command_template" not in spend
    command = writeback["command_template"]
    assert {"--settle-turn", "--settlement-receipt"} <= set(shlex.split(command))
    assert current_cli["next_cli_actions"] == [command]
    # The ordered plan carries the composed command and its runtime spend step.
    # The initial read omits the duplicate fallback.
    assert not any(path == actions_path or path.startswith(actions_path + "/") for path in values)
    # Every distinct CLI leaf outside the authoring reference is still delivered.
    for path, item in expected_cli.items():
        if path == actions_path or path.startswith(actions_path + "/"):
            continue
        if path.startswith(vision_path + "/") or (isinstance(item, (dict, list)) and item):
            continue
        assert values[path] == item
    assert values[vision_path + "/rule"] == expected_cli[vision_path]["rule"]
    code, detail = _run_cli_inprocess(registry, runtime, "quota", "context-read", "--reference-file",
        view["recovery"]["reference_file"], "--select", vision_path, "--page-bytes", "8000",
        "--max-page-output-bytes", "9000", cwd=project)
    assert code == 0 and detail["eof"]
    assert selected_context_values(detail["content"])[vision_path] == expected_cli[vision_path]
    code, fallback = _run_cli_inprocess(registry, runtime, "quota", "context-read", "--reference-file",
        view["recovery"]["reference_file"], "--select", actions_path, cwd=project)
    assert code == 0 and fallback["eof"]
    assert selected_context_values(fallback["content"])[actions_path] == [command]
    assert values["/heartbeat_receipt"] == source["heartbeat_receipt"]
    assert values["/selected_todo"] == source["selected_todo"]
    assert _heartbeat_receipt_count(runtime, turn_id) == 1 and _spend_run_count(runtime) == 0
    assert Path(reference["path"]).read_bytes() == raw and state.read_bytes() == original_state


def test_initial_read_keeps_fallback_actions_when_the_bound_plan_is_not_equivalent(tmp_path, decision):
    for variant in ("different_argument", "unready", "future_plan"):
        sub = tmp_path / variant
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        interaction = case["interaction_contract"]
        cli = interaction["cli_channel"]
        identity = {"schema_version": "quota_settlement_identity_v0", "effect_id": "original-effect",
                    "todo_id": case["selected_todo"]["todo_id"], "turn_instance_id": "original"}
        case.update(effective_action="normal_run", normal_delivery_allowed=True,
                    heartbeat_receipt={"settlement_identity": identity})
        interaction["agent_channel"]["delivery_allowed"] = True
        writeback = "loopx refresh-state --turn-instance-id original"
        spend = "loopx quota spend-slot --turn-instance-id original --execute"
        cli.update(execution_preparation={"state": "ready", "todo_id": identity["todo_id"]},
                   next_cli_actions=[writeback, spend],
                   settlement_plan={"schema_version": "quota_settlement_plan_v1", "identity": identity,
                                    "ordered_steps": [{"kind": "durable_writeback", "command_template": writeback},
                                                      {"kind": "quota_spend", "command_template": spend}]})
        if variant == "different_argument":
            cli["next_cli_actions"][0] += " --suppress-external-sinks"
        elif variant == "unready":
            cli["execution_preparation"]["state"] = "claim_required"
        else:
            cli["settlement_plan"]["schema_version"] = "unknown_settlement_plan"

        view = native_context_capture_view(case, sub)
        _, values = read_selection(view["first_read_command"])
        assert values["/interaction_contract/cli_channel/next_cli_actions"] == cli["next_cli_actions"]


def test_initial_read_keeps_current_constraints_whole_and_history_reachable(tmp_path, decision):
    before = json.loads(json.dumps(decision))
    view = native_context_capture_view(decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    assert values["/execution_obligation"] == {"must_attempt_work": False}
    assert values["/should_run"] is False and values["/normal_delivery_allowed"] is False
    assert values["/workspace_repair_allowed"] is False
    assert values["/goal_boundary"] == decision["goal_boundary"]
    assert values["/selected_todo"] == decision["selected_todo"]
    assert values["/interaction_contract/agent_channel/required_reads"] == decision["interaction_contract"]["agent_channel"]["required_reads"]
    assert values["/interaction_contract/cli_channel/spend_allowed_now"] is False
    goal = "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    assert values[goal] == decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]["text"]
    assert values[goal.removesuffix("text") + "status"] == "unavailable"
    assert values[goal.removesuffix("text") + "revision"] == "current-revision"
    assert values[goal.removesuffix("text") + "recovery"] == "Restore this source before dependent work."
    assert "writeback_results" not in page["content"]
    assert "selected_pointers" not in page and page["selection_sha256"]
    assert "first_read_command" in view and "overview" not in view and "field_index" not in view
    raw = Path(view["recovery"]["path"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == view["recovery"]["sha256"]
    assert json.loads(raw) == before == decision
    assert capture_page_range(page, raw=raw, digest=page["sha256"]) is None
    # Deferred criteria and history can still be selected, with the same SHA.
    for pointer in [goal.removesuffix("text") + "full_criteria", "/interaction_contract/agent_channel/work_context/sources/1/content/graph/writeback_results"]:
        recovery = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
            capture_sha256=view["recovery"]["sha256"], format="json", select=[pointer], offset=0,
            page_bytes=64000, max_page_output_bytes=64000))
        assert recovery["ok"] and recovery["sha256"] == page["sha256"]


def test_initial_read_keeps_settlement_obligations_and_optional_routes(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    step = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/0/"
    assert values[step + "precondition"] == "Validate first; preserve the original effect identity."
    assert values[step + "unknown_obligation"] == "This new obligation must remain visible."
    assert values[step + "optional_attachments/0/required"] is False
    assert values[step + "optional_attachments/0/option"] == "--example-json <file>"
    assert values[step + "optional_attachments/0/new_gate"] == "Preserve this future attachment constraint."
    assert values[step + "optional_attachments/1"]["guidance"] == "This attachment is required."
    assert "optional recipe" not in page["content"]
    # Existing explicit EOF selections retain their wire contract.
    exact = read_context_capture(Namespace(capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", select=["/goal_boundary"], offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert exact["selected_pointers"] == ["/goal_boundary"]


def test_initial_read_preserves_unfinished_requests_and_incomplete_observation(tmp_path, decision):
    for unavailable in (False, True):
        sub = tmp_path / f"unavail-{unavailable}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        summary = {
            "count_unit": "request", "incoming_count": 2, "outgoing_count": 1,
            "items": [] if unavailable else [
                {"request_id": "incoming", "direction": "incoming", "decision": "adopt",
                 "todo_ids": ["todo_finished"], "step": "review_request_work"},
                {"request_id": "outgoing", "direction": "outgoing", "step": "await_peer_result"},
                {"request_id": "return", "direction": "incoming", "step": "await_return_delivery",
                 "returns": [{"status": "queued", "consumed": False}]},
            ],
            "omitted_count": 3 if unavailable else 0,
            "scan_complete": not unavailable, "unavailable_count": int(unavailable),
            "instruction": "A done Todo or a queued return does not complete the request.",
            "read_command": "read the full current request before acting",
        }
        sources = case["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        sources.append({"source": "turn_start_capability_hook", "kind": "operator_inbox",
            "content": {"ok": not unavailable, "read_complete": False, "unfinished_delegations": summary,
                "items": [{"brief": {"context": "FULL-REQUEST-DETAIL-ON-DEMAND"}}]}})
        before = json.loads(json.dumps(case))
        view = native_context_capture_view(case, sub)
        page, values = read_selection(view["first_read_command"])
        prefix = "/interaction_contract/agent_channel/work_context/sources/3/content/"
        assert values[prefix + "unfinished_delegations"] == summary
        assert values[prefix + "read_complete"] is False
        assert values[prefix + "ok"] is not unavailable
        assert "FULL-REQUEST-DETAIL-ON-DEMAND" not in page["content"]
        # The starting view does not consume, complete or rewrite any request.
        assert case == before == json.loads(Path(view["recovery"]["path"]).read_bytes())
        detail = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
            capture_sha256=view["recovery"]["sha256"], format="json", select=[prefix + "items"],
            offset=0, page_bytes=64000, max_page_output_bytes=64000))
        assert detail["ok"] and "FULL-REQUEST-DETAIL-ON-DEMAND" in detail["content"]


@pytest.mark.parametrize("route", [
    "matching", "bounded", "different", "missing", "incomplete", "omitted", "unknown",
    "bad_counts", "small", "held", "missing_instruction", "selection",
    "selection_unavailable_route", "selection_spend_allowed", "selection_different_read",
    "replan", "replan_bounded", "replan_missing_read", "replan_different_read", "replan_no_attempt", "replan_settlement",
    "deferred", "deferred_unbound", "deferred_bad_pointer", "deferred_missing_read",
])
def test_initial_read_leaves_large_agenda_rows_to_the_matching_required_read(tmp_path, decision, route):
    command = "loopx manager-inbox read --goal-id fixture --agent-id author"
    read = {"source": "turn_start_capability_hook", "kind": "operator_inbox",
        "capability_id": "manager-context", "hook_id": "manager.context_inbox",
        "ordering": "before_work", "command": command}
    prefix = "/interaction_contract/agent_channel/work_context/sources/3/content"
    agenda_path = prefix + "/unfinished_delegations"
    purpose = "保留原反馈与验收材料。" * (4 if route == "small" else 48)
    bounded = route in {"bounded", "missing_instruction", "replan_bounded"}
    agenda = {"count_unit": "request", "incoming_count": 3 if bounded or route == "bad_counts" else 2,
        "outgoing_count": 1,
        "items": [{"request_id": f"request-{index}", "next_action": purpose} for index in range(3)],
        "omitted_count": int(bounded or route == "omitted"), "scan_complete": route != "incomplete",
        "unavailable_count": int(route == "incomplete"), "read_command": command,
        "instruction": "Read the full current request before acting."}
    if route == "unknown":
        agenda["future_gate"] = "Check the retained restriction."
    if route == "missing_instruction":
        del agenda["instruction"]
    if route.startswith("deferred_"):
        del agenda["items"]
        agenda["supporting_material_pointer"] = agenda_path + ("/other" if route == "deferred_bad_pointer" else "")
    decision.update(should_run=True, normal_delivery_allowed=True, effective_action="normal_run")
    channel = decision["interaction_contract"]["agent_channel"]
    selecting = route.startswith("selection")
    channel.update(delivery_allowed=not selecting and route != "held", must_attempt=True)
    if selecting:
        decision["interaction_contract"]["cli_channel"] = {
            "selection_required": True, "next_cli_actions": [],
            "spend_allowed_now": route == "selection_spend_allowed", "spend_after_validation": False,
            **({"selection_command": {"schema_version": "action_selection_cli_command_v1",
                "route_prefix": "loopx --format json",
                "command_args_template": "quota should-run --todo-id '{todo_id}' --turn-instance-id fixture-turn",
                "candidate_discovery_args": "todo list --goal-id fixture --status open"}}
                if route != "selection_unavailable_route" else {}),
        }
    if route.startswith("replan"):
        decision.update(normal_delivery_allowed=False, effective_action="autonomous_replan_required",
            execution_obligation={"must_attempt_work": route != "replan_no_attempt"},
            replan_action_packet={"schema_version": "replan_action_packet_v0", "decision": "replan_required",
                "settlement_only": route == "replan_settlement",
                "review": "loopx quota replan-view --replan-stage review"})
        channel.update(delivery_allowed=False, must_attempt=route != "replan_no_attempt")
    channel["work_context"]["sources"].append({**read, "content": {
        "ok": True, "read_complete": False, "unfinished_delegations": agenda,
    }})
    if route not in {"missing", "replan_missing_read", "deferred_missing_read"}:
        required = ({**read, "command": command + " --agent-id other"}
                    if route in {"different", "selection_different_read", "replan_different_read"} else read)
        channel["required_reads"].append(required)

    if route == "deferred":
        capture_directory = tmp_path / "capture"
        capture_directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(
            decision, directory=None, capture_directory=capture_directory,
            goal_id="fixture", agent_id="author", surface="quota_packet",
            capture_id="manager-agenda", progressive_enabled=True,
        )
        view = native_context_capture_view(prepared.delivery, capture_directory)
    else:
        view = native_context_capture_view(decision, tmp_path)
    _, values = read_selection(view["first_read_command"])
    recovery = view["recovery"]
    assert values[prefix + "/read_complete"] is False
    if route in {"matching", "bounded", "selection", "replan", "replan_bounded", "deferred"}:
        assert agenda_path not in values and agenda_path + "/items" not in values
        for field in ("incoming_count", "outgoing_count", "scan_complete"):
            assert values[f"{agenda_path}/{field}"] == agenda[field]
        if bounded:
            assert values[agenda_path + "/omitted_count"] == 1
            assert values[agenda_path + "/instruction"] == agenda["instruction"]
        else:
            assert agenda_path + "/instruction" not in values
        if route == "deferred":
            index = "/context_details/unread_context_index"
            assert values[index + "/read_before_dependent_work"] is True
            recovery = values[index + "/source"]
        assert read in values["/interaction_contract/agent_channel/required_reads"]
        if route.startswith("replan"):
            assert values["/replan_action_packet/review"] == decision["replan_action_packet"]["review"]
            assert values["/interaction_contract/agent_channel/delivery_allowed"] is False
    else:
        assert values[agenda_path] == agenda
    detail = read_context_capture(Namespace(capture_file=recovery["path"],
        capture_sha256=recovery["sha256"], format="json", select=[agenda_path],
        offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert detail["ok"] and detail["eof"]
    assert json.loads(detail["content"])["selections"][0]["value"] == agenda


def test_initial_read_surfaces_bounded_peer_return_attention_before_long_sources(tmp_path, decision):
    command = "loopx manager-inbox read --goal-id fixture --agent-id author"
    read = {"source": "turn_start_capability_hook", "kind": "operator_inbox",
        "capability_id": "manager-context", "hook_id": "manager.context_inbox",
        "ordering": "before_work", "command": command}
    attention = {"count": 1, "omitted_count": 0, "items": [{
        "request_id": "a" * 64, "request_revision": 1, "step": "consume_peer_result",
        "unconsumed_return_count": 1,
        "returns": [{"result_key": "conclusion", "request_revision": 1,
            "status": "delivered", "consumed": False}],
    }]}
    items = [{"request_id": f"{index:064x}", "direction": "incoming" if index < 10 else "outgoing",
        "step": "review_request_work", "purpose": "Keep the original evidence. " * 16}
        for index in range(20)]
    agenda = {"count_unit": "request", "incoming_count": 10, "outgoing_count": 11,
        "items": items, "omitted_count": 1, "return_attention": attention,
        "scan_complete": True, "unavailable_count": 0, "read_command": command,
        "instruction": "Read the full current request before acting."}
    decision.update(should_run=True, normal_delivery_allowed=True, effective_action="normal_run")
    channel = decision["interaction_contract"]["agent_channel"]
    channel.update(delivery_allowed=True, must_attempt=True)
    channel["required_reads"].append(read)
    sources = channel["work_context"]["sources"]
    sources.append({**read, "content": {"ok": True, "read_complete": False,
        "unfinished_delegations": agenda}})

    view = native_context_capture_view(decision, tmp_path)
    _, values = read_selection(view["first_read_command"])
    prefix = f"/interaction_contract/agent_channel/work_context/sources/{len(sources) - 1}/content/unfinished_delegations"
    attention_path = prefix + "/return_attention"
    assert values[attention_path] == attention
    assert prefix not in values and prefix + "/items" not in values
    goal_text = "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    assert list(values).index(attention_path) < list(values).index(goal_text)


def test_initial_read_surfaces_bounded_incoming_attention_before_long_sources(tmp_path, decision):
    command = "loopx manager-inbox read --goal-id fixture --agent-id author"
    read = {"source": "turn_start_capability_hook", "kind": "operator_inbox",
        "capability_id": "manager-context", "hook_id": "manager.context_inbox",
        "ordering": "before_work", "command": command}
    incoming_attention = {"count": 2, "omitted_count": 1, "items": [{
        "request_id": "c" * 64, "request_revision": 1, "step": "assess_request",
        "decision": None, "source_agent_id": "steward", "agent_id": "author",
    }]}
    items = [{"request_id": f"{index:064x}", "direction": "incoming",
        "step": "review_request_work", "purpose": "Keep the original evidence. " * 16}
        for index in range(20)]
    agenda = {"count_unit": "request", "incoming_count": 20, "outgoing_count": 0,
        "items": items, "omitted_count": 0, "incoming_attention": incoming_attention,
        "return_attention": {"count": 0, "items": [], "omitted_count": 0},
        "scan_complete": True, "unavailable_count": 0, "read_command": command,
        "instruction": "Read the full current request before acting."}
    decision.update(should_run=True, normal_delivery_allowed=True, effective_action="normal_run")
    channel = decision["interaction_contract"]["agent_channel"]
    channel.update(delivery_allowed=True, must_attempt=True)
    channel["required_reads"].append(read)
    sources = channel["work_context"]["sources"]
    sources.append({**read, "content": {"ok": True, "read_complete": False,
        "unfinished_delegations": agenda}})

    view = native_context_capture_view(decision, tmp_path)
    _, values = read_selection(view["first_read_command"])
    prefix = f"/interaction_contract/agent_channel/work_context/sources/{len(sources) - 1}/content/unfinished_delegations"
    incoming_path = prefix + "/incoming_attention"
    assert values[incoming_path] == incoming_attention
    assert prefix not in values and prefix + "/items" not in values
    assert prefix + "/return_attention" not in values
    goal_text = "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    assert list(values).index(incoming_path) < list(values).index(goal_text)


def test_unknown_settlement_plan_is_not_compacted(tmp_path, decision):
    plan = {"schema_version": "future", "new_stop": "Stop before every new effect."}
    decision["interaction_contract"]["cli_channel"]["settlement_plan"] = plan
    view = native_context_capture_view(decision, tmp_path)
    _, values = read_selection(view["first_read_command"])
    assert values["/interaction_contract/cli_channel/settlement_plan"] == plan


def test_initial_read_preserves_empty_and_unknown_current_preference_values(tmp_path, decision):
    for idx, current in enumerate((None, {
        "schema_version": "agent_preferences_v1", "authority": "advisory_only",
        "revision": "empty-current", "instructions": "Replace prior scoped context, including an empty view.",
        "items": [], "future_context": {"a/b~c": [None, False, 0, "Keep this complete current value."]},
    })):
        sub = tmp_path / f"pref-{idx}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        source = {"source": "turn_start_capability_hook", "kind": "agent_preferences",
            "content": {"ok": current is not None, "status": "read" if current is not None else "unavailable",
                "current": current}}
        sources = case["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        sources.append(source)
        before = json.loads(json.dumps(case))
        view = native_context_capture_view(case, sub)
        page, values = read_selection(view["first_read_command"])
        pointer = f"/interaction_contract/agent_channel/work_context/sources/{len(sources) - 1}/content/current"
        assert values[pointer] == current
        wire_pointers = [row["pointer"] for row in json.loads(page["content"])["selections"]]
        assert not any(key.startswith(pointer + "/") for key in wire_pointers)
        raw = Path(view["recovery"]["path"]).read_bytes()
        assert json.loads(raw) == before == case
        assert capture_page_range(page, raw=raw, digest=page["sha256"]) is None


def test_initial_read_exposes_existing_outcome_addresses_without_loading_all_criteria(tmp_path, decision):
    pointer = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes/0"
    outcome = {"id": "current-work", "supporting_material_pointer": pointer,
        "requirements": [{"description": "Read this whole criterion before claiming success. Final stop."}]}
    decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]["goal_acceptance_contract"] = {
        "outcome_requirements": {"outcomes": [outcome]}}
    view = native_context_capture_view(decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    assert values[pointer + "/id"] == "current-work"
    assert values[pointer + "/supporting_material_pointer"] == pointer
    assert "Read this whole criterion" not in page["content"]
    detail = read_context_capture(Namespace(capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", select=[values[pointer + "/supporting_material_pointer"]], offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert json.loads(detail["content"])["selections"][0]["value"] == outcome


@pytest.fixture
def navigated_decision(decision):
    decision["agent_identity"] = {"agent_id": "author"}
    content = decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]
    decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["source"] = "goal_acceptance"
    outcomes = [{"id": name, "owner_agent_id": owner, "revision": 1,
        "requirements": [{"id": "tail", "description": text,
            "future_required_fact": "Keep this unknown requirement field whole."}]}
        for name, owner, text in [
            ("current", "author", "Current work must retain the final cancellation condition."),
            ("dependency", "peer", "The peer dependency must be delivered before publication."),
            ("independent", "peer", "Read this other complete criterion when it becomes relevant.")]]
    content.update(status="loaded", ok=True, provider_revision="fixture-current", decision_read_from_provider=True,
        legacy_fallback_used=False,
        goal_acceptance_contract={"outcome_requirements": {"schema_version": "loopx_goal_outcomes_v0",
            "current_lifetime": True, "revision": 7, "outcomes": outcomes}},
        outcome_context={"schema_version": "outcome_context_navigation_v1", "goal_id": "fixture",
            "agent_id": "author", "todo_id": "todo_current", "outcome_revision": 7,
            "provider_revision": "fixture-current", "coverage_complete": True,
            "suggested_outcome_ids": ["current", "dependency"],
            "instruction": "Navigation is guidance; other applicable criteria still require reading."})
    return decision


def test_initial_read_uses_current_navigation_without_hiding_peer_constraints(tmp_path, navigated_decision):
    before = json.loads(json.dumps(navigated_decision))
    view = native_context_capture_view(navigated_decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes"
    outcomes = before["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert values[prefix + "/0"] == outcomes[0]
    assert values[prefix + "/1"] == outcomes[1]  # Shared work crosses Agent ownership.
    wire_pointers = [row["pointer"] for row in json.loads(page["content"])["selections"]]
    assert prefix + "/0/id" not in wire_pointers  # Do not repeat a delivered parent.
    assert values[prefix + "/2/id"] == "independent"
    assert outcomes[2]["requirements"][0]["description"] not in page["content"]
    detail = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
        capture_sha256=view["recovery"]["sha256"], format="json", select=[prefix + "/2"],
        offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert json.loads(detail["content"])["selections"][0]["value"] == outcomes[2]
    assert json.loads(Path(view["recovery"]["path"]).read_bytes()) == before
    assert capture_page_range(page, raw=Path(view["recovery"]["path"]).read_bytes(), digest=page["sha256"]) is None


@pytest.mark.parametrize(("large", "ready", "known_source", "max_page_output_bytes", "historical"), [
    (True, True, True, None, True),
    (True, False, True, None, False),
])
def test_native_ready_opening_bounds_suggested_outcomes(
    tmp_path, monkeypatch, navigated_decision, large, ready, known_source, max_page_output_bytes, historical,
):
    from test_codex_context_lifecycle import deliver, setup

    event = setup(tmp_path, monkeypatch)
    source = navigated_decision
    source.update(
        effective_action="normal_run", should_run=True, normal_delivery_allowed=True,
        registry="/fixture/registry-a.json", runtime_root="/fixture/runtime-a",
        goal_ref={"goal_id": "fixture", "goal_instance_id": "ginst_" + "a" * 32},
    )
    interaction = source["interaction_contract"]
    agent = interaction["agent_channel"]
    cli = interaction["cli_channel"]
    agent["delivery_allowed"] = True
    identity = {"schema_version": "quota_settlement_identity_v0", "effect_id": "original-effect",
        "goal_id": "fixture", "agent_id": "author", "todo_id": "todo_current", "turn_instance_id": "original"}
    source["heartbeat_receipt"] = {"settlement_identity": identity}
    cli["settlement_plan"]["identity"] = identity
    cli["execution_preparation"] = {"state": "ready" if ready else "claim_required", "todo_id": "todo_current"}
    outcome_source = agent["work_context"]["sources"][0]["content"]
    outcome_source["source_authority"] = "file"
    outcomes = outcome_source["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    for index, outcome in enumerate(outcomes[:2]):
        outcome["objective"] = f"Verify the {outcome['id']} obligation."
        outcome["sources"] = [{"ref": "fixture:original-evidence", "summary": "Original authority evidence. " * 160}]
        if known_source or index == 0:
            outcome["requirements"][0].pop("future_required_fact")
        if large:
            outcome["requirements"][0]["description"] *= 160
    peer = outcomes[1]
    peer["declaration_owner_agent_id"] = "previous-owner"
    peer["requirements"][0]["agent_review"] = {
        "id": "tail", "recorded_for_agent_id": "previous-reviewer", "conclusion": "unmet",
        "basis_current": False, "independently_verified": False,
        "note": "The dependency was still missing.", "evidence_refs": ["original-check"],
    }
    if historical:
        outcomes.extend({
            "id": f"history-{index}", "objective": "An independent prior outcome.", "revision": 1,
            "owner_agent_id": "other-agent", "todo_ids": [f"old-task-{index}"],
            "sources": [{"ref": f"fixture:history-{index}", "summary": "Previous verification."}],
            "requirements": [{"id": "past", "description": "A prior acceptance requirement."}],
        } for index in range(5))
    short_opening = large and ready and known_source and max_page_output_bytes is None
    directory = tmp_path / "capture"
    directory.mkdir(mode=0o700)
    prepared = codex_context.prepare_codex_context(source, directory=str(tmp_path),
        capture_directory=directory, goal_id="fixture", agent_id="author", surface="quota_packet",
        capture_id="first-read-budget", progressive_enabled=True, max_page_output_bytes=max_page_output_bytes)
    view = model_context_reference(native_context_capture_view(prepared.delivery, directory,
        context_directory=str(tmp_path), initial_read_plan=prepared.initial_read_plan,
        max_page_output_bytes=max_page_output_bytes))
    opening_pages = []
    command = view["first_read_command"]
    absent_reg, absent_rt = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    while command:
        words = shlex.split(command)
        rc_open, page = _run_cli_inprocess(absent_reg, absent_rt, *words[words.index("quota"):], cwd=tmp_path)
        assert rc_open == 0 and page["ok"], page
        opening_pages.append(page)
        command = page.get("next_command")
    assert opening_pages[-1]["eof"]
    opening_raw = "".join(page["content"] for page in opening_pages)
    opening = selected_context_values(opening_raw)
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content"
    outcomes_path = prefix + "/goal_acceptance_contract/outcome_requirements/outcomes"
    assert opening[prefix + "/outcome_context"] == outcome_source["outcome_context"]
    assert opening["/goal_boundary"] == source["goal_boundary"]
    assert opening["/heartbeat_receipt"] == source["heartbeat_receipt"]
    assert opening["/interaction_contract/agent_channel/required_reads"] == agent["required_reads"]
    assert opening["/interaction_contract/agent_channel/work_context/sources/2/content/todo/note"] == (
        agent["work_context"]["sources"][2]["content"]["todo"]["note"]
    )
    for index, original in enumerate(outcomes[:2]):
        outcome = f"{outcomes_path}/{index}"
        _, detail = read_selection(view["recovery"]["command"] + " --select " + outcome)
        expected_requirements = json.loads(json.dumps(original["requirements"]))
        if index == 1:
            assert detail[outcome]["owner_agent_id"] == "peer"
            assert detail[outcome]["declaration_owner_agent_id"] == "previous-owner"
            if known_source:
                review = expected_requirements[0]["agent_review"]
                del review["note"], review["evidence_refs"]
        assert detail[outcome]["requirements"] == expected_requirements
        if short_opening:
            assert outcome not in opening
            assert opening[outcome + "/id"] == original["id"]
            assert opening[outcome + "/objective"] == original["objective"]
            assert opening[outcome + "/revision"] == original["revision"]
        else:
            assert opening[outcome] == detail[outcome]
    if short_opening:
        instruction = opening["/context_details/instruction"]
        assert "retain complete requirements" not in instruction
        assert "Before dependent work" in instruction
        assert "recovery.command" in instruction and "remove /id" in instruction
        if historical:
            assert "Historical non-selected outcome requirements" in instruction
            assert "unread_context_index.pointers" in instruction
        assert outcomes_path not in instruction
        selection_row = next(row for row in json.loads(opening_raw)["selections"]
            if row["pointer"] == "/context_details/instruction")
        assert "presentation" in selection_row

        # Native lifecycle observation must verify the presented opening and
        # leave omitted parent outcome pointers unconsumed until explicitly read.
        deliver(tmp_path, event, opening_pages)
        consumed = codex_context._state(tmp_path).get("consumed_pointers", {})
        assert "/context_details/instruction" not in consumed
        assert f"{outcomes_path}/0" not in consumed and f"{outcomes_path}/1" not in consumed

        detail_words = shlex.split(view["recovery"]["command"] + " --select " + f"{outcomes_path}/0")
        rc_det, detail_page = _run_cli_inprocess(
            absent_reg, absent_rt, *detail_words[detail_words.index("quota"):], cwd=tmp_path,
        )
        assert rc_det == 0 and detail_page["ok"] and detail_page["eof"]
        deliver(tmp_path, event, [detail_page])
        parent = f"{outcomes_path}/0"
        other = f"{outcomes_path}/1"
        assert parent in codex_context._state(tmp_path).get("consumed_pointers", {})

        def later_capture(name):
            directory = tmp_path / name
            directory.mkdir(mode=0o700)
            prepared = codex_context.prepare_codex_context(source, directory=str(tmp_path),
                capture_directory=directory, goal_id="fixture", agent_id="author", surface="quota_packet",
                capture_id=name, progressive_enabled=True)
            return model_context_reference(native_context_capture_view(prepared.delivery, directory,
                context_directory=str(tmp_path), initial_read_plan=prepared.initial_read_plan))

        warm = later_capture("previously-observed-outcome")
        first, _ = read_selection(warm["first_read_command"])
        assert parent in first["previously_delivered_fields"]
        assert other not in first["previously_delivered_fields"]

        # A new review can change acceptance even when the outcome revision is stable.
        outcomes[0]["requirements"][0]["agent_review"] = {
            "id": outcomes[0]["requirements"][0]["id"], "conclusion": "uncertain",
            "basis_current": True, "independently_verified": False,
        }
        changed = later_capture("current-outcome-review")
        changed_page, _ = read_selection(changed["first_read_command"])
        assert parent not in changed_page.get("previously_delivered_fields", [])
        _, fresh = read_selection(changed["recovery"]["command"] + " --select " + parent)
        assert fresh[parent]["requirements"][0]["agent_review"]["conclusion"] == "uncertain"
        del outcomes[0]["requirements"][0]["agent_review"]

        # Cross-source observations with byte-identical outcome bodies must not
        # reuse a prior Goal lifetime, registry route, runtime root, or authority provider.
        for label, mutate in (
            ("different-goal-ref", lambda payload: payload.update(
                goal_ref={"goal_id": "fixture", "goal_instance_id": "ginst_" + "b" * 32},
            )),
            ("different-registry", lambda payload: payload.update(registry="/fixture/registry-b.json")),
            ("different-runtime", lambda payload: payload.update(runtime_root="/fixture/runtime-b")),
            ("different-authority", lambda payload: payload["interaction_contract"]["agent_channel"][
                "work_context"]["sources"][0]["content"].update(source_authority="sqlite")),
        ):
            alternate = deepcopy(source)
            mutate(alternate)
            alt_dir = tmp_path / label
            alt_dir.mkdir(mode=0o700)
            alt_prepared = codex_context.prepare_codex_context(
                alternate, directory=str(tmp_path), capture_directory=alt_dir,
                goal_id="fixture", agent_id="author", surface="quota_packet",
                capture_id=label, progressive_enabled=True,
            )
            alt_view = model_context_reference(native_context_capture_view(
                alt_prepared.delivery, alt_dir,
                context_directory=str(tmp_path), initial_read_plan=alt_prepared.initial_read_plan,
            ))
            alt_page, _ = read_selection(alt_view["first_read_command"])
            assert parent not in alt_page.get("previously_delivered_fields", []), label
            _, alt_full = read_selection(alt_view["recovery"]["command"] + " --select " + parent)
            assert alt_full[parent]["requirements"] == outcomes[0]["requirements"]

        # An explicit ordinary initial read and the immutable supporting source
        # remain lossless. The shorter plan belongs to this native presentation.
        _, cold = read_selection(view["recovery"]["command"] + " --initial-read")
        assert cold[outcomes_path + "/0"]["requirements"] == outcomes[0]["requirements"]
        assert "Read complete applicable requirements" in cold["/context_details/instruction"]
        assert "shown only by id" not in cold["/context_details/instruction"]
        if historical:
            assert "Historical non-selected outcome requirements" in cold["/context_details/instruction"]
        source_command = opening["/context_details/command_template"]
        if historical:
            address = f"{outcomes_path}/{len(outcomes) - 1}/requirements"
            _, history = read_selection(source_command.replace("<pointer>", address))
            assert history[address] == outcomes[-1]["requirements"]
        for index, original in enumerate(outcomes[:2]):
            address = f"{outcomes_path}/{index}"
            _, evidence = read_selection(source_command.replace("<pointer>", address))
            assert evidence[address] == original
    elif "/context_details/instruction" in opening:
        assert "Read complete applicable requirements" in opening["/context_details/instruction"]
        assert "shown only by id" not in opening["/context_details/instruction"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_ready_quota_cli_opening_bounds_suggested_outcomes_and_discloses_parents(tmp_path, monkeypatch, provider):
    from test_codex_context_lifecycle import setup
    from test_quota_settlement_cli import AGENT_ID, GOAL_ID, TODO_ID, _initialize_fixture_authority, _write_fixture

    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text(encoding="utf-8").replace("status: active-read-only", "status: active"), encoding="utf-8")
    registry.write_text(registry.read_text(encoding="utf-8").replace('"active-read-only"', '"active"'), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    code, claim = _run_cli_inprocess(registry, runtime, "todo", "claim", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--claimed-by", AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    for oid in ("first", "second", "third", "fourth"):
        for index in range(3):
            document = tmp_path / f"{oid}-{index}.json"
            document.write_text(json.dumps({
                "outcome_id": oid, "owner_agent_id": AGENT_ID, "todo_ids": [TODO_ID],
                "objective": f"Deliver outcome {oid}.",
                "requirements": [{
                    "id": f"req-{oid}-{item}",
                    "description": f"Requirement {oid}-{item}: preserve complete stop conditions, boundary limits, and independent verification evidence before completion.",
                } for item in range(25)],
                "source": {"ref": f"fixture:{oid}-{index}", "summary": ("Supporting source evidence. " * 14).strip()},
            }), encoding="utf-8")
            code, inspected = _run_cli_inprocess(registry, runtime, "goal-acceptance", "inspect", "--goal-id", GOAL_ID, cwd=project)
            assert code == 0 and inspected["ok"], inspected
            code, refined = _run_cli_inprocess(registry, runtime, "goal-acceptance", "refine", "--goal-id", GOAL_ID,
                "--agent-id", AGENT_ID, "--document", str(document),
                "--expected-provider-revision", inspected["provider_revision"],
                "--operation-id", f"op-{oid}-{index}", "--execute", cwd=project)
            assert code == 0 and refined["ok"], refined
    journal, captures = tmp_path / "native", tmp_path / "captures"
    journal.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    setup(journal, monkeypatch)
    code, packet = _run_cli_inprocess(registry, runtime, "quota", "should-run", "--codex-app",
        "--context-delivery", "on", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", TODO_ID, "--turn-instance-id", "cli-bounded-opening",
        "--codex-context-dir", str(journal), "--decision-output-root", str(captures), cwd=project)
    assert code == 0 and packet["ok"], packet

    def read_all(command):
        parts = []
        while command:
            words = shlex.split(command)
            rc, page = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=project)
            assert rc == 0 and page["ok"], page
            parts.append(page["content"])
            command = page.get("next_command")
        return selected_context_values("".join(parts))

    opening = read_all(packet["first_read_command"])
    key = next(pointer for pointer in opening if pointer.endswith("/id") and "/outcome_requirements/outcomes/" in pointer)
    outcomes_path = key.rsplit("/", 2)[0]
    first, second = f"{outcomes_path}/0", f"{outcomes_path}/1"
    assert first not in opening and second not in opening
    assert opening[f"{first}/id"] == "first" and opening[f"{second}/id"] == "second"
    instruction = opening["/context_details/instruction"]
    assert "retain complete requirements" not in instruction
    assert "Before dependent work" in instruction and "remove /id" in instruction
    assert first not in instruction and second not in instruction
    source_reason = opening[f"{outcomes_path.split('/content/', 1)[0]}/reason"]
    assert "retain complete requirements" not in source_reason
    recovered = read_all(packet["recovery"]["command"] + " --select " + first)
    assert len(recovered[first]["requirements"]) == 25
    evidence = read_all(opening["/context_details/command_template"].replace("<pointer>", f"{first}/sources"))
    assert len(evidence[f"{first}/sources"]) == 3


@pytest.mark.parametrize("navigation", ["linked", "unbound", "stale", "missing", "conflict"])
def test_opening_keeps_current_goal_and_owner_hold_independent_of_navigation(
    tmp_path, navigated_decision, navigation,
):
    content = navigated_decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]
    contract = content["goal_acceptance_contract"]
    contract["goal_objective"] = {
        "revision": 3, "digest": "b" * 64,
        "objective": "Review the draft. Stop before publishing.",
        "original_objective": "Publish the draft.",
        "peer_adoption": [{"agent_id": "peer", "current": True, "revision": 3},
                          {"agent_id": "author", "current": False, "revision": 2}],
        "acceptance_gaps": [{"acceptance_summary": "Unrelated peer history. " * 5000}],
    }
    contract["acceptance_tree"] = {"pending_owner_gate": {"reason": "Owner approval required."}}
    nav = content["outcome_context"]
    if navigation == "unbound":
        nav.update(coverage_complete=False, limitations=["selected_work_unbound"],
                   suggested_outcome_ids=["current", "dependency", "independent"])
    elif navigation == "stale":
        nav["provider_revision"] = "older"
    elif navigation == "missing":
        del content["outcome_context"]
    elif navigation == "conflict":
        navigated_decision["agent_id"] = "peer"

    view = native_context_capture_view(navigated_decision, tmp_path)
    page, values = read_selection(view["first_read_command"])
    base = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract"
    for key in ("objective", "revision", "digest"):
        assert values[f"{base}/goal_objective/{key}"] == contract["goal_objective"][key]
    assert f"{base}/goal_objective/peer_adoption/0" not in values
    if navigation == "conflict":
        assert f"{base}/goal_objective/peer_adoption/1" not in values
    else:
        assert values[f"{base}/goal_objective/peer_adoption/1"]["current"] is False
    assert values[f"{base}/acceptance_tree/pending_owner_gate"] == contract["acceptance_tree"]["pending_owner_gate"]
    assert "Unrelated peer history." not in page["content"]
    assert "Publish the draft." not in page["content"]
    assert (f"{base}/outcome_requirements/outcomes/0" in values) == (navigation == "linked")
    assert f"{base}/outcome_requirements/outcomes/2/requirements" not in values
    assert json.loads(Path(view["recovery"]["path"]).read_bytes()) == navigated_decision


def test_initial_read_does_not_expand_unbound_navigation(tmp_path, navigated_decision):
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes"
    for field, value in (("goal_id", "other-goal"), ("outcome_revision", 6), ("coverage_complete", False)):
        sub = tmp_path / field
        sub.mkdir(mode=0o700)
        case = deepcopy(navigated_decision)
        source = case["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]
        source["content"]["outcome_context"][field] = value
        view = native_context_capture_view(case, sub)
        page, values = read_selection(view["first_read_command"])
        assert values[prefix + "/0/id"] == "current" and prefix + "/0" not in values
        assert "Current work must retain the final cancellation condition." not in page["content"]
        assert values["/interaction_contract/agent_channel/work_context/sources/0/content/outcome_context"] == source["content"]["outcome_context"]


def test_initial_read_keeps_uncertain_sources_on_the_existing_detail_route(tmp_path, navigated_decision):
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes"
    for failure in ("source_incomplete", "old_lifetime", "ambiguous_outcome"):
        sub = tmp_path / failure
        sub.mkdir(mode=0o700)
        case = deepcopy(navigated_decision)
        content = case["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]
        declaration = content["goal_acceptance_contract"]["outcome_requirements"]
        if failure == "source_incomplete":
            content["read_complete"] = False
        elif failure == "old_lifetime":
            declaration["current_lifetime"] = False
        else:
            declaration["outcomes"].append({"id": "current", "requirements": ["A different captured revision."]})
        view = native_context_capture_view(case, sub)
        page, values = read_selection(view["first_read_command"])
        assert values[prefix + "/0/id"] == "current" and prefix + "/0" not in values
        assert "Current work must retain the final cancellation condition." not in page["content"]


def test_small_reference_budget_omits_the_whole_initial_command(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path, max_page_output_bytes=3000)
    assert "first_read_command" not in view
    assert len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 3000
    assert Path(view["recovery"]["path"]).exists()


def test_initial_command_rejects_tampered_capture_without_reentering_admission(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path)
    capture = Path(view["recovery"]["path"])
    capture.write_text(json.dumps({**decision, "goal_boundary": {"stop_condition": "tampered"}}))
    words = shlex.split(view["first_read_command"])
    page = read_context_capture(Namespace(capture_file=str(capture),
        capture_sha256=words[words.index("--capture-sha256") + 1], format="json", select=["/goal_boundary"],
        offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert not page["ok"]
    assert "no guard, admission or spend" in page["recovery"]


def test_initial_read_pages_pin_the_exact_selection_for_continuation(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path)
    args = Namespace(capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", initial_read=True, offset=0, page_bytes=256, max_page_output_bytes=24000)
    page = read_context_capture(args)
    assert page["ok"] and not page["eof"]
    assert "--selection-sha256" in page["next_command"] and "--initial-read" in page["next_command"]
    assert "--select " not in page["next_command"] and "selected_pointers" not in page
    args.selection_sha256 = page["selection_sha256"]
    args.offset = page["next_offset"]
    following = read_context_capture(args)
    assert following["ok"] and following["offset"] == 256
    assert following["selection_sha256"] == page["selection_sha256"]
    args.selection_sha256 = "0" * 64
    changed = read_context_capture(args)
    assert not changed["ok"] and "digest changed" in changed["reason"]


def test_pinned_value_pages_replay_the_resolved_paths(tmp_path, monkeypatch):
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.turn_driver.decision_capture import (
        read_context_read_reference, write_context_read_reference, write_decision_capture,
    )

    capture = tmp_path / "decision.json"
    payload = {"a/~": {"0": "原捕获的精确正文。" * 160}, "array": [{"number": 9007199254740993}]}
    digest = write_decision_capture(capture, payload)
    reference = write_context_read_reference(capture, digest)
    start = read_context_capture(Namespace(reference_file=str(reference), format="json", offset=0, page_bytes=256,
        select=["/a~1~0/0", "/array/0/number"], max_page_output_bytes=5000))
    assert start["ok"] and not start["eof"]
    pinned = start["reference_file"]
    _, saved = read_context_read_reference(pinned)
    assert saved["selection_paths"] == [["array", 0, "number"], ["a/~", "0"]]

    legacy = write_context_read_reference(capture, digest, selection=saved["selection"])
    legacy_page = read_context_capture(Namespace(reference_file=str(legacy), format="json", offset=0, page_bytes=256))
    assert legacy_page["ok"] and legacy_page["content"] == start["content"]

    def unavailable(*_args, **_kwargs):
        pytest.fail("a pinned value page should reuse the writer's resolved paths")

    monkeypatch.setattr(turn_envelope, "_turn_envelope_result", unavailable)
    page, parts = start, [start["content"]]
    while not page["eof"]:
        page = read_context_capture(Namespace(reference_file=pinned, format="json", offset=page["next_offset"],
            page_bytes=256, max_page_output_bytes=5000))
        assert page["ok"]
        parts.append(page["content"])
    assert json.loads("".join(parts))["selections"] == [
        {"pointer": "/array/0/number", "value": payload["array"][0]["number"]},
        {"pointer": "/a~1~0/0", "value": payload["a/~"]["0"]},
    ]


def test_initial_selection_that_fits_raw_still_needs_room_for_the_reader_page(tmp_path):
    from loopx.control_plane.turn_driver.decision_capture import (
        write_decision_capture, write_initial_context_read_reference,
    )
    from loopx.control_plane.turn_driver.native_selection_layout import native_opening_prefix_threshold

    parent = "acceptance_checks_for_the_current_shift"
    checks = {f"check-{i}": {"verdict": "passed"} for i in range(60)}
    payload = {parent: checks}
    capture = tmp_path / "decision.json"
    digest = write_decision_capture(capture, payload)
    rows = [{"pointer": f"/{parent}/{key}", "path": [parent, key]} for key in checks]
    flat_ref, flat = write_initial_context_read_reference(capture, digest, payload, rows)
    limit = len(flat) + 1
    threshold = native_opening_prefix_threshold({"initial": True}, limit)
    ref, raw = write_initial_context_read_reference(
        capture, digest, payload, rows, prefix_layout_minimum_bytes=threshold)

    def page(reference):
        return read_context_capture(Namespace(reference_file=str(reference), format="json",
            offset=0, page_bytes=limit, max_page_output_bytes=limit))

    assert page(flat_ref)["eof"] is False
    current = page(ref)
    assert current["eof"] and current["content"].encode() == raw
    assert selected_context_rows(raw) == json.loads(flat)["selections"]


def test_native_packed_selection_keeps_exact_order_values_and_original_recovery(tmp_path):
    from loopx.control_plane.turn_driver.decision_capture import (
        read_context_read_reference, write_context_read_reference, write_decision_capture,
        write_initial_context_read_reference,
    )

    parent = "long/~ repeated source"
    encoded_parent = "long~1~0 repeated source"
    nested = {f"case-{i}": f"当前事实 {i}。" * 20 for i in range(35)}
    payload = {parent: nested, "distinct": [9007199254740993, {"space": "unchanged"}]}
    capture = tmp_path / "decision.json"
    digest = write_decision_capture(capture, payload)
    selections = [
        {"pointer": "/distinct/1/space", "path": ["distinct", 1, "space"]},
        *[
            {"pointer": f"/{encoded_parent}/{key}", "path": [parent, key]}
            for key in reversed(nested)
        ],
        {"pointer": "/distinct/0", "path": ["distinct", 0]},
    ]
    legacy, flat = write_initial_context_read_reference(capture, digest, payload, selections)
    packed, raw = write_initial_context_read_reference(
        capture, digest, payload, selections, prefix_layout_minimum_bytes=2000,
    )
    assert len(raw) < len(flat)
    document = json.loads(raw)
    assert document["schema_version"] == "context_capture_selection_v2"
    assert selected_context_rows(raw) == json.loads(flat)["selections"]

    def page(reference: Path, offset: int = 0, **options):
        return read_context_capture(Namespace(reference_file=str(reference), format="json",
            offset=offset, page_bytes=2000, max_page_output_bytes=3500, **options))

    for reference, expected in [(legacy, flat), (packed, raw)]:
        result = page(reference)
        parts = []
        while True:
            assert result["ok"]
            parts.append(result["content"])
            if result["eof"]:
                break
            result = page(reference, result["next_offset"])
        assert "".join(parts).encode("utf-8") == expected

    _, metadata = read_context_read_reference(str(packed))
    layout = metadata["selection_paths"]
    altered = write_context_read_reference(capture, digest, selection=metadata["selection"],
        selection_paths={**layout, "schema_version": "unknown"})
    assert "layout is unsupported" in page(altered)["reason"]
    wrong_layout = write_context_read_reference(capture, digest, selection=metadata["selection"],
        selection_paths=layout["paths"])
    assert "digest changed" in page(wrong_layout)["reason"]
    full = write_context_read_reference(capture, digest)
    recovered = page(full, select=["/distinct/0"])
    assert recovered["ok"] and recovered["eof"]
    assert json.loads(recovered["content"])["selections"] == [{"pointer": "/distinct/0", "value": payload["distinct"][0]}]


def test_pinned_value_page_rejects_changed_path_or_bytes(tmp_path):
    from loopx.control_plane.turn_driver.decision_capture import (
        read_context_read_reference, write_context_read_reference, write_decision_capture,
    )

    for damage in ("different_path", "wrong_key_type", "view_digest", "capture_digest"):
        sub = tmp_path / damage
        sub.mkdir(mode=0o700)
        capture = sub / "decision.json"
        digest = write_decision_capture(capture, {"array": ["value"], "alias": ["value"]})
        original = write_context_read_reference(capture, digest)
        first = read_context_capture(Namespace(reference_file=str(original), format="json", offset=0, page_bytes=256,
            select=["/array/0"]))
        assert first["ok"]
        _, saved = read_context_read_reference(first["reference_file"])
        selection, paths = saved["selection"], saved["selection_paths"]
        if damage == "different_path":
            paths = [["alias", 0]]  # The value itself is identical.
        elif damage == "wrong_key_type":
            paths = [["array", "0"]]
        elif damage == "view_digest":
            selection = {**selection, "sha256": "0" * 64}
        else:
            capture.write_text('{"array":["changed"],"alias":["value"]}', encoding="utf-8")
        reference = write_context_read_reference(capture, digest, selection=selection, selection_paths=paths)
        rejected = read_context_capture(Namespace(reference_file=str(reference), format="json", offset=0, page_bytes=256))
        assert not rejected["ok"] and "content" not in rejected
        reason = "digest" if "digest" in damage else "address"
        assert reason in rejected["reason"]


def test_small_initial_pages_progress_without_repeating_the_pointer_vector(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path, max_page_output_bytes=4500)
    assert "first_read_command" in view
    args = Namespace(capture_file=view["recovery"]["path"], capture_sha256=view["recovery"]["sha256"],
        format="json", initial_read=True, offset=0, page_bytes=4500, max_page_output_bytes=4500)
    content = []
    for _ in range(30):
        page = read_context_capture(args)
        assert page["ok"] and len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 4500
        content.append(page["content"])
        if page["eof"]:
            break
        words = shlex.split(page["next_command"])
        assert "--initial-read" in words and "--select" not in words
        args.offset = int(words[words.index("--offset") + 1])
        args.selection_sha256 = words[words.index("--selection-sha256") + 1]
    assert page["eof"]
    values = {item["pointer"]: item["value"] for item in json.loads("".join(content))["selections"]}
    assert values["/goal_boundary"] == decision["goal_boundary"]
    assert values["/interaction_contract/agent_channel/work_context/sources/0/content/text"].endswith("STOP at the original budget.")


def test_initial_read_rejects_ambiguous_scope_or_continuation(tmp_path, decision):
    view = native_context_capture_view(decision, tmp_path)
    for options in ({"select": ["/goal_boundary"]}, {"list_fields": True}, {"offset": 256}, {"selection_sha256": "0" * 64}):
        args = Namespace(**{"capture_file": view["recovery"]["path"], "capture_sha256": view["recovery"]["sha256"],
            "format": "json", "initial_read": True, "offset": 0, "page_bytes": 64000, "max_page_output_bytes": 64000, **options})
        failure = read_context_capture(args)
        assert not failure["ok"] and "no guard, admission or spend" in failure["recovery"]
        assert any(text in failure["reason"] for text in ["cannot be combined", "requires selection-sha256", "digest changed"])


def test_unknown_schema_keeps_generic_discovery_and_rejects_initial_read(tmp_path):
    view = native_context_capture_view({"ok": True, "interaction_contract": {"schema_version": "future"}}, tmp_path)
    assert "first_read_command" not in view and "index_command" in view
    failure = read_context_capture(Namespace(capture_file=view["recovery"]["path"],
        capture_sha256=view["recovery"]["sha256"], format="json", initial_read=True, offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert not failure["ok"] and "generic discovery" in failure["reason"]


def test_initial_read_is_rejected_before_quota_or_machine_access(tmp_path):
    output = []
    code = handle_native_context_command(Namespace(initial_read=True, quota_command="should-run", format="json"),
        print_payload=lambda value, *_args: output.append(value), registry_path=tmp_path / "unopened-registry.json")
    assert code == 1 and not output[0]["ok"] and "only supported by context-read" in output[0]["reason"]
    assert not (tmp_path / "unopened-registry.json").exists()


def test_warm_delta_initial_read_uses_current_action_without_the_old_base(tmp_path, monkeypatch, decision):
    for opaque in (False, True):
        sub = tmp_path / f"delta-{opaque}"
        sub.mkdir(mode=0o700)
        case = deepcopy(decision)
        monkeypatch.chdir(sub)
        monkeypatch.setenv("CODEX_THREAD_ID", f"fixture-session-{opaque}")
        codex_context.codex_context_hook(str(sub), {
            "session_id": f"fixture-session-{opaque}", "cwd": str(sub), "hook_event_name": "SessionStart", "source": "startup"})
        for name, marker in [("first", "before"), ("second", "after")]:
            directory = sub / name
            directory.mkdir(mode=0o700)
            case["agent_lane_next_action"]["next_action_basis"] = marker
            case["effective_action"] = "normal_run" if marker == "before" else "autonomous_replan_required"
            case["interaction_contract"]["agent_channel"].update(
                primary_action=f"Read {marker} action.", delivery_allowed=marker == "before")
            wire = codex_context.prepare_codex_context(case, directory=str(sub), capture_directory=directory,
                goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=name).delivery
            view = native_context_capture_view(wire, directory, context_directory=str(sub))
        assert view["mode"] == "delta" and "first_read_command" in view
        current = json.loads(Path(view["recovery"]["path"]).read_bytes())
        assert current["agent_lane_next_action"]["next_action_basis"] == "after"
        assert view["sha256"] != view["recovery"]["sha256"]
        baseline = Path(view["baseline_reference"]["path"])
        baseline.rename(baseline.with_suffix(".unavailable"))
        navigation = model_context_reference(view) if opaque else view
        words = shlex.split(navigation["first_read_command"])
        registry, runtime = sub / "absent-registry.json", sub / "absent-runtime"
        rc_ok, page = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=sub)
        assert rc_ok == 0 and page["ok"] and page["eof"], page
        values = selected_context_values(page["content"])
        assert values["/agent_lane_next_action/next_action_basis"] == "after"
        assert values["/effective_action"] == "autonomous_replan_required"
        assert values["/interaction_contract/agent_channel/primary_action"] == "Read after action."
        assert values["/interaction_contract/agent_channel/delivery_allowed"] is False
        if opaque:
            assert "sha256" not in page
        else:
            assert page["sha256"] == view["recovery"]["sha256"]
        assert "Read before action." not in page["content"]
        delta = read_context_capture(Namespace(capture_file=view["path"], capture_sha256=view["sha256"],
            format="json", offset=0, page_bytes=64000, max_page_output_bytes=64000))
        assert delta["ok"] and json.loads(delta["content"])["mode"] == "delta"
        Path(view["recovery"]["path"]).write_text("{}\n")
        rc_fail, failure = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=sub)
        assert rc_fail != 0 and not failure["ok"] and "content" not in failure
        assert not registry.exists() and not runtime.exists()


@pytest.mark.parametrize("invalidate,retained", [("none", 7), ("off", 7)])
def test_native_first_read_reuses_requirement_bodies_after_canonical_correction(
        tmp_path, monkeypatch, navigated_decision, invalidate, retained):
    from test_codex_context_lifecycle import setup, deliver

    event = setup(tmp_path, monkeypatch)
    source = navigated_decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]
    content = source["content"]
    outcome = content["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][0]
    outcome.update(objective="Preserve cumulative acceptance.", sources=[], requirements=[
        {"id": f"criterion-{i}", "description": (f"Criterion {i}: preserve original requirements, cancellation, source and independent validation. " * 12),
         "status": "unverified", "planning_satisfied": False} for i in range(8)])
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes/0"
    absent_reg, absent_rt = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"

    def navigation(name, enabled=True):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(navigated_decision, directory=str(tmp_path),
            capture_directory=directory, goal_id="fixture", agent_id="agent", surface="quota_packet",
            capture_id=name, progressive_enabled=enabled)
        return model_context_reference(native_context_capture_view(prepared.delivery, directory,
            context_directory=str(tmp_path), progressive_enabled=enabled,
            initial_read_plan=prepared.initial_read_plan, max_page_output_bytes=6000))

    def pages(command):
        result = []
        while command:
            words = shlex.split(command)
            rc_pg, page = _run_cli_inprocess(absent_reg, absent_rt, *words[words.index("quota"):], cwd=tmp_path)
            assert rc_pg == 0 and page["ok"]
            result.append(page)
            command = page.get("next_command")
        return result

    first = pages(navigation("before")["first_read_command"])
    assert len(first) > 1
    deliver(tmp_path, event, first[1:] if invalidate == "partial" else first)
    if invalidate == "compact":
        codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
    # A real canonical correction also changes metadata and may switch from a
    # complete source to a smaller supporting-material projection. Neither is a
    # change to the seven retained descriptions. Reviews and new controls are.
    outcome["revision"] += 1
    outcome["sources"] = [{"ref": "fixture:correction", "summary": "Supporting correction evidence. " * 600}]
    outcome["requirements"][0]["description"] = "Revised cancellation: never publish the result."
    outcome["requirements"][1]["status"] = "accepted"
    outcome["requirements"][2]["new_control"] = "Read the current authorization before acting."
    outcome["requirements"].append({"id": "new", "description": "A newly required independent check."})
    if retained == 1:
        for item in outcome["requirements"][2:8]:
            item["description"] = "Revised requirement: " + item["description"]
    current = navigation("after", invalidate != "off")
    read = pages(current["first_read_command"] if invalidate != "off" else current["recovery"]["command"])
    if invalidate == "off":
        assert "first_read_command" not in current
        assert json.loads("".join(page["content"] for page in read)) == navigated_decision
        assert all("previously_delivered_fields" not in page for page in read)
        return
    body = "".join(page["content"] for page in read)
    facts = selected_context_values(body)
    assert facts[prefix + "/revision"] == 2
    assert facts[prefix + "/requirements/0/description"] == outcome["requirements"][0]["description"]
    assert facts[prefix + "/requirements/1/status"] == "accepted"
    assert facts[prefix + "/requirements/2/new_control"] == outcome["requirements"][2]["new_control"]
    assert facts[prefix + "/requirements/8"] == outcome["requirements"][8]
    assert facts["/goal_boundary"] == navigated_decision["goal_boundary"]
    if invalidate != "none" or retained == 1:
        assert "previously_delivered_fields" not in read[0]
        assert facts[prefix + "/requirements/1/description"] == outcome["requirements"][1]["description"]
        return
    expected = {prefix + f"/requirements/{i}/description" for i in (1, 2)} | {
        prefix + f"/requirements/{i}" for i in range(3, 8)}
    assert set(read[0]["previously_delivered_fields"]) >= expected
    assert prefix + "/requirements/1/description" not in facts
    cold = pages(current["recovery"]["command"] + " --initial-read")
    assert len(body.encode()) < sum(len(page["content"].encode()) for page in cold)
    recovered = pages(current["recovery"]["command"] + " --select " + prefix + "/requirements/1/description")
    assert selected_context_values("".join(page["content"] for page in recovered))[
        prefix + "/requirements/1/description"] == outcome["requirements"][1]["description"]
    before = codex_context._state(tmp_path)["consumed_pointers"][prefix]
    metadata = json.loads(Path(read[0]["reference_file"]).read_text())
    metadata["observed_read"]["fields"][next(iter(metadata["observed_read"]["fields"]))] = "f" * 64
    forged = tmp_path / "forged-reference.json"
    forged.write_text(json.dumps(metadata))
    forged.chmod(0o600)
    deliver(tmp_path, event, [{**page, "reference_file": str(forged)} for page in read])
    assert codex_context._state(tmp_path)["consumed_pointers"][prefix] == before
    # Only complete current pages plus authenticated, exact inherited fields
    # can qualify the revised parent. No full-input baseline is manufactured.
    with monkeypatch.context() as hook_env:
        hook_env.delenv("CODEX_THREAD_ID")
        deliver(tmp_path, event, read[:-1])
        assert codex_context._state(tmp_path)["consumed_pointers"][prefix] == before
        deliver(tmp_path, event, read[-1:])
    assert codex_context._state(tmp_path)["consumed_pointers"][prefix] != before
    next_read = pages(navigation("continued")["first_read_command"])
    assert prefix in next_read[0]["previously_delivered_fields"]
    assert selected_context_values("".join(page["content"] for page in next_read))[prefix + "/revision"] == 2


@pytest.mark.parametrize(("replan", "linked"), [(False, False), (True, False), (False, True), (True, True)])
def test_native_observed_opening_uses_same_pointer_layout_as_fallback(
    tmp_path, monkeypatch, navigated_decision, replan, linked,
):
    from test_codex_context_lifecycle import deliver, setup
    from loopx.cli_commands.quota_capture import project_native_quota_context
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    event = setup(tmp_path, monkeypatch)
    source = navigated_decision
    source.update(effective_action="autonomous_replan_required" if replan else "normal_run",
                  should_run=True, normal_delivery_allowed=not replan)
    source["interaction_contract"]["agent_channel"]["delivery_allowed"] = not replan
    if replan:
        source["replan_action_packet"] = {"schema_version": "replan_action_packet_v0", "decision": "replan_required",
            "review": "Read the pinned review.", "guidance": "Resolve the current gap before writing back."}
    if linked:
        source["goal_boundary"]["checkpointed_boundary_authority"] = {
            "schema_version": "checkpointed_boundary_authority_v0", "active_count": 1, "inactive_count": 0,
            "active_write_scope": ["docs/**"], "entries": [{"gate": "Publish only after approval."}]}
    source["goal_boundary"]["stop_condition"] = "Preserve every cancellation condition. " * 220
    work = source["interaction_contract"]["agent_channel"]["work_context"]
    outcomes = work["sources"][0]["content"]["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    for outcome in outcomes[:2]:
        outcome["requirements"][0]["description"] *= 200
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes"
    stable, changed = prefix + "/0", prefix + "/1"
    absent_reg, absent_rt = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"

    def capture(name):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        view = project_native_quota_context(source,
            Namespace(codex_context_dir=str(tmp_path), quota_command="should-run", begin_turn=True),
            capture_directory=directory, decision_identity=("fixture", "author"), capture_id=name,
            progressive_enabled=True, reader_argv=None, max_page_output_bytes=8000)
        # A code-mode reader chooses its decoder before fetching any content.
        # A v1-only object map silently loses every packed row.
        assert len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 7900
        assert "schema_version" in view["instruction"]
        assert "{pointer,value}" in view["instruction"] and "[i,suffix,value" in view["instruction"]
        assert "pointer_prefixes[i]+suffix" in view["instruction"]
        return view

    def read(command):
        pages = []
        while command:
            words = shlex.split(command)
            rc_pg, page = _run_cli_inprocess(absent_reg, absent_rt, *words[words.index("quota"):], cwd=tmp_path)
            assert rc_pg == 0 and page["ok"], page
            pages.append(page)
            command = page.get("next_command")
        return pages, selected_context_values("".join(page["content"] for page in pages))

    cold, cold_facts = read(capture("cold")["first_read_command"])
    assert cold_facts[stable] == outcomes[0] and cold_facts[changed] == outcomes[1]
    content = "".join(page["content"] for page in cold)
    flat = json.dumps({"schema_version": "context_capture_selection_v1", "selections": selected_context_rows(content)},
                      ensure_ascii=False, separators=(",", ":"))
    assert len(content.encode()) < len(flat.encode())
    assert cold_facts["/normal_delivery_allowed"] is (not replan)
    if replan:
        assert cold_facts["/replan_action_packet/review"] == source["replan_action_packet"]["review"]
    deliver(tmp_path, event, cold)
    outcomes[1]["requirements"][0]["description"] += " Read the newly required evidence."
    view = capture("warm")
    warm, facts = read(view["first_read_command"])
    assert stable in warm[0]["previously_delivered_fields"] and stable not in facts
    assert changed not in warm[0]["previously_delivered_fields"] and facts[changed] == outcomes[1]
    assert facts["/goal_boundary"] == source["goal_boundary"]

    _, metadata = read_context_read_reference(warm[0]["reference_file"])
    addresses = metadata["selection_paths"]
    assert isinstance(addresses, dict) and addresses["schema_version"] == "context_capture_selection_v2"
    codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
    restored, exact = read(view["first_read_command"])
    assert "previously_delivered_fields" not in restored[0]
    assert exact[stable] == outcomes[0] and exact[changed] == outcomes[1]
    assert exact["/goal_boundary"] == source["goal_boundary"]
    assert exact["/normal_delivery_allowed"] is (not replan)
    if replan:
        assert exact["/replan_action_packet/guidance"] == source["replan_action_packet"]["guidance"]


@pytest.mark.parametrize(
    ("invalidate", "coalesced"),
    [("compact", False), ("resume", True)],
)
def test_native_first_read_reuses_only_observed_current_fields(tmp_path, monkeypatch, navigated_decision, invalidate, coalesced):
    from test_codex_context_lifecycle import setup, deliver

    event = setup(tmp_path, monkeypatch)
    source = navigated_decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]
    content = source["content"]
    outcomes = content["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    if coalesced:
        # All outcomes are relevant, so the reader may package them as one
        # complete parent. Delivery still observes each complete outcome.
        outcomes.pop()
    for outcome in outcomes:
        outcome["requirements"][0]["description"] *= 240
    if coalesced:
        outcomes.append({"id": "small", "owner_agent_id": "author", "revision": 1,
            "requirements": [{"id": "short", "description": "Keep this short current fact."}]})
        content["outcome_context"]["suggested_outcome_ids"].append("small")
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content/goal_acceptance_contract/outcome_requirements/outcomes"
    absent_reg, absent_rt = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    def navigation(capture, enabled=True):
        directory = tmp_path / capture
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(navigated_decision, directory=str(tmp_path),
            capture_directory=directory, goal_id="fixture", agent_id="agent", surface="quota_packet",
            capture_id=capture, progressive_enabled=enabled)
        view = native_context_capture_view(prepared.delivery, directory, context_directory=str(tmp_path),
            progressive_enabled=enabled, initial_read_plan=prepared.initial_read_plan, max_page_output_bytes=6000)
        return model_context_reference(view)

    def pages(command):
        found = []
        while command:
            words = shlex.split(command)
            rc_pg, page = _run_cli_inprocess(absent_reg, absent_rt, *words[words.index("quota"):], cwd=tmp_path)
            assert rc_pg == 0 and page["ok"], page
            found.append(page)
            command = page.get("next_command")
        return found

    def facts(pages):
        return selected_context_values("".join(page["content"] for page in pages))

    navigated_decision["goal_boundary"]["stop_condition"] = "Preserve every applicable stop. " * 220
    first = pages(navigation("first")["first_read_command"])
    assert len(first) > 1 and facts(first)[prefix + "/0"] == outcomes[0]
    deliver(tmp_path, event, first[1:] if invalidate == "partial" else first)
    if coalesced:
        assert prefix + "/2" not in codex_context._state(tmp_path).get("consumed_pointers", {})
    outcomes[1]["requirements"][0]["description"] = "Revised stop: require the audited result."
    if invalidate == "task_switch":
        navigated_decision["selected_todo"]["todo_id"] = content["outcome_context"]["todo_id"] = "todo_next"
    second = navigation("next", invalidate != "off")
    if invalidate == "off":
        # Independent Delta does not enable Progressive navigation or observed
        # field reuse. Its current recovery still contains every original field.
        assert "first_read_command" not in second
        assert "observed_first_read" not in codex_context._state(tmp_path)["pending"]
        recovery = pages(second["recovery"]["command"])
        assert all("previously_delivered_fields" not in page for page in recovery)
        assert json.loads("".join(page["content"] for page in recovery)) == navigated_decision
        return
    warm = pages(second["first_read_command"])
    observed = facts(warm)
    assert observed[prefix + "/1"] == outcomes[1]
    assert observed["/goal_boundary"] == navigated_decision["goal_boundary"]
    if invalidate not in {"compact", "resume"}:
        assert observed[prefix + "/0"] == outcomes[0]
        assert "previously_delivered_fields" not in warm[0]
        return
    assert warm[0]["previously_delivered_fields"] == [prefix + "/0"]
    assert observed[prefix + "/0/id"] == outcomes[0]["id"] and prefix + "/0" not in observed
    assert facts(pages(second["recovery"]["command"] + " --select " + prefix + "/0"))[prefix + "/0"] == outcomes[0]
    lifecycle = {"hook_event_name": "PostCompact"} if invalidate == "compact" else {"source": "resume"}
    codex_context.codex_context_hook(str(tmp_path), {**event, **lifecycle})
    assert len(warm) > 1
    stale_words = shlex.split(warm[0]["next_command"])
    stale_rc, rejection = _run_cli_inprocess(
        absent_reg, absent_rt, *stale_words[stale_words.index("quota"):], cwd=tmp_path,
    )
    assert stale_rc != 0
    assert "content" not in rejection
    restarted = pages(rejection["recovery_command"])
    assert facts(restarted)[prefix + "/0"] == outcomes[0]
    recovered = pages(second["first_read_command"])
    assert facts(recovered)[prefix + "/0"] == outcomes[0]


@pytest.mark.parametrize(("transition", "distinct_tool_workdir"), [
    pytest.param("unchanged", True, id="unchanged-other-tool-workdir"),
    ("corrected", False),
])
def test_native_first_read_goal_narrative_reuse(tmp_path, monkeypatch, decision, transition, distinct_tool_workdir):
    from test_codex_context_lifecycle import deliver, setup

    event = setup(tmp_path, monkeypatch)
    narrative = "保留完整目标、独立验收、权限边界和停止条件。\n" * 140
    source = decision["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]
    plan = decision["interaction_contract"]["cli_channel"]["settlement_plan"]
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content"
    body_pointer = prefix + "/text"
    source.update(source="goal_state", ordering="before_work")
    absent_reg, absent_rt = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"

    def goal_source(path, text, generated):
        def revision(value):
            return "sha256:" + hashlib.sha256(value.encode()).hexdigest()

        line = len(text.splitlines()) + 1
        return {"state_file": path, "text": text, "revision": revision(text + generated),
                "excluded_todo_regions": [{"role": "agent", "start_line": line, "end_line": line,
                                           "revision": revision(generated)}]}

    def capture(name, content):
        source.update(content=content, command=f"cat -- {content['state_file']}")
        plan["identity"]["turn_instance_id"] = name
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(decision, directory=str(tmp_path),
            capture_directory=directory, goal_id="fixture", agent_id="agent",
            surface="quota_packet", capture_id=name)
        return model_context_reference(native_context_capture_view(prepared.delivery, directory,
            context_directory=str(tmp_path), initial_read_plan=prepared.initial_read_plan))

    def read(command):
        pages, size, offset = [], 0, 0
        while command:
            words = shlex.split(command)
            rc_pg, page = _run_cli_inprocess(absent_reg, absent_rt, *words[words.index("quota"):], cwd=tmp_path)
            assert rc_pg == 0 and page["ok"] and page["offset"] == offset, page
            pages.append(page)
            size += len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
            offset += len(page["content"].encode())
            command = page.get("next_command")
        assert pages[-1]["eof"] and offset == pages[-1]["total_bytes"]
        return pages, selected_context_values("".join(page["content"] for page in pages)), size

    first = capture("first", goal_source("goal.md", narrative, "old generated todo\n"))
    pages, facts, _ = read(first["first_read_command"])
    assert facts[body_pointer] == narrative and "previously_delivered_fields" not in pages[0]
    read_event = event
    if distinct_tool_workdir:
        tool_workdir = tmp_path / "tool-worktree"
        tool_workdir.mkdir()
        read_event = {**event, "cwd": str(tool_workdir)}
        before = codex_context._state(tmp_path)
        deliver(tmp_path, {**read_event, "session_id": "foreign-native-session"}, pages)
        deliver(tmp_path, read_event, [{**pages[0], "content": pages[0]["content"][:-1]}])
        assert codex_context._state(tmp_path) == before
    deliver(tmp_path, read_event, pages)
    observed = codex_context._state(tmp_path)
    assert body_pointer in observed["consumed_pointers"]
    assert observed["cwd"] == event["cwd"] and "candidate" not in observed

    text = narrative + "Use the revised owner decision.\n" if transition == "corrected" else narrative
    current = goal_source("alternate.md" if transition == "different_source" else "goal.md",
                          text, "new generated todo\n")
    if transition == "incomplete":
        current.update(read_complete=False, recovery="Restore the complete Goal source.")
    decision["goal_boundary"]["stop_condition"] = "Stop before an external write."
    second = capture("second", current)
    pages, facts, warm_bytes = read(second["first_read_command"])
    assert facts[prefix + "/revision"] == current["revision"]
    assert facts["/goal_boundary"] == decision["goal_boundary"]
    assert facts["/interaction_contract/cli_channel/settlement_plan/identity/turn_instance_id"] == "second"
    if transition != "unchanged":
        assert facts[body_pointer] == text and "previously_delivered_fields" not in pages[0]
        if transition == "incomplete":
            assert facts[prefix + "/recovery"] == current["recovery"]
        return

    assert pages[0]["previously_delivered_fields"] == [body_pointer] and body_pointer not in facts
    observed = json.loads(Path(pages[0]["reference_file"]).read_text())["observed_read"]
    ordinary = Path(pages[0]["reference_file"]).with_name(observed["fallback_reference"]["filename"])
    recovery = second["recovery"]["command"]
    _, restored, _ = read(recovery + " --select " + body_pointer)
    assert restored[body_pointer] == narrative
    codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
    fallback, after, fallback_bytes = read(second["first_read_command"])
    assert "previously_delivered_fields" not in fallback[0] and after[body_pointer] == narrative
    assert Path(fallback[0]["reference_file"]) == ordinary
    assert {key: value for key, value in after.items() if key != body_pointer} == facts
    assert fallback_bytes - warm_bytes > 3000


@pytest.mark.parametrize(
    ("provider", "change"),
    [("sqlite", "none"), ("file", "compact")],
)
def test_native_first_read_identifies_already_observed_vision_authoring(tmp_path, monkeypatch, provider, change):
    from test_codex_context_lifecycle import deliver, setup
    from test_replan_successor_guard_reentry import AGENT, GOAL, _fixture

    call, _, _ = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    added = call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Independently verify the source artifact.", "--task-class", "advancement_task",
        "--action-kind", "validate", "--target-key", "verify-source-artifact")
    todo = added["todo_id"]
    decision = call("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
        "--turn-instance-id", "fixture-original-authoring", "--todo-id", todo)
    assert decision["effective_action"] == "normal_run"
    assert decision["heartbeat_receipt"]["closeout_required"] is True
    interaction = decision["interaction_contract"]["cli_channel"]
    steps = interaction["settlement_plan"]["ordered_steps"]
    index, = (i for i, step in enumerate(steps) if step["kind"] == "durable_writeback")
    prefix = "/interaction_contract/cli_channel/settlement_plan"
    address = f"{prefix}/ordered_steps/{index}/vision_authoring"
    original = steps[index]["vision_authoring"]
    native = tmp_path / "native"
    native.mkdir(mode=0o700)
    event = setup(native, monkeypatch)

    def navigation(name, payload):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(payload, directory=str(native),
            capture_directory=directory, goal_id=GOAL, agent_id=AGENT, surface="quota_packet", capture_id=name)
        return model_context_reference(native_context_capture_view(prepared.delivery, directory,
            context_directory=str(native), initial_read_plan=prepared.initial_read_plan))

    first = navigation("original", decision)
    page, _ = read_selection(first["first_read_command"])
    assert "previously_delivered_fields" not in page
    if change == "partial":
        page = read_context_capture(Namespace(reference_file=first["recovery"]["reference_file"], offset=0,
            page_bytes=900, format="json", select=[address]))
        assert page["ok"] and not page["eof"]
    else:
        page, facts = read_selection(first["recovery"]["command"] + " --select " + address)
        assert facts[address] == original
    deliver(native, event, [page])

    current = json.loads(json.dumps(decision).replace("fixture-original-authoring", "fixture-current-authoring"))
    current_plan = current["interaction_contract"]["cli_channel"]["settlement_plan"]
    if change == "different_todo":
        current["selected_todo"]["todo_id"] = current_plan["identity"]["todo_id"] = "todo_distinct"
        current["heartbeat_receipt"]["settlement_identity"]["todo_id"] = "todo_distinct"
    if change == "changed_rule":
        current_plan["ordered_steps"][index]["vision_authoring"]["authoring_hint"] += " New applicable rule."
    if change == "rebound":
        current["registry"] = str(tmp_path / "alternate-registry.json")
    second = navigation("current", current)
    page, facts = read_selection(second["first_read_command"])
    seen = change in {"none", "compact"}
    assert (address in page.get("previously_delivered_fields", [])) is seen
    for key, value in current_plan["identity"].items():
        assert facts[prefix + "/identity/" + key] == value
    command_path = f"{prefix}/ordered_steps/{index}/semantic_closeout_command_template"
    assert facts[command_path] == current_plan["ordered_steps"][index]["semantic_closeout_command_template"]
    assert "fixture-current-authoring" in facts[command_path]
    if change == "compact":
        codex_context.codex_context_hook(str(native), {**event, "hook_event_name": "PostCompact"})
        fallback, _ = read_selection(second["first_read_command"])
        assert "previously_delivered_fields" not in fallback
    if change == "none":
        deliver(native, event, [page])
        next_page, _ = read_selection(navigation("later", current)["first_read_command"])
        assert address in next_page.get("previously_delivered_fields", [])
    _, full = read_selection(second["recovery"]["command"] + " --select " + address)
    assert full[address] == current_plan["ordered_steps"][index]["vision_authoring"]


def test_native_vision_authoring_reuse_after_same_turn_todo_selection(tmp_path, monkeypatch):
    provider = "sqlite"
    from test_codex_context_lifecycle import deliver, setup
    from test_replan_successor_guard_reentry import AGENT, GOAL, _fixture

    call, _, _ = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    added = call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Independently verify the source artifact.", "--task-class", "advancement_task",
        "--priority", "P0", "--action-kind", "validate", "--target-key", "verify-source-artifact",
        "--continuation-policy", "same_agent_non_delivery", "--required-capability", "filesystem_read")
    todo = added["todo_id"]
    call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Verify a separate synthetic artifact.", "--task-class", "advancement_task",
        "--priority", "P2", "--action-kind", "validate", "--target-key", "verify-other-artifact",
        "--continuation-policy", "same_agent_non_delivery", "--required-capability", "filesystem_read")
    native, captures = tmp_path / "native", tmp_path / "captures"
    native.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    event = setup(native, monkeypatch)
    cli = "/interaction_contract/cli_channel"
    selection = cli + "/selection_command"
    settlement = cli + "/settlement_plan"
    receipt_path = "/heartbeat_receipt"

    def read(navigation, *pointers):
        return read_selection(navigation["recovery"]["command"] +
            "".join(" --select " + shlex.quote(pointer) for pointer in pointers))

    def bind(turn):
        unbound = call("quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
            "--turn-instance-id", turn, "--context-delivery", "on", "--codex-context-dir", str(native),
            "--decision-output-root", str(captures))
        unbound_page, facts = read(unbound, receipt_path, selection)
        assert facts[receipt_path]["turn_instance_id"] == turn
        assert facts[receipt_path]["settlement_binding_owed"] is True
        assert "settlement_identity" not in facts[receipt_path]
        deliver(native, event, [unbound_page])
        args = shlex.split(facts[selection]["command_args_template"].replace("{todo_id}", todo))
        bound = call(*args)
        _, facts = read(bound, receipt_path, settlement)
        receipt, plan = facts[receipt_path], facts[settlement]
        assert receipt["status"] == "upgraded" and receipt["closeout_required"] is True
        assert receipt["delivery_workspace_causality"]["requirement"] == "not_required"
        assert receipt["settlement_identity"] == plan["identity"]
        assert plan["identity"]["turn_instance_id"] == turn and plan["identity"]["todo_id"] == todo
        return bound, args, receipt, plan

    first, _, _, first_plan = bind("fixture-selection-original")
    index, = (i for i, step in enumerate(first_plan["ordered_steps"]) if step["kind"] == "durable_writeback")
    step = f"{settlement}/ordered_steps/{index}"
    authoring = step + "/vision_authoring"
    original_page, original = read(first, authoring)
    assert original[authoring] == first_plan["ordered_steps"][index]["vision_authoring"]
    deliver(native, event, [original_page])
    # Settle the original admitted Turn so that the next guard exercises
    # ordinary selection rather than correctly entering unfinished recovery.
    evidence_id = "evidence:synthetic-source-artifact"
    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "The first source artifact was checked. Continue the verification."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "continue",
            "prior_assumption": "A local source artifact was available.",
            "observed_reality": "The artifact was checked; the remaining source still needs verification.",
            "retained": ["The same Todo remains open."], "evidence_refs": [evidence_id]},
    }))
    replacements = {"<validated_progress>": "synthetic_source_verified", "<scale>": "implementation",
                    "<outcome>": "outcome_progress", "<file>": str(vision)}
    args = shlex.split(first_plan["ordered_steps"][index]["semantic_closeout_command_template"])
    result = call(*(replacements.get(word, word) for word in args[args.index("refresh-state"):]),
        "--progress-result-class", "advanced", "--progress-evidence-id", evidence_id,
        "--no-global-sync", "--suppress-external-sinks")
    if result["settlement_progress"]["state"] == "spend_required":
        spend, = (step["command_template"] for step in first_plan["ordered_steps"] if step["kind"] == "quota_spend")
        args = shlex.split(spend)
        result = call(*args[args.index("quota"):])
    assert result["settlement_progress"]["state"] == "settled"

    current, args, receipt, plan = bind("fixture-selection-current")
    command = step + "/semantic_closeout_command_template"
    current_page, facts = read_selection(current["first_read_command"])
    assert authoring in current_page.get("previously_delivered_fields", [])
    assert "previously_delivered_fields" in current["instruction"]
    assert facts[command] == plan["ordered_steps"][index]["semantic_closeout_command_template"]
    assert "fixture-selection-current" in facts[command]
    assert facts[settlement + "/identity/turn_instance_id"] == plan["identity"]["turn_instance_id"]
    deliver(native, event, [current_page])

    replay = call(*args)
    _, replay_facts = read(replay, receipt_path)
    assert replay_facts[receipt_path]["status"] == "replayed"
    assert replay_facts[receipt_path]["event_id"] == receipt["event_id"]
    replay_page, facts = read_selection(replay["first_read_command"])
    assert authoring in replay_page.get("previously_delivered_fields", [])
    assert facts[command] == plan["ordered_steps"][index]["semantic_closeout_command_template"]
    _, explicit = read(replay, authoring)
    assert explicit == original
@pytest.mark.parametrize(
    ("version", "transition"),
    [
        ("quota_settlement_plan_v2", "same"),
        ("quota_settlement_plan_v1", "wrong_binding"),
    ],
)
def test_native_first_read_reuses_only_observed_settlement_guidance(
    tmp_path, monkeypatch, decision, version, transition,
):
    from test_codex_context_lifecycle import deliver, setup

    event = setup(tmp_path, monkeypatch)
    decision.update(agent_id="agent", should_run=True, normal_delivery_allowed=True, effective_action="normal_run")
    decision.update(registry=str(tmp_path / "registry.json"), runtime_root=str(tmp_path / "runtime"))
    contract = decision["interaction_contract"]
    contract["agent_channel"]["delivery_allowed"] = True
    source = contract["agent_channel"]["work_context"]["sources"][0]
    narrative = source["content"]["text"]
    source.update(source="goal_state", content={
        "state_file": "fixture-goal.md", "full_source": True, "text": narrative,
        "revision": "sha256:" + hashlib.sha256(narrative.encode()).hexdigest(),
    })
    goal_text = "/interaction_contract/agent_channel/work_context/sources/0/content/text"
    cli = contract["cli_channel"]
    cli["execution_preparation"] = {"state": "ready", "todo_id": "todo_current", "agent_id": "agent"}
    plan = cli["settlement_plan"]
    plan["schema_version"] = version
    text = "After independent validation, write back under the original identity and respect the current stop. " * 38
    step = {"kind": "durable_writeback", "owner": "agent", "precondition": text}
    plan["ordered_steps"] = [step]
    root = "/interaction_contract/cli_channel/settlement_plan"
    precondition = root + "/ordered_steps/0/precondition"
    command = root + "/ordered_steps/0/command_template"
    audit = "/interaction_contract/cli_channel/vision_continuation_audit"
    original_audit = {
        "required": True,
        "recommended_action": "Use existing Goal evidence before continuing or completing work.",
        "required_before_closeout": ["Preserve the observed evidence and the accepted stop."],
        "vision_gap_judge": {
            "decision": "continue", "done": False,
            "evidence_read_instruction": "Read the currently applicable outcome and confirm its owner. " * 22,
        },
    }
    cli["vision_continuation_audit"] = deepcopy(original_audit)

    def capture(turn):
        identity = {"goal_id": "fixture", "agent_id": "agent", "todo_id": "todo_current",
                    "turn_instance_id": turn, "effect_id": f"fixture:agent:todo_current:{turn}"}
        decision["heartbeat_receipt"] = {"settlement_identity": identity}
        plan["identity"] = {**identity, "effect_id": "mismatch"} if turn == "next" and transition == "wrong_binding" else identity
        step["command_template"] = f"loopx refresh-state --turn-instance-id {turn}"
        directory = tmp_path / turn
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(decision, directory=str(tmp_path), capture_directory=directory,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=turn)
        return model_context_reference(native_context_capture_view(prepared.delivery, directory,
            context_directory=str(tmp_path), initial_read_plan=prepared.initial_read_plan))

    first = capture("first")
    page, facts = read_selection(first["first_read_command"])
    assert facts[precondition] == text and "previously_delivered_fields" not in page
    assert facts[audit] == original_audit
    deliver(tmp_path, event, [page])

    if transition == "changed":
        step["precondition"] += " Await the updated external approval."
    elif transition == "audit_changed":
        cli["vision_continuation_audit"]["recommended_action"] = "Inspect the newly required evidence."
    elif transition == "audit_closed":
        cli["vision_continuation_audit"]["vision_gap_judge"].update(decision="done", done=True)
    elif transition == "unknown_version":
        plan["schema_version"] = "unknown"
    elif transition == "rebound":
        decision["registry"] = str(tmp_path / "another-registry.json")
    decision["goal_boundary"]["stop_condition"] = "Stop before publishing."
    second = capture("next")
    page, facts = read_selection(second["first_read_command"])
    assert facts[command] == "loopx refresh-state --turn-instance-id next"
    assert facts["/goal_boundary"] == decision["goal_boundary"]
    assert facts[root + "/identity/effect_id"] == plan["identity"]["effect_id"]
    reused = set(page.get("previously_delivered_fields", []))
    if transition in {"same", "audit_changed", "audit_closed"}:
        assert precondition in reused and precondition not in facts
    else:
        assert precondition not in reused and facts[precondition] == step["precondition"]
    if transition in {"same", "changed"}:
        assert audit in reused and audit not in facts
        assert facts[audit + "/required"] is True
    else:
        assert audit not in reused and facts[audit] == cli["vision_continuation_audit"]
    if transition != "same":
        return

    assert reused == {goal_text, precondition, audit}
    assert goal_text not in facts
    _, recovered = read_selection(second["recovery"]["command"] + " --select " + precondition + " --select " + audit)
    assert recovered[precondition] == text and recovered[audit] == original_audit
    codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
    page, facts = read_selection(second["first_read_command"])
    assert "previously_delivered_fields" not in page and facts[precondition] == text
    assert facts[goal_text] == narrative and facts[audit] == original_audit

@pytest.mark.parametrize(("provider", "invalidation"), [("file", "compact"), ("sqlite", "journal_write")])
def test_native_first_read_reuses_only_observed_write_scope(tmp_path, monkeypatch, provider, invalidation):
    import errno

    from test_codex_context_lifecycle import deliver, setup
    from test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    project, runtime, registry = _write_fixture(tmp_path)
    configuration = json.loads(registry.read_text())
    scopes = [f"docs/areas/{i:03d}/entrypoints/public-fixture/**" for i in range(270)]
    configuration["goals"][0]["quota"]["allowed_slots"] = 6
    coordination = configuration["goals"][0]["coordination"]
    coordination["write_scope"] = scopes
    registry.write_text(json.dumps(configuration))
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    journal, captures = tmp_path / "journal", tmp_path / "captures"
    journal.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    event = setup(journal, monkeypatch)
    scope_path = "/goal_boundary/write_scope"

    def cli(*args, registry_path=registry):
        code, payload = _run_cli_inprocess(registry_path, runtime, *args, cwd=project)
        assert code == 0 and payload["ok"], payload
        return payload

    def binding(turn):
        return ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", turn)

    proofs = {}

    def capture(turn, registry_path=registry):
        view = cli("quota", "should-run", "--codex-app", "--context-delivery", "auto", "--delta-delivery", "auto",
                   *binding(turn), "--decision-output-root", str(captures), "--codex-context-dir", str(journal),
                   registry_path=registry_path)
        _, reference = read_context_read_reference(view["recovery"]["reference_file"])
        source = json.loads(Path(reference["path"]).read_bytes())
        proofs[turn] = source["interaction_contract"]["cli_channel"]["execution_preparation"]["lease_proof"]
        return view

    def writeback(turn, registry_path):
        lease = cli("task-lease", "inspect", "--goal-id", GOAL_ID, "--todo-id", TODO_ID,
                    registry_path=registry_path)["lease"]
        return ("refresh-state", *binding(turn), "--classification", "fixture_validated",
                "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                "--delivery-boundary", "in_flight_continuation", "--delivery-workspace-path", str(project),
                "--task-lease-idempotency-key", lease["idempotency_key"],
                "--task-lease-expected-version", str(lease["version"]),
                "--no-global-sync", "--suppress-external-sinks")

    def settle(turn, registry_path=registry):
        cli(*writeback(turn, registry_path), registry_path=registry_path)
        spent = cli("quota", "spend-slot", *binding(turn), "--slots", "1", "--source", "heartbeat", "--execute",
                    registry_path=registry_path)
        assert spent["appended"]

    def read_page(command):
        words = shlex.split(command)
        rc_pg, page = _run_cli_inprocess(registry, runtime, *words[words.index("quota"):], cwd=project)
        wire_len = len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
        return rc_pg, page, wire_len

    def read(command):
        pages, size, offset = [], 0, 0
        while command:
            code, page, output_bytes = read_page(command)
            assert code == 0 and page["ok"] and page["offset"] == offset, page
            pages.append(page)
            size += output_bytes
            offset += len(page["content"].encode())
            command = page.get("next_command")
        assert pages[-1]["eof"] and offset == pages[-1]["total_bytes"]
        return pages, selected_context_values("".join(page["content"] for page in pages)), size

    def read_initial(view):
        pages, facts, size = read(view["first_read_command"])
        if continuation := view.get("remaining_read_command"):
            more_pages, more_facts, more_size = read(continuation)
            assert not facts.keys() & more_facts.keys()
            return pages + more_pages, facts | more_facts, size + more_size
        return pages, facts, size

    cli("todo", "claim", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--claimed-by", AGENT_ID)
    cold, cold_facts, _ = read_initial(capture("scope-cold"))
    assert cold_facts[scope_path] == scopes and len(cold) > 1
    assert scope_path not in cold[0].get("previously_delivered_fields", [])
    deliver(journal, event, cold[:1])
    settle("scope-cold")

    first_complete, complete_facts, _ = read_initial(capture("scope-unobserved"))
    assert scope_path not in first_complete[0].get("previously_delivered_fields", [])
    assert complete_facts[scope_path] == scopes
    deliver(journal, event, first_complete)
    settle("scope-unobserved")

    guard = "Check the current authorization before writing outside the project."
    configuration["goals"][0]["guards"] = [guard]
    registry.write_text(json.dumps(configuration))
    current = capture("scope-warm")
    _, source_ref = read_context_read_reference(current["recovery"]["reference_file"])
    original = Path(source_ref["path"])
    raw = original.read_bytes()
    boundary = json.loads(raw)["goal_boundary"]
    warm, warm_facts, warm_bytes = read_initial(current)
    _, restored_scope, scope_bytes = read(current["recovery"]["command"] + " --select " + scope_path)
    assert restored_scope[scope_path] == scopes
    recovered_values = {}
    if invalidation == "journal_write":
        partial = next(page for page in warm if page["offset"] == 0 and page.get("next_command")
                       and scope_path in page.get("previously_delivered_fields", []))
        failed_writes = []

        def exhausted(*_args):
            failed_writes.append(True)
            raise OSError(errno.ENOSPC, "synthetic native journal storage exhaustion")

        with monkeypatch.context() as failing_journal:
            failing_journal.setattr(codex_context, "_save", exhausted)
            deliver(journal, event, [partial])
        assert len(failed_writes) == 1 and not (journal / "session.json").exists()
        code, refused, _ = read_page(partial["next_command"])
        assert code != 0 and refused["ok"] is False and refused.get("recovery_command"), refused
        recovered, recovered_values, _ = read(refused["recovery_command"])
        assert recovered_values[scope_path] == scopes
        assert not recovered[0].get("previously_delivered_fields")
        _, fallback_ref = read_context_read_reference(recovered[0]["reference_file"])
        assert fallback_ref["path"] == source_ref["path"] and fallback_ref["sha256"] == source_ref["sha256"]
    else:
        codex_context.codex_context_hook(str(journal), {**event, "hook_event_name": "PostCompact"})
    restored, restored_facts, restored_bytes = read_initial(current)
    assert scope_path not in restored[0].get("previously_delivered_fields", [])
    assert restored_facts[scope_path] == scopes and original.read_bytes() == raw
    assert all(restored_facts[key] == value for key, value in recovered_values.items())
    deliver(journal, event, restored)
    if invalidation == "journal_write":
        assert _heartbeat_receipt_count(runtime, "scope-warm") == 1 and _spend_run_count(runtime) == 2
        command = (*writeback("scope-warm", registry), "--settle-turn", "--settlement-receipt")
        settled = cli(*command)["settlement_result"]
        assert settled["ok"]
        effect = json.loads(raw)["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]["effect_id"]
        assert [(receipt["step_kind"], receipt["effect_id"]) for receipt in settled["receipts"]] == [
            (kind, effect) for kind in ("validation", "durable_writeback", "quota_spend")
        ]
        assert cli(*command)["settlement_result"]["receipts"] == settled["receipts"]
        assert _heartbeat_receipt_count(runtime, "scope-warm") == 1 and _spend_run_count(runtime) == 3
    else:
        settle("scope-warm")

    alternate_registry = registry.with_name("alternate-registry.json")
    alternate_registry.write_bytes(registry.read_bytes())
    rebound, rebound_facts, _ = read_initial(capture("scope-rebound", alternate_registry))
    assert scope_path not in rebound[0].get("previously_delivered_fields", [])
    assert rebound_facts[scope_path] == scopes
    settle("scope-rebound", alternate_registry)

    coordination["write_scope"] = scopes[:-1] + ["docs/areas/fresh-scope/**"]
    registry.write_text(json.dumps(configuration))
    changed, changed_facts, _ = read_initial(capture("scope-revised"))
    assert scope_path not in changed[0].get("previously_delivered_fields", [])
    assert changed_facts[scope_path] == coordination["write_scope"]
    settle("scope-revised")
    off = cli("quota", "should-run", "--codex-app", "--context-delivery", "off", *binding("scope-off"))
    assert off["goal_boundary"]["write_scope"] == coordination["write_scope"]
    assert "first_read_command" not in off
    assert _heartbeat_receipt_count(runtime, "scope-warm") == 1 and _spend_run_count(runtime) == 5

    print(json.dumps({"provider": provider, "warm_bytes": warm_bytes, "recovery_bytes": restored_bytes,
                      "warm_pages": len(warm), "recovery_pages": len(restored), "scope_selection_bytes": scope_bytes}))
    assert scope_path in warm[0].get("previously_delivered_fields", []) and scope_path not in warm_facts
    assert warm_facts["/goal_boundary/guards"] == [guard]
    for key, value in boundary.items():
        if key != "write_scope":
            assert warm_facts[f"/goal_boundary/{key}"] == value
    assert warm_facts["/interaction_contract/cli_channel/settlement_plan/identity/turn_instance_id"] == "scope-warm"
    observed = warm[0].get("previously_delivered_fields", [])
    restored_selection = {key: value for key, value in restored_facts.items()
        if not key.startswith(scope_path) and not any(pointer.startswith(key + "/") for pointer in observed)}
    assert restored_selection == {
        **warm_facts,
        **{key: value for key, value in restored_selection.items()
           if any(key == pointer or key.startswith(pointer + "/") for pointer in observed)},
    }
    assert restored_bytes - warm_bytes > 10_000


@pytest.mark.parametrize(
    ("provider", "revision", "observation"),
    [("sqlite", "selected_evidence", "complete"), ("file", "unrelated", "partial")],
)
def test_native_first_read_reuses_only_the_observed_selected_todo_note(
    tmp_path, monkeypatch, provider, revision, observation,
):
    from test_codex_context_lifecycle import deliver, setup
    from test_quota_settlement_cli import (
        AGENT_ID, ALTERNATIVE_TODO_ID, GOAL_ID, TODO_ID, _heartbeat_receipt_count,
        _initialize_fixture_authority, _spend_run_count, _write_fixture,
    )
    from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference

    project, runtime, registry = _write_fixture(tmp_path)
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["quota"]["allowed_slots"] = 6
    registry.write_text(json.dumps(configuration))
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    if provider == "sqlite":
        # Exercise the full canonical row when its text exceeds the selected
        # summary's display limit. The File fixture covers the referenced row.
        state.write_text(state.read_text().replace(
            "[P1] Validate and settle the selected delivery.",
            "[P1] " + "Validate and settle the selected delivery. " * 12,
        ))
    with state.open("a") as handle:
        handle.write(f"- [ ] [P2] Validate the alternate delivery.\n"
                     f"  <!-- loopx:todo todo_id={ALTERNATIVE_TODO_ID} status=open "
                     "task_class=advancement_task action_kind=validate -->\n")
    _initialize_fixture_authority(project, runtime, provider=provider, handoff_mode="hard_lease")
    journal = tmp_path / "journal"
    journal.mkdir()
    event = setup(journal, monkeypatch)
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)

    def cli(*args):
        code, payload = _run_cli_inprocess(registry, runtime, *args, cwd=project)
        assert code == 0 and payload["ok"], payload
        return payload

    def update(todo_id, note, action):
        key = f"lease-{todo_id}"
        if action == "seed":
            lease = cli("todo", "claim", "--goal-id", GOAL_ID, "--todo-id", todo_id,
                        "--agent-id", AGENT_ID, "--claimed-by", AGENT_ID,
                        "--task-lease-idempotency-key", key)["lease"]
        else:
            lease = cli("task-lease", "inspect", "--goal-id", GOAL_ID, "--todo-id", todo_id)["lease"]
        cli("todo", "update", "--goal-id", GOAL_ID, "--todo-id", todo_id, "--agent-id", AGENT_ID,
            "--note", note, "--task-lease-idempotency-key", key,
            "--task-lease-expected-version", str(lease["version"]), "--update-operation-id", f"{action}-{todo_id}")

    def binding(turn, todo_id=TODO_ID):
        return ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
                "--todo-id", todo_id, "--turn-instance-id", turn)

    proofs = {}

    def capture(turn, todo_id=TODO_ID):
        view = cli("quota", "should-run", "--codex-app", "--context-delivery", "on",
                   "--delta-delivery", "auto", *binding(turn, todo_id),
                   "--decision-output-root", str(captures), "--codex-context-dir", str(journal))
        _, reference = read_context_read_reference(view["recovery"]["reference_file"])
        source = json.loads(Path(reference["path"]).read_bytes())
        proofs[turn] = source["interaction_contract"]["cli_channel"]["execution_preparation"]["lease_proof"]
        return view

    def settle(turn):
        lease = cli("task-lease", "inspect", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)["lease"]
        cli("refresh-state", *binding(turn), "--classification", "fixture_validated",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "in_flight_continuation", "--delivery-workspace-path", str(project),
            "--task-lease-idempotency-key", lease["idempotency_key"],
            "--task-lease-expected-version", str(lease["version"]),
            "--no-global-sync", "--suppress-external-sinks")
        spent = cli("quota", "spend-slot", *binding(turn), "--slots", "1", "--source", "heartbeat", "--execute")
        assert spent["appended"]

    def read(command):
        pages, size, offset = [], 0, 0
        while command:
            args = shlex.split(command)
            rc_pg, page = _run_cli_inprocess(registry, runtime, *args[args.index("quota"):], cwd=project)
            assert rc_pg == 0 and page["ok"] and page["offset"] == offset, page
            pages.append(page)
            size += len((json.dumps(page, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
            offset += len(page["content"].encode())
            command = page.get("next_command")
        assert pages[-1]["eof"] and offset == pages[-1]["total_bytes"]
        return pages, selected_context_values("".join(p["content"] for p in pages)), size

    note = "原始交付条件与验收材料。Keep the cited acceptance evidence. " * 260
    update(TODO_ID, note.rstrip(), "seed")
    first = capture("note-cold")
    cold, cold_facts, _ = read(first["first_read_command"])
    pointer = next(p for p in cold_facts if p.endswith("/content/todo/note"))
    assert cold_facts[pointer] == note.rstrip()
    updated_at_pointer = pointer.removesuffix("/note") + "/updated_at"
    cold_updated_at = read(first["recovery"]["command"] + " --select " + updated_at_pointer)[1][updated_at_pointer]
    complete = observation == "complete"
    assert len(cold) > 1 and len(note.encode()) > len(cold[0]["content"].encode())
    deliver(journal, event, cold if complete else cold[:1])
    assert (pointer in codex_context._state(journal).get("consumed_pointers", {})) == complete
    settle("note-cold")
    if revision == "unrelated":
        update(ALTERNATIVE_TODO_ID, "Prepare an unrelated result.", "seed")
    else:
        # Canonical timestamps use seconds. Exercise a distinct current-Todo
        # revision while leaving the note itself byte-for-byte unchanged.
        import time

        time.sleep(1.05)
        lease = cli("task-lease", "inspect", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)["lease"]
        cli("todo", "update", "--goal-id", GOAL_ID, "--todo-id", TODO_ID, "--agent-id", AGENT_ID,
            "--evidence", "result:independent-verification", "--task-lease-idempotency-key", f"lease-{TODO_ID}",
            "--task-lease-expected-version", str(lease["version"]), "--update-operation-id", "revise-evidence")
        # The later task switch retains the same independent acceptance path.
        update(ALTERNATIVE_TODO_ID, "Prepare an unrelated result.", "seed")

    warm_note = note.rstrip()
    if not complete:
        warm_note += " Appended after an incomplete observation."
        update(TODO_ID, warm_note, "append-after-partial")
    second = capture("note-warm")
    _, original = read_context_read_reference(second["recovery"]["reference_file"])
    source_path = Path(original["path"])
    source = source_path.read_bytes()
    context = json.loads(source)["interaction_contract"]["agent_channel"]["work_context"]
    assert context["selected_todo_text_verified"]
    assert context.get("selected_todo_ref") == ("selected_todo" if provider == "file" else None)
    source_pointer = pointer.removesuffix("/todo/note")
    _, current_source, _ = read(second["recovery"]["command"] + " --select " + source_pointer)
    current_authority = current_source[source_pointer]["authority_read"]
    cold_authority = cold_facts[source_pointer + "/authority_read"]
    assert current_authority["provider_revision"] != cold_authority["provider_revision"]
    warm, facts, warm_bytes = read(second["first_read_command"])
    assert current_source[source_pointer]["todo"]["note"] == warm_note
    if revision == "selected_evidence":
        current_todo = current_source[source_pointer]["todo"]
        assert current_todo["evidence"] == "result:independent-verification"
        assert current_todo["updated_at"] != cold_updated_at
    codex_context.codex_context_hook(str(journal), {**event, "hook_event_name": "PostCompact"})
    recovered, restored, fallback_bytes = read(second["first_read_command"])
    assert pointer not in recovered[0].get("previously_delivered_fields", [])
    assert restored[pointer] == warm_note and source_path.read_bytes() == source

    assert _spend_run_count(runtime) == 1
    deliver(journal, event, recovered)
    settle("note-warm")
    revised = "Revised acceptance check. " + note.rstrip()
    update(TODO_ID, revised, "revise")
    update(ALTERNATIVE_TODO_ID, revised, "revise")
    corrected, current, _ = read(capture("note-corrected")["first_read_command"])
    assert current[pointer] == revised and pointer not in corrected[0].get("previously_delivered_fields", [])
    deliver(journal, event, corrected)
    settle("note-corrected")

    expected_spends = 3
    if revision == "selected_evidence":
        def appended_turn(turn, prefix, suffix):
            update(TODO_ID, prefix + suffix, turn)
            guard = capture(turn)
            pages, _, wire_bytes = read(guard["first_read_command"])
            rows = selected_context_rows("".join(page["content"] for page in pages))
            appended = next(row for row in rows if row["pointer"] == pointer)
            assert appended == {"pointer": pointer, "value": suffix,
                                "presentation": "append_to_observed_text",
                                "prefix_bytes": len(prefix.encode("utf-8"))}
            assert pointer not in pages[0].get("previously_delivered_fields", [])
            _, exact, _ = read(guard["recovery"]["command"] + " --select " + pointer)
            assert exact[pointer] == prefix + suffix
            reference = Path(pages[0]["reference_file"])
            _, metadata = read_context_read_reference(str(reference))
            fallback_name = metadata["observed_read"]["fallback_reference"]["filename"]
            fallback_command = guard["first_read_command"].replace(
                shlex.quote(str(reference)), shlex.quote(str(reference.with_name(fallback_name))))
            _, _, full_bytes = read(fallback_command)
            assert full_bytes - wire_bytes > 10_000
            print(json.dumps({"provider": provider, "prior_read": observation, "turn": turn,
                              "full_bytes": full_bytes, "append_bytes": wire_bytes}))
            return guard, pages

        _, appended = appended_turn("note-append", revised, " 新增决策 🧪，沿用前面的验收。")
        note_proof = codex_context._state(journal)["consumed_pointers"][pointer]
        assert len(appended) > 1
        deliver(journal, event, appended[-1:])
        assert codex_context._state(journal)["consumed_pointers"][pointer] == note_proof
        deliver(journal, event, appended[:-1])
        assert codex_context._state(journal)["consumed_pointers"][pointer] != note_proof
        settle("note-append")

        revised += " 新增决策 🧪，沿用前面的验收。"
        second_suffix = " Second addition with new evidence."
        chained, _ = appended_turn("note-append-next", revised, second_suffix)
        revised += second_suffix
        codex_context.codex_context_hook(str(journal), {**event, "hook_event_name": "PostCompact"})
        fallback, exact, _ = read(chained["first_read_command"])
        assert exact[pointer] == revised
        assert pointer not in fallback[0].get("previously_delivered_fields", [])
        settle("note-append-next")
        update(ALTERNATIVE_TODO_ID, revised, "copy-final-note")
        expected_spends += 2

    alternate, other, _ = read(capture("note-alternate", ALTERNATIVE_TODO_ID)["first_read_command"])
    assert other[pointer] == revised and other["/selected_todo"]["todo_id"] == ALTERNATIVE_TODO_ID
    assert pointer not in alternate[0].get("previously_delivered_fields", [])
    assert _heartbeat_receipt_count(runtime, "note-warm") == 1 and _spend_run_count(runtime) == expected_spends

    print(json.dumps({"provider": provider, "revision": revision, "observation": observation,
                      "warm_bytes": warm_bytes, "recovery_bytes": fallback_bytes,
                      "warm_pages": len(warm), "recovery_pages": len(recovered)}))
    assert facts[source_pointer + "/authority_read"] == current_authority
    if complete:
        assert pointer in warm[0].get("previously_delivered_fields", []) and pointer not in facts
        observed = warm[0].get("previously_delivered_fields", [])
        restored_note = {key: value for key, value in restored.items()
            if key != pointer and not any(address.startswith(key + "/") for address in observed)}
        assert restored_note == {
            **facts,
            **{key: value for key, value in restored_note.items()
               if any(key == address or key.startswith(address + "/") for address in observed)},
        }
        assert fallback_bytes - warm_bytes > 10_000
    else:
        assert pointer not in warm[0].get("previously_delivered_fields", [])
        assert facts[pointer] == restored[pointer] == warm_note


@pytest.fixture
def preference_decision(decision):
    decision.update(registry="registry", runtime_root="runtime", agent_identity={"agent_id": "agent"})
    items = [{"key": f"fixture-{i}", "state": "active", "source_kind": "user_instruction",
              "statement": "Check the current evidence. " * 32, "source_ref": "fixture",
              "source_quote": "Check first.", "operation_id": str(i), "recorded_at": "2030-01-01T00:00:00Z",
              "expires_at": None, "supersedes_operation_id": None} for i in range(10)]
    current = {"schema_version": "agent_preferences_v1", "revision": "r1", "authority": "advisory_only",
               "instructions": "Read again before dependent effects.", "items": items}
    source = {"source": "turn_start_capability_hook", "kind": "agent_preferences", "ordering": "before_work",
              "capability_id": "semantic-preference", "hook_id": "semantic_preference.agent_context",
              "content": {"ok": True, "status": "read", "current": current}}
    decision["interaction_contract"]["agent_channel"]["work_context"]["sources"].insert(0, source)
    return decision, source, current, items


def test_native_registered_preference_reuse_requires_complete_current_evidence(tmp_path, monkeypatch, preference_decision):
    from test_codex_context_lifecycle import deliver, setup

    event = setup(tmp_path, monkeypatch)
    decision, source, current, items = preference_decision
    prefix = "/interaction_contract/agent_channel/work_context/sources/0/content"
    address = prefix + "/current/items"

    def capture(name):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(decision, directory=str(tmp_path), capture_directory=directory,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=name)
        view = native_context_capture_view(prepared.delivery, directory, context_directory=str(tmp_path),
            initial_read_plan=prepared.initial_read_plan)
        return view["first_read_command"]

    page, cold = read_selection(capture("cold"))
    assert cold[address] == items
    deliver(tmp_path, event, [{**page, "content": page["content"][:-1]}])
    assert read_selection(capture("unobserved"))[1][address] == items
    page, _ = read_selection(capture("observed"))
    deliver(tmp_path, event, [page])
    command = capture("warm")
    warm, values = read_selection(command)
    assert address in warm.get("previously_delivered_fields", []) and address not in values
    assert values[prefix + "/status"] == "read"
    for key in ("revision", "instructions", "authority"):
        assert values[prefix + "/current/" + key] == current[key]
    assert len(page["content"]) - len(warm["content"]) > 8000
    codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
    assert read_selection(command)[1][address] == items
    for name, row, key, change in (
        ("corrected", items[0], "statement", "Use the new scope."),
        ("expired", items[0], "state", "expired"),
        ("revision", current, "revision", "r2"),
        ("unregistered", source, "hook_id", "other"),
        ("rerouted", decision, "registry", "another"),
    ):
        page, _ = read_selection(capture(name + "-prior"))
        deliver(tmp_path, event, [page])
        with monkeypatch.context() as patch:
            patch.setitem(row, key, change)
            assert read_selection(capture(name))[1][address] == items

    for name, key, change in (("temporary", "expires_at", "2099-01-01T00:00:00Z"),
                              ("future", "future_control", True)):
        with monkeypatch.context() as patch:
            patch.setitem(items[0], key, change)
            page, _ = read_selection(capture(name + "-prior"))
            deliver(tmp_path, event, [page])
            assert read_selection(capture(name))[1][address] == items


@pytest.mark.parametrize("case", ["normal", "replan", "revised", "other_todo", "other_turn", "wrong_effect", "wrong_plan",
                                  "partial", "gap", "unrelated", "compact", "interrupt", "generation", "unbound"])
def test_selection_reuses_only_observed_preferences_after_matching_binding(
    tmp_path, monkeypatch, preference_decision, case,
):
    from test_codex_context_lifecycle import deliver, setup

    event = setup(tmp_path, monkeypatch)
    decision, _, current, items = preference_decision
    replan = case == "replan"
    decision.update(should_run=True, effective_action="autonomous_replan_required" if replan else "normal_run",
                    normal_delivery_allowed=not replan)
    contract = decision["interaction_contract"]
    receipt = {"schema_version": "heartbeat_quota_receipt_v0", "turn_instance_id": "original", "status": "committed"}
    decision["heartbeat_receipt"] = {**receipt, "selection_required": True, "settlement_binding_owed": True}
    contract["agent_channel"]["delivery_allowed"] = False
    contract["cli_channel"] = {"selection_required": True, "spend_allowed_now": False, "spend_after_validation": False,
        "selection_command": {"schema_version": "action_selection_cli_command_v1", "command_args_template": "select"}}
    address = "/interaction_contract/agent_channel/work_context/sources/0/content/current/items"

    def capture(name, generation="a"):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        prepared = codex_context.prepare_codex_context(decision, directory=str(tmp_path), capture_directory=directory,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=name,
            continuity_generation=generation, include_work_opening=True, progressive_enabled=True)
        view = native_context_capture_view(prepared.delivery, directory, context_directory=str(tmp_path),
            initial_read_plan=prepared.initial_read_plan, include_work_opening=True)
        return model_context_reference(view)

    preview = capture("preview")
    first, facts = read_selection(preview["first_read_command"])
    assert facts[address] == items
    if case == "unrelated":
        first, _ = read_selection(preview["recovery"]["command"] + " --select /selected_todo")
    if case in ("gap", "replan"):
        words = shlex.split(preview["first_read_command"])
        reference = words[words.index("--reference-file") + 1]
        parts, offset = [], 0
        while True:
            part = read_context_capture(Namespace(format="json", reference_file=reference,
                offset=offset, page_bytes=3500, max_page_output_bytes=4500))
            assert part["ok"] and part["offset"] == offset
            parts.append(part)
            if part["eof"]:
                break
            offset = part["next_offset"]
        assert len(parts) >= 3
        deliver(tmp_path, event, [parts[0], *parts[2:]])
        if case == "replan":
            deliver(tmp_path, event, [parts[1]])
    else:
        deliver(tmp_path, event, [{**first, "content": first["content"][:-1]} if case == "partial" else first])
    journal = codex_context._state(tmp_path)
    assert not journal.get("consumed_pointers") and not journal.get("candidate")
    if case in {"compact", "interrupt"}:
        codex_context.codex_context_hook(str(tmp_path), {**event,
            "hook_event_name": "PreCompact" if case == "compact" else "Interrupt"})
    if case == "revised":
        items[-1]["statement"] = "Apply the correction before acting."
    if case == "other_todo":
        decision["selected_todo"]["todo_id"] = "todo_alternative"
    todo = decision["selected_todo"]["todo_id"]
    turn = "different" if case == "other_turn" else "original"
    identity = {"schema_version": "quota_settlement_identity_v0", "goal_id": "fixture", "agent_id": "agent",
                "todo_id": todo, "turn_instance_id": turn,
                "effect_id": "mismatch" if case == "wrong_effect" else f"fixture:agent:{todo}:{turn}"}
    if case != "unbound":
        decision["heartbeat_receipt"] = {**receipt, "turn_instance_id": turn, "settlement_identity": identity, "status": "upgraded"}
        contract["cli_channel"] = {"spend_allowed_now": False, "next_cli_actions": ["validate first"]}
        if replan:
            contract["cli_channel"]["settlement_identity"] = identity
        else:
            contract["cli_channel"]["settlement_plan"] = {"schema_version": "quota_settlement_plan_v1",
                "identity": {**identity, "agent_id": "another"} if case == "wrong_plan" else identity,
                "ordered_steps": [{"kind": "durable_writeback", "precondition": "Check first."}]}
        contract["agent_channel"]["delivery_allowed"] = not replan
    decision["goal_boundary"]["stop_condition"] = "Stop at the newly published boundary."
    command = capture("next", "b" if case == "generation" else "a")["first_read_command"]
    page, values = read_selection(command)
    assert values["/heartbeat_receipt"] == decision["heartbeat_receipt"]
    assert values["/goal_boundary"] == decision["goal_boundary"]
    assert values["/selected_todo"] == decision["selected_todo"]
    if case in ("normal", "replan"):
        assert page.get("previously_delivered_fields") == [address] and address not in values
        assert values[address.removesuffix("items") + "revision"] == current["revision"]
        codex_context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostCompact"})
        assert read_selection(command)[1][address] == items
    else:
        assert not page.get("previously_delivered_fields") and values[address] == items
