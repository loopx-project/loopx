from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import pytest

from loopx.cli_commands import explore as explore_cli
from loopx.cli_commands import lark_kanban as lark_kanban_cli
from loopx.cli_commands import quota_native_context
from loopx.cli_commands import research_checkpoint as research_checkpoint_cli
from loopx.control_plane.goals import peer_coordination_digest_source
from loopx.control_plane.quota.turn_envelope import COMPLETE_TURN_DECISION_VERSION


def _write_relative_runtime_registry(tmp_path: Path) -> tuple[Path, Path, Path]:
    project_dir = tmp_path / "project"
    outside_dir = tmp_path / "outside"
    project_dir.mkdir()
    outside_dir.mkdir()
    registry_path = project_dir / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    expected_runtime = (project_dir / "custom-runtime").resolve()
    expected_runtime.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": "custom-runtime",
                "goals": [
                    {
                        "id": "rel-goal",
                        "display_name": "Relative Goal",
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(project_dir),
                        "state_file": ".loopx/goals/rel-goal/ACTIVE_GOAL_STATE.md",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry_path, expected_runtime, outside_dir


def test_explore_cli_anchors_relative_common_runtime_root_to_registry_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, expected_runtime, outside_dir = _write_relative_runtime_registry(tmp_path)
    monkeypatch.chdir(outside_dir)

    observed_roots: list[Path] = []
    from loopx.extensions import runtime as ext_runtime

    def fake_state_file(runtime_root: Path) -> Path:
        observed_roots.append(runtime_root.resolve())
        return runtime_root / "extensions.json"

    def fake_resolve_activation(*_args: object, **_kwargs: object) -> dict[str, object]:
        return {"ok": True, "enabled": True}

    monkeypatch.setattr(ext_runtime, "default_extension_state_file", fake_state_file)
    monkeypatch.setattr(ext_runtime, "resolve_extension_activation", fake_resolve_activation)

    emitted: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="explore",
        explore_command="schema",
        format="json",
        table_name=None,
    )
    rc = explore_cli.handle_explore_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
        print_payload=lambda payload, _fmt, _render: emitted.append(payload),
        output_format=lambda _args: "json",
    )
    assert rc == 0, emitted
    assert observed_roots == [expected_runtime]
    assert not (outside_dir / "custom-runtime").exists()


def test_lark_kanban_cli_anchors_relative_common_runtime_root_to_registry_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, expected_runtime, outside_dir = _write_relative_runtime_registry(tmp_path)
    monkeypatch.chdir(outside_dir)

    observed_roots: list[Path] = []

    def fake_state_file(runtime_root: Path) -> Path:
        observed_roots.append(runtime_root.resolve())
        return runtime_root / "extensions.json"

    monkeypatch.setattr(lark_kanban_cli, "default_extension_state_file", fake_state_file)
    monkeypatch.setattr(
        lark_kanban_cli,
        "resolve_extension_activation",
        lambda *_args, **_kwargs: {"ok": True, "enabled": True},
    )

    emitted: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="lark-kanban",
        lark_kanban_command="schema",
        format="json",
        table_name=None,
        config_path=None,
    )
    rc = lark_kanban_cli.handle_lark_kanban_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
        print_payload=lambda payload, _fmt, _render: emitted.append(payload),
        output_format=lambda _args: "json",
    )
    assert rc == 0, emitted
    assert observed_roots == [expected_runtime]
    assert not (outside_dir / "custom-runtime").exists()


def test_research_checkpoint_cli_anchors_relative_common_runtime_root_to_registry_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, expected_runtime, outside_dir = _write_relative_runtime_registry(tmp_path)
    monkeypatch.chdir(outside_dir)
    monkeypatch.setenv("CODEX_BIN", "codex")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("MODEL_NAME", "test-model")
    monkeypatch.setenv("REASONING_EFFORT", "medium")

    request_file = tmp_path / "request.json"
    request_file.write_text('{"kind": "checkpoint"}', encoding="utf-8")

    observed_env: dict[str, str] = {}
    from loopx.hosts import research_checkpoint as host_checkpoint

    def fake_capture(
        env: dict[str, str],
        _request: dict[str, object],
        *,
        turn_instance_id: str | None = None,
        timeout: int | None = None,
    ) -> dict[str, object]:
        observed_env.update(env)
        return {"ok": True, "captured": True}

    monkeypatch.setattr(host_checkpoint, "capture_research_checkpoint", fake_capture)

    emitted: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="research-checkpoint",
        operation="capture",
        goal_id="rel-goal",
        agent_id="agent-1",
        project=str(registry_path.parent.parent),
        request_file=request_file,
        sandbox="workspace-write",
        turn_instance_id="2026-12-14T10:00:00Z",
        timeout_seconds=30,
        runtime_root=None,
        execute=True,
        watch=False,
        expected_plan_sha256=None,
        format="json",
    )
    rc = research_checkpoint_cli.handle_research_checkpoint(
        args,
        registry_path=registry_path,
        print_payload=lambda payload, _fmt, _render: emitted.append(payload),
        output_format=lambda _args: "json",
    )
    assert rc == 0, emitted
    assert Path(observed_env["LOOPX_RUNTIME_ROOT"]).resolve() == expected_runtime
    assert not (outside_dir / "custom-runtime").exists()


