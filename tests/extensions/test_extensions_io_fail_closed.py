"""Adversarial fail-closed regular-file I/O tests for loopx.extensions."""

from __future__ import annotations

import errno
import json
import os
import stat
import struct
import warnings
from pathlib import Path

import pytest

from loopx.extensions import (
    ego_source_reader,
    extensions_regular_file_io,
    external_connector_runtime,
    governed_capability_execution,
    manifest,
    presentation,
    readiness,
    runtime_state,
    ts_runtime,
)

POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symlink/FIFO/permission semantics",
)


def _minimal_png_bytes(width: int = 8, height: int = 8) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"


def test_extensions_regular_file_io_regular_oversized_dir_and_missing(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    target.write_text('{"ok": true}\n', encoding="utf-8")
    assert extensions_regular_file_io.read_regular_json(target) == {"ok": True}

    with pytest.raises(OSError) as big_exc:
        extensions_regular_file_io.read_regular_bytes(target, max_bytes=4)
    assert big_exc.value.errno == errno.EFBIG

    with pytest.raises(ValueError, match="non-negative"):
        extensions_regular_file_io.read_regular_bytes(target, max_bytes=-1)

    subdir = tmp_path / "dir"
    subdir.mkdir()
    with pytest.raises(OSError) as dir_exc:
        extensions_regular_file_io.read_regular_text(subdir)
    assert dir_exc.value.errno == errno.EINVAL

    with pytest.raises(FileNotFoundError):
        extensions_regular_file_io.read_regular_text(tmp_path / "missing.json")


@POSIX_ONLY
def test_extensions_regular_file_io_rejects_symlinks_hardlinks_and_fifo(tmp_path: Path) -> None:
    secret = tmp_path / "secret.json"
    secret.write_text('{"secret": 1}\n', encoding="utf-8")

    link = tmp_path / "link.json"
    link.symlink_to(secret)
    with pytest.raises(OSError) as link_exc:
        extensions_regular_file_io.read_regular_json(link)
    assert link_exc.value.errno == errno.ELOOP

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "does-not-exist.json")
    with pytest.raises(OSError) as dangling_exc:
        extensions_regular_file_io.read_regular_json(dangling)
    assert dangling_exc.value.errno == errno.ELOOP

    hard = tmp_path / "hard.json"
    os.link(secret, hard)
    with pytest.raises(OSError) as hard_exc:
        extensions_regular_file_io.read_regular_json(hard, require_single_link=True)
    assert hard_exc.value.errno == errno.EMLINK

    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)
    with pytest.raises(OSError) as fifo_exc:
        extensions_regular_file_io.read_regular_text(fifo)
    assert fifo_exc.value.errno == errno.EINVAL

    fifo_link = tmp_path / "fifo-link"
    fifo_link.symlink_to(fifo)
    with pytest.raises(OSError) as resolved_fifo_exc:
        extensions_regular_file_io.open_resolved_regular_binary_read(fifo_link)
    assert resolved_fifo_exc.value.errno == errno.EINVAL

    resolved, opened, stream = extensions_regular_file_io.open_resolved_regular_binary_read(link)
    with stream:
        assert resolved == secret.resolve()
        assert opened.st_size == secret.stat().st_size
        assert stream.read() == secret.read_bytes()


@POSIX_ONLY
def test_runtime_state_read_and_write_fail_closed_and_avoid_predictable_tmp(tmp_path: Path) -> None:
    missing = tmp_path / "missing-state.json"
    assert runtime_state._read_state(missing)["extensions"] == {}

    valid = tmp_path / "valid-state.json"
    runtime_state._write_state(valid, runtime_state._empty_state())
    assert stat.S_IMODE(valid.stat().st_mode) == 0o600
    assert runtime_state._read_state(valid)["extensions"] == {}

    # Plant a symlink at the old predictable tmp filename to ensure mkstemp ignores it.
    trap_target = tmp_path / "trap.txt"
    trap_target.write_text("untouched", encoding="utf-8")
    predictable_tmp = tmp_path / f".{valid.name}.tmp.{os.getpid()}"
    predictable_tmp.symlink_to(trap_target)
    runtime_state._write_state(valid, runtime_state._empty_state())
    assert trap_target.read_text(encoding="utf-8") == "untouched"

    link = tmp_path / "state-link.json"
    link.symlink_to(valid)
    dangling = tmp_path / "state-dangling.json"
    dangling_target = tmp_path / "should-not-exist.json"
    dangling.symlink_to(dangling_target)
    fifo = tmp_path / "state.fifo"
    os.mkfifo(fifo)

    for bad_path in (link, dangling, fifo):
        with pytest.raises(ValueError, match="extension runtime state is unreadable"):
            runtime_state._read_state(bad_path)

    for bad_write in (link, dangling):
        with pytest.raises(OSError) as write_exc:
            runtime_state._write_state(bad_write, runtime_state._empty_state())
        assert write_exc.value.errno == errno.ELOOP
    assert not dangling_target.exists()


