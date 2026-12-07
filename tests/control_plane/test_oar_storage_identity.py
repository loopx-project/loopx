from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path

import pytest

from loopx.hosts import oar_client
from loopx.hosts.oar_client import OarSessionClient


def test_shared_runtime_uses_the_configured_session_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "host"
    db_a = tmp_path / "state" / "a.sqlite"
    db_b = tmp_path / "state" / "b.sqlite"
    legacy_a = tmp_path / "legacy-a"
    legacy_b = tmp_path / "legacy-b"
    for directory in (legacy_a, legacy_b):
        session = directory / "same-id"
        session.mkdir(parents=True)
        (session / "session.json").write_text(json.dumps({
            "schema_version": "loopx_chat_session_v1", "session_id": "same-id",
        }))
        (session / "messages.jsonl").write_text(json.dumps({"text": directory.name}) + "\n")

    monkeypatch.setenv("LOOPX_OAR_SESSIONS_DB", "  ")
    monkeypatch.delenv("LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR", raising=False)
    disabled = OarSessionClient(runtime_dir=runtime, idle_ms=30_000)
    # Relative environment paths historically use the daemon's working directory.
    root = oar_client._repo_root()
    env_db = os.path.relpath(db_a, root) if db_a.drive == root.drive else str(db_a)
    monkeypatch.setenv("LOOPX_OAR_SESSIONS_DB", f" {env_db} ")
    monkeypatch.setenv("LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR", str(legacy_a))
    enabled = OarSessionClient(runtime_dir=runtime, idle_ms=30_000)
    monkeypatch.setenv("LOOPX_OAR_SESSIONS_DB", str(db_b))
    other_db = OarSessionClient(runtime_dir=runtime, idle_ms=30_000)
    monkeypatch.setenv("LOOPX_OAR_LEGACY_CHAT_SESSIONS_DIR", str(legacy_b))
    other_legacy = OarSessionClient(runtime_dir=runtime, idle_ms=30_000)
    explicit = OarSessionClient(
        runtime_dir=runtime, idle_ms=30_000, sessions_db_path=db_a,
        legacy_chat_sessions_dir=legacy_a,
    )

    clients = (disabled, enabled, other_db, other_legacy, explicit)
    with ExitStack() as cleanup:
        pids = set()
        for client in clients:
            cleanup.callback(client.close_transport)
            health = client.health()
            if health["pid"] not in pids:
                cleanup.callback(client.shutdown)
            pids.add(health["pid"])

        assert disabled.health()["sessions_db_path"] is None
        assert enabled.health()["sessions_db_path"] == str(db_a)
        assert other_db.health()["sessions_db_path"] == str(db_b)
        assert len(pids) == 4
        assert explicit.health()["pid"] == enabled.health()["pid"]
        assert other_db.read_persisted_session("same-id")["legacy_messages"] == [{"text": "legacy-a"}]
        assert other_legacy.read_persisted_session("same-id")["legacy_messages"] == [{"text": "legacy-b"}]
