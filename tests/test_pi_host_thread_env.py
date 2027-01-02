from __future__ import annotations

from loopx.thread_agent_binding import HOST_THREAD_ID_ENV, ambient_host_thread_id


def test_pi_host_surface_reads_pi_session_id(monkeypatch) -> None:
    assert HOST_THREAD_ID_ENV["pi"] == "PI_SESSION_ID"
    monkeypatch.setenv("PI_SESSION_ID", "pi-session-123")
    assert ambient_host_thread_id("pi") == "pi-session-123"
    monkeypatch.delenv("PI_SESSION_ID")
    assert ambient_host_thread_id("pi") is None