@POSIX_ONLY
def test_readiness_handles_fifo_without_blocking_and_closes_script_fd(tmp_path: Path) -> None:
    fifo = tmp_path / "tool.fifo"
    os.mkfifo(fifo)
    assert readiness._file_identity(fifo, executable=False) is None
    assert readiness._python_executable_for_script(fifo) is None

    fifo_link = tmp_path / "tool-link"
    fifo_link.symlink_to(fifo)
    assert readiness._file_identity(fifo_link, executable=False) is None

    script = tmp_path / "demo-script"
    script.write_text("#!/usr/bin/env nonexistent-interpreter-xyz\nprint('hi')\n", encoding="utf-8")
    script.chmod(0o755)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        assert readiness._python_executable_for_script(script) is None
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]
    identified = readiness._file_identity(script, executable=True)
    assert identified is not None and identified[0] == script.resolve()


@POSIX_ONLY
def test_presentation_preserves_leaf_symlink_and_rejects_bad_projection_files(tmp_path: Path) -> None:
    state_file = tmp_path / "state.json"
    proj_root = presentation.default_extension_projection_root(state_file)
    ext_dir = proj_root / "demo-ext"
    ext_dir.mkdir(parents=True)

    sibling = ext_dir / "other.json"
    sibling.write_text('{"other": true}\n', encoding="utf-8")
    in_root_link = ext_dir / "surface-a.json"
    in_root_link.symlink_to(sibling)

    resolved_path = presentation._extension_projection_path(
        state_file, extension_id="demo-ext", surface_id="surface-a"
    )
    assert resolved_path.is_symlink()

    with pytest.raises(OSError) as write_exc:
        presentation._atomic_write_projection(resolved_path, {"ok": True})
    assert write_exc.value.errno == errno.ELOOP
    assert sibling.read_text(encoding="utf-8") == '{"other": true}\n'

    dangling_target = ext_dir / "missing-target.json"
    dangling = ext_dir / "surface-b.json"
    dangling.symlink_to(dangling_target)
    dangling_path = presentation._extension_projection_path(
        state_file, extension_id="demo-ext", surface_id="surface-b"
    )
    assert dangling_path.is_symlink()
    with pytest.raises(OSError) as dangling_write_exc:
        presentation._atomic_write_projection(dangling_path, {"ok": True})
    assert dangling_write_exc.value.errno == errno.ELOOP
    assert not dangling_target.exists()


