"""Regression tests for Goal Channel operation and runtime CLI validation."""

from __future__ import annotations

from argparse import Namespace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx.cli_commands import goal_channel_operation, goal_channel_runtime
from loopx.cli_commands.goal_channel_operation import (
    GoalChannelOperationContext,
    _prepare_goal_channel_operation,
    run_goal_channel_operation,
)
from loopx.control_plane.goals import botmux_binding_store
from loopx.control_plane.goals.botmux_binding_store import (
    BOTMUX_RUNTIME_BINDING_SCHEMA_VERSION,
    read_botmux_runtime_binding,
)


def _write_project_registry(tmp_path: Path, goal_id: str = "goal-cli-validation") -> Path:
    registry_path = tmp_path / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    state_path = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_path.write_text("# Active Goal\n", encoding="utf-8")
    registry_path.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(tmp_path),
                        "state_file": str(state_path),
                        "coordination": {
                            "registered_agents": ["agent-1"],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return registry_path


def _run_entrypoint(
    registry_path: Path,
    extra_args: list[str],
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(registry_path.parent / "runtime"),
            "--format",
            "json",
            *extra_args,
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=15,
        env=env,
    )


def _valid_binding_payload(goal_id: str = "goal-cli-validation") -> dict[str, Any]:
    return {
        "schema_version": BOTMUX_RUNTIME_BINDING_SCHEMA_VERSION,
        "bindings": {
            goal_id: {
                "goal_id": goal_id,
                "provider": "botmux",
                "enabled": True,
                "endpoint": "http://127.0.0.1:7891",
                "bot_id": "bot-fixture",
                "chat_id": "chat-fixture",
                "token_env": "BOTMUX_DASHBOARD_TOKEN",
            }
        },
    }


def _valid_operation_request() -> dict[str, Any]:
    payload = {"symbol": "SYNTH-TEST", "side": "buy", "quantity": "1.00"}
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {
        "schema_version": "loopx_operation_request_v0",
        "domain": "validation",
        "operation_kind": "fixture.submit",
        "operation_schema": "fixture_submit_v0",
        "payload_ref": "fixture:cli-validation",
        "payload": payload,
        "payload_digest": digest,
        "projection": {
            "schema_version": "loopx_operation_projection_v0",
            "title": "Synthetic validation fixture",
            "subtitle": "Synthetic fixture · no live call",
            "focus": "SYNTH-TEST",
            "fields": [{"label": "Action", "value": "Dry-run preview"}],
            "warning": "Synthetic test payload only.",
            "simulated": True,
        },
        "destination_account_ref": "account:synthetic-fixture",
        "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
        "authorized_principals": ["lark:ou_synthetic_operator"],
        "executor": {
            "extension_id": "synthetic.validation",
            "protocol": "loopx_operation_v0",
            "permission": "operation:simulate",
            "revision": "validation-v0",
        },
    }


# ---------------------------------------------------------------------------
# goal-channel runtime & botmux_binding_store validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("operation", ["setup", "doctor", "trigger", "status", "disable"])
@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        "~loopx-missing-user-xyz/binding.json",
    ],
)
def test_runtime_cli_rejects_blank_and_unknown_tilde_binding_path(
    tmp_path: Path,
    operation: str,
    bad_path: str,
) -> None:
    registry_path = _write_project_registry(tmp_path)
    # Create a valid default binding file to prove explicit blank does NOT fall back.
    default_binding = registry_path.parent / "goal-channel-runtime.json"
    default_binding.write_text(json.dumps(_valid_binding_payload()), encoding="utf-8")

    argv = [
        "goal-channel",
        "runtime",
        operation,
        "--goal-id",
        "goal-cli-validation",
        "--runtime-binding-path",
        bad_path,
    ]
    if operation == "setup":
        argv += ["--bot-id", "bot-fixture", "--chat-id", "chat-fixture"]

    result = _run_entrypoint(registry_path, argv)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    payload = json.loads(result.stdout)
    assert payload["schema_version"] == "loopx_goal_channel_runtime_operation_v0"
    assert payload["ok"] is False
    assert payload["operation"] == f"runtime_{operation}"
    assert payload["blocker"] == "invalid_configuration"
    assert payload["external_write_performed"] is False
    assert str(tmp_path) not in result.stdout


