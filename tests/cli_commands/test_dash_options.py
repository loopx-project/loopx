from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import build_parser, main
from loopx.cli_commands import dash
from loopx.dash_server import (
    DEFAULT_DASH_HOST,
    DEFAULT_DASH_PORT,
    DEFAULT_DASH_REFRESH_SECONDS,
    serve_dash,
)
from loopx.entrypoint import main as entrypoint_main
from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture


@pytest.mark.parametrize(
    ("options", "field", "expected"),
    [
        (["--goal-id", "sample-goal"], "goal_id", "sample-goal"),
        (["--host", "localhost"], "host", "localhost"),
        (["--port", "19001"], "port", 19001),
        (["--refresh-seconds", "5"], "refresh_seconds", 5),
        (["--verbose"], "verbose", True),
    ],
)
def test_serve_preserves_options_before_subcommand(options, field, expected):
    args = build_parser().parse_args(["dash", *options, "serve"])
    assert getattr(args, field) == expected


@pytest.mark.parametrize("subcommand", [[], ["serve"], ["generate"]])
def test_dash_defaults_are_preserved(subcommand):
    args = build_parser().parse_args(["dash", *subcommand])
    assert args.goal_id is None
    assert args.host == DEFAULT_DASH_HOST
    assert args.port == DEFAULT_DASH_PORT
    assert args.refresh_seconds == DEFAULT_DASH_REFRESH_SECONDS
    assert args.verbose is False


def test_explicit_serve_options_override_parent_values():
    args = build_parser().parse_args(
        [
            "dash", "--goal-id", "first-goal", "--host", "127.0.0.1",
            "--port", "19001", "--refresh-seconds", "5",
            "serve", "--goal-id", "second-goal", "--host", "localhost",
            "--port", "19002", "--refresh-seconds", "7", "--verbose",
        ]
    )
    assert args.goal_id == "second-goal"
    assert args.host == "localhost"
    assert args.port == 19002
    assert args.refresh_seconds == 7
    assert args.verbose is True


@pytest.mark.parametrize(
    "options",
    [
        ["--goal-id", "sample-goal", "generate"],
        ["generate", "--goal-id", "sample-goal"],
        ["--goal-id", "first-goal", "generate", "--goal-id", "sample-goal"],
    ],
)
def test_generate_preserves_goal_selection(options):
    args = build_parser().parse_args(["dash", *options])
    assert args.goal_id == "sample-goal"


@pytest.mark.parametrize("command", [["dashboard"], ["dash", "serve"]])
def test_deprecated_workspace_help_shows_migration(command, capsys):
    with pytest.raises(SystemExit) as exit_info:
        entrypoint_main([*command, "--help"])
    assert exit_info.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "deprecated" in help_text.lower()
    assert "loopx workbench start --with-core" in help_text
    assert "--legacy" in help_text
    if command[0] == "dash":
        assert "loopx dash generate" in help_text


@pytest.mark.parametrize("selector", ["group/goal", r"group\goal", ".", ".."])
@pytest.mark.parametrize("action", ["generate", "serve"])
def test_dash_rejects_invalid_goal_before_export_or_legacy_serve(
    tmp_path: Path, monkeypatch, capsys, selector, action
):
    def unexpected(**kwargs):
        pytest.fail("invalid selector reached status collection or server startup")

    monkeypatch.setattr(dash, "collect_status", unexpected)
    monkeypatch.setattr(dash, "serve_dash", unexpected)
    output = tmp_path / "report.html"
    output.write_text("existing report", encoding="utf-8")
    options = ["--out", str(output)] if action == "generate" else ["--legacy"]
    code = entrypoint_main(
        [
            "--registry", str(tmp_path / "registry.json"),
            "--runtime-root", str(tmp_path / "runtime"),
            "--format", "json", "dash", action, "--goal-id", selector, *options,
        ]
    )
    assert code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] is False
    assert result["error_code"] == "invalid_goal_id"
    if action == "generate":
        assert result["write_performed"] is False
        assert output.read_text(encoding="utf-8") == "existing report"


