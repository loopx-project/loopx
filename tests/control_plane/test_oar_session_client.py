"""End-to-end tests for Python OarSessionClient <-> Node 24 OarSessionHost daemon."""
from __future__ import annotations

from pathlib import Path

import pytest

from loopx.hosts.oar_client import (
    OAR_EXECUTION_ENGINE_ENV,
    OarHostError,
    OarSessionClient,
    collect_oar_runtime_readiness,
    oar_execution_engine_selected,
)


def test_oar_execution_engine_selection_flag() -> None:
    assert oar_execution_engine_selected({}) is False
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


def test_oar_session_client_roundtrip_health_probe_and_shutdown(tmp_path: Path) -> None:
    client = OarSessionClient(runtime_dir=tmp_path / "oar-host", idle_ms=30_000)
    try:
        health1 = client.health()
        assert health1["ok"] is True
        assert health1["active_sessions"] == 0
        pid = health1["pid"]

        # Second call reuses the same persistent Keep-Alive socket & daemon PID.
        health2 = client.health()
        assert health2["pid"] == pid

        # Probing a built-in OAR runtime loads only that runtime lazily.
        probed = client.probe_runtime("dsh")
        assert probed["schema_version"] == "loopx_oar_runtime_probe_v0"
        assert probed["runtime_id"] == "dsh"
        assert probed["min_version"] == "0.2.1-rc.5"

        health3 = client.health()
        assert health3["loaded_runtimes"] == ["dsh"]

        # Unknown runtime fails with typed OarHostError.
        with pytest.raises(OarHostError) as exc:
            client.probe_runtime("nonexistent-runtime-xyz")
        assert exc.value.code == "oar_unknown_runtime"

        # Graceful shutdown retires the daemon cleanly.
        stopped = client.shutdown()
        assert stopped["status"] == "shutting_down"
        assert stopped["disposed_sessions"] == 0
    finally:
        client.close_transport()
