"""Private snapshot leaves must be exclusive regular files.

A hard link is still a regular file, so rejecting a symlink does not stop a
second name outside the private directory from sharing the inode.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import tempfile
from pathlib import Path

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import private_permissions
from loopx.control_plane.runtime.private_permissions import (
    _WIN_ERROR_HANDLE_EOF,
    _WIN_ERROR_MORE_DATA,
    _enumerate_windows_file_names_contract,
    _format_windows_file_identity,
    _qualify_windows_link_name,
    _require_windows_exclusive_leaf_names,
    protect_private_path,
    require_private_path,
)

_HARDLINK_UNSUPPORTED = {
    errno.EPERM,
    errno.EOPNOTSUPP,
    errno.ENOTSUP,
    errno.EXDEV,
    errno.ENOSYS,
}


def _private_directory(tmp_path: Path) -> Path:
    directory = Path(tempfile.mkdtemp(prefix="loopx-effect-", dir=tmp_path))
    directory.chmod(0o700)
    protect_private_path(directory, directory=True)
    return directory


def _exclusive_leaf(tmp_path: Path, name: str = "response.json") -> tuple[Path, Path, bytes]:
    directory = _private_directory(tmp_path)
    leaf = directory / name
    payload = b'{"sentinel":"keep"}'
    leaf.write_bytes(payload)
    protect_private_path(leaf)
    return directory, leaf, payload


def _hard_linked_leaf(tmp_path: Path) -> tuple[Path, Path, bytes]:
    sentinel = tmp_path / "sentinel.json"
    original = b'{"sentinel":"keep"}'
    sentinel.write_bytes(original)
    directory = _private_directory(tmp_path)
    link = directory / "response.json"
    try:
        os.link(sentinel, link)
    except OSError as exc:
        if exc.errno in _HARDLINK_UNSUPPORTED:
            pytest.skip("this host cannot create a hard link")
        raise
    protect_private_path(link)
    if os.name != "nt":
        assert not stat.S_ISLNK(link.lstat().st_mode)
    with link.open("rb") as opened, sentinel.open("rb") as original_file:
        info = os.fstat(opened.fileno())
        external = os.fstat(original_file.fileno())
    assert stat.S_ISREG(info.st_mode)
    assert info.st_ino == external.st_ino and info.st_dev == external.st_dev
    assert info.st_nlink == 2
    assert sentinel.read_bytes() == original
    return sentinel, link, original


def test_exclusive_private_leaf_is_admitted(tmp_path: Path) -> None:
    _directory, leaf, payload = _exclusive_leaf(tmp_path)
    require_private_path(leaf)
    descriptor = os.open(leaf, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        require_private_path(leaf, descriptor=descriptor)
        assert os.fstat(descriptor).st_nlink == 1
    finally:
        os.close(descriptor)
    assert leaf.read_bytes() == payload


def test_private_directory_keeps_its_ordinary_link_count(tmp_path: Path) -> None:
    directory = _private_directory(tmp_path)
    (directory / "nested").mkdir()
    info = directory.lstat()
    assert stat.S_ISDIR(info.st_mode)
    if os.name == "posix":
        assert info.st_nlink > 1
    require_private_path(directory, directory=True)


def test_require_private_path_rejects_a_hard_linked_leaf(tmp_path: Path) -> None:
    sentinel, link, original = _hard_linked_leaf(tmp_path)
    with pytest.raises(OSError, match="private IO path is not a regular owned leaf"):
        require_private_path(link)
    descriptor = os.open(link, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        with pytest.raises(OSError, match="private IO path is not a regular owned leaf"):
            require_private_path(link, descriptor=descriptor)
    finally:
        os.close(descriptor)
    assert sentinel.read_bytes() == original


def test_snapshot_read_rejects_a_hard_linked_leaf_without_changing_it(tmp_path: Path) -> None:
    sentinel, link, original = _hard_linked_leaf(tmp_path)
    envelope = {
        "schema_version": effect_runtime.EFFECT_RUNTIME_RESPONSE_SCHEMA_VERSION,
        "request_id": "owned-request",
        "ok": True,
        "result_ref": {
            "byte_count": len(original),
            "sha256": hashlib.sha256(original).hexdigest(),
        },
    }
    with pytest.raises(effect_runtime.EffectRuntimeResponseAmbiguous):
        effect_runtime._read_local_snapshot_response(
            envelope,
            link,
            method="goal.checkpoint_read_context.commit",
            request_id="owned-request",
            timeout=10,
        )
    assert sentinel.read_bytes() == original
    with link.open("rb") as opened:
        assert os.fstat(opened.fileno()).st_nlink == 2


def test_windows_exclusive_leaf_name_qualification_uses_verified_volume_root() -> None:
    vol_root = r"\\?\Volume{5477ca26-26a1-4b78-b9f6-0b06c3f3ef20}"
    parent = rf"{vol_root}\tmp\loopx-effect-1"
    leaf = rf"{parent}\response.json"
    # Volume-root-relative names from FindFirstFileNameW resolve against volume_root
    # (never against the process current drive) and expand 8.3 aliases via resolve_long_path.
    assert _qualify_windows_link_name(r"\tmp\loopx-effect-1\response.json", "D:\\") == (
        r"D:\tmp\loopx-effect-1\response.json"
    )
    assert _qualify_windows_link_name(r"\tmp\loopx-effect-1\response.json", vol_root) == leaf
    short_alias = rf"{vol_root}\tmp\LOOPX-~1\RESPON~1.JSO"
    _require_windows_exclusive_leaf_names(
        [r"\tmp\LOOPX-~1\RESPON~1.JSO", r"\tmp\loopx-effect-1\response.json"],
        allowed_parent=parent,
        volume_root=vol_root,
        expected_leaf=leaf,
        resolve_long_path=lambda p: leaf if p == short_alias else p,
    )
    for bad_names in (
        [r"\tmp\loopx-effect-1\response.json", r"\tmp\outside\sentinel.json"],
        [r"\tmp\loopx-effect-1\response.json", r"\tmp\loopx-effect-10\sibling.json"],
        [r"\tmp\loopx-effect-1\response.json", r"\tmp\loopx-effect-1\sub\nested.json"],
        # A case-sensitive directory can retain distinct names after long-name expansion.
        [r"\tmp\loopx-effect-1\response.json", r"\tmp\LoopX-effect-1\sibling.json"],
        [r"\tmp\loopx-effect-1\Response.json"],
        [r"relative\response.json"],
        [],
    ):
        with pytest.raises(OSError, match="private IO path is not a regular owned leaf"):
            _require_windows_exclusive_leaf_names(
                bad_names, allowed_parent=parent, volume_root=vol_root, expected_leaf=leaf,
            )


def test_windows_file_identity_needs_a_successful_full_width_read(monkeypatch) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(private_permissions, "sys", SimpleNamespace(platform="win32"))
    kernel = SimpleNamespace(
        GetFileInformationByHandle=lambda *_: True,
        GetFileType=lambda *_: 1,
        GetFileInformationByHandleEx=lambda *_: False,
    )
    with pytest.raises(OSError):
        private_permissions._win_read_handle_facts(kernel, 42, directory=False)


def test_windows_file_name_enumeration_handles_more_data_and_handle_eof() -> None:
    closed: list[int] = []
    first_calls = 0

    def find_first(_path: str, cap: int) -> tuple[int | None, str | None, int, int]:
        nonlocal first_calls
        first_calls += 1
        if cap < 300:
            return None, None, 320, _WIN_ERROR_MORE_DATA
        return 77, r"\tmp\loopx-effect-1\response.json", 35, 0

    next_step = 0

    def find_next(handle: int, cap: int) -> tuple[bool, str | None, int, int]:
        nonlocal next_step
        assert handle == 77
        if next_step == 0:
            if cap < 310:
                return False, None, 315, _WIN_ERROR_MORE_DATA
            next_step += 1
            return True, r"\tmp\loopx-effect-1\response-alias.json", 40, 0
        return False, None, 0, _WIN_ERROR_HANDLE_EOF

    names = _enumerate_windows_file_names_contract(
        r"D:\tmp\loopx-effect-1\response.json",
        find_first=find_first,
        find_next=find_next,
        find_close=closed.append,
    )
    assert names == [r"\tmp\loopx-effect-1\response.json", r"\tmp\loopx-effect-1\response-alias.json"]
    assert first_calls == 2 and closed == [77]

    # Non-EOF errors (including ERROR_NO_MORE_FILES=18) fail closed and still close the handle.
    closed_err: list[int] = []
    with pytest.raises(OSError, match="private IO path is not a regular owned leaf"):
        _enumerate_windows_file_names_contract(
            r"D:\tmp\loopx-effect-1\response.json",
            find_first=lambda _p, _c: (88, r"\tmp\loopx-effect-1\response.json", 35, 0),
            find_next=lambda _h, _c: (False, None, 0, 18),
            find_close=closed_err.append,
        )
    assert closed_err == [88]

    # Wide 64-bit NTFS IDs (> 2**53) and high halves encode losslessly as fixed-width lowercase hex.
    assert _format_windows_file_identity(0xEF21C578, 0xFFFF000000000001, 0x0000000000000002) == {
        "volume_serial_number": "ef21c578",
        "file_index": "ffff000000000001",
        "file_index_high": "0000000000000002",
    }
