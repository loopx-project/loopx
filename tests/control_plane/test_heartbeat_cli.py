"""Heartbeat CLI routing preserves the public grammar, context and recovery."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from test_cli_entrypoint import run_cli_batch, run_cli_main, run_isolated_script, write_command_fixture


PARSER_CASES = [
    (["heartbeat-prompt", "--help"], 0),
    (["--format=json", "heartbeat-prompt", "--help"], 0),
    (["heartbeat-prompt"], 2),
    (["heartbeat-prompt", "--goal-id"], 2),
    (["heartbeat-prompt", "--goal", "fixture"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--unknown"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--turn-envelope", "--complete-turn"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--full", "--thin"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--runtime-profile=unknown"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--context-delivery=invalid"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--codex-context-dir=a", "--codex-context-root=b"], 2),
    (["heartbeat-prompt", "--goal-id=fixture", "--format=invalid"], 2),
    (["--format=invalid", "heartbeat-prompt", "--help"], 2),
]


def test_heartbeat_parser_and_full_diagnostics_match():
    cases = [args for args, _ in PARSER_CASES]
    full = run_cli_batch("loopx.cli", cases)
    entry = run_cli_batch("loopx.entrypoint", cases)
    assert [row["returncode"] for row in full] == [code for _, code in PARSER_CASES]
    assert entry == full


def heartbeat_args(registry: Path, runtime: Path) -> list[str]:
    return ["--registry", str(registry), "--runtime-root", str(runtime),
            "heartbeat-prompt", "--goal-id=perf-goal", "--agent-id=perf-agent"]


@pytest.mark.parametrize("global_format,local_format", [("json", None), ("markdown", None), ("markdown", "json")])
def test_heartbeat_output_and_format_precedence(tmp_path, global_format, local_format):
    registry, runtime = write_command_fixture(tmp_path)
    base = ["--format", global_format, *heartbeat_args(registry, runtime), "--codex-app"]
    if local_format:
        base += ["--format", local_format]
    cases = [base + mode for mode in ([], ["--thin"], ["--brief"], ["--compact"], ["--full"], ["--bootstrap"])]
    full = run_cli_batch("loopx.cli", cases)
    entry = run_cli_batch("loopx.entrypoint", cases)
    assert entry == full
    assert all(row["returncode"] == 0 for row in entry)
    if (local_format or global_format) == "json":
        for row in entry:
            payload = json.loads(row["stdout"])
            assert payload["ok"] is True
            assert payload["agent_id"] == "perf-agent"
            assert "--registry" in payload["task_body"]
            assert str(registry) in payload["task_body"]
            assert "--runtime-root" in payload["task_body"]


def test_generator_json_keeps_the_selected_route_and_lossless_mode_variants(tmp_path):
    registry, runtime = write_command_fixture(tmp_path)
    state = str(tmp_path / "owner's state --compact 目标.md")
    args = ["--format=json", *heartbeat_args(registry, runtime), "--active-state", state]
    rows = run_cli_batch("loopx.entrypoint", [
        args + ["--compact"], args + ["--full"], args + ["--brief"],
        args + ["--compact", "--context-delivery=off"],
        args + ["--full", "--agent-scope", "try heartbeat-prompt --full first"],
        args + ["--compact", "--agent-id=unregistered"],
    ])
    compact, full, brief, disabled, ambiguous, error = [json.loads(row["stdout"]) for row in rows]
    commands = {"full": "expanded_prompt_command", "compact": "compact_prompt_command",
                "brief": "brief_prompt_command", "thin": "thin_prompt_command"}
    for mode, packet in (("compact", compact), ("full", full), ("brief", brief)):
        assert packet["ok"] and packet["active_state"] == state
        assert packet["active_state_source"] == "explicit" and "resolved_active_state" not in packet
        assert packet["interface_budget"]["char_count"] == len(packet["task_body"])
        for field in ("quota_guard_command", "quota_spend_command", "refresh_state_command",
                      "progress_refresh_state_command", commands[mode]):
            assert str(registry) in packet[field] and str(runtime) in packet[field]
        if mode == "brief":
            continue
        selected = packet[commands[mode]]
        assert set(packet["prompt_variants"]) == commands.keys() - {mode}
        for other, suffix in packet["prompt_variants"].items():
            assert commands[other] not in packet
            command = selected.replace(f"heartbeat-prompt --{mode}", f"heartbeat-prompt --{other}", 1) + suffix
            if other == "thin":
                assert command == disabled["thin_prompt_command"].replace("--context-delivery off", "--context-delivery auto")
            else:
                assert command == {"compact": compact, "full": full, "brief": brief}[other][commands[other]]
    assert "thin" not in disabled["prompt_variants"]
    assert "--context-delivery off" in disabled["thin_prompt_command"]
    assert "prompt_variants" not in ambiguous and all(ambiguous.get(key) for key in commands.values())
    assert not error["ok"] and all(error.get(key) for key in commands.values())


def test_heartbeat_semantic_errors_keep_recovery_and_exit_status(tmp_path):
    registry, runtime = write_command_fixture(tmp_path)
    base = ["--format=json", *heartbeat_args(registry, runtime)]
    cases = [base + options for options in (
        ["--codex-app", "--trae_app"],
        ["--codex-app", "--runtime-profile=codex_app_heartbeat"],
        ["--runtime-profile=codex_app_heartbeat", "--host-surface=codex_app"],
        ["--agent-id=unregistered"],
        ["--goal-id=missing"],
        ["--context-delivery=on", "--trae_app"],
        ["--decision-handoff-socket=missing"],
    )]
    full = run_cli_batch("loopx.cli", cases)
    entry = run_cli_batch("loopx.entrypoint", cases)
    assert entry == full
    assert all(row["returncode"] == 1 for row in entry)
    for row in entry:
        payload = json.loads(row["stdout"])
        assert payload["ok"] is False
        assert payload.get("error") or payload.get("task_body")


def test_heartbeat_explicit_missing_registry_retains_fallback_contract(tmp_path):
    registry, runtime = write_command_fixture(tmp_path)
    # Explicitly missing registry and an absent Goal have different recovery;
    # compare both without supplying a real user's global registry.
    cases = [["--format=json", *heartbeat_args(registry.with_name("absent.json"), runtime)],
             ["--format=json", *heartbeat_args(registry, runtime), "--goal-id=absent"]]
    assert run_cli_batch("loopx.entrypoint", cases) == run_cli_batch("loopx.cli", cases)
    assert not registry.with_name("absent.json").exists()


def test_heartbeat_read_only_prompt_respects_explicit_node_with_empty_path(tmp_path):
    from loopx.control_plane.runtime.node_probe import resolve_node_executable

    registry, runtime = write_command_fixture(tmp_path)
    args = ["--format=json", *heartbeat_args(registry, runtime), "--codex-app", "--context-delivery=off"]
    node = resolve_node_executable()
    assert node
    # Empty PATH alone still allows the Python scripts directory. Pin both
    # cases so neither depends on another installation or a warm renderer.
    for binary, expected in ((node, 0), (str(tmp_path / "missing-node"), 1)):
        env = {"PATH": str(tmp_path / "no-executables"), "LOOPX_NODE_BIN": binary}
        full = run_cli_main("loopx.cli", args, environment=env)
        entry = run_cli_main("loopx.entrypoint", args, environment=env)
        assert (entry.returncode, entry.stdout, entry.stderr) == (full.returncode, full.stdout, full.stderr)
        assert entry.returncode == expected, entry.stderr
        payload = json.loads(entry.stdout)
        assert payload["schema_version"] == "heartbeat_agent_input_v1"
        if expected == 0:
            assert payload["ok"] is True and "--context-delivery off" in payload["task_body"]
        else:
            assert payload["ok"] is False and "Node.js" in payload["error"]
            assert "task_body" not in payload


@pytest.mark.parametrize("mode", ["help", "thin", "bootstrap"])
def test_cold_heartbeat_avoids_unrelated_modules_and_external_io(tmp_path, mode):
    registry, runtime = write_command_fixture(tmp_path)
    args = (["heartbeat-prompt", "--help"] if mode == "help" else
            ["--format=json", *heartbeat_args(registry, runtime), "--codex-app",
             "--context-delivery=off", "--" + mode])
    # #10912 moved even thin task-body rendering to the local TS owner.
    # Account for that exact cold transport and reject every other process,
    # including retries, extra probes, shells and all network activity.
    local_processes = []
    if mode != "help":
        from loopx.control_plane.effect_runtime import _runtime_fingerprint
        from loopx.control_plane.runtime.node_probe import node_typescript_flags, resolve_node_executable

        node = resolve_node_executable()
        entry = Path(__file__).resolve().parents[2] / "loopx/control_plane/effect_runtime_stdio.ts"
        local_processes = [
            [node, "--version"],
            [node, "--no-warnings", "--experimental-strip-types", *node_typescript_flags(), str(entry),
             _runtime_fingerprint()],
        ]
    script = f"""
