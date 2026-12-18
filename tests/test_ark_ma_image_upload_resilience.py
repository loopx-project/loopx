"""Unit tests for fail-open image attachment compaction and Ark MA large-payload write timeout."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import shutil
import time
from typing import Any

import pytest

import loopx.chat.attachments as attachments_mod
from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
import loopx.control_plane.turn_driver.ark_ma_http_transport as transport_mod


_TINY_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
_TINY_GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"


def _attachment(raw: bytes, *, mime: str = "image/jpeg", name: str = "pic-1") -> dict[str, Any]:
    return {
        "id": "img-1",
        "name": name,
        "mime_type": mime,
        "size": len(raw),
        "data_url": f"data:{mime};base64," + base64.b64encode(raw).decode("ascii"),
    }


def test_compact_image_skips_small_images_and_gifs(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"pillow": 0, "ffmpeg": 0}
    monkeypatch.setattr(
        attachments_mod,
        "_compact_image_bytes_pillow",
        lambda *_a, **_kw: called.__setitem__("pillow", called["pillow"] + 1) or None,
    )
    monkeypatch.setattr(
        attachments_mod,
        "_compact_image_bytes_ffmpeg",
        lambda *_a, **_kw: called.__setitem__("ffmpeg", called["ffmpeg"] + 1) or None,
    )

    small = _attachment(_TINY_JPEG)
    assert attachments_mod.compact_chat_image_attachment(small, max_bytes=1024) == small
    big_gif = _attachment(_TINY_GIF + (b"\x00" * 4096), mime="image/gif")
    assert attachments_mod.compact_chat_image_attachment(big_gif, max_bytes=64) == big_gif
    assert called == {"pillow": 0, "ffmpeg": 0}


def test_compact_image_uses_pillow_or_ffmpeg_and_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    oversized_png = b"\x89PNG\r\n\x1a\n" + (b"x" * 2048)
    src = _attachment(oversized_png, mime="image/png")

    # Pillow succeeds and shrinks -> adopts JPEG bytes and updates mime/size/data_url.
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_pillow", lambda *_a, **_kw: _TINY_JPEG)
    compacted = attachments_mod.compact_chat_image_attachment(src, max_bytes=256)
    assert compacted["mime_type"] == "image/jpeg"
    assert compacted["size"] == len(_TINY_JPEG)
    assert compacted["data_url"] == "data:image/jpeg;base64," + base64.b64encode(_TINY_JPEG).decode("ascii")

    # Pillow unavailable -> falls back to ffmpeg.
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_pillow", lambda *_a, **_kw: None)
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_ffmpeg", lambda *_a, **_kw: _TINY_JPEG)
    compacted_ff = attachments_mod.compact_chat_image_attachment(src, max_bytes=256)
    assert compacted_ff["mime_type"] == "image/jpeg"
    assert compacted_ff["size"] == len(_TINY_JPEG)

    # Non-smaller or invalid magic bytes -> fail-open preserves original attachment verbatim.
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_ffmpeg", lambda *_a, **_kw: b"not-a-jpeg")
    assert attachments_mod.compact_chat_image_attachment(src, max_bytes=256) == src

    monkeypatch.setattr(
        attachments_mod,
        "_compact_image_bytes_ffmpeg",
        lambda *_a, **_kw: _TINY_JPEG + (b"\x00" * (len(oversized_png) + 100)),
    )
    assert attachments_mod.compact_chat_image_attachment(src, max_bytes=256) == src

    # Both backends unavailable -> fail-open preserves original attachment.
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_ffmpeg", lambda *_a, **_kw: None)
    assert attachments_mod.compact_chat_image_attachment(src, max_bytes=256) == src


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not available on host")
def test_compact_image_real_ffmpeg_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify real ffmpeg downscales an oversized synthetic PNG into a smaller valid JPEG."""
    import struct
    import zlib

    width, height = 2200, 1200
    row_seed = bytes(((x * 37 + y * 17) & 0xFF) for y in range(1) for x in range(width * 3))
    rows = b"".join(b"\x00" + bytes((b ^ (y & 0xFF)) for b in row_seed) for y in range(height))

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(rows, level=0)) + _chunk(b"IEND", b"")
    assert len(raw) > 512 * 1024
    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_pillow", lambda *_a, **_kw: None)
    compacted = attachments_mod.compact_chat_image_attachment(_attachment(raw, mime="image/png"))
    assert compacted["mime_type"] == "image/jpeg"
    assert compacted["size"] < len(raw)
    decoded = base64.b64decode(compacted["data_url"].split(",", 1)[1], validate=True)
    assert decoded.startswith(b"\xff\xd8\xff")


def test_ark_ma_chat_adapter_compacts_image_attachments_before_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    oversized_jpeg = _TINY_JPEG[:-2] + (b"\x00" * (600 * 1024)) + b"\xff\xd9"
    captured: list[Any] = []

    class _FakeClient:
        def send_turn_events(self, **kwargs: Any) -> list[dict[str, Any]]:
            captured.append(kwargs.get("content_blocks"))
            return [
                {"id": "evt-1", "type": "agent.message", "content": [{"type": "text", "text": "ok"}]},
                {"id": "evt-2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
            ]

    monkeypatch.setattr(attachments_mod, "_compact_image_bytes_pillow", lambda *_a, **_kw: _TINY_JPEG)
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-demo",
        client=_FakeClient(),
        session_id="sesn-demo-1",
    )
    resp = adapter.start_turn_with_attachments(
        "describe this screenshot",
        attachments=[_attachment(oversized_jpeg, mime="image/jpeg")],
    )
    assert resp["message"] == "ok"
    assert len(captured) == 1 and isinstance(captured[0], list) and len(captured[0]) == 1
    block = captured[0][0]
    assert block["type"] == "image"
    assert block["source"]["media_type"] == "image/jpeg"
    assert base64.b64decode(block["source"]["data"]) == _TINY_JPEG


def test_ark_ma_http_transport_scales_socket_timeout_for_large_post_bodies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_timeouts: list[float] = []

    class _FakeResp(io.BytesIO):
        def __enter__(self) -> "_FakeResp":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def _fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeResp:
        observed_timeouts.append(timeout)
        return _FakeResp(json.dumps({"data": []}).encode("utf-8"))

    monkeypatch.setenv("ARK_API_KEY", "test-key-123")
    monkeypatch.setattr(transport_mod.urllib.request, "urlopen", _fake_urlopen)
    client = transport_mod.ArkMaHttpClient(base_url="https://example.invalid/api/v3")

    client._request_json("POST", "/sessions/s1/events", body={"events": [{"text": "small"}]})
    client._request_json(
        "POST",
        "/sessions/s1/events",
        body={"events": [{"data": "A" * (300 * 1024)}]},
    )
    client._request_json(
        "POST",
        "/sessions/s1/events",
        body={"events": [{"data": "B" * (300 * 1024)}]},
        deadline=time.monotonic() + 25.0,
    )
    assert observed_timeouts[0] == 60.0
    assert observed_timeouts[1] == 180.0
    assert 20.0 <= observed_timeouts[2] <= 26.0