def test_cli_serve_defaults_to_deprecation_and_legacy_dispatches_to_server(
    tmp_path: Path, monkeypatch, capsys
):
    import shlex

    captured = {}
    monkeypatch.setattr(dash, "serve_dash", lambda **kwargs: captured.update(kwargs))
    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)

    # Without explicit global source overrides, suggested commands stay concise.
    empty_dir = tmp_path / "empty-default"
    empty_dir.mkdir()
    monkeypatch.chdir(empty_dir)
    assert main(["dash", "--format", "json"]) == 1
    concise = json.loads(capsys.readouterr().out)
    assert concise["recommended_command"] == "loopx workbench start --with-core"
    assert concise["static_export_command"] == "loopx dash generate"
    assert concise["legacy_fallback_command"] == "loopx dash serve --legacy"

    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    # Default `loopx dash` and `loopx dash serve` refuse polling startup and preserve explicit global sources.
    for argv in (
        ["dash", "--format", "json"],
        ["dash", "--goal-id", "sample-goal", "serve", "--format", "json"],
    ):
        result = main(
            [
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                *argv,
            ]
        )
        assert result == 1
        assert captured == {}
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"] is False
        assert payload["mode"] == "serve"
        assert payload["deprecated"] is True
        assert payload["started"] is False
        assert payload["error_code"] == "dash_serve_deprecated"
        expected_prefix = ["loopx", "--registry", str(registry), "--runtime-root", str(runtime)]
        assert shlex.split(payload["recommended_command"]) == [
            *expected_prefix, "workbench", "start", "--with-core"
        ]
        assert shlex.split(payload["static_export_command"])[:len(expected_prefix) + 2] == [
            *expected_prefix, "dash", "generate"
        ]
        assert shlex.split(payload["legacy_fallback_command"])[:len(expected_prefix) + 3] == [
            *expected_prefix, "dash", "serve", "--legacy"
        ]

    md_rc = main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "dash",
        ]
    )
    assert md_rc == 1
    md_out = capsys.readouterr().out
    assert "workbench start --with-core" in md_out
    assert "dash generate" in md_out
    assert str(registry) in md_out
    assert str(runtime) in md_out
    assert captured == {}

    # Explicit `--legacy` (on parent or subcommand) dispatches options to `serve_dash`.
    result = main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "dash", "--legacy", "--goal-id", "sample-goal", "--host", "localhost",
            "--port", "19001", "--refresh-seconds", "5", "--verbose", "serve",
        ]
    )

    assert result == 0
    assert captured["goal_id"] == "sample-goal"
    assert captured["host"] == "localhost"
    assert captured["port"] == 19001
    assert captured["refresh_seconds"] == 5
    assert captured["verbose"] is True