import contextlib
import io
import json
import sys

events = []
expected = {local_processes!r}
def audit(event, args):
    if event == "subprocess.Popen" and expected and args[0] == expected[0][0] and args[1] == expected[0]:
        expected.pop(0)
        return
    if event in {{"subprocess.Popen", "os.system", "os.posix_spawn"}} or event.startswith("socket."):
        events.append(event)
        raise AssertionError("unexpected external IO: " + event)
sys.addaudithook(audit)

from loopx.entrypoint import main
output = io.StringIO()
with contextlib.redirect_stdout(output):
    try:
        code = main({args!r})
    except SystemExit as exc:
        code = exc.code
assert code == 0, output.getvalue()
assert not events, events
assert not expected, "the cold local renderer was not exercised"
if {mode!r} != "help":
    assert json.loads(output.getvalue())["ok"] is True
for module in ("loopx.cli", "loopx.cli_commands.support_control", "loopx.chat.server",
               "loopx.dashboard_launcher", "loopx.status_server"):
    assert module not in sys.modules, "unexpected module import: " + module
if {mode!r} == "help":
    assert "loopx.cli_commands.support_control_heartbeat" not in sys.modules
"""
    # The no-evidence fixture must not inherit an authenticated host's
    # auto-detected poll path. Capability memory tests cover that real path.
    result = run_isolated_script(script, environment={
        "LOOPX_USAGE_PING": "0", "LOOPX_AUTO_CAPABILITY_PROBE": "0", "LOOPX_EFFECT_RUNTIME_TRANSPORT": "stdio",
    })
    assert result.returncode == 0, result.stderr