@pytest.mark.parametrize("operation", ["setup", "doctor", "trigger", "status", "disable"])
def test_runtime_cli_rejects_directory_binding_path_without_traceback(
    tmp_path: Path,
    operation: str,
) -> None:
    registry_path = _write_project_registry(tmp_path)
    binding_dir = tmp_path / "binding-dir"
    binding_dir.mkdir()

    argv = [
        "goal-channel",
        "runtime",
        operation,
        "--goal-id",
        "goal-cli-validation",
        "--runtime-binding-path",
        str(binding_dir),
    ]
    if operation == "setup":
        argv += ["--bot-id", "bot-fixture", "--chat-id", "chat-fixture"]

    result = _run_entrypoint(registry_path, argv)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["blocker"] == "invalid_configuration"
    assert payload["external_write_performed"] is False
    assert not (tmp_path / "binding-dir.lock").exists()
    assert str(tmp_path) not in result.stdout


def test_runtime_cli_rejects_broken_symlink_parent_file_and_corrupt_binding(
    tmp_path: Path,
) -> None:
    registry_path = _write_project_registry(tmp_path)

    broken_link = tmp_path / "broken-binding.json"
    broken_link.symlink_to(tmp_path / "does-not-exist.json")
    for op in ("doctor", "status", "disable"):
        res = _run_entrypoint(
            registry_path,
            [
                "goal-channel",
                "runtime",
                op,
                "--goal-id",
                "goal-cli-validation",
                "--runtime-binding-path",
                str(broken_link),
            ],
        )
        assert res.returncode == 1
        assert "Traceback" not in res.stderr
        assert json.loads(res.stdout)["blocker"] == "invalid_configuration"

    regular_parent = tmp_path / "not-a-dir"
    regular_parent.write_text("x", encoding="utf-8")
    res_parent = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "runtime",
            "status",
            "--goal-id",
            "goal-cli-validation",
            "--runtime-binding-path",
            str(regular_parent / "binding.json"),
        ],
    )
    assert res_parent.returncode == 1
    assert "Traceback" not in res_parent.stderr
    assert json.loads(res_parent.stdout)["blocker"] == "invalid_configuration"

    invalid_utf8 = tmp_path / "bad-utf8.json"
    invalid_utf8.write_bytes(b"\xff\xfe\xfd")
    res_utf8 = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "runtime",
            "status",
            "--goal-id",
            "goal-cli-validation",
            "--runtime-binding-path",
            str(invalid_utf8),
        ],
    )
    assert res_utf8.returncode == 1
    assert "Traceback" not in res_utf8.stderr
    assert json.loads(res_utf8.stdout)["blocker"] == "invalid_configuration"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX mkfifo required")
def test_runtime_binding_rejects_posix_fifo_without_blocking(tmp_path: Path) -> None:
    registry_path = _write_project_registry(tmp_path)
    fifo_path = tmp_path / "binding.fifo"
    os.mkfifo(fifo_path)

    with pytest.raises(ValueError, match="regular file"):
        read_botmux_runtime_binding(fifo_path)

    res = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "runtime",
            "status",
            "--goal-id",
            "goal-cli-validation",
            "--runtime-binding-path",
            str(fifo_path),
        ],
    )
    assert res.returncode == 1
    assert "Traceback" not in res.stderr
    assert json.loads(res.stdout)["blocker"] == "invalid_configuration"


def test_botmux_binding_store_rejects_oversized_and_nul_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    binding_path = tmp_path / "binding.json"
    binding_path.write_text(json.dumps(_valid_binding_payload()), encoding="utf-8")
    monkeypatch.setattr(botmux_binding_store, "_MAX_BINDING_BYTES", 32)
    with pytest.raises(ValueError, match="maximum allowed size"):
        read_botmux_runtime_binding(binding_path)

    with pytest.raises(ValueError, match="invalid"):
        read_botmux_runtime_binding(Path("bad\x00path.json"))


