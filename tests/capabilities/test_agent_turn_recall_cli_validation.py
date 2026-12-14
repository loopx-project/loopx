from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.agent_turn_recall import cli as recall_cli
from loopx.capabilities.agent_turn_recall.runtime import (
    AGENT_TURN_RECALL_RECEIPT_SCHEMA_VERSION,
    load_agent_turn_recall_receipt,
)


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    return env


def _write_registry(
    tmp_path: Path,
    *,
    goal_id: str = "goal-alpha",
    agent_id: str = "pilot",
) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(repo),
                        "coordination": {"registered_agents": [agent_id]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, repo


def _run_cli(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=cwd,
        env=env,
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _sample_quota_decision(
    *,
    goal_id: str = "goal-alpha",
    agent_id: str = "pilot",
    turn_instance_id: str = "2026-12-14T19:00:00Z",
) -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "should-run",
        "goal_id": goal_id,
        "decision": "run",
        "lifecycle_phase": "reviewing",
        "recommended_action": "Review bounded change.",
        "agent_identity": {"agent_id": agent_id},
        "heartbeat_receipt": {
            "turn_instance_id": turn_instance_id,
            "status": "committed",
        },
        "selected_todo": {
            "todo_id": "todo_1",
            "text": "Validate CLI inputs.",
            "action_kind": "review_refine_merge",
            "target_key": "pr:1",
            "claimed_by": agent_id,
        },
    }


def _invoke_handler_with_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    quota_decision_json: str,
    goal_id: str = "goal-alpha",
    agent_id: str = "pilot",
    turn_instance_id: str = "2026-12-14T19:00:00Z",
    session_ref: str | None = None,
    fmt: str = "json",
) -> tuple[int, dict[str, Any], str]:
    registry, repo = _write_registry(tmp_path, goal_id=goal_id, agent_id=agent_id)
    config: dict[str, Any] = {"schema_version": "reward_memory_experiment_config_v1"}
    monkeypatch.setattr(
        recall_cli,
        "resolve_reward_memory_experiment",
        lambda **_kwargs: ({"status": "available"}, config),
    )
    monkeypatch.setattr(
        recall_cli,
        "_identity_scope",
        lambda _cfg: {
            "workspace_ref": "workspace:example",
            "project_ref": "github:example/repo",
            "user_ref": "user:example",
            "peer_ref": None,
            "session_ref": None,
        },
    )
    monkeypatch.setattr(recall_cli, "_goal_repo", lambda *_args: repo)
    captured_payloads: list[dict[str, Any]] = []
    captured_markdown: list[str] = []

    def _capture(payload: dict[str, Any], format_name: str, render_fn: Any) -> None:
        captured_payloads.append(payload)
        if format_name == "markdown":
            captured_markdown.append(render_fn(payload))

    rc = recall_cli.handle_agent_turn_recall_command(
        argparse.Namespace(
            command="agent-turn-recall",
            goal_id=goal_id,
            agent_id=agent_id,
            turn_instance_id=turn_instance_id,
            quota_decision_json=quota_decision_json,
            session_ref=session_ref,
            force_refresh=False,
            execute=False,
        ),
        registry_path=registry,
        output_format=lambda *_args: fmt,
        print_payload=_capture,
    )
    assert rc is not None and len(captured_payloads) == 1
    return rc, captured_payloads[0], captured_markdown[0] if captured_markdown else ""


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--goal-id", ""),
        ("--goal-id", "   "),
        ("--goal-id", " goal-alpha "),
        ("--goal-id", "../escape"),
        ("--goal-id", "a/b"),
        ("--goal-id", "a\\b"),
        ("--goal-id", ".."),
        ("--agent-id", ""),
        ("--agent-id", "   "),
        ("--agent-id", " pilot "),
        ("--turn-instance-id", ""),
        ("--turn-instance-id", "   "),
        ("--turn-instance-id", " turn-1 "),
        ("--turn-instance-id", "turn-1\nnext"),
        ("--quota-decision-json", ""),
        ("--quota-decision-json", "   "),
        ("--quota-decision-json", "bad\npath.json"),
        ("--session-ref", ""),
        ("--session-ref", "   "),
        ("--session-ref", " sess-1 "),
    ],
)
def test_cli_rejects_blank_and_malformed_flags_even_when_experiment_disabled(
    tmp_path: Path, flag: str, value: str
) -> None:
    registry, _ = _write_registry(tmp_path)
    base: dict[str, str] = {
        "--goal-id": "goal-alpha",
        "--agent-id": "pilot",
        "--turn-instance-id": "2026-12-14T19:00:00Z",
        "--quota-decision-json": str(tmp_path / "missing-decision.json"),
    }
    base[flag] = value
    argv = ["--registry", str(registry), "--format", "json", "agent-turn-recall"]
    for key, item in base.items():
        argv.extend([key, item])

    proc = _run_cli(*argv, cwd=tmp_path)
    assert proc.returncode == 2, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["status"] == "invalid_request"
    assert payload["error"]
    assert str(tmp_path) not in payload["error"]