def test_dash_serve_suggested_commands_execute_with_same_explicit_registry_from_empty_cwd(
    tmp_path: Path, monkeypatch, capsys
):
    import shlex

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    goals = []
    for goal_id in ("sample-a", "sample-b"):
        project = tmp_path / goal_id
        state = project / ".codex" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        state.parent.mkdir(parents=True)
        state.write_text(
            "---\nstatus: active-read-only\nowner_mode: goal\n"
            'objective: "Read the synthetic sample."\n---\n\n'
            f"# {goal_id}\n\n## Agent Todo\n\n- [ ] Inspect the sample.\n",
            encoding="utf-8",
        )
        goals.append(
            {
                "id": goal_id,
                "status": "active-read-only",
                "repo": str(project),
                "state_file": str(state.relative_to(project)),
                "adapter": {
                    "kind": "read_only_project_map_v0",
                    "status": "connected-read-only",
                },
                "coordination": {
                    "registered_agents": [f"{goal_id}-agent"],
                    "agent_model": "peer_v1",
                },
                "authority_sources": [],
            }
        )
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": goals}), encoding="utf-8"
    )
    for goal in goals:
        initialize_canonical_source_fixture(
            runtime,
            goal["id"],
            state_path=Path(goal["repo"]) / goal["state_file"],
        )

    empty_cwd = tmp_path / "isolated-empty-cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    rc = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "--format", "json",
            "dash", "serve", "--goal-id", "sample-a",
        ]
    )
    assert rc == 1
    deprecation = json.loads(capsys.readouterr().out)
    assert deprecation["error_code"] == "dash_serve_deprecated"
    assert deprecation["focus_goal_hash"] == "#/goals/sample-a/overview"

    # Execute the exact suggested static_export_command verbatim from empty_cwd.
    export_tokens = shlex.split(deprecation["static_export_command"])
    assert export_tokens[0] == "loopx"
    export_rc = entrypoint_main([*export_tokens[1:], "--format", "json"])
    export_payload = json.loads(capsys.readouterr().out)
    assert export_rc == 0
    assert export_payload["ok"] is True
    assert export_payload["boundary_ok"] is True
    assert export_payload["focus_goal_id"] == "sample-a"
    assert export_payload["projection"]["overview"]["goal_count"] == 1
    assert "sample-a" in export_payload["html"]
    assert "sample-b" not in export_payload["html"]

    # Execute the exact suggested legacy_fallback_command verbatim from empty_cwd.
    captured_legacy: dict[str, object] = {}
    monkeypatch.setattr(dash, "serve_dash", lambda **kwargs: captured_legacy.update(kwargs))
    legacy_tokens = shlex.split(deprecation["legacy_fallback_command"])
    assert legacy_tokens[0] == "loopx"
    assert entrypoint_main(legacy_tokens[1:]) == 0
    assert captured_legacy["registry_path"] == registry
    assert captured_legacy["runtime_root_override"] == str(runtime)
    assert captured_legacy["goal_id"] == "sample-a"


@pytest.mark.parametrize(
    ("options", "expected_focus", "expected_count"),
    [
        (["generate"], None, 2),
        (["--goal-id", "sample-a", "generate"], "sample-a", 1),
        (["generate", "--goal-id", "sample-a"], "sample-a", 1),
    ],
)
def test_generate_filters_real_registry(
    tmp_path: Path, capsys, options, expected_focus, expected_count
):
    goals = []
    for goal_id in ("sample-a", "sample-b"):
        project = tmp_path / goal_id
        state = project / ".codex" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        state.parent.mkdir(parents=True)
        state.write_text(
            "---\nstatus: active-read-only\nowner_mode: goal\n"
            'objective: "Read the synthetic sample."\n---\n\n'
            f"# {goal_id}\n\n## Agent Todo\n\n- [ ] Inspect the sample.\n",
            encoding="utf-8",
        )
        goals.append(
            {
                "id": goal_id,
                "status": "active-read-only",
                "repo": str(project),
                "state_file": str(state.relative_to(project)),
                "adapter": {
                    "kind": "read_only_project_map_v0",
                    "status": "connected-read-only",
                },
                "coordination": {
                    "registered_agents": [f"{goal_id}-agent"],
                    "agent_model": "peer_v1",
                },
                "authority_sources": [],
            }
        )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": goals}), encoding="utf-8"
    )
    for goal in goals:
        initialize_canonical_source_fixture(
            tmp_path / "runtime", goal["id"],
            state_path=Path(goal["repo"]) / goal["state_file"],
        )

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(tmp_path / "runtime"),
            "--format", "json", "dash", *options,
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert result == 0
    assert payload["boundary_ok"] is True
    assert payload["focus_goal_id"] == expected_focus
    assert payload["projection"]["overview"]["goal_count"] == expected_count
    assert "sample-a" in payload["html"]
    assert ("sample-b" in payload["html"]) is (expected_focus is None)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_generate_supports_focused_unscoped_goal_on_real_authority_store(
    tmp_path: Path, capsys, provider: str
):
    goals = []
    for goal_id in ("unscoped-a", "unscoped-b"):
        project = tmp_path / goal_id
        state = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        state.parent.mkdir(parents=True)
        state.write_text(
            "---\nstatus: active\nowner_mode: goal\n"
            'objective: "Track an unscoped goal without registered agents."\n---\n\n'
            f"# {goal_id}\n\n## Agent Todo\n\n- [ ] Verify focused dash output.\n",
            encoding="utf-8",
        )
        goals.append(
            {
                "id": goal_id,
                "status": "active",
                "repo": str(project),
                "state_file": str(state.relative_to(project)),
                "adapter": {
                    "kind": "generic_project_goal_v0",
                    "status": "connected",
                },
                "coordination": {},
                "authority_sources": [],
            }
        )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": goals}), encoding="utf-8"
    )
    runtime_root = tmp_path / "runtime"
    for goal in goals:
        initialize_canonical_source_fixture(
            runtime_root,
            goal["id"],
            state_path=Path(goal["repo"]) / goal["state_file"],
            provider=provider,
        )

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "json", "dash", "generate", "--goal-id", "unscoped-a",
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert result == 0
    assert payload["ok"] is True
    assert payload["boundary_ok"] is True
    assert payload["focus_goal_id"] == "unscoped-a"
    assert payload["projection"]["sessions"] == []
    assert [g["goal_id"] for g in payload["projection"]["unassigned_goals"]] == ["unscoped-a"]
    assert payload["projection"]["overview"]["goal_count"] == 1
    assert 'data-panel="unassigned"' in payload["html"]
    assert 'data-goal-id="unscoped-a"' in payload["html"]
    assert "unscoped-b" not in payload["html"]
    assert "No sessions projected." not in payload["html"]


