from __future__ import annotations

import pytest

from loopx.hosts import oar_client, oar_containment, oar_status


def test_oar_client_reexports_status_and_containment_symbols_with_exact_identity() -> None:
    assert oar_client.OarHostError is oar_status.OarHostError
    assert oar_client.OarHostEndpoint is oar_status.OarHostEndpoint
    assert oar_client.OAR_HOST_INFO_SCHEMA == oar_status.OAR_HOST_INFO_SCHEMA
    assert oar_client.OAR_TERMINAL_SESSION_REJECTIONS is oar_status.OAR_TERMINAL_SESSION_REJECTIONS
    assert oar_client.OAR_ENDED_SESSION_STATUS_CODES is oar_status.OAR_ENDED_SESSION_STATUS_CODES
    assert oar_client.public_oar_status is oar_status.public_oar_status
    assert oar_client.read_public_oar_status is oar_status.read_public_oar_status
    assert oar_client.ensure_oar_execution_engine is oar_status.ensure_oar_execution_engine
    assert oar_client._OarDaemonContainment is oar_containment._OarDaemonContainment


def test_oar_status_execution_engine_validation_and_telemetry_projection() -> None:
    assert oar_status.oar_execution_engine_selected({"LOOPX_EXECUTION_ENGINE": "oar"}) is True
    with pytest.raises(oar_status.OarHostError) as exc_info:
        oar_status.ensure_oar_execution_engine({"LOOPX_EXECUTION_ENGINE": "legacy"})
    assert exc_info.value.code == oar_status.OAR_LEGACY_ENGINE_REMOVED_CODE

    ended: dict[str, object] = {"session_key": "s1", "status": {"kind": "closed", "released": True}}
    assert oar_status.is_oar_session_ended_telemetry(ended, "s1") is True
    assert oar_status.public_oar_status_or_none(ended, "s1") is None

    live: dict[str, object] = {
        "session_key": "s1",
        "model": "gpt-5",
        "status": {"kind": "running", "phase": {"tool": "shell"}},
        "context_usage": {"percent": 42},
    }
    assert oar_status.public_oar_status(live, "s1") == {
        "kind": "running",
        "model": "gpt-5",
        "phase": "tool",
        "context_percent": 42,
    }


def test_oar_containment_mode_and_popen_kwargs_for_posix_and_windows() -> None:
    posix = oar_containment._OarDaemonContainment(platform_name="posix")
    assert posix.mode == "posix_process_group"
    assert posix.popen_kwargs() == {"start_new_session": True}

    win = oar_containment._OarDaemonContainment(platform_name="nt")
    assert win.mode == "windows_job_object"
    assert "creationflags" in win.popen_kwargs()