def test_cli_disabled_experiment_allows_valid_nonexistent_quota_path(
    tmp_path: Path,
) -> None:
    registry, _ = _write_registry(tmp_path)
    home = tmp_path / "isolated-home"
    home.mkdir()
    proc = _run_cli(
        "--registry",
        str(registry),
        "--format",
        "json",
        "agent-turn-recall",
        "--goal-id",
        "goal-alpha",
        "--agent-id",
        "pilot",
        "--turn-instance-id",
        "2026-12-14T19:00:00Z",
        "--quota-decision-json",
        "~/not-created-yet.json",
        "--session-ref",
        "session-1",
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["status"] == "disabled"
    assert payload["provider_call_count"] == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion behavior")
def test_cli_rejects_unknown_tilde_user_quota_path_without_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry, _ = _write_registry(tmp_path)
    unknown = "~loopx-missing-user-xyz/decision.json"
    proc = _run_cli(
        "--registry",
        str(registry),
        "--format",
        "json",
        "agent-turn-recall",
        "--goal-id",
        "goal-alpha",
        "--agent-id",
        "pilot",
        "--turn-instance-id",
        "2026-12-14T19:00:00Z",
        "--quota-decision-json",
        unknown,
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    disabled_payload = json.loads(proc.stdout)
    assert disabled_payload["ok"] is False
    assert disabled_payload["status"] == "invalid_request"
    assert "home directory" in disabled_payload["error"]

    rc, enabled_payload, _ = _invoke_handler_with_config(
        tmp_path,
        monkeypatch,
        quota_decision_json=unknown,
    )
    assert rc == 2
    assert enabled_payload["ok"] is False
    assert enabled_payload["status"] == "invalid_request"
    assert "home directory" in enabled_payload["error"]
    assert unknown not in enabled_payload["error"]


def test_quota_decision_rejects_directory_file_parent_and_broken_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dir_target = tmp_path / "a-dir"
    dir_target.mkdir()
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(dir_target)
    )
    assert rc == 2 and payload["status"] == "invalid_request"
    assert "directory" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    regular_parent = tmp_path / "not-a-dir"
    regular_parent.write_text("x", encoding="utf-8")
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(regular_parent / "decision.json")
    )
    assert rc == 2 and payload["status"] == "invalid_request"
    assert "parent path must be a directory" in payload["error"]

    if os.name != "nt":
        broken_file = tmp_path / "broken.json"
        broken_file.symlink_to(tmp_path / "missing-target.json")
        rc, payload, _ = _invoke_handler_with_config(
            tmp_path, monkeypatch, quota_decision_json=str(broken_file)
        )
        assert rc == 2 and payload["status"] == "invalid_request"
        assert "broken symlink" in payload["error"]

        broken_parent = tmp_path / "broken-parent"
        broken_parent.symlink_to(tmp_path / "missing-dir")
        rc, payload, _ = _invoke_handler_with_config(
            tmp_path,
            monkeypatch,
            quota_decision_json=str(broken_parent / "decision.json"),
        )
        assert rc == 2 and payload["status"] == "invalid_request"
        assert "broken symlink" in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO test")
def test_quota_decision_rejects_fifo_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo_path = tmp_path / "decision.fifo"
    os.mkfifo(fifo_path)

    registry, _ = _write_registry(tmp_path)
    proc = _run_cli(
        "--registry",
        str(registry),
        "--format",
        "json",
        "agent-turn-recall",
        "--goal-id",
        "goal-alpha",
        "--agent-id",
        "pilot",
        "--turn-instance-id",
        "2026-12-14T19:00:00Z",
        "--quota-decision-json",
        str(fifo_path),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert json.loads(proc.stdout)["status"] == "invalid_request"

    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(fifo_path)
    )
    assert rc == 2
    assert payload["status"] == "invalid_request"
    assert "regular file" in payload["error"]


def test_quota_decision_enforces_size_limit_and_handles_bom_and_non_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_utf8 = tmp_path / "bad.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(bad_utf8)
    )
    assert rc == 2
    assert payload["status"] == "invalid_request"
    assert payload["error"] == "quota decision must be readable JSON"
    assert str(tmp_path) not in payload["error"]

    bom_file = tmp_path / "bom.json"
    bom_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps(_sample_quota_decision()).encode("utf-8")
    )
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(bom_file)
    )
    assert rc == 0 and payload["ok"] is True and payload["status"] == "preview"

    monkeypatch.setattr(recall_cli, "MAX_QUOTA_DECISION_BYTES", 64)
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json=str(bom_file)
    )
    assert rc == 2
    assert payload["status"] == "invalid_request"
    assert "maximum supported size" in payload["error"]

    monkeypatch.setattr(
        sys, "stdin", io.StringIO(json.dumps(_sample_quota_decision()))
    )
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json="-"
    )
    assert rc == 2
    assert payload["status"] == "invalid_request"
    assert "maximum supported size" in payload["error"]


