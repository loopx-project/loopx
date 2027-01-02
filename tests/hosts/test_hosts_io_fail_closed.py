"""Adversarial fail-closed regular-file I/O tests for loopx.hosts."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import plistlib
import stat
from pathlib import Path

import pytest

from loopx.hosts import (
    checkpoint_retention,
    codex_checkpoint,
    hosts_regular_file_io,
    slash_command_config_io,
)
from loopx.hosts.agy import hooks_sync, launchd_watchdog, thread_activity
from loopx.hosts.zcode_goal_mode import diagnostics as zcode_diagnostics

POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX symlink/FIFO/permission semantics",
)


def test_hosts_regular_file_io_regular_oversized_dir_and_missing(tmp_path: Path) -> None:
    target = tmp_path / "data.json"
    target.write_text('{"ok": true}\n', encoding="utf-8")
    assert hosts_regular_file_io.read_regular_json(target) == {"ok": True}

    with pytest.raises(OSError) as big_exc:
        hosts_regular_file_io.read_regular_bytes(target, max_bytes=4)
    assert big_exc.value.errno == errno.EFBIG

    with pytest.raises(ValueError, match="non-negative"):
        hosts_regular_file_io.read_regular_bytes(target, max_bytes=-1)

    subdir = tmp_path / "dir"
    subdir.mkdir()
    with pytest.raises(OSError) as dir_exc:
        hosts_regular_file_io.read_regular_text(subdir)
    assert dir_exc.value.errno == errno.EINVAL

    with pytest.raises(FileNotFoundError):
        hosts_regular_file_io.read_regular_text(tmp_path / "missing.json")


@POSIX_ONLY
def test_hosts_regular_file_io_rejects_symlinks_hardlinks_fifo_and_exclusive_write(
    tmp_path: Path,
) -> None:
    secret = tmp_path / "secret.json"
    secret.write_text('{"secret": 1}\n', encoding="utf-8")

    link = tmp_path / "link.json"
    link.symlink_to(secret)
    with pytest.raises(OSError) as link_exc:
        hosts_regular_file_io.read_regular_json(link)
    assert link_exc.value.errno == errno.ELOOP

    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "absent.json")
    with pytest.raises(OSError) as dangling_exc:
        hosts_regular_file_io.read_regular_json(dangling)
    assert dangling_exc.value.errno == errno.ELOOP

    hard = tmp_path / "hard.json"
    os.link(secret, hard)
    with pytest.raises(OSError) as hard_exc:
        hosts_regular_file_io.read_regular_bytes(hard, require_single_link=True)
    assert hard_exc.value.errno == errno.EMLINK

    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)
    with pytest.raises(OSError) as fifo_exc:
        hosts_regular_file_io.read_regular_text(fifo)
    assert fifo_exc.value.errno == errno.EINVAL

    created = tmp_path / "exclusive.json"
    with hosts_regular_file_io.open_exclusive_regular_write(created, mode=0o600) as handle:
        handle.write(b"{}")
    assert stat.S_IMODE(created.stat().st_mode) == 0o600

    with pytest.raises(FileExistsError):
        hosts_regular_file_io.open_exclusive_regular_write(created, mode=0o600)

    with pytest.raises(OSError) as excl_link_exc:
        hosts_regular_file_io.open_exclusive_regular_write(link, mode=0o600)
    assert excl_link_exc.value.errno == errno.ELOOP

    with pytest.raises(OSError) as atomic_link_exc:
        hosts_regular_file_io.atomic_write_regular_bytes(
            link, b"overwrite", reject_existing_symlink=True
        )
    assert atomic_link_exc.value.errno == errno.ELOOP
    assert secret.read_text(encoding="utf-8") == '{"secret": 1}\n'


@POSIX_ONLY
def test_slash_command_config_io_fails_closed_on_symlinks_dangling_and_fifo(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"plugin": ["loopx-goal"]}\n', encoding="utf-8")

    # opencode_direct_goal_plugin_conflicts treats symlinks, dangling symlinks, and FIFOs as invalid.
    for case_name, setup in (
        ("link", lambda p: p.symlink_to(outside)),
        ("dangling", lambda p: p.symlink_to(tmp_path / "missing.json")),
        ("fifo", lambda p: os.mkfifo(p)),
    ):
        root = tmp_path / f"oc-{case_name}"
        root.mkdir()
        cfg = root / "opencode.json"
        setup(cfg)
        conflicts, invalid = slash_command_config_io.opencode_direct_goal_plugin_conflicts(
            root, frozenset({"loopx-goal"})
        )
        assert conflicts == []
        assert invalid == [str(cfg)]

    # target_package_dependencies refuses symlink, dangling symlink, and FIFO without touching targets.
    pkg_dangling_target = tmp_path / "should-not-create-pkg.json"
    pkg_dangling = tmp_path / "dangling-package.json"
    pkg_dangling.symlink_to(pkg_dangling_target)
    assert (
        slash_command_config_io.target_package_dependencies(
            pkg_dangling, {"dep": "1.0.0"}, execute=True
        )
        == "blocked_invalid_user_package_json"
    )
    assert not pkg_dangling_target.exists()

    pkg_link = tmp_path / "link-package.json"
    pkg_link.symlink_to(outside)
    assert (
        slash_command_config_io.target_package_dependencies(
            pkg_link, {"dep": "1.0.0"}, execute=True
        )
        == "blocked_invalid_user_package_json"
    )
    assert outside.read_text(encoding="utf-8") == '{"plugin": ["loopx-goal"]}\n'

    pkg_fifo = tmp_path / "fifo-package.json"
    os.mkfifo(pkg_fifo)
    assert (
        slash_command_config_io.target_package_dependencies(
            pkg_fifo, {"dep": "1.0.0"}, execute=True
        )
        == "blocked_invalid_user_package_json"
    )

    # write_json_atomic preserves existing regular file mode and rejects symlinks.
    regular_cfg = tmp_path / "regular.json"
    regular_cfg.write_text('{"a": 1}\n', encoding="utf-8")
    regular_cfg.chmod(0o640)
    slash_command_config_io.write_json_atomic(regular_cfg, {"a": 2})
    assert json.loads(regular_cfg.read_text(encoding="utf-8")) == {"a": 2}
    assert stat.S_IMODE(regular_cfg.stat().st_mode) == 0o640

    with pytest.raises(OSError) as write_link_exc:
        slash_command_config_io.write_json_atomic(pkg_link, {"a": 3})
    assert write_link_exc.value.errno == errno.ELOOP

    # merge_managed_json_entry treats dangling symlink config as invalid_status (never empty {}).
    marker = tmp_path / "marker.json"
    dangling_cfg = tmp_path / "dangling-cfg.json"
    dangling_cfg.symlink_to(tmp_path / "missing-cfg.json")
    assert (
        slash_command_config_io.merge_managed_json_entry(
            config_path=dangling_cfg,
            marker_path=marker,
            marker_section="hooks",
            marker_schema_version="v0",
            entry_key="loopx",
            container_key=None,
            legacy_container_key=None,
            invalid_status="blocked_invalid",
            user_owned_status="user_owned",
            missing_dependency_status="missing_dep",
            entry_factory=lambda: {"enabled": True},
            resolve_before_dry_run=False,
            uninstall=False,
            execute=True,
        )
        == "blocked_invalid"
    )


@POSIX_ONLY
def test_agy_hooks_sync_launchd_watchdog_and_thread_activity_fail_closed(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "hooks.marker.json"
    outside = tmp_path / "outside-hooks.json"
    outside.write_text("{}\n", encoding="utf-8")

    for name, setup in (
        ("link", lambda p: p.symlink_to(outside)),
        ("dangling", lambda p: p.symlink_to(tmp_path / "absent-hooks.json")),
        ("fifo", lambda p: os.mkfifo(p)),
    ):
        cfg = tmp_path / f"hooks-{name}.json"
        setup(cfg)
        assert (
            hooks_sync.merge_antigravity_hooks_json(
                config_path=cfg,
                marker_path=marker,
                marker_schema_version="v0",
                uninstall=False,
                execute=False,
            )
            == "blocked_invalid_antigravity_hooks_json"
        )

    # _write_plist_atomic ignores predictable .tmp symlink trap and refuses symlink plist target.
    plist_path = tmp_path / "com.loopx.agy-watchdog.demo.plist"
    trap_target = tmp_path / "trap.bin"
    trap_target.write_bytes(b"untouched")
    predictable_tmp = plist_path.with_suffix(".tmp")
    predictable_tmp.symlink_to(trap_target)

    stdout_log = tmp_path / "logs" / "out.log"
    payload: dict[str, object] = {
        "Label": "com.loopx.agy-watchdog.demo",
        "StandardOutPath": str(stdout_log),
        "ProgramArguments": ["/usr/bin/true"],
    }
    launchd_watchdog._write_plist_atomic(plist_path, payload)
    assert trap_target.read_bytes() == b"untouched"
    assert plistlib.loads(plist_path.read_bytes())["Label"] == "com.loopx.agy-watchdog.demo"
    assert stat.S_IMODE(plist_path.stat().st_mode) == 0o644

    plist_link = tmp_path / "com.loopx.agy-watchdog.link.plist"
    plist_link.symlink_to(trap_target)
    with pytest.raises(OSError) as plist_link_exc:
        launchd_watchdog._write_plist_atomic(plist_link, payload)
    assert plist_link_exc.value.errno == errno.ELOOP
    assert trap_target.read_bytes() == b"untouched"

    # thread_activity ignores FIFO plist without blocking.
    agents_dir = tmp_path / "LaunchAgents"
    agents_dir.mkdir()
    os.mkfifo(agents_dir / "com.loopx.agy-watchdog.fifo.plist")
    assert thread_activity.installed_antigravity_watchdogs(launch_agents_dir=agents_dir) == {}


@POSIX_ONLY
def test_checkpoint_retention_codex_checkpoint_and_zcode_diagnostics_fail_closed(
    tmp_path: Path,
) -> None:
    bank = tmp_path / "bank"
    bank.mkdir()
    fifo_policy = tmp_path / "policy.fifo"
    os.mkfifo(fifo_policy)
    with pytest.raises(OSError) as pol_exc:
        checkpoint_retention.retention_policy_bytes(bank, request_file=fifo_policy)
    assert pol_exc.value.errno == errno.EINVAL

    cfg = tmp_path / "config.toml"
    cfg.write_text('model = "gpt-5"\nmodel_reasoning_effort = "high"\n', encoding="utf-8")
    digest = hashlib.sha256(cfg.read_bytes()).hexdigest()
    cfg_link = tmp_path / "config-link.toml"
    cfg_link.symlink_to(cfg)
    with pytest.raises(OSError) as cfg_exc:
        codex_checkpoint.checkpoint_destination_config(cfg_link, digest)
    assert cfg_exc.value.errno == errno.ELOOP

    # zcode diagnostics _read_json rejects symlinks, FIFOs, and oversized JSON cleanly.
    meta = tmp_path / "package.json"
    meta.write_text('{"name": "zcode", "version": "1.2.3"}\n', encoding="utf-8")
    assert zcode_diagnostics._read_json(meta) == {"name": "zcode", "version": "1.2.3"}

    meta_link = tmp_path / "package-link.json"
    meta_link.symlink_to(meta)
    assert zcode_diagnostics._read_json(meta_link) is None

    meta_fifo = tmp_path / "package.fifo"
    os.mkfifo(meta_fifo)
    assert zcode_diagnostics._read_json(meta_fifo) is None
