"""Regression tests anchoring relative common_runtime_root to registry_path across CLI callers."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands import quota_native_context
from loopx.cli_commands.research_checkpoint import handle_research_checkpoint
from loopx.control_plane.goals.peer_coordination_digest_source import (
    PEER_COORDINATION_DIGEST_SCHEMA,
    maybe_commit_captured_peer_coordination_cursor,
    peer_coordination_cursor_path,
)
from loopx.control_plane.quota.turn_envelope import COMPLETE_TURN_DECISION_VERSION

REPO_ROOT = Path(__file__).resolve().parents[2]
ANCHORED_FILES = (
    "loopx/cli_commands/explore.py",
    "loopx/cli_commands/lark_kanban.py",
    "loopx/cli_commands/quota_native_context.py",
    "loopx/cli_commands/research_checkpoint.py",
    "loopx/control_plane/goals/peer_coordination_digest_source.py",
)


def _write_relative_registry(project: Path, *, relative_runtime: str = ".loopx-runtime") -> Path:
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "common_runtime_root": relative_runtime,
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    return registry_path


def _run_cli(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _install_bundled_lark(registry_path: Path, *, cwd: Path) -> None:
    install = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "extension",
            "install",
            "--bundled",
            "loopx-lark",
            "--execute",
        ],
        cwd=cwd,
    )
    assert install.returncode == 0, install.stdout + install.stderr
    enable = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "extension",
            "enable",
            "loopx-lark",
            "--execute",
        ],
        cwd=cwd,
    )
    assert enable.returncode == 0, enable.stdout + enable.stderr


@pytest.mark.parametrize(
    ("subcommand", "expected_schema"),
    [
        (["explore", "schema"], "loopx_lark_explore_result_board_v0"),
        (["lark-kanban", "schema"], "loopx_lark_kanban_control_plane_v0"),
    ],
)
def test_explore_and_lark_kanban_resolve_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    subcommand: list[str],
    expected_schema: str,
) -> None:
    project = tmp_path / "project"
    foreign_cwd = tmp_path / "foreign-cwd"
    project.mkdir()
    foreign_cwd.mkdir()
    registry_path = _write_relative_registry(project)

    _install_bundled_lark(registry_path, cwd=project)
    assert (project / ".loopx-runtime").is_dir()

    result = _run_cli(
        ["--registry", str(registry_path), "--format", "json", *subcommand],
        cwd=foreign_cwd,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["schema_version"] == expected_schema
    assert not (foreign_cwd / ".loopx-runtime").exists()

    # Explicit --runtime-root override still wins over registry common_runtime_root.
    empty_override = tmp_path / "empty-runtime"
    empty_override.mkdir()
    overridden = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(empty_override),
            "--format",
            "json",
            *subcommand,
        ],
        cwd=foreign_cwd,
    )
    assert overridden.returncode == 1
    overridden_payload = json.loads(overridden.stdout)
    assert overridden_payload["ok"] is False
    assert "loopx-lark" in overridden_payload["error"]


def test_quota_native_context_recovery_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    foreign_cwd = tmp_path / "foreign-cwd"
    project.mkdir()
    foreign_cwd.mkdir()
    registry_path = _write_relative_registry(project)

    capture_payload = {
        "ok": True,
        "schema_version": COMPLETE_TURN_DECISION_VERSION,
        "goal_id": "goal-anchor",
        "agent_identity": {"agent_id": "agent-a"},
        "heartbeat_receipt": {"turn_instance_id": "turn-1", "event_id": "evt-1"},
    }
    capture_file = tmp_path / "decision.json"
    raw_bytes = json.dumps(capture_payload).encode("utf-8")
    capture_file.write_bytes(raw_bytes)
    capture_file.chmod(0o600)
    capture_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    seen_require: list[dict[str, Any]] = []
    seen_guard: list[dict[str, Any]] = []

    monkeypatch.setattr(
        quota_native_context,
        "require_native_recovery_lease",
        lambda payload, **kwargs: seen_require.append(kwargs),
    )

    def _fake_guard(payload: Any, **kwargs: Any) -> Any:
        seen_guard.append(kwargs)
        return nullcontext()

    monkeypatch.setattr(quota_native_context, "guard_native_recovery_publication", _fake_guard)
    monkeypatch.setattr(
        "loopx.control_plane.quota.turn_envelope.assert_complete_turn_decision",
        lambda payload: None,
    )
    monkeypatch.setattr(
        quota_native_context,
        "_read_capture",
        lambda path, sha, *, private=False: (capture_file, raw_bytes, dict(capture_payload)),
    )
    monkeypatch.chdir(foreign_cwd)

    args = argparse.Namespace(
        format="json",
        goal_id="goal-anchor",
        agent_id="agent-a",
        turn_instance_id="turn-1",
        capture_file=str(capture_file),
        capture_sha256=capture_sha256,
        prepared_claim_operation_id="claim-op-1",
        context_delivery="off",
        delta_delivery="off",
        codex_context_dir=None,
        codex_context_root=None,
        decision_output_dir=None,
        decision_handoff_socket=None,
        initial_read=False,
        select=None,
        offset=0,
        page_bytes=None,
        max_page_output_bytes=None,
        reference_file=None,
        selection_sha256=None,
        include_detail=None,
        list=False,
        list_depth=None,
    )

    result = quota_native_context.project_saved_context_capture(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
    )

    expected_runtime = (project / ".loopx-runtime").resolve()
    assert seen_require, result
    assert seen_require[0]["runtime_root"] == expected_runtime
    assert seen_require[0]["registry_path"] == registry_path.resolve()
    assert seen_guard and seen_guard[0]["runtime_root"] == expected_runtime
    assert not (foreign_cwd / ".loopx-runtime").exists()


def test_research_checkpoint_execute_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    foreign_cwd = tmp_path / "foreign-cwd"
    project.mkdir()
    foreign_cwd.mkdir()
    registry_path = _write_relative_registry(project)

    request_file = tmp_path / "capture-request.json"
    request_file.write_text(json.dumps({"destination": str(tmp_path / "out")}), encoding="utf-8")

    captured_envs: list[dict[str, str]] = []

    def _fake_capture(env: dict[str, str], request_payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        captured_envs.append(dict(env))
        return {"captured": True}

    monkeypatch.setattr("loopx.hosts.research_checkpoint.capture_research_checkpoint", _fake_capture)
    monkeypatch.setenv("CODEX_BIN", sys.executable)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("MODEL_NAME", "fixture")
    monkeypatch.setenv("REASONING_EFFORT", "high")
    monkeypatch.chdir(foreign_cwd)

    emitted: list[dict[str, Any]] = []
    args = argparse.Namespace(
        command="research-checkpoint",
        operation="capture",
        request_file=request_file,
        turn_instance_id="turn-1",
        goal_id="goal-anchor",
        agent_id="agent-a",
        sandbox="read-only",
        project=str(project),
        runtime_root=None,
        execute=True,
        watch=False,
        expected_plan_sha256=None,
        timeout_seconds=30,
        format="json",
    )

    rc = handle_research_checkpoint(
        args,
        registry_path=registry_path,
        print_payload=lambda payload, fmt, renderer: emitted.append(dict(payload)),
        output_format=lambda ns: ns.format,
    )

    assert rc == 0, emitted
    assert emitted and emitted[0]["ok"] is True
    assert len(captured_envs) == 1
    assert Path(captured_envs[0]["LOOPX_RUNTIME_ROOT"]).resolve() == (project / ".loopx-runtime").resolve()
    assert not (foreign_cwd / ".loopx-runtime").exists()

    # Explicit --runtime-root still overrides registry common_runtime_root.
    explicit_runtime = tmp_path / "explicit-runtime"
    args.runtime_root = str(explicit_runtime)
    rc_override = handle_research_checkpoint(
        args,
        registry_path=registry_path,
        print_payload=lambda payload, fmt, renderer: emitted.append(dict(payload)),
        output_format=lambda ns: ns.format,
    )
    assert rc_override == 0
    assert Path(captured_envs[1]["LOOPX_RUNTIME_ROOT"]).resolve() == explicit_runtime.resolve()


def test_peer_coordination_cursor_recovery_anchors_relative_runtime_root_from_foreign_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    foreign_cwd = tmp_path / "foreign-cwd"
    project.mkdir()
    foreign_cwd.mkdir()
    registry_path = _write_relative_registry(project)

    digest = {
        "schema_version": PEER_COORDINATION_DIGEST_SCHEMA,
        "goal_id": "goal-anchor",
        "agent_id": "agent-a",
        "items": [{"id": "opp-1"}],
    }
    captured_payload = {
        "ok": True,
        "goal_id": "goal-anchor",
        "effective_action": "normal_run",
        "agent_identity": {"agent_id": "agent-a"},
        "heartbeat_receipt": {"event_id": "evt-1", "turn_instance_id": "turn-1"},
        "peer_coordination_digest": digest,
    }

    monkeypatch.chdir(foreign_cwd)

    committed = maybe_commit_captured_peer_coordination_cursor(
        argparse.Namespace(),
        emitted_payload={"ok": True, "peer_coordination_digest": digest},
        captured_payload=captured_payload,
        registry_path=registry_path,
        runtime_root_arg=None,
    )

    assert committed is True
    cursor_file = peer_coordination_cursor_path(
        project / ".loopx-runtime",
        goal_id="goal-anchor",
        agent_id="agent-a",
    )
    assert cursor_file.is_file()
    cursor_data = json.loads(cursor_file.read_text(encoding="utf-8"))
    assert cursor_data["seen_opportunity_ids"] == ["opp-1"]
    assert not (foreign_cwd / ".loopx-runtime").exists()


@pytest.mark.parametrize("rel_path", ANCHORED_FILES)
def test_anchored_callers_always_bind_registry_path(rel_path: str) -> None:
    source = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=rel_path)
    unanchored: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else None)
        if name != "resolve_runtime_root":
            continue
        keyword_names = {kw.arg for kw in node.keywords}
        if "registry_path" not in keyword_names and len(node.args) < 3:
            unanchored.append(node.lineno)
    assert unanchored == [], f"{rel_path} has unanchored resolve_runtime_root calls at lines {unanchored}"