def test_generate_fails_closed_for_missing_focus_goal_id(tmp_path: Path, capsys):
    project = tmp_path / "real-goal"
    state = project / ".loopx" / "goals" / "real-goal" / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "---\nstatus: active\nowner_mode: goal\n"
        'objective: "Real goal."\n---\n\n# real-goal\n\n## Agent Todo\n\n- [ ] Work.\n',
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "real-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                        "coordination": {},
                        "authority_sources": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    initialize_canonical_source_fixture(runtime_root, "real-goal", state_path=state)

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "json", "dash", "generate", "--goal-id", "does-not-exist",
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert result == 1
    assert payload["ok"] is False
    assert payload["focus_goal_id"] == "does-not-exist"
    assert payload["error"] == "goal 'does-not-exist' not found in status projection"
    assert "pass --goal-id" not in payload["error"]

    md_result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "markdown", "dash", "generate", "--goal-id", "does-not-exist",
        ]
    )
    md_out = capsys.readouterr().out
    assert md_result == 1
    assert "goal 'does-not-exist' not found in status projection" in md_out


def test_generate_reports_typed_error_for_unmigrated_focus_goal(tmp_path: Path, capsys):
    project = tmp_path / "unmigrated-goal"
    state = project / ".loopx" / "goals" / "unmigrated-goal" / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    state.write_text(
        "---\nstatus: active\nowner_mode: goal\n"
        'objective: "Unmigrated goal."\n---\n\n# unmigrated-goal\n\n## Agent Todo\n\n- [ ] Migrate.\n',
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "unmigrated-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                        "coordination": {},
                        "authority_sources": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    out_file = tmp_path / "out.html"

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(tmp_path / "runtime"),
            "--format", "json", "dash", "generate",
            "--goal-id", "unmigrated-goal", "--out", str(out_file),
        ]
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert result == 1
    assert captured.err == ""
    assert payload["ok"] is False
    assert payload["focus_goal_id"] == "unmigrated-goal"
    assert payload["error_code"] == "canonical_authority_required"
    assert payload["write_performed"] is False
    assert not out_file.exists()


