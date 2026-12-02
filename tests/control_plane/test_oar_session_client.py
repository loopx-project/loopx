"""End-to-end tests for Python OarSessionClient <-> Node 24 OarSessionHost daemon,
including live NDJSON streaming, runtime catalog, session telemetry, DSH/Codex
OAR Turn adapters, ACP runtime promotion, and in-process serveMcpTools callbacks.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.chat.acp import resolve_oar_acp_runtime
from loopx.control_plane.turn_driver.codex_cli import (
    build_oar_codex_session_params,
    run_codex_cli_host,
)
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from loopx.hosts.oar_client import (
    OAR_EXECUTION_ENGINE_ENV,
    OarHostError,
    OarSessionClient,
    collect_oar_runtime_readiness,
    oar_execution_engine_selected,
)


def test_oar_execution_engine_selection_flag() -> None:
    assert oar_execution_engine_selected({}) is True
    assert oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: "legacy"}) is False
    assert oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: "oar"}) is True
    assert oar_execution_engine_selected({OAR_EXECUTION_ENGINE_ENV: " OAR "}) is True


def test_collect_oar_runtime_readiness_reports_node_and_package() -> None:
    snap = collect_oar_runtime_readiness()
    assert snap["schema_version"] == "loopx_oar_readiness_v0"
    assert snap["minimum_node_version"] == "24.21.0"
    assert snap["oar_package_installed"] is True
    assert snap["oar_version"] == "0.142.0"
    assert snap["ready"] is True


def test_acp_command_promotion_detects_oar_native_runtimes() -> None:
    assert resolve_oar_acp_runtime(("kimi", "acp")) == "kimi"
    assert resolve_oar_acp_runtime(("/usr/local/bin/opencode", "acp")) == "opencode"
    assert resolve_oar_acp_runtime(("agy", "acp")) == "antigravity"
    assert resolve_oar_acp_runtime(("qwen", "--acp")) == "qwen"
    assert resolve_oar_acp_runtime(("kiro-cli", "acp")) is None
    assert resolve_oar_acp_runtime(("python3", "custom-acp.py")) is None


def test_build_oar_codex_session_params_enforces_sandbox_and_write_dir(tmp_path: Path) -> None:
    params = build_oar_codex_session_params(
        project=tmp_path,
        sandbox="read-only",
        model="gpt-5.4",
        reasoning_effort="high",
        session_id="thread-abc",
        result_schema={"type": "object"},
        mcp_server={"name": "loopx_delegation", "command": ["python3", "-m", "mcp"]},
        mcp_turn_environment={"LOOPX_TURN_KEY": "sha256:abc"},
        write_directory=tmp_path / "src",
        executable_path="/usr/bin/codex",
    )
    assert params["runtimeId"] == "codex"
    assert params["permissionMode"] == "workspace_write"
    assert params["writeDirectory"] == str(tmp_path / "src")
    assert params["resume"] == "thread-abc"
    assert params["outputSchema"] == {"type": "object"}
    assert params["mcpServers"][0]["name"] == "loopx_delegation"
    assert params["mcpServers"][0]["env"] == {"LOOPX_TURN_KEY": "sha256:abc"}


def test_oar_session_client_roundtrip_streaming_telemetry_and_shutdown(tmp_path: Path) -> None:
    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    try:
        health1 = client.health()
        assert health1["ok"] is True
        assert health1["active_sessions"] == 0
        pid = health1["pid"]

        # Second call reuses the same persistent Keep-Alive socket & daemon PID.
        health2 = client.health()
        assert health2["pid"] == pid

        # Catalog lists all built-in OAR runtimes.
        catalog = client.list_runtimes()
        assert catalog["schema_version"] == "loopx_oar_runtime_catalog_v0"
        runtime_ids = [item["runtime_id"] for item in catalog["runtimes"]]  # type: ignore[index]
        assert {"codex", "claude", "dsh", "kimi", "opencode", "antigravity"} <= set(runtime_ids)

        # Probing a built-in OAR runtime loads only that runtime lazily.
        probed = client.probe_runtime("dsh")
        assert probed["schema_version"] == "loopx_oar_runtime_probe_v0"
        assert probed["runtime_id"] == "dsh"
        assert probed["min_version"] == "0.2.1-rc.5"
        assert client.health()["loaded_runtimes"] == ["dsh"]

        # Live streaming over dedicated connection + session list + telemetry.
        opened = client.open_session(
            {
                "runtimeId": "scripted",
                "cwd": str(tmp_path),
                "permissionMode": "read_only",
                "scriptedTurns": [{"thought": "thinking", "chunks": ["hello ", "stream"]}],
            }
        )
        session_key = str(opened["session_key"])
        assert client.list_sessions()["active_sessions"] == 1

        streamed_events: list[dict[str, object]] = []
        result = client.prompt_stream(
            {"sessionKey": session_key, "input": "ping", "inputId": "client-stream-1"},
            on_event=streamed_events.append,
        )
        assert result["kind"] == "ended"
        assert result["text"] == "hello stream"
        assert result["loopx_failure"] is None
        assert any(ev.get("kind") == "text_delta" for ev in streamed_events)

        telemetry = client.session_telemetry(session_key)
        assert telemetry["schema_version"] == "loopx_oar_session_telemetry_v0"
        assert telemetry["session_key"] == session_key

        assert client.close_session(session_key)["closed"] is True
        assert client.list_sessions()["active_sessions"] == 0

        # Unknown runtime fails with typed OarHostError.
        with pytest.raises(OarHostError) as exc:
            client.probe_runtime("nonexistent-runtime-xyz")
        assert exc.value.code == "oar_unknown_runtime"

        stopped = client.shutdown()
        assert stopped["status"] == "shutting_down"
        assert stopped["disposed_sessions"] == 0
    finally:
        client.close_transport()


def test_run_codex_cli_host_executes_and_maps_failures_via_oar(tmp_path: Path) -> None:
    from test_loopx_turn_codex_cli import _request

    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-codex-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    req = _request()
    expected_result: dict[str, Any] = {
        "schema_version": "loopx_turn_result_v0",
        "turn_key": req["turn_key"],
        "result_kind": "validated_progress",
        "completed_phases": ["host_execute", "typed_result"],
        "classification": "oar_codex_progress",
        "summary": "Completed bounded Codex Turn on OarSessionHost.",
        "recommended_action": "Continue next todo.",
        "work_evidence": {"summary": "patched module"},
        "validation_evidence": {"summary": "unit tests green"},
    }
    try:
        result = run_codex_cli_host(
            req,
            runtime_root=tmp_path / "runtime",
            project=tmp_path,
            sandbox="read-only",
            oar_client=client,
            oar_runtime_id="scripted",
            oar_scripted_turns=[{"text": json.dumps(expected_result)}],
        )
        assert result["result_kind"] == "validated_progress"
        assert result["summary"] == "Completed bounded Codex Turn on OarSessionHost."

        # Failure path surfaces typed BuiltInHostError cleanly.
        req_fail = _request()
        req_fail["session"]["context_policy"] = {"mode": "fresh"}
        with pytest.raises(BuiltInHostError) as failed:
            run_codex_cli_host(
                req_fail,
                runtime_root=tmp_path / "runtime",
                project=tmp_path,
                sandbox="read-only",
                oar_client=client,
                oar_runtime_id="scripted",
                oar_scripted_turns=[{"failure": "simulated upstream error"}],
            )
        assert failed.value.reason.startswith("codex_cli_")
    finally:
        client.shutdown()
        client.close_transport()
