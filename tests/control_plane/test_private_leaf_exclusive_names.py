"""Windows exclusive-name verdicts for private leaves; POSIX nlink stays authoritative.

On Windows the by-name stat query can misreport link counts (8.3 aliases,
filter-driver fast paths), so a private leaf's exclusivity is its full name
set: every name the inode carries must live inside the admitted private
parent. The normalization and verdict are pure; only the native enumeration
wrapping them is Windows-resident.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path

import pytest

from loopx.control_plane.runtime.private_permissions import (
    _windows_leaf_name_contained,
    _windows_strip_device_prefix,
    require_private_path,
    windows_snapshot_identity_receipt,
)

PARENT = r"C:\Users\u\AppData\Local\Temp\loopx-effect-ab12cd34"


def test_leaf_name_inside_the_private_parent_is_contained() -> None:
    assert _windows_leaf_name_contained(PARENT + r"\response.json", PARENT)


def test_leaf_name_verdict_is_case_insensitive() -> None:
    assert _windows_leaf_name_contained(
        PARENT + r"\RESPONSE.JSON", PARENT.lower(),
    )


def test_leaf_name_in_a_sibling_directory_is_not_contained() -> None:
    assert not _windows_leaf_name_contained(
        PARENT + "-other\\response.json", PARENT,
    )


def test_hard_linked_name_outside_the_parent_is_not_contained() -> None:
    assert not _windows_leaf_name_contained(
        r"C:\Shared\sentinel.json", PARENT,
    )


def test_device_prefix_is_stripped_for_verdicts() -> None:
    assert _windows_strip_device_prefix("\\\\?\\" + PARENT + "\\response.json") == (
        PARENT + "\\response.json"
    )
    assert _windows_strip_device_prefix("\\\\?\\UNC\\server\\share\\leaf.json") == (
        "\\\\server\\share\\leaf.json"
    )
    assert _windows_strip_device_prefix(PARENT + "\\leaf.json") == PARENT + "\\leaf.json"


def test_prefixed_hard_linked_name_outside_the_parent_is_not_contained() -> None:
    # FindFirstFileNameW enumerates \\?\-prefixed names; the verdict applies to
    # the ordinary spelling.
    assert not _windows_leaf_name_contained(
        "\\\\?\\C:\\Shared\\sentinel.json", PARENT,
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX nlink admission")
def test_posix_hard_link_admission_is_unchanged(tmp_path: Path) -> None:
    directory = Path(tempfile.mkdtemp(prefix="loopx-effect-", dir=tmp_path))
    sentinel = tmp_path / "sentinel.json"
    sentinel.write_bytes(b'{"sentinel":"keep"}')
    link = directory / "response.json"
    os.link(sentinel, link)
    with pytest.raises(OSError, match="private IO path is not a regular owned leaf"):
        require_private_path(link)
    assert sentinel.read_bytes() == b'{"sentinel":"keep"}'


def test_posix_exclusive_leaf_still_reads_ordinary_mode_facts(tmp_path: Path) -> None:
    directory = Path(tempfile.mkdtemp(prefix="loopx-effect-", dir=tmp_path))
    leaf = directory / "response.json"
    leaf.write_bytes(b"{}")
    leaf.chmod(0o600)
    require_private_path(leaf)
    info = leaf.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def test_identity_receipt_is_lossless_hex_for_an_ordinary_identity() -> None:
    receipt = windows_snapshot_identity_receipt(0x1A2B3C4D, 0x1234)
    assert receipt == {
        "volume_serial_number": "1a2b3c4d",
        "file_index": "0000000000001234",
        "file_index_high": "0000000000000000",
    }
    assert json.loads(json.dumps(receipt)) == receipt


def test_identity_receipt_keeps_a_legal_wide_low_half_lossless() -> None:
    # A legal 64-bit file reference with high-order sequence bits above the
    # 2^53 exact-Number range must survive the JSON boundary unchanged.
    receipt = windows_snapshot_identity_receipt(0xFFFFFFFF, 0x0020000000000001)
    assert receipt["file_index"] == "0020000000000001"
    assert receipt["file_index_high"] == "0000000000000000"


def test_identity_receipt_reports_the_full_128_bit_file_id() -> None:
    # CPython recombines MS-FSCC FILE_ID_INFO.FileId into st_ino; the receipt
    # splits the halves so the Node caller sees the same caliber as libuv.
    receipt = windows_snapshot_identity_receipt(0x1A2B3C4D, (0x1 << 64) | 0x1234)
    assert receipt["file_index"] == "0000000000001234"
    assert receipt["file_index_high"] == "0000000000000001"


def test_identity_receipt_masks_the_volume_serial_to_its_dword_width() -> None:
    receipt = windows_snapshot_identity_receipt((1 << 40) | 0x1A2B3C4D, 0x1234)
    assert receipt["volume_serial_number"] == "1a2b3c4d"
