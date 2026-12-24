"""Fail-closed I/O tests for machine_configuration store, transactions, backups, and CLI inputs."""

from __future__ import annotations

from collections.abc import Mapping
import io
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

import pytest

from loopx.capabilities.machine_configuration import cli, store
from loopx.capabilities.machine_configuration.contract import (
    MachineConfigurationNamespace,
    MachineConfigurationRegistry,
)


_POSIX = os.name == "posix"


def _registry() -> MachineConfigurationRegistry:
    def _normalize(value: Mapping[str, Any]) -> dict[str, Any]:
        if value.get("schema_version") != "example_v0":
            raise ValueError("invalid schema_version")
        return dict(value)

    return MachineConfigurationRegistry().register(
        MachineConfigurationNamespace(
            namespace="example",
            schema_versions=frozenset({"example_v0"}),
            normalize=_normalize,
            project_public=dict,
            apply_public_update=lambda _cur, upd: dict(upd),
            title="Example",
            description="Example namespace.",
            default_configuration={"schema_version": "example_v0", "enabled": False},
        )
    )


def _config(enabled: bool = True) -> dict[str, Any]:
    return {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "example": {"schema_version": "example_v0", "enabled": enabled}
        },
    }


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_machine_configuration_store_rejects_symlinks_dangling_dirs_fifos_and_oversized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runtime"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    ext_cfg = external / "configuration.json"
    ext_cfg.write_text(json.dumps(_config()), encoding="utf-8")
    registry = _registry()

    # Symlinked machine/ directory must fail closed on read, stored read, and apply
    (root / "machine").symlink_to(external)
    with pytest.raises(ValueError, match="symlink"):
        store.read_machine_configuration(root, registry=registry)
    with pytest.raises(ValueError, match="symlink"):
        store.read_stored_machine_configuration(root)
    with pytest.raises(ValueError, match="symlink"):
        store.read_stored_machine_configuration(root, source_snapshots={})
    with pytest.raises(ValueError, match="symlink"):
        store.configure_machine_configuration(
            runtime_root=root, configuration=_config(), registry=registry, execute=True
        )

    # Live symlink leaf must NOT pass is_file() and must fail closed on all readers & writers
    (root / "machine").unlink()
    (root / "machine").mkdir()
    cfg_path = root / "machine" / "configuration.json"
    cfg_path.symlink_to(ext_cfg)
    with pytest.raises(ValueError, match="symlink"):
        store.read_machine_configuration(root, registry=registry)
    with pytest.raises(ValueError, match="symlink"):
        store.read_stored_machine_configuration(root)
    with pytest.raises(ValueError, match="symlink"):
        store.read_stored_machine_configuration(root, source_snapshots={})

    # Dangling symlink leaf must fail closed (not return None!)
    cfg_path.unlink()
    cfg_path.symlink_to(external / "missing.json")
    with pytest.raises(ValueError, match="symlink"):
        store.read_machine_configuration(root, registry=registry)
    with pytest.raises(ValueError, match="symlink"):
        store.read_stored_machine_configuration(root)
    with pytest.raises(ValueError, match="broken symbolic link"):
        store.read_stored_machine_configuration(root, source_snapshots={})

    # Internal regular symlink is witnessed ONLY for backup snapshots (still rejects FIFO/external)
    internal_target = root / "internal-alias.json"
    internal_target.write_text(json.dumps(_config(True)), encoding="utf-8")
    cfg_path.unlink()
    cfg_path.symlink_to("../internal-alias.json")
    snapshots: dict[Path, bytes | None] = {}
    assert store.read_stored_machine_configuration(root, source_snapshots=snapshots) == _config(True)
    assert snapshots[cfg_path] == internal_target.read_bytes()
    with pytest.raises(ValueError, match="symlink"):
        store.read_machine_configuration(root, registry=registry)
    internal_target.unlink()
    os.mkfifo(internal_target)
    with pytest.raises(ValueError, match="regular file"):
        store.read_stored_machine_configuration(root, source_snapshots={})
    internal_target.unlink()

    # Directory and FIFO leaves must fail closed without hanging
    cfg_path.unlink()
    cfg_path.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        store.read_stored_machine_configuration(root)
    cfg_path.rmdir()
    os.mkfifo(cfg_path)
    with pytest.raises(ValueError, match="regular file"):
        store.read_machine_configuration(root, registry=registry)
    with pytest.raises(ValueError, match="regular file"):
        store.read_stored_machine_configuration(root)

    # Symlinked lock file blocks configure_machine_configuration before lock acquisition
    cfg_path.unlink()
    lock_path = root / "machine" / "configuration.json.lock"
    lock_path.symlink_to(external / "escape.lock")
    preview = store.plan_machine_configuration_update(
        runtime_root=root, configuration=_config(), registry=registry
    )
    with pytest.raises(ValueError, match="symlink"):
        store.configure_machine_configuration(
            runtime_root=root,
            configuration=_config(),
            registry=registry,
            execute=True,
            expected_plan_revision=preview["plan_revision"],
        )
    lock_path.unlink()

    # Normal apply writes 0600 file and 0700 dirs; oversized read fails closed
    applied = store.configure_machine_configuration(
        runtime_root=root,
        configuration=_config(True),
        registry=registry,
        execute=True,
        expected_plan_revision=preview["plan_revision"],
    )
    assert applied["status"] == "applied"
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
    assert stat.S_IMODE((root / "machine").stat().st_mode) == 0o700

    monkeypatch.setattr(store, "MAX_MACHINE_CONFIGURATION_BYTES", 16)
    with pytest.raises(ValueError, match="maximum size"):
        store.read_machine_configuration(root, registry=registry)
    with pytest.raises(ValueError, match="maximum size"):
        store.read_stored_machine_configuration(root)


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_transaction_and_backup_reads_fail_closed_on_symlinks_and_fifos(
    tmp_path: Path,
) -> None:
    root = tmp_path / "runtime"
    root.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    registry = _registry()

    preview = store.plan_machine_configuration_update(
        runtime_root=root, configuration=_config(True), registry=registry
    )
    applied = store.configure_machine_configuration(
        runtime_root=root,
        configuration=_config(True),
        registry=registry,
        execute=True,
        expected_plan_revision=preview["plan_revision"],
    )
    tx_id = applied["transaction_id"]
    tx_path = root / applied["transaction_ref"]
    backup_path = root / applied["backup_ref"]

    # Replace transaction receipt with live symlink to identical external copy -> must reject!
    ext_tx = external / tx_path.name
    ext_tx.write_bytes(tx_path.read_bytes())
    tx_bytes = tx_path.read_bytes()
    tx_path.unlink()
    tx_path.symlink_to(ext_tx)
    with pytest.raises(ValueError, match="symlink"):
        store.plan_machine_configuration_rollback(
            runtime_root=root, transaction_id=tx_id, registry=registry
        )
    tx_path.unlink()
    tx_path.write_bytes(tx_bytes)

    # Replace backup with live symlink to identical external copy -> must reject!
    ext_bk = external / backup_path.name
    ext_bk.write_bytes(backup_path.read_bytes())
    bk_bytes = backup_path.read_bytes()
    backup_path.unlink()
    backup_path.symlink_to(ext_bk)
    with pytest.raises(ValueError, match="symlink"):
        store.plan_machine_configuration_rollback(
            runtime_root=root, transaction_id=tx_id, registry=registry
        )

    # Replace backup with FIFO -> must fail closed without hanging
    backup_path.unlink()
    os.mkfifo(backup_path)
    with pytest.raises(ValueError, match="regular file"):
        store.plan_machine_configuration_rollback(
            runtime_root=root, transaction_id=tx_id, registry=registry
        )

    # Restore valid backup and confirm rollback succeeds and removes configuration cleanly
    backup_path.unlink()
    backup_path.write_bytes(bk_bytes)
    rb_plan = store.plan_machine_configuration_rollback(
        runtime_root=root, transaction_id=tx_id, registry=registry
    )
    rb_receipt = store.rollback_machine_configuration(
        runtime_root=root,
        transaction_id=tx_id,
        registry=registry,
        execute=True,
        expected_plan_revision=rb_plan["plan_revision"],
    )
    assert rb_receipt["status"] == "rolled_back"
    assert store.read_machine_configuration(root, registry=registry) is None


@pytest.mark.skipif(not _POSIX, reason="POSIX symlink and FIFO checks")
def test_cli_load_json_object_rejects_symlinks_fifos_and_oversized_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    external = tmp_path / "external"
    external.mkdir()
    real_cfg = external / "input.json"
    real_cfg.write_text(json.dumps(_config()), encoding="utf-8")

    link_cfg = tmp_path / "link.json"
    link_cfg.symlink_to(real_cfg)
    with pytest.raises(ValueError, match="symlink"):
        cli._load_json_object(str(link_cfg))

    fifo_cfg = tmp_path / "input.fifo"
    os.mkfifo(fifo_cfg)
    with pytest.raises(ValueError, match="regular file"):
        cli._load_json_object(str(fifo_cfg))

    monkeypatch.setattr(store, "MAX_MACHINE_CONFIG_INPUT_BYTES", 16)
    monkeypatch.setattr(cli, "MAX_MACHINE_CONFIG_INPUT_BYTES", 16)
    with pytest.raises(ValueError, match="maximum size"):
        cli._load_json_object(str(real_cfg))
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_config())))
    with pytest.raises(ValueError, match="maximum size"):
        cli._load_json_object("-")
