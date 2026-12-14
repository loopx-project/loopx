"""Fail-closed `--goal-id` validation and normalization across `loopx quota` CLI."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)

import loopx.cli_commands.quota as quota_command_module
from loopx.cli_commands.quota import handle_quota_command
from loopx.cli_commands.quota_failure_report import should_log_quota
from loopx.cli_commands.quota_request import (
    normalize_quota_goal_id,
    validate_quota_command_request,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.quota.error_codes import QuotaCommandValidationError
from loopx.control_plane.testing.canary_harness import (
    run_json_cli_result,
    write_fixture_registry,
)


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    yield
    assert restart_effect_runtime()["status"] in {"stopped", "not_running"}


def _print_collector(out: list[str], *, markdown: bool = False):
    def print_payload(payload, fmt, renderer):  # noqa: ANN001
        if markdown or fmt == "markdown":
            out.append(renderer(payload))
        else:
            out.append(json.dumps(payload))

    return print_payload


@pytest.mark.parametrize("command", ["status", "plan"])
def test_normalize_quota_goal_id_allows_omitted_scope_on_status_and_plan(
    command: str,
) -> None:
    assert normalize_quota_goal_id(None, command=command) is None


@pytest.mark.parametrize(
    "command",
    [
        "should-run",
        "monitor-poll",
        "spend-slot",
        "void-slot",
        "scheduler-ack",
        "scheduler-ack-current",
        "scheduler-fail-current",
    ],
)
@pytest.mark.parametrize("bad_goal_id", [None, "", "   ", "\t\n"])
def test_normalize_quota_goal_id_rejects_missing_or_blank_on_goal_scoped_commands(
    command: str,
    bad_goal_id: str | None,
) -> None:
    with pytest.raises(QuotaCommandValidationError, match="requires --goal-id"):
        normalize_quota_goal_id(bad_goal_id, command=command)


@pytest.mark.parametrize("command", ["status", "plan"])
@pytest.mark.parametrize("blank_goal_id", ["", "   ", "\t"])
def test_normalize_quota_goal_id_rejects_explicit_blank_on_status_and_plan(
    command: str,
    blank_goal_id: str,
) -> None:
    with pytest.raises(QuotaCommandValidationError, match="goal id is required"):
        normalize_quota_goal_id(blank_goal_id, command=command)


@pytest.mark.parametrize("command", ["status", "plan", "should-run", "spend-slot"])
@pytest.mark.parametrize(
    "bad_goal_id",
    [".", "..", "../escape", "a/b", "a\\b", "/abs/path"],
)
def test_normalize_quota_goal_id_rejects_path_traversal(
    command: str,
    bad_goal_id: str,
) -> None:
    with pytest.raises(QuotaCommandValidationError, match="single path segment"):
        normalize_quota_goal_id(bad_goal_id, command=command)


@pytest.mark.parametrize("bad_goal_id", ["bad\x00id", "bad\nid", "bad\rid", "bad\x7fid"])
def test_normalize_quota_goal_id_rejects_control_characters(bad_goal_id: str) -> None:
    with pytest.raises(QuotaCommandValidationError, match="control characters"):
        normalize_quota_goal_id(bad_goal_id, command="should-run")


def test_validate_quota_command_request_trims_valid_padded_goal_id() -> None:
    args = argparse.Namespace(quota_command="should-run", goal_id="  demo-goal  ")
    validate_quota_command_request(args)
    assert args.goal_id == "demo-goal"


def test_should_log_quota_skips_invalid_goal_id_validation_failures() -> None:
    assert should_log_quota(
        "should-run",
        {
            "ok": False,
            "goal_id": "valid-goal",
            "error_code": "QUOTA_VALIDATION_FAILED",
        },
    ) is True
    for bad_goal_id in (None, "", "   ", "../escape", "bad\x00id"):
        assert should_log_quota(
            "should-run",
            {
                "ok": False,
                "goal_id": bad_goal_id,
                "error_code": "QUOTA_VALIDATION_FAILED",
            },
        ) is False


@pytest.mark.parametrize(
    "command",
    ["status", "plan", "should-run", "monitor-poll", "spend-slot", "void-slot", "scheduler-ack"],
)
@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape", "/abs/path", "bad\x00id"])
def test_handle_quota_command_rejects_invalid_goal_id_before_collection_or_rollout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    bad_goal_id: str,
) -> None:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text("{}", encoding="utf-8")

    def _forbid_collection(*_args, **_kwargs):
        raise AssertionError("status collection must not run for invalid --goal-id")

    def _forbid_rollout(*_args, **_kwargs):
        raise AssertionError("rollout event log must not run for invalid --goal-id")

    monkeypatch.setattr(quota_command_module, "collect_status", _forbid_collection)
    args = argparse.Namespace(
        quota_command=command,
        goal_id=bad_goal_id,
        agent_id="worker" if command == "scheduler-ack" else None,
        void_generated_at="2026-12-14T00:00:00Z" if command == "void-slot" else None,
        format="json",
    )
    out: list[str] = []
    rc = handle_quota_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
        print_payload=_print_collector(out),
        append_cli_rollout_event=_forbid_rollout,
    )
    assert rc == 1
    payload = json.loads(out[-1])
    assert payload["ok"] is False
    assert payload["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert "rollout_event_log_error" not in payload
    if command in {"status", "plan"}:
        assert payload["summary"]["registered_goals"] == 0
        assert payload["error"]
        assert payload["reason"] == payload["error"]
    else:
        assert payload["state"] == "blocked_validation"
        assert payload["status"] == "quota_validation_failed"
        assert payload["decision"] == "skip"
        assert payload["should_run"] is False


@pytest.fixture
def routed_goal_env(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "---\nstatus: active\nwaiting_on: codex\n---\n# Active Goal\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    source_registry = project / ".loopx" / "registry.json"
    source_runtime = tmp_path / "source-runtime"
    write_fixture_registry(
        project=project,
        runtime_root=source_runtime,
        registry_path=source_registry,
        goal_id="selected",
        domain="engineering",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state),
        registered_agents=["worker"],
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="selected", todos=[], handoff_mode="soft_claim"
    )
    initialize_canonical_authority(
        source_runtime, "selected", projection, state_path=state, provider="sqlite"
    )

    global_registry = tmp_path / "registry.global.json"
    global_runtime = tmp_path / "global-runtime"
    global_doc = json.loads(source_registry.read_text(encoding="utf-8"))
    global_doc["registry_role"] = "global-local"
    global_doc["common_runtime_root"] = str(global_runtime)
    global_doc["goals"][0]["source_registry"] = str(source_registry)
    global_registry.write_text(json.dumps(global_doc), encoding="utf-8")
    return global_registry, source_registry, source_runtime


@pytest.mark.parametrize("mode", ["status", "plan"])
@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape"])
def test_real_cli_status_and_plan_do_not_widen_or_crash_on_invalid_goal_id(
    routed_goal_env: tuple[Path, Path, Path],
    mode: str,
    bad_goal_id: str,
) -> None:
    global_registry, _source_registry, _source_runtime = routed_goal_env
    rc, payload = run_json_cli_result(
        "quota",
        mode,
        "--goal-id",
        bad_goal_id,
        registry_path=global_registry,
    )
    assert rc == 1, payload
    assert payload["ok"] is False
    assert payload["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert payload["summary"]["registered_goals"] == 0
    assert payload["groups"] == {}


@pytest.mark.parametrize(
    "argv",
    [
        ("quota", "should-run", "--goal-id", "   "),
        ("quota", "should-run", "--goal-id", "../escape"),
        ("quota", "monitor-poll", "--goal-id", "../escape"),
        ("quota", "spend-slot", "--goal-id", "../escape"),
        ("quota", "void-slot", "--goal-id", "../escape", "--void-generated-at", "2026-12-14T00:00:00Z"),
        ("quota", "scheduler-ack", "--goal-id", "../escape", "--agent-id", "worker"),
    ],
)
def test_real_cli_goal_scoped_quota_commands_fail_closed_with_validation_error(
    routed_goal_env: tuple[Path, Path, Path],
    argv: tuple[str, ...],
) -> None:
    global_registry, _source_registry, _source_runtime = routed_goal_env
    rc, payload = run_json_cli_result(*argv, registry_path=global_registry)
    assert rc == 1, payload
    assert payload["ok"] is False
    assert payload["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert payload["state"] == "blocked_validation"
    assert payload["status"] == "quota_validation_failed"
    assert "rollout_event_log_error" not in payload


def test_real_cli_omitted_goal_id_preserves_registry_scope_and_padded_goal_id_routes(
    routed_goal_env: tuple[Path, Path, Path],
) -> None:
    global_registry, source_registry, source_runtime = routed_goal_env

    # Omitted --goal-id still inspects the full registry on status/plan.
    rc_all, payload_all = run_json_cli_result(
        "quota", "status", registry_path=source_registry
    )
    assert rc_all == 0, payload_all
    assert "goal_filter" not in payload_all
    assert payload_all["summary"]["registered_goals"] == 1

    # Padded valid --goal-id trims cleanly and routes through source_registry.
    rc_status, payload_status = run_json_cli_result(
        "quota", "status", "--goal-id", "  selected  ", registry_path=global_registry
    )
    assert rc_status == 0, payload_status
    assert payload_status["goal_filter"] == "selected"
    assert Path(payload_status["runtime_root"]).resolve() == source_runtime.resolve()

    rc_guard, payload_guard = run_json_cli_result(
        "quota",
        "should-run",
        "--dry-run",
        "--context-delivery",
        "off",
        "--goal-id",
        "  selected  ",
        registry_path=global_registry,
    )
    assert rc_guard == 0, payload_guard
    assert payload_guard["goal_id"] == "selected"


def test_real_cli_markdown_validation_error_surfaces_reason(
    routed_goal_env: tuple[Path, Path, Path],
) -> None:
    global_registry, _source_registry, _source_runtime = routed_goal_env
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--format",
            "markdown",
            "--registry",
            str(global_registry),
            "quota",
            "status",
            "--goal-id",
            "../escape",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "goal id must be a single path segment" in proc.stdout