def test_runtime_trigger_rejects_explicit_blank_instruction_and_turn_key(
    tmp_path: Path,
) -> None:
    registry_path = _write_project_registry(tmp_path)
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    binding_path = registry_path.parent / "goal-channel-runtime.json"
    binding_path.write_text(json.dumps(_valid_binding_payload()), encoding="utf-8")

    for kwargs in (
        {"instruction": "", "turn_key": None},
        {"instruction": "   ", "turn_key": None},
        {"instruction": "valid\x00text", "turn_key": None},
        {"instruction": None, "turn_key": ""},
        {"instruction": None, "turn_key": "   "},
        {"instruction": None, "turn_key": "rev\x07bad"},
    ):
        args = Namespace(
            goal_channel_runtime_command="trigger",
            goal_id="goal-cli-validation",
            runtime_binding_path=str(binding_path),
            execute=False,
            **kwargs,
        )
        payload = goal_channel_runtime.run_goal_channel_runtime(
            args,
            registry=registry,
            registry_path=registry_path,
        )
        assert payload["ok"] is False
        assert payload["blocker"] == "invalid_configuration"
        assert payload["external_write_performed"] is False


def test_runtime_binding_positive_controls_tilde_and_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    real_binding = fake_home / "botmux-binding.json"
    real_binding.write_text(json.dumps(_valid_binding_payload()), encoding="utf-8")
    symlink_binding = tmp_path / "link-binding.json"
    symlink_binding.symlink_to(real_binding)

    loaded_tilde = read_botmux_runtime_binding(Path("~/botmux-binding.json"))
    assert loaded_tilde["schema_version"] == BOTMUX_RUNTIME_BINDING_SCHEMA_VERSION
    bindings = loaded_tilde["bindings"]
    assert isinstance(bindings, dict)
    assert "goal-cli-validation" in bindings

    loaded_link = read_botmux_runtime_binding(symlink_binding)
    assert loaded_link == loaded_tilde

    registry_path = _write_project_registry(tmp_path)
    env = dict(os.environ)
    env["HOME"] = str(fake_home)
    env["USERPROFILE"] = str(fake_home)
    res = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "runtime",
            "disable",
            "--goal-id",
            "goal-cli-validation",
            "--runtime-binding-path",
            "~/botmux-binding.json",
        ],
        env=env,
    )
    assert res.returncode == 0
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "preview_ready"


# ---------------------------------------------------------------------------
# goal-channel operation CLI validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_outcome",
    [
        "",
        "   ",
        "~loopx-missing-user-xyz/outcome.json",
    ],
)
def test_report_operation_cli_rejects_invalid_outcome_json_without_traceback(
    tmp_path: Path,
    bad_outcome: str,
) -> None:
    registry_path = _write_project_registry(tmp_path)
    result = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "report-operation",
            "--goal-id",
            "goal-cli-validation",
            "--agent-id",
            "agent-1",
            "--proposal-id",
            "prop-1",
            "--host-surface",
            "codex-app",
            "--thread-id",
            "thread-1",
            "--outcome-json",
            bad_outcome,
        ],
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["operation"] == "report_operation"
    assert payload["blocker"] == "invalid_configuration"
    assert payload["external_write_performed"] is False
    assert str(tmp_path) not in result.stdout