@POSIX_ONLY
def test_external_connector_runtime_fails_closed_on_symlinks_dangling_and_fifo(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    local_dir = project / ".local" / "connector"
    local_dir.mkdir(parents=True)

    victim = local_dir / "victim.json"
    victim.write_text('{"keep": true}\n', encoding="utf-8")
    cursor_link = local_dir / "cursor.json"
    cursor_link.symlink_to(victim)

    resolved_cursor = external_connector_runtime._resolve_owner_local_path(
        project=project,
        ref=".local/connector/cursor.json",
        field="cursor_ref",
    )
    assert resolved_cursor.is_symlink()

    with pytest.raises(ValueError, match="cursor state is unreadable"):
        external_connector_runtime._load_cursor_state(resolved_cursor)

    with pytest.raises(OSError) as write_exc:
        external_connector_runtime._write_private_json_atomic(resolved_cursor, {"a": 1})
    assert write_exc.value.errno == errno.ELOOP
    assert victim.read_text(encoding="utf-8") == '{"keep": true}\n'

    dangling_cursor = local_dir / "dangling-cursor.json"
    dangling_cursor.symlink_to(local_dir / "absent.json")
    with pytest.raises(ValueError, match="cursor state is unreadable"):
        external_connector_runtime._load_cursor_state(dangling_cursor)

    fifo_cursor = local_dir / "fifo-cursor.json"
    os.mkfifo(fifo_cursor)
    with pytest.raises(ValueError, match="cursor state is unreadable"):
        external_connector_runtime._load_cursor_state(fifo_cursor)

    inbox = local_dir / "inbox"
    events_dir = inbox / "events"
    events_dir.mkdir(parents=True)
    linked_event = events_dir / "01.json"
    linked_event.symlink_to(victim)
    with pytest.raises(ValueError, match="inbox event is unreadable"):
        external_connector_runtime._stored_events(inbox)
    linked_event.unlink()

    fifo_event = events_dir / "02.json"
    os.mkfifo(fifo_event)
    with pytest.raises(ValueError, match="inbox event is unreadable"):
        external_connector_runtime._stored_events(inbox)
    fifo_event.unlink()

    events_dir.rmdir()
    outside_events = local_dir / "outside-events"
    outside_events.mkdir()
    events_dir.symlink_to(outside_events, target_is_directory=True)
    with pytest.raises(ValueError, match="inbox event is unreadable"):
        external_connector_runtime._stored_events(inbox)


@POSIX_ONLY
def test_governed_capability_journal_rejects_symlinks_fifo_and_loose_mode(tmp_path: Path) -> None:
    missing = tmp_path / "capability-000000000000000000000000.json"
    with pytest.raises(ValueError, match="does not exist"):
        governed_capability_execution._read_journal(missing)

    journal = tmp_path / "capability-111111111111111111111111.json"
    payload = {
        "schema_version": governed_capability_execution.GOVERNED_CAPABILITY_RUN_SCHEMA_VERSION,
        "invocation_id": "capability-111111111111111111111111",
    }
    journal.write_text(json.dumps(payload), encoding="utf-8")
    journal.chmod(0o600)
    assert governed_capability_execution._read_journal(journal)["invocation_id"] == payload["invocation_id"]

    link = tmp_path / "capability-222222222222222222222222.json"
    link.symlink_to(journal)
    with pytest.raises(ValueError, match="journal is unreadable"):
        governed_capability_execution._read_journal(link)

    dangling = tmp_path / "capability-333333333333333333333333.json"
    dangling.symlink_to(tmp_path / "missing.json")
    with pytest.raises(ValueError, match="journal is unreadable"):
        governed_capability_execution._read_journal(dangling)

    fifo = tmp_path / "capability-444444444444444444444444.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="journal is unreadable"):
        governed_capability_execution._read_journal(fifo)

    journal.chmod(0o644)
    with pytest.raises(ValueError, match="must use mode 0600"):
        governed_capability_execution._read_journal(journal)


@POSIX_ONLY
def test_manifest_and_ts_runtime_and_ego_reader_fail_closed(tmp_path: Path) -> None:
    ext_root = tmp_path / "ext"
    ext_root.mkdir()
    real_toml = ext_root / "real.toml"
    real_toml.write_text('schema_version = "loopx_extension_manifest_v0"\n', encoding="utf-8")
    link_toml = ext_root / "extension.toml"
    link_toml.symlink_to(real_toml)
    with pytest.raises(ValueError, match="cannot read extension manifest"):
        manifest.load_extension_manifest(link_toml)

    fifo_toml = ext_root / "fifo.toml"
    os.mkfifo(fifo_toml)
    with pytest.raises(ValueError, match="cannot read extension manifest"):
        manifest.load_extension_manifest(fifo_toml)

    profile_target = ext_root / "real-profile.json"
    profile_target.write_text("{}", encoding="utf-8")
    profile_link = ext_root / "profile-link.json"
    profile_link.symlink_to(profile_target)
    with pytest.raises(ValueError, match="integration_profile is unreadable"):
        manifest._integration_profile(
            real_toml,
            "profile-link.json",
            capability_id="demo-cap",
            runtime={"protocol": "json_stdio_v0"},
            context="demo",
        )

    oversized_profile = ext_root / "oversized-profile.json"
    oversized_profile.write_bytes(b" " * (manifest.MAX_INTEGRATION_PROFILE_BYTES + 1))
    with pytest.raises(ValueError, match="exceeds 65536 bytes"):
        manifest._integration_profile(
            real_toml,
            "oversized-profile.json",
            capability_id="demo-cap",
            runtime={"protocol": "json_stdio_v0"},
            context="demo",
        )

    fifo_ts = ext_root / "entry.ts"
    os.mkfifo(fifo_ts)
    with pytest.raises(ValueError, match="escapes allowed root"):
        ts_runtime._compute_ts_module_tree_digest(fifo_ts, ext_root.resolve())

    # Ego image reader rejects symlinked screenshot path and accepts regular PNG.
    url = "https://example.com/post"
    marker_line = (
        ego_source_reader.MARKER
        + json.dumps(
            {
                "url": url,
                "requested_url": url,
                "canonical_url": url,
                "index": 0,
                "alt": "chart",
            }
        )
    )
    png_file = tmp_path / "shot.png"
    png_file.write_bytes(_minimal_png_bytes())
    ok_res = ego_source_reader._image_result(marker_line, "", url, 0, str(png_file))
    assert ok_res["ok"] is True

    png_link = tmp_path / "shot-link.png"
    png_link.symlink_to(png_file)
    bad_res = ego_source_reader._image_result(marker_line, "", url, 0, str(png_link))
    assert bad_res == {"ok": False, "error": "browser_image_result_invalid"}

    png_fifo = tmp_path / "shot.fifo"
    os.mkfifo(png_fifo)
    fifo_res = ego_source_reader._image_result(marker_line, "", url, 0, str(png_fifo))
    assert fifo_res == {"ok": False, "error": "browser_image_result_invalid"}
