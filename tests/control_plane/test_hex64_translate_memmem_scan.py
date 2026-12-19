from __future__ import annotations

from loopx.cli_commands.context_delivery_retention_scan import (
    _compile_needle_groups,
    _scan_window_needles,
)


def test_scan_window_needles_hex64_translate_memmem_handles_case_boundaries_and_long_runs() -> None:
    dig_a = (b"a1b2c3d4" * 8)
    dig_b = (b"deadbeef" * 8)
    dig_c = (b"01234567" * 8)
    dig_miss = (b"ffffffff" * 8)
    groups, hex_set, hex_buckets, other = _compile_needle_groups(
        (b"context-abc123", dig_a, dig_b, dig_c, dig_miss)
    )

    # 1) Exact 64-hex at start (uppercase), embedded inside >64-hex run (mixed case),
    #    63-hex near-miss, and exact 64-hex flush at EOF without trailing delimiter.
    window = (
        dig_a.upper()
        + b" non-hex "
        + b"0000" + dig_b[:32].upper() + dig_b[32:] + b"9999"
        + b" short:" + dig_miss[:63]
        + b" context-abc123 "
        + dig_c
    )
    matched: set[bytes] = set()
    assert _scan_window_needles(window, groups, hex_set, hex_buckets, other, matched) is True
    assert matched == {b"context-abc123", dig_a, dig_b, dig_c}

    # 2) Early-exit mode (matched_out=None) matches and rejects accurately.
    assert _scan_window_needles(dig_b.upper(), (), hex_set, hex_buckets, (), None) is True
    assert _scan_window_needles(b"only 63 hex: " + dig_b[:63], (), hex_set, hex_buckets, (), None) is False
    assert _scan_window_needles(b"zzzz" * 100, (), hex_set, hex_buckets, (), None) is False