def test_quota_native_context_anchors_relative_common_runtime_root_to_registry_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, expected_runtime, outside_dir = _write_relative_runtime_registry(tmp_path)
    monkeypatch.chdir(outside_dir)

    capture_payload = {
        "ok": True,
        "schema_version": COMPLETE_TURN_DECISION_VERSION,
        "goal_id": "rel-goal",
        "agent_identity": {"agent_id": "agent-1"},
        "heartbeat_receipt": {"turn_instance_id": "2026-12-14T10:00:00Z"},
    }
    capture_bytes = json.dumps(capture_payload).encode("utf-8")
    capture_file = tmp_path / "capture.json"
    capture_file.write_bytes(capture_bytes)
    capture_file.chmod(0o600)
    capture_sha = hashlib.sha256(capture_bytes).hexdigest()

    observed_roots: list[Path] = []
    monkeypatch.setattr(
        "loopx.control_plane.quota.turn_envelope.assert_complete_turn_decision",
        lambda _payload: None,
    )

    def fake_require_lease(
        _payload: object,
        *,
        claim_operation_id: str,
        registry_path: Path,
        runtime_root: Path,
    ) -> None:
        observed_roots.append(runtime_root.resolve())
        raise RuntimeError("lease verified boundary reached")

    monkeypatch.setattr(
        quota_native_context, "require_native_recovery_lease", fake_require_lease
    )

    args = argparse.Namespace(
        format="json",
        capture_file=str(capture_file),
        capture_sha256=capture_sha,
        goal_id="rel-goal",
        agent_id="agent-1",
        turn_instance_id="2026-12-14T10:00:00Z",
        prepared_claim_operation_id="claim-op-1",
        decision_output_dir=None,
        decision_handoff_socket=None,
        context_delivery="off",
        delta_delivery="off",
        codex_context_dir=None,
        codex_context_root=None,
        initial_read=False,
        select=None,
        offset=0,
        page_bytes=None,
        max_page_output_bytes=None,
        reference_file=None,
        selection_sha256=None,
        runtime_profile=None,
        host_surface=None,
        execution_mode=None,
        scheduler_owner=None,
        codex_app=False,
        trae_app=False,
        antigravity_app=False,
    )
    result = quota_native_context.project_saved_context_capture(
        args,
        registry_path=registry_path,
        runtime_root_arg=None,
    )
    assert result["ok"] is False
    assert "lease verified boundary reached" in str(result.get("reason") or "")
    assert observed_roots == [expected_runtime]
    assert not (outside_dir / "custom-runtime").exists()


def test_peer_coordination_cursor_commit_anchors_relative_common_runtime_root_to_registry_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, expected_runtime, outside_dir = _write_relative_runtime_registry(tmp_path)
    monkeypatch.chdir(outside_dir)

    observed_roots: list[Path] = []

    def fake_commit(
        runtime_root: Path,
        *,
        goal_id: str,
        agent_id: str,
        displayed_opportunity_ids: list[str],
        turn_instance_id: str,
    ) -> bool:
        observed_roots.append(runtime_root.resolve())
        return True

    monkeypatch.setattr(
        peer_coordination_digest_source,
        "commit_recovered_peer_coordination_cursor",
        fake_commit,
    )
    monkeypatch.setattr(
        peer_coordination_digest_source,
        "extract_delivered_peer_coordination_digest",
        lambda _payload: {"opportunities": [{"opportunity_id": "opp-1"}]},
    )
    monkeypatch.setattr(
        peer_coordination_digest_source,
        "displayed_opportunity_ids_from_digest",
        lambda _digest: ["opp-1"],
    )

    captured = {
        "ok": True,
        "effective_action": "normal_run",
        "goal_id": "rel-goal",
        "agent_identity": {"agent_id": "agent-1"},
        "heartbeat_receipt": {
            "event_id": "evt-1",
            "turn_instance_id": "2026-12-14T10:00:00Z",
        },
    }
    committed = peer_coordination_digest_source.maybe_commit_captured_peer_coordination_cursor(
        argparse.Namespace(),
        emitted_payload={"ok": True},
        captured_payload=captured,
        registry_path=registry_path,
        runtime_root_arg=None,
    )
    assert committed is True
    assert observed_roots == [expected_runtime]
    assert not (outside_dir / "custom-runtime").exists()
