from __future__ import annotations

import http.client
import json
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest

from loopx.chat_server import ChatHTTPServer, ChatRequestHandler
from loopx.control_plane.state_recovery_io import StateRecoveryError, _regular_input
from loopx.presentation import content_media_api as media_api
from loopx.presentation.goal_storage_api import GoalStorageRequestMixin


@contextmanager
def _chat_server(runtime_root: Path, registry_path: Path) -> Iterator[tuple[str, int]]:
    instance = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    instance.runtime_root = runtime_root
    instance.registry_path = registry_path
    instance.verbose = False
    thread = threading.Thread(target=instance.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = instance.server_address[:2]
        yield str(host), int(port)
    finally:
        instance.shutdown()
        instance.server_close()
        thread.join(timeout=5)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs are required")
def test_state_recovery_regular_input_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "backup.tar.gz"
    os.mkfifo(fifo)
    os.chmod(fifo, 0o600)

    started = time.monotonic()
    with pytest.raises(StateRecoveryError) as exc_info:
        with _regular_input(fifo, 1024):
            pass
    assert time.monotonic() - started < 2.0
    assert exc_info.value.code == "recovery_input_not_regular"

    # Positive control: valid private regular file opens cleanly.
    regular = tmp_path / "valid.json"
    regular.write_bytes(b'{"ok":true}')
    os.chmod(regular, 0o600)
    with _regular_input(regular, 1024) as handle:
        assert handle.read() == b'{"ok":true}'


def test_content_media_file_rejects_fifo_directory_and_duplicate_range_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")

    artifact_target: dict[str, Path] = {}

    class _FakeWorkspace:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def file(self, _ident: str, _name: str, *, expected_revision: int | None = None) -> Path:
            return artifact_target["path"]

    monkeypatch.setattr(media_api, "source_registry_for_goal", lambda _reg, _gid: registry_path)
    monkeypatch.setattr(media_api, "MediaWorkspace", _FakeWorkspace)

    query = "/api/chat/content-media/file?goal_id=demo-goal&composition_id=comp-1&file=clip.mp4"

    with _chat_server(tmp_path, registry_path) as address:
        # 1. Directory target must return clean 404 before sending 200 headers.
        dir_target = tmp_path / "as-dir"
        dir_target.mkdir()
        artifact_target["path"] = dir_target
        conn = http.client.HTTPConnection(*address, timeout=2)
        conn.request("GET", query)
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        assert resp.status == 404
        assert body["ok"] is False

        # 2. POSIX FIFO target must fail closed promptly without blocking the server.
        if hasattr(os, "mkfifo"):
            fifo_target = tmp_path / "clip.fifo"
            os.mkfifo(fifo_target)
            artifact_target["path"] = fifo_target
            started = time.monotonic()
            conn = http.client.HTTPConnection(*address, timeout=2)
            conn.request("GET", query)
            resp = conn.getresponse()
            body = json.loads(resp.read())
            conn.close()
            assert time.monotonic() - started < 2.0
            assert resp.status == 404
            assert body["ok"] is False

        # 3. Regular file positive control + duplicate Range header rejection.
        regular_target = tmp_path / "clip.mp4"
        regular_target.write_bytes(b"0123456789abcdef")
        artifact_target["path"] = regular_target

        conn = http.client.HTTPConnection(*address, timeout=2)
        conn.request("GET", query, headers={"Range": "bytes=0-3"})
        resp = conn.getresponse()
        assert resp.status == 206
        assert resp.read() == b"0123"
        conn.close()

        conn = http.client.HTTPConnection(*address, timeout=2)
        conn.putrequest("GET", query)
        conn.putheader("Range", "bytes=0-3")
        conn.putheader("Range", "bytes=4-7")
        conn.endheaders()
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        assert resp.status == 404
        assert body["ok"] is False


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs are required")
def test_goal_storage_preview_read_handles_fifo_swap_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    preview = tmp_path / "preview.json"
    preview.write_text('{"carrier": null}', encoding="utf-8")
    real_lstat = Path.lstat

    def swapping_lstat(self: Path) -> os.stat_result:
        observed = real_lstat(self)
        if self == preview:
            # Simulate a TOCTOU swap from regular file to POSIX FIFO between lstat and os.open.
            self.unlink()
            os.mkfifo(self)
        return observed

    monkeypatch.setattr(Path, "lstat", swapping_lstat)
    mixin = GoalStorageRequestMixin()
    started = time.monotonic()
    with pytest.raises(OSError, match="storage preview changed during read"):
        mixin._storage_preview_read(preview, "demo-goal")
    assert time.monotonic() - started < 2.0