def test_report_operation_valid_path_still_hits_actor_gate_without_reading_file(
    tmp_path: Path,
) -> None:
    registry_path = _write_project_registry(tmp_path)
    # Non-existent outcome file should still hit the TS actor gate before any file read.
    result = _run_entrypoint(
        registry_path,
        [
            "goal-channel",
            "report-operation",
            "--goal-id",
            "goal-cli-validation",
            "--agent-id",
            "agent-1",
            "--proposal-id",
            "prop-1",
            "--host-surface",
            "codex-app",
            "--thread-id",
            "thread-1",
            "--outcome-json",
            str(tmp_path / "never-read-outcome.json"),
        ],
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["blocker"] != "invalid_configuration"
    assert payload["details"]["execution_allowed"] is False


def _operation_context(tmp_path: Path) -> GoalChannelOperationContext:
    registry_path = _write_project_registry(tmp_path)
    runtime_root = tmp_path / ".loopx" / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    return GoalChannelOperationContext(
        invoked_runtime_root=runtime_root,
        source_registry_path=registry_path,
        source_runtime_root=runtime_root,
        binding_path=tmp_path / ".loopx" / "goal-channel.json",
    )


def test_prepare_operation_rejects_bad_request_paths_as_invalid_configuration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _operation_context(tmp_path)
    req_dir = tmp_path / "req-dir"
    req_dir.mkdir()
    broken_link = tmp_path / "broken-req.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe")
    bad_json = tmp_path / "bad-json.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    list_json = tmp_path / "list.json"
    list_json.write_text("[]", encoding="utf-8")

    cases = [
        "",
        "   ",
        "bad\x00req.json",
        "~loopx-missing-user-xyz/req.json",
        str(tmp_path / "missing-req.json"),
        str(req_dir),
        str(broken_link),
        str(bad_utf8),
        str(bad_json),
        str(list_json),
    ]
    for bad_req in cases:
        args = Namespace(
            goal_channel_command="prepare-operation",
            goal_id="goal-cli-validation",
            agent_id="agent-1",
            summary="Synthetic preview",
            idempotency_key="idem-1",
            request_json=bad_req,
            execute=False,
            target_path=None,
        )
        payload = run_goal_channel_operation(args, context=ctx)
        assert payload is not None
        assert payload["ok"] is False
        assert payload["blocker"] == "invalid_configuration", f"failed for {bad_req!r}: {payload}"
        assert str(tmp_path) not in json.dumps(payload)

    # Oversized request JSON fails closed with invalid_configuration.
    valid_req = tmp_path / "big.json"
    valid_req.write_text(json.dumps(_valid_operation_request()), encoding="utf-8")
    monkeypatch.setattr(goal_channel_operation, "_MAX_OPERATION_JSON_BYTES", 32)
    args = Namespace(
        goal_channel_command="prepare-operation",
        goal_id="goal-cli-validation",
        agent_id="agent-1",
        summary="Synthetic preview",
        idempotency_key="idem-1",
        request_json=str(valid_req),
        execute=False,
        target_path=None,
    )
    payload = run_goal_channel_operation(args, context=ctx)
    assert payload is not None
    assert payload["ok"] is False
    assert payload["blocker"] == "invalid_configuration"
    assert "maximum allowed size" in payload["details"]["validation_reason"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX mkfifo required")
def test_prepare_and_deliver_operation_reject_posix_fifo_without_blocking(
    tmp_path: Path,
) -> None:
    ctx = _operation_context(tmp_path)
    req_fifo = tmp_path / "req.fifo"
    os.mkfifo(req_fifo)

    args = Namespace(
        goal_channel_command="prepare-operation",
        goal_id="goal-cli-validation",
        agent_id="agent-1",
        summary="Synthetic preview",
        idempotency_key="idem-fifo",
        request_json=str(req_fifo),
        execute=False,
        target_path=None,
    )
    payload = run_goal_channel_operation(args, context=ctx)
    assert payload is not None
    assert payload["ok"] is False
    assert payload["blocker"] == "invalid_configuration"
    assert "regular file" in payload["details"]["validation_reason"]

    target_fifo = tmp_path / "targets.fifo"
    os.mkfifo(target_fifo)
    deliver_args = Namespace(
        goal_channel_command="deliver-operation",
        goal_id="goal-cli-validation",
        proposal_id="prop-1",
        execute=False,
        target_path=str(target_fifo),
    )
    deliver_payload = run_goal_channel_operation(deliver_args, context=ctx)
    assert deliver_payload is not None
    assert deliver_payload["ok"] is False
    assert deliver_payload["blocker"] == "invalid_configuration"
    assert "regular file" in deliver_payload["details"]["validation_reason"]


def test_operation_rejects_blank_identifiers_and_bad_target_path(
    tmp_path: Path,
) -> None:
    ctx = _operation_context(tmp_path)

    # Unknown ~user in --target-path on deliver-operation
    deliver_tilde = Namespace(
        goal_channel_command="deliver-operation",
        goal_id="goal-cli-validation",
        proposal_id="prop-1",
        execute=False,
        target_path="~loopx-missing-user-xyz/targets.json",
    )
    payload = run_goal_channel_operation(deliver_tilde, context=ctx)
    assert payload is not None
    assert payload["ok"] is False
    assert payload["blocker"] == "invalid_configuration"
    assert "home directory" in payload["details"]["validation_reason"]

    # Blank --target-path "" on deliver-operation
    deliver_blank_target = Namespace(
        goal_channel_command="deliver-operation",
        goal_id="goal-cli-validation",
        proposal_id="prop-1",
        execute=False,
        target_path="   ",
    )
    payload2 = run_goal_channel_operation(deliver_blank_target, context=ctx)
    assert payload2 is not None
    assert payload2["ok"] is False
    assert payload2["blocker"] == "invalid_configuration"

    # Blank --proposal-id on deliver-operation
    deliver_blank_prop = Namespace(
        goal_channel_command="deliver-operation",
        goal_id="goal-cli-validation",
        proposal_id="   ",
        execute=False,
        target_path=None,
    )
    payload3 = run_goal_channel_operation(deliver_blank_prop, context=ctx)
    assert payload3 is not None
    assert payload3["ok"] is False
    assert payload3["blocker"] == "invalid_configuration"

    # Control char in --consumption-id on consume-operation
    consume_ctrl = Namespace(
        goal_channel_command="consume-operation",
        goal_id="goal-cli-validation",
        agent_id="agent-1",
        proposal_id="prop-1",
        host_surface="codex-app",
        thread_id="thread-1",
        consumption_id="c\x07id",
        execute=False,
        target_path=None,
    )
    payload4 = run_goal_channel_operation(consume_ctrl, context=ctx)
    assert payload4 is not None
    assert payload4["ok"] is False
    assert payload4["blocker"] == "invalid_configuration"

    # Directory as context.binding_path fails closed as invalid_configuration
    dir_binding = tmp_path / "binding-dir"
    dir_binding.mkdir()
    bad_ctx = GoalChannelOperationContext(
        invoked_runtime_root=ctx.invoked_runtime_root,
        source_registry_path=ctx.source_registry_path,
        source_runtime_root=ctx.source_runtime_root,
        binding_path=dir_binding,
    )
    deliver_dir_binding = Namespace(
        goal_channel_command="deliver-operation",
        goal_id="goal-cli-validation",
        proposal_id="prop-1",
        execute=False,
        target_path=None,
    )
    payload5 = run_goal_channel_operation(deliver_dir_binding, context=bad_ctx)
    assert payload5 is not None
    assert payload5["ok"] is False
    assert payload5["blocker"] == "invalid_configuration"


def test_prepare_operation_positive_controls_tilde_and_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    ctx = _operation_context(tmp_path)
    req_file = fake_home / "op-request.json"
    req_file.write_text(json.dumps(_valid_operation_request()), encoding="utf-8")
    req_link = tmp_path / "op-request-link.json"
    req_link.symlink_to(req_file)

    for candidate in (Path("~/op-request.json"), req_link):
        result = _prepare_goal_channel_operation(
            registry_path=ctx.source_registry_path,
            runtime_root=ctx.source_runtime_root,
            goal_id="goal-cli-validation",
            agent_id="agent-1",
            summary="Synthetic preview",
            idempotency_key="idem-positive",
            request_path=candidate,
            execute=False,
            executor_binding_resolver=lambda params, _root: dict(params["executor"]),
        )
        assert result["ok"] is True
        assert result["status"] == "preview_ready"
        assert result["external_write_performed"] is False