def test_generate_withholds_private_text_in_focused_unscoped_goal(tmp_path: Path, capsys):
    project = tmp_path / "private-unscoped"
    state = project / ".loopx" / "goals" / "private-unscoped" / "ACTIVE_GOAL_STATE.md"
    state.parent.mkdir(parents=True)
    private_marker = "/" + "Users/example/private-dash-leak.md"
    state.write_text(
        "---\nstatus: active\nowner_mode: goal\n"
        'objective: "Public objective."\n---\n\n'
        f"# private-unscoped\n\n## Next Action\n\n- Inspect {private_marker}\n\n"
        f"## Agent Todo\n\n- [ ] Inspect {private_marker}\n",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        "id": "private-unscoped",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                        "coordination": {},
                        "authority_sources": [],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    initialize_canonical_source_fixture(runtime_root, "private-unscoped", state_path=state)
    out_file = tmp_path / "withheld.html"

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "json", "dash", "generate",
            "--goal-id", "private-unscoped", "--out", str(out_file),
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert result == 1
    assert payload["ok"] is False
    assert payload["boundary_ok"] is False
    assert payload["write_performed"] is False
    assert "html" not in payload
    assert "projection" not in payload
    assert not out_file.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("blank_goal_id", ["", "   ", "\t\n"])
@pytest.mark.parametrize("place_before", [False, True])
def test_generate_rejects_explicit_blank_goal_id_without_writing_file(
    tmp_path: Path,
    capsys,
    provider: str,
    blank_goal_id: str,
    place_before: bool,
):
    goals = []
    for goal_id in ("unscoped-a", "unscoped-b"):
        project = tmp_path / goal_id
        state = project / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        state.parent.mkdir(parents=True)
        state.write_text(
            "---\nstatus: active\nowner_mode: goal\n"
            'objective: "Track an unscoped goal."\n---\n\n'
            f"# {goal_id}\n\n## Agent Todo\n\n- [ ] Verify selector validation.\n",
            encoding="utf-8",
        )
        goals.append(
            {
                "id": goal_id,
                "status": "active",
                "repo": str(project),
                "state_file": str(state.relative_to(project)),
                "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                "coordination": {},
                "authority_sources": [],
            }
        )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": goals}), encoding="utf-8"
    )
    runtime_root = tmp_path / "runtime"
    for goal in goals:
        initialize_canonical_source_fixture(
            runtime_root,
            goal["id"],
            state_path=Path(goal["repo"]) / goal["state_file"],
            provider=provider,
        )
    out_file = tmp_path / "report.html"
    dash_args = (
        ["dash", "--goal-id", blank_goal_id, "generate", "--out", str(out_file)]
        if place_before
        else ["dash", "generate", "--goal-id", blank_goal_id, "--out", str(out_file)]
    )

    result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "json",
            *dash_args,
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert result == 1
    assert payload["ok"] is False
    assert payload["error_code"] == "invalid_goal_id"
    assert payload["write_performed"] is False
    assert not out_file.exists()

    # Omitting --goal-id keeps the fleet-wide default.
    fleet_out = tmp_path / "fleet.html"
    fleet_result = entrypoint_main(
        [
            "--registry", str(registry),
            "--runtime-root", str(runtime_root),
            "--format", "json",
            "dash", "generate", "--out", str(fleet_out),
        ]
    )
    fleet_payload = json.loads(capsys.readouterr().out)
    assert fleet_result == 0
    assert fleet_payload["ok"] is True
    assert fleet_payload["focus_goal_id"] is None
    assert fleet_payload["write_performed"] is True
    assert fleet_payload["projection"]["overview"]["goal_count"] == 2
    assert fleet_out.exists()