def test_quota_decision_accepts_bom_stdin_tilde_home_valid_symlinks_and_trailing_space_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    decision_text = "\ufeff" + json.dumps(_sample_quota_decision())
    monkeypatch.setattr(sys, "stdin", io.StringIO(decision_text))
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json="-"
    )
    assert rc == 0 and payload["ok"] is True and payload["status"] == "preview"

    home = tmp_path / "fake-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    home_decision = home / "decision.json"
    home_decision.write_text(json.dumps(_sample_quota_decision()), encoding="utf-8")
    rc, payload, _ = _invoke_handler_with_config(
        tmp_path, monkeypatch, quota_decision_json="~/decision.json"
    )
    assert rc == 0 and payload["ok"] is True and payload["status"] == "preview"

    if os.name != "nt":
        real_dir = tmp_path / "real-dir "
        real_dir.mkdir()
        real_file = real_dir / "decision.json"
        real_file.write_text(json.dumps(_sample_quota_decision()), encoding="utf-8")
        rc, payload, _ = _invoke_handler_with_config(
            tmp_path, monkeypatch, quota_decision_json=str(real_file)
        )
        assert rc == 0 and payload["ok"] is True

        linked_dir = tmp_path / "linked-dir"
        linked_dir.symlink_to(real_dir)
        linked_file = tmp_path / "linked.json"
        linked_file.symlink_to(real_file)
        for valid_path in (linked_dir / "decision.json", linked_file):
            rc, payload, _ = _invoke_handler_with_config(
                tmp_path, monkeypatch, quota_decision_json=str(valid_path)
            )
            assert rc == 0 and payload["ok"] is True


def test_corrupt_registry_and_markdown_error_rendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_reg = tmp_path / "bad-registry.json"
    bad_reg.write_bytes(b"\xff\xfe{not-utf8")
    proc = _run_cli(
        "--registry",
        str(bad_reg),
        "--format",
        "markdown",
        "agent-turn-recall",
        "--goal-id",
        "goal-alpha",
        "--agent-id",
        "pilot",
        "--turn-instance-id",
        "2026-12-14T19:00:00Z",
        "--quota-decision-json",
        str(tmp_path / "decision.json"),
        cwd=tmp_path,
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    assert "- status: `invalid_request`" in proc.stdout
    assert "- error: `registry must be readable JSON`" in proc.stdout
    assert str(tmp_path) not in proc.stdout

    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()
    proc_dir = _run_cli(
        "--registry",
        str(reg_dir),
        "--format",
        "json",
        "agent-turn-recall",
        "--goal-id",
        "goal-alpha",
        "--agent-id",
        "pilot",
        "--turn-instance-id",
        "2026-12-14T19:00:00Z",
        "--quota-decision-json",
        str(tmp_path / "decision.json"),
        cwd=tmp_path,
    )
    assert proc_dir.returncode == 2
    assert json.loads(proc_dir.stdout)["status"] == "invalid_request"

    # Markdown also renders reason_code on runtime_unavailable.
    rendered = recall_cli._render(
        recall_cli._runtime_unavailable_payload("goal-alpha", "pilot")
    )
    assert "- status: `runtime_unavailable`" in rendered
    assert "- reason_code: `automatic_recall_runtime_failed`" in rendered


def test_load_agent_turn_recall_receipt_fails_safe_on_corrupt_oversized_and_fifo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_utf8 = tmp_path / "corrupt.json"
    bad_utf8.write_bytes(b"\xff\xfe")
    assert load_agent_turn_recall_receipt(bad_utf8) is None

    valid_receipt = tmp_path / "valid.json"
    valid_receipt.write_text(
        json.dumps(
            {
                "schema_version": AGENT_TURN_RECALL_RECEIPT_SCHEMA_VERSION,
                "goal_id": "goal-alpha",
                "agent_id": "pilot",
            }
        ),
        encoding="utf-8",
    )
    assert load_agent_turn_recall_receipt(valid_receipt) is not None

    from loopx.capabilities.agent_turn_recall import runtime as recall_runtime

    monkeypatch.setattr(recall_runtime, "MAX_AGENT_TURN_RECALL_RECEIPT_BYTES", 16)
    assert load_agent_turn_recall_receipt(valid_receipt) is None

    if os.name != "nt":
        fifo = tmp_path / "receipt.fifo"
        os.mkfifo(fifo)
        assert load_agent_turn_recall_receipt(fifo) is None
