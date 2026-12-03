"""Byte limits apply to the UTF-8 text delivered by an optional epoch prefetch."""
import sys

import pytest

from loopx.control_plane.turn_driver.epoch_prefetch import _decode_prefetch_output, run_bounded_prefetch_subprocess


@pytest.mark.parametrize(
    ("raw", "cap", "expected", "was_truncated"),
    [
        ("界".encode(), 3, "界", False),
        ("界x".encode(), 3, "界", True),
        ("ab界z".encode(), 4, "ab", True),
        ("a🎯z".encode(), 2, "a", True),
        ("a🎯z".encode(), 3, "a", True),
        ("a🎯z".encode(), 4, "a", True),
        ("a🎯z".encode(), 5, "a🎯", True),
        (b"ab\xff", 3, "ab", True),
        (b"\xff", 3, "\ufffd", False),
        (b"ab\xe7", 6, "ab\ufffd", False),
        (b"", 0, "", False),
    ],
)
def test_decode_prefetch_output(raw, cap, expected, was_truncated):
    kept = bytearray(raw[:cap])
    text, truncated = _decode_prefetch_output(kept, cap, truncated=len(raw) > cap)
    assert (text, truncated) == (expected, was_truncated)
    assert len(text.encode("utf-8")) <= cap


@pytest.mark.skipif(sys.platform == "win32", reason="The prefetch pipe selector requires POSIX file descriptors")
def test_runner_reports_raw_count_when_a_utf8_character_crosses_the_cap(tmp_path):
    path = tmp_path / "source.txt"
    path.write_bytes("ab界z".encode("utf-8"))
    probe = run_bounded_prefetch_subprocess(["cat", str(path)], timeout_ms=2000, max_output_bytes=4)
    assert probe["exit_code"] == 0
    assert probe["prefetched_output"] == "ab"
    assert probe["truncated"] is True
    assert probe["raw_bytes_read"] == 6