@pytest.mark.parametrize("blank_goal_id", ["", "   "])
@pytest.mark.parametrize(
    "dash_args",
    [
        ["dash", "--goal-id"],
        ["dash", "serve", "--goal-id"],
    ],
)
def test_serve_rejects_explicit_blank_goal_id_before_starting_server(
    tmp_path: Path,
    monkeypatch,
    capsys,
    blank_goal_id: str,
    dash_args: list[str],
):
    called = False

    def _fail_if_called(**_kwargs):
        nonlocal called
        called = True
        raise AssertionError("serve_dash must not be called for blank --goal-id")

    monkeypatch.setattr(dash, "serve_dash", _fail_if_called)

    result = entrypoint_main(
        [
            "--registry", str(tmp_path / "registry.json"),
            "--runtime-root", str(tmp_path / "runtime"),
            "--format", "json",
            *dash_args,
            blank_goal_id,
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert result == 1
    assert called is False
    assert payload["ok"] is False
    assert payload["error_code"] == "invalid_goal_id"


def test_serve_dash_rejects_blank_goal_id_before_binding_socket(
    tmp_path: Path,
    monkeypatch,
):
    from loopx import dash_server

    def _fail_bind(*_args, **_kwargs):
        raise AssertionError("DashHTTPServer must not bind for blank goal_id")

    monkeypatch.setattr(dash_server, "DashHTTPServer", _fail_bind)

    with pytest.raises(ValueError, match="non-empty goal id"):
        serve_dash(
            registry_path=tmp_path / "registry.json",
            runtime_root_override=str(tmp_path / "runtime"),
            host="127.0.0.1",
            port=0,
            goal_id="   ",
        )


def test_dash_serve_recommended_command_preserves_runtime_root_into_managed_core_and_standalone_fallback(
    tmp_path: Path,
    monkeypatch,
    capsys,
):
    import os
    import shlex
    import socket
    import subprocess
    import tempfile
    from types import SimpleNamespace
    from loopx.cli import build_parser
    from loopx.cli_commands import workbench as wb_cmd
    from loopx.cli_commands.support_control_chat import chat_server_options
    from loopx.cli_runtime import parse_cli_args, resolve_cli_registry
    from loopx.control_plane.runtime.node_probe import node_typescript_flags, probe_node
    from loopx.paths import effective_runtime_root

    monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    runtime_a = tmp_path / "runtime-a"
    runtime_b = tmp_path / "runtime-b"
    runtime_a.mkdir()
    runtime_b.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime_b),
                "goals": [],
            }
        ),
        encoding="utf-8",
    )

    empty_cwd = tmp_path / "empty-cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)

    # 1. Standalone loopx-core without `loopx workbench` falls back to static_export_command.
    monkeypatch.setattr(wb_cmd, "workbench_cli_is_available", lambda **_kw: False)
    assert (
        entrypoint_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_a),
                "--format",
                "json",
                "dash",
                "serve",
                "--goal-id",
                "sample-a",
            ]
        )
        == 1
    )
    standalone_payload = json.loads(capsys.readouterr().out)
    assert standalone_payload["workbench_cli_available"] is False
    assert standalone_payload["recommended_command"] == standalone_payload["static_export_command"]

    # 2. Full install propagates explicit `--runtime-root A` (overriding registry `common_runtime_root: B`)
    #    all the way through `recommended_command` -> `workbench.ts` -> spawned Core `chat` consumer.
    monkeypatch.setattr(wb_cmd, "workbench_cli_is_available", lambda **_kw: True)
    assert (
        entrypoint_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_a),
                "--format",
                "json",
                "dash",
                "serve",
                "--goal-id",
                "sample-a",
            ]
        )
        == 1
    )
    deprecation = json.loads(capsys.readouterr().out)
    assert deprecation["workbench_cli_available"] is True

    probe = probe_node()
    if not (probe.ready and probe.executable):
        pytest.skip("Node.js 24.21.0+ is required to exercise workbench.ts managed Core spawn")

    captured_requests: list[dict[str, object]] = []

    real_run = subprocess.run

    def capture_wb_request(cmd, **kwargs):
        if "input" not in kwargs:
            return real_run(cmd, **kwargs)
        captured_requests.append(json.loads(kwargs["input"]))
        return SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "state": "running"}))

    monkeypatch.setattr(wb_cmd.subprocess, "run", capture_wb_request)
    rec_tokens = shlex.split(deprecation["recommended_command"])
    assert rec_tokens[0] == "loopx"
    assert entrypoint_main(rec_tokens[1:]) == 0
    monkeypatch.setattr(wb_cmd.subprocess, "run", real_run)
    capsys.readouterr()
    assert len(captured_requests) == 1
    wb_request = dict(captured_requests[0])
    assert wb_request["registry"] == str(registry.resolve())
    assert wb_request["runtimeRoot"] == str(runtime_a.resolve())

    stub_app = tmp_path / "stub-wb-dash"
    (stub_app / "packages" / "daemon" / "dist").mkdir(parents=True)
    (stub_app / "packages" / "web" / "dist").mkdir(parents=True)
    (stub_app / "node_modules").mkdir(parents=True)
    (stub_app / "packages" / "daemon" / "package.json").write_text(
        '{"name": "stub-workbench-daemon", "type": "module"}\n',
        encoding="utf-8",
    )
    (stub_app / "packages" / "daemon" / "dist" / "index.js").write_text("export {};\n", encoding="utf-8")
    (stub_app / "packages" / "daemon" / "dist" / "workbench-lifecycle.js").write_text(
        "export const configuredOarSessionOwner = () => 'core';\n",
        encoding="utf-8",
    )
    (stub_app / "packages" / "daemon" / "dist" / "config.js").write_text(
        "export const adoptLegacyEnv = () => {};\n",
        encoding="utf-8",
    )
    (stub_app / "packages" / "web" / "dist" / "index.html").write_text("<!doctype html>\n", encoding="utf-8")

    captured_spawn = tmp_path / "dash-core-spawn.json"
    fake_python = tmp_path / "fake-python"
    fake_python.write_text(
        f"#!{probe.executable}\n"
        "const { writeFileSync } = require('node:fs');\n"
        f"writeFileSync({json.dumps(str(captured_spawn))}, JSON.stringify({{\n"
        "  argv: process.argv.slice(2),\n"
        "  loopx_registry: process.env.LOOPX_REGISTRY ?? null,\n"
        "}));\n"
        "process.exit(1);\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o700)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        unused_core_port = sock.getsockname()[1]

    repo_root = Path(__file__).resolve().parents[2]
    workbench_entry = repo_root / "loopx" / "control_plane" / "runtime" / "workbench.ts"
    short_tmp_root = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(dir=short_tmp_root, prefix="lxwb-") as short_state:
        wb_request.update(
            {
                "stateDir": short_state,
                "appDir": str(stub_app),
                "pythonExecutable": str(fake_python),
                "corePort": unused_core_port,
            }
        )
        proc = subprocess.run(
            [
                probe.executable,
                "--no-warnings",
                "--experimental-strip-types",
                *node_typescript_flags(),
                str(workbench_entry),
            ],
            input=json.dumps(wb_request),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    assert proc.returncode == 1
    assert captured_spawn.is_file(), proc.stdout + proc.stderr
    spawn_data = json.loads(captured_spawn.read_text(encoding="utf-8"))
    cli_argv = list(spawn_data["argv"])[2:]

    if spawn_data["loopx_registry"] is not None:
        monkeypatch.setenv("LOOPX_REGISTRY", str(spawn_data["loopx_registry"]))
    else:
        monkeypatch.delenv("LOOPX_REGISTRY", raising=False)
    parsed_args = parse_cli_args(build_parser(), cli_argv)
    resolved_reg, _ = resolve_cli_registry(parsed_args, cli_argv)
    chat_opts = chat_server_options(parsed_args, registry_path=resolved_reg)
    assert Path(chat_opts["registry_path"]).resolve() == registry.resolve()
    assert chat_opts["runtime_root_override"] == str(runtime_a.resolve())
    assert os.path.samefile(
        effective_runtime_root(chat_opts["registry_path"], chat_opts["runtime_root_override"]),
        runtime_a,
    )
