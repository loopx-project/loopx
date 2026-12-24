from __future__ import annotations

import errno
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...file_lock import exclusive_file_lock, write_json_atomic
from ...registry import atomic_write_json
from ...configuration_transaction import (
    CONFIGURATION_REVISION_MISSING,
    build_configuration_update_plan,
    configuration_payload_revision,
    require_expected_configuration_plan_revision,
)
from ...control_plane.content_digest import ENVELOPED_SHA256_PATTERN
from ...control_plane.runtime.private_permissions import protect_private_path
from .contract import (
    MachineConfigurationRegistry,
    machine_configuration_revision,
    normalize_machine_configuration,
    project_machine_configuration,
)


MACHINE_CONFIGURATION_UPDATE_PLAN_SCHEMA = "machine_configuration_update_plan_v0"
MACHINE_CONFIGURATION_TRANSACTION_SCHEMA = "machine_configuration_transaction_v0"
MACHINE_CONFIGURATION_BACKUP_SCHEMA = "machine_configuration_backup_v0"
MACHINE_CONFIGURATION_INSPECTION_SCHEMA = "machine_configuration_inspection_v0"
MACHINE_CONFIGURATION_ROLLBACK_PLAN_SCHEMA = "machine_configuration_rollback_plan_v0"
MACHINE_CONFIGURATION_ROLLBACK_RECEIPT_SCHEMA = (
    "machine_configuration_rollback_receipt_v0"
)

_MISSING_REVISION = CONFIGURATION_REVISION_MISSING
_TRANSACTION_ID_RE = re.compile(r"^machine_configuration_[0-9a-f]{24}$")
MAX_MACHINE_CONFIGURATION_BYTES = 1024 * 1024
MAX_MACHINE_CONFIG_INPUT_BYTES = 1024 * 1024
JsonWriter = Callable[[Path, dict[str, Any]], None]


def _supports_dir_fd_nofollow() -> bool:
    return (
        os.open in os.supports_dir_fd
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    )


def _relative_parts(root: Path, path: Path, *, label: str) -> tuple[str, ...]:
    if "\x00" in str(root) or "\x00" in str(path):
        raise ValueError(f"{label} path contains a NUL byte")
    try:
        rel = path.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{label} escapes runtime root") from exc
    parts = rel.parts
    if any(part in {"", ".", ".."} or "\x00" in part for part in parts):
        raise ValueError(f"{label} path contains an invalid component")
    return parts


def _open_directory_chain_fd(
    root: Path,
    dir_parts: tuple[str, ...],
    *,
    create: bool,
    missing_ok: bool,
    label: str,
) -> int | None:
    dir_flag = getattr(os, "O_DIRECTORY", 0)
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    if create and not root.exists():
        root.mkdir(parents=True, exist_ok=True)
    try:
        parent_fd = os.open(root, os.O_RDONLY | dir_flag)
    except FileNotFoundError:
        if missing_ok:
            return None
        raise
    except NotADirectoryError as exc:
        raise ValueError(f"{label} root must be a directory") from exc
    try:
        for part in dir_parts:
            try:
                child_fd = os.open(
                    part, os.O_RDONLY | dir_flag | no_follow, dir_fd=parent_fd
                )
            except FileNotFoundError:
                if create:
                    try:
                        os.mkdir(part, 0o700, dir_fd=parent_fd)
                    except FileExistsError:
                        pass
                    try:
                        child_fd = os.open(
                            part, os.O_RDONLY | dir_flag | no_follow, dir_fd=parent_fd
                        )
                    except OSError as exc:
                        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                            raise ValueError(
                                f"{label} directory must not be a symlink or non-directory"
                            ) from exc
                        raise
                elif missing_ok:
                    os.close(parent_fd)
                    return None
                else:
                    raise
            except OSError as exc:
                if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
                    raise ValueError(
                        f"{label} directory must not be a symlink or non-directory"
                    ) from exc
                raise
            os.close(parent_fd)
            parent_fd = child_fd
        return parent_fd
    except BaseException:
        os.close(parent_fd)
        raise


def _ensure_unlinked_dir_chain(
    root: Path, directory: Path, *, create: bool, label: str
) -> Path:
    parts = _relative_parts(root, directory, label=label)
    if _supports_dir_fd_nofollow():
        dir_fd = _open_directory_chain_fd(
            root, parts, create=create, missing_ok=not create, label=label
        )
        if dir_fd is not None:
            os.close(dir_fd)
        target = root.joinpath(*parts) if parts else root
        if create and parts:
            current = root
            for part in parts:
                current = current / part
                protect_private_path(current, directory=True)
        return target

    if create and not root.exists():
        root.mkdir(parents=True, exist_ok=True)
    elif not root.exists():
        return root.joinpath(*parts) if parts else root
    current = root
    for part in parts:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            if not create:
                return root.joinpath(*parts)
            current.mkdir(mode=0o700, exist_ok=True)
            st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"{label} directory must not be a symlink")
        if not stat.S_ISDIR(st.st_mode):
            raise ValueError(f"{label} directory must not be a non-directory")
        if create:
            protect_private_path(current, directory=True)
    return current


def _ensure_unlinked_regular_leaf(path: Path, *, label: str) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode):
        raise ValueError(f"{label} must not be a symlink")
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"{label} must be a regular file")


def _read_bounded_regular_bytes(
    root: Path | None,
    path: Path,
    *,
    max_bytes: int,
    missing_ok: bool,
    label: str,
) -> bytes | None:
    no_follow = getattr(os, "O_NOFOLLOW", 0)
    non_block = getattr(os, "O_NONBLOCK", 0)
    open_flags = os.O_RDONLY | non_block | no_follow

    if root is not None and _supports_dir_fd_nofollow():
        parts = _relative_parts(root, path, label=label)
        if not parts:
            raise ValueError(f"{label} must be inside runtime root")
        parent_fd = _open_directory_chain_fd(
            root, parts[:-1], create=False, missing_ok=missing_ok, label=label
        )
        if parent_fd is None:
            return None
        try:
            try:
                fd = os.open(parts[-1], open_flags, dir_fd=parent_fd)
            except FileNotFoundError:
                if missing_ok:
                    return None
                raise
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise ValueError(f"{label} must not be a symlink") from exc
                raise
        finally:
            os.close(parent_fd)
    else:
        if root is not None:
            parts = _relative_parts(root, path, label=label)
            if not parts:
                raise ValueError(f"{label} must be inside runtime root")
            _ensure_unlinked_dir_chain(
                root, root.joinpath(*parts[:-1]), create=False, label=label
            )
        _ensure_unlinked_regular_leaf(path, label=label)
        try:
            fd = os.open(path, open_flags)
        except FileNotFoundError:
            if missing_ok:
                return None
            raise
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(f"{label} must not be a symlink") from exc
            raise

    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{label} must be a regular file")
        if st.st_size > max_bytes:
            raise ValueError(
                f"{label} exceeds maximum size ({st.st_size} > {max_bytes} bytes)"
            )
    except BaseException:
        os.close(fd)
        raise

    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(f"{label} exceeds maximum size ({max_bytes} bytes)")
    return raw


def _unlink_regular_under_root(root: Path, path: Path, *, label: str) -> None:
    parts = _relative_parts(root, path, label=label)
    if not parts:
        raise ValueError(f"{label} must be inside runtime root")
    if _supports_dir_fd_nofollow() and os.unlink in os.supports_dir_fd:
        parent_fd = _open_directory_chain_fd(
            root, parts[:-1], create=False, missing_ok=True, label=label
        )
        if parent_fd is None:
            return
        try:
            if os.lstat in os.supports_dir_fd:
                try:
                    st = os.lstat(parts[-1], dir_fd=parent_fd)
                except FileNotFoundError:
                    return
                if stat.S_ISLNK(st.st_mode):
                    raise ValueError(f"{label} must not be a symlink")
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError(f"{label} must be a regular file")
            try:
                os.unlink(parts[-1], dir_fd=parent_fd)
            except FileNotFoundError:
                return
        finally:
            os.close(parent_fd)
        return
    _ensure_unlinked_dir_chain(root, root.joinpath(*parts[:-1]), create=False, label=label)
    _ensure_unlinked_regular_leaf(path, label=label)
    path.unlink(missing_ok=True)


def read_bounded_machine_config_json(
    path: Path, *, max_bytes: int | None = None
) -> dict[str, Any]:
    """Read a JSON object from a local config input file without following symlinks or blocking on FIFOs."""
    limit = MAX_MACHINE_CONFIG_INPUT_BYTES if max_bytes is None else max_bytes
    target = Path(path).expanduser()
    raw = _read_bounded_regular_bytes(
        None, target, max_bytes=limit, missing_ok=False, label="machine configuration input"
    )
    assert raw is not None
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def _digest(value: object) -> str:
    return configuration_payload_revision(value)


def _now_iso(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError("now must include a timezone")
    return current.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _runtime_root(runtime_root: Path) -> Path:
    return runtime_root.expanduser().resolve()


def machine_configuration_store_path(runtime_root: Path) -> Path:
    return _runtime_root(runtime_root) / "machine" / "configuration.json"


def _store_ref() -> str:
    return "machine/configuration.json"


def _transaction_ref(transaction_id: str) -> str:
    return f"machine/configuration/transactions/{transaction_id}.json"


def _backup_ref(transaction_id: str) -> str:
    return f"machine/configuration/backups/{transaction_id}.json"


def _transaction_path(runtime_root: Path, transaction_id: str) -> Path:
    return _runtime_root(runtime_root) / _transaction_ref(transaction_id)


def _backup_path(runtime_root: Path, transaction_id: str) -> Path:
    return _runtime_root(runtime_root) / _backup_ref(transaction_id)


def _safe_transaction_id(value: str) -> str:
    transaction_id = str(value or "").strip()
    if not _TRANSACTION_ID_RE.fullmatch(transaction_id):
        raise ValueError("transaction_id is invalid")
    return transaction_id


def _new_transaction_id() -> str:
    return f"machine_configuration_{uuid4().hex[:24]}"


def _new_rollback_id() -> str:
    return f"machine_configuration_rollback_{uuid4().hex[:24]}"


def _secure_write(
    path: Path,
    payload: dict[str, Any],
    *,
    writer: JsonWriter = atomic_write_json,
    runtime_root: Path | None = None,
) -> None:
    if runtime_root is not None:
        _ensure_unlinked_dir_chain(
            _runtime_root(runtime_root),
            path.parent,
            create=True,
            label="machine configuration",
        )
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        protect_private_path(path.parent, directory=True)
    _ensure_unlinked_regular_leaf(path, label="machine configuration")
    if writer is atomic_write_json:
        write_json_atomic(
            path,
            payload,
            mode=0o600,
            directory_mode=0o700,
            indent=2,
            sort_keys=True,
        )
        protect_private_path(path)
        return
    writer(path, payload)
    _ensure_unlinked_regular_leaf(path, label="machine configuration")
    protect_private_path(path)


def read_machine_configuration(
    runtime_root: Path, *, registry: MachineConfigurationRegistry,
    namespace_ids: tuple[str, ...] | None = None,
) -> dict[str, Any] | None:
    root = _runtime_root(runtime_root)
    path = machine_configuration_store_path(root)
    raw = _read_bounded_regular_bytes(
        root,
        path,
        max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
        missing_ok=True,
        label="machine configuration",
    )
    if raw is None:
        return None
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("machine_configuration must be an object")
    normalized: dict[str, Any] = normalize_machine_configuration(
        payload, registry=registry, namespace_ids=namespace_ids,
    )
    return normalized


def _read_backup_witness_bytes(root: Path, path: Path) -> bytes | None:
    """Read raw machine configuration bytes for backup witnessing.

    Preserves qualified local aliases (an internal symlink resolving to a
    bounded regular file inside `runtime_root`) while failing closed on
    symlinked directories, broken symlinks, symlinks escaping `runtime_root`,
    non-regular files (directories/FIFOs), and oversized payloads.
    """
    _ensure_unlinked_dir_chain(
        root, path.parent, create=False, label="machine configuration"
    )
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(st.st_mode):
        try:
            resolved = path.resolve(strict=True)
        except FileNotFoundError:
            raise ValueError(
                "machine configuration source is a broken symbolic link"
            ) from None
        except OSError as exc:
            raise ValueError("machine configuration symlink is unreadable") from exc
        if not resolved.is_relative_to(root):
            raise ValueError("machine configuration must not be a symlink outside runtime root")
        return _read_bounded_regular_bytes(
            root,
            resolved,
            max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
            missing_ok=False,
            label="machine configuration",
        )
    return _read_bounded_regular_bytes(
        root,
        path,
        max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
        missing_ok=True,
        label="machine configuration",
    )


def read_stored_machine_configuration(
    runtime_root: Path, *, source_snapshots: dict[Path, bytes | None] | None = None,
) -> dict[str, Any] | None:
    """Read the exact stored envelope for fenced repair and rollback.

    Normal reads remain fail-closed through ``read_machine_configuration``.
    Mutation planning needs the prior bytes even when one namespace became
    legacy, otherwise the transactional API cannot replace or restore it.
    """

    root = _runtime_root(runtime_root)
    path = machine_configuration_store_path(root)
    if source_snapshots is None:
        raw = _read_bounded_regular_bytes(
            root,
            path,
            max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
            missing_ok=True,
            label="machine configuration",
        )
    else:
        # The backup caller needs the exact bytes this owner decoded, including
        # a confirmed absence. A later live read cannot witness this snapshot.
        if path not in source_snapshots:
            source_snapshots[path] = _read_backup_witness_bytes(root, path)
        raw = source_snapshots[path]
    if raw is None:
        return None
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("machine_configuration must be an object")
    return payload


def inspect_machine_configuration(
    runtime_root: Path,
    *,
    registry: MachineConfigurationRegistry,
    namespace: str | None = None,
) -> dict[str, Any]:
    selected_owner = registry.resolve(namespace) if namespace is not None else None
    current = read_machine_configuration(runtime_root, registry=registry)
    projected = (
        project_machine_configuration(current, registry=registry)
        if current is not None
        else None
    )
    revision = (
        machine_configuration_revision(current)
        if current is not None
        else _MISSING_REVISION
    )
    if selected_owner is not None:
        selected_namespace = selected_owner.namespace
        projected_namespaces = (
            projected.get("namespaces") if isinstance(projected, Mapping) else None
        )
        namespace_value = (
            projected_namespaces.get(selected_namespace)
            if isinstance(projected_namespaces, Mapping)
            else None
        )
        namespace_configured = namespace_value is not None
        scoped_machine_configuration = (
            {
                "schema_version": projected["schema_version"],
                "namespaces": (
                    {selected_namespace: namespace_value}
                    if namespace_configured
                    else {}
                ),
            }
            if isinstance(projected, Mapping)
            else None
        )
        return {
            "ok": True,
            "schema_version": MACHINE_CONFIGURATION_INSPECTION_SCHEMA,
            "status": "configured" if namespace_configured else "absent",
            "defaults_ref": _store_ref(),
            "revision": revision,
            "namespace": selected_namespace,
            "namespace_status": "configured" if namespace_configured else "absent",
            "namespace_configuration": namespace_value,
            "changed_namespaces": [],
            "machine_configuration": scoped_machine_configuration,
        }
    return {
        "ok": True,
        "schema_version": MACHINE_CONFIGURATION_INSPECTION_SCHEMA,
        "status": "configured" if current is not None else "absent",
        "defaults_ref": _store_ref(),
        "revision": revision,
        "changed_namespaces": [],
        "machine_configuration": projected,
    }


def _update_plan(
    *,
    current: Mapping[str, Any] | None,
    desired: Mapping[str, Any] | None,
    registry: MachineConfigurationRegistry,
) -> dict[str, Any]:
    normalized_desired = (
        normalize_machine_configuration(desired, registry=registry)
        if desired is not None
        else None
    )
    stored_current = dict(current) if current is not None else None
    current_revision = (
        machine_configuration_revision(stored_current)
        if stored_current is not None
        else _MISSING_REVISION
    )
    desired_revision = (
        machine_configuration_revision(normalized_desired)
        if normalized_desired is not None
        else _MISSING_REVISION
    )
    changed_namespaces = sorted(
            namespace
            for namespace in set((normalized_desired or {}).get("namespaces", {}))
            | set((stored_current or {}).get("namespaces", {}))
            if (stored_current or {}).get("namespaces", {}).get(namespace)
            != (normalized_desired or {}).get("namespaces", {}).get(namespace)
        )
    return build_configuration_update_plan(
        schema_version=MACHINE_CONFIGURATION_UPDATE_PLAN_SCHEMA,
        current_present=stored_current is not None,
        desired_present=normalized_desired is not None,
        current_revision=current_revision,
        desired_revision=desired_revision,
        target_identity={"defaults_ref": _store_ref()},
        changed_units={"changed_namespaces": changed_namespaces},
        projected_configuration=(
            project_machine_configuration(normalized_desired, registry=registry)
            if normalized_desired is not None
            else None
        ),
        projection_field="machine_configuration",
    )


def plan_machine_configuration_update(
    *,
    runtime_root: Path,
    configuration: Mapping[str, Any] | None,
    registry: MachineConfigurationRegistry,
) -> dict[str, Any]:
    return _update_plan(
        current=read_stored_machine_configuration(runtime_root),
        desired=configuration,
        registry=registry,
    )


def _restore_prior_state(
    *,
    runtime_root: Path,
    store_path: Path,
    prior: Mapping[str, Any] | None,
    writer: JsonWriter,
) -> None:
    if prior is None:
        _unlink_regular_under_root(
            _runtime_root(runtime_root), store_path, label="machine configuration"
        )
        return
    _secure_write(store_path, dict(prior), writer=writer, runtime_root=runtime_root)


def configure_machine_configuration(
    *,
    runtime_root: Path,
    configuration: Mapping[str, Any] | None,
    registry: MachineConfigurationRegistry,
    execute: bool = False,
    expected_plan_revision: str | None = None,
    now: datetime | None = None,
    writer: JsonWriter = atomic_write_json,
) -> dict[str, Any]:
    """Preview or atomically apply one machine policy with a rollback receipt."""

    preview = plan_machine_configuration_update(
        runtime_root=runtime_root,
        configuration=configuration,
        registry=registry,
    )
    if not execute:
        return preview
    root = _runtime_root(runtime_root)
    store_path = machine_configuration_store_path(root)
    _ensure_unlinked_dir_chain(
        root, store_path.parent, create=True, label="machine configuration"
    )
    _ensure_unlinked_regular_leaf(store_path, label="machine configuration")
    _ensure_unlinked_regular_leaf(
        store_path.with_name(f"{store_path.name}.lock"),
        label="machine configuration lock",
    )
    with exclusive_file_lock(store_path, operation="configure_machine_configuration"):
        current = read_stored_machine_configuration(root)
        plan = _update_plan(current=current, desired=configuration, registry=registry)
        require_expected_configuration_plan_revision(
            expected_plan_revision=expected_plan_revision,
            actual_plan_revision=str(plan["plan_revision"]),
            subject="machine-configuration",
        )
        if plan["action"] == "unchanged":
            return {
                **plan,
                "schema_version": MACHINE_CONFIGURATION_TRANSACTION_SCHEMA,
                "status": "unchanged",
                "transaction_id": None,
                "transaction_ref": None,
                "backup_ref": None,
                "readback_verified": True,
                "rollback_available": False,
            }

        transaction_id = _new_transaction_id()
        backup_path = _backup_path(root, transaction_id)
        receipt_path = _transaction_path(root, transaction_id)
        prior_revision = str(plan["current_revision"])
        backup = {
            "schema_version": MACHINE_CONFIGURATION_BACKUP_SCHEMA,
            "transaction_id": transaction_id,
            "prior_revision": prior_revision,
            "prior_machine_configuration": current,
        }
        desired = (
            normalize_machine_configuration(configuration, registry=registry)
            if configuration is not None
            else None
        )
        try:
            _secure_write(backup_path, backup, writer=writer, runtime_root=root)
            if desired is None:
                _unlink_regular_under_root(root, store_path, label="machine configuration")
            else:
                _secure_write(store_path, desired, writer=writer, runtime_root=root)
            readback = read_machine_configuration(root, registry=registry)
            if readback != desired:
                raise RuntimeError(
                    "machine-configuration readback did not match the requested policy"
                )
            receipt = {
                "ok": True,
                "schema_version": MACHINE_CONFIGURATION_TRANSACTION_SCHEMA,
                "status": "applied",
                "transaction_id": transaction_id,
                "transaction_ref": _transaction_ref(transaction_id),
                "backup_ref": _backup_ref(transaction_id),
                "defaults_ref": _store_ref(),
                "plan_revision": plan["plan_revision"],
                "prior_revision": prior_revision,
                "applied_revision": plan["desired_revision"],
                "applied_at": _now_iso(now),
                "readback_verified": True,
                "rollback_available": True,
                "changed_namespaces": plan["changed_namespaces"],
                "machine_configuration": (
                    project_machine_configuration(readback, registry=registry)
                    if readback is not None
                    else None
                ),
            }
            receipt["receipt_revision"] = _digest(receipt)
            _secure_write(receipt_path, receipt, writer=writer, runtime_root=root)
            return receipt
        except Exception as exc:
            try:
                _restore_prior_state(
                    runtime_root=root,
                    store_path=store_path,
                    prior=current,
                    writer=writer,
                )
            except Exception as rollback_exc:
                raise RuntimeError(
                    "machine-configuration apply failed and automatic rollback also failed"
                ) from rollback_exc
            raise RuntimeError(
                "machine-configuration apply failed; prior state was restored"
            ) from exc


def _read_transaction(runtime_root: Path, transaction_id: str) -> dict[str, Any]:
    safe_id = _safe_transaction_id(transaction_id)
    root = _runtime_root(runtime_root)
    path = _transaction_path(root, safe_id)
    try:
        raw = _read_bounded_regular_bytes(
            root,
            path,
            max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
            missing_ok=False,
            label="machine-configuration transaction",
        )
    except FileNotFoundError as exc:
        raise ValueError(
            f"machine-configuration transaction not found: {safe_id}"
        ) from exc
    assert raw is not None
    receipt: Any = json.loads(raw.decode("utf-8"))
    if not isinstance(receipt, dict):
        raise ValueError("machine-configuration transaction receipt is invalid")
    if (
        receipt.get("schema_version") != MACHINE_CONFIGURATION_TRANSACTION_SCHEMA
        or receipt.get("transaction_id") != safe_id
        or receipt.get("status") != "applied"
        or receipt.get("transaction_ref") != _transaction_ref(safe_id)
        or receipt.get("defaults_ref") != _store_ref()
    ):
        raise ValueError("machine-configuration transaction receipt is invalid")
    receipt_revision = str(receipt.pop("receipt_revision", ""))
    if receipt_revision != _digest(receipt):
        raise ValueError("machine-configuration transaction receipt is invalid")
    receipt["receipt_revision"] = receipt_revision
    applied_revision = str(receipt.get("applied_revision") or "")
    if applied_revision != _MISSING_REVISION and not (
        ENVELOPED_SHA256_PATTERN.fullmatch(applied_revision)
    ):
        raise ValueError("machine-configuration transaction revision is invalid")
    return receipt


def _read_backup(
    runtime_root: Path,
    transaction_id: str,
    receipt: Mapping[str, Any],
    *,
    registry: MachineConfigurationRegistry,
) -> dict[str, Any]:
    root = _runtime_root(runtime_root)
    path = _backup_path(root, transaction_id)
    if receipt.get("backup_ref") != _backup_ref(transaction_id):
        raise ValueError("machine-configuration transaction backup is unavailable")
    try:
        raw = _read_bounded_regular_bytes(
            root,
            path,
            max_bytes=MAX_MACHINE_CONFIGURATION_BYTES,
            missing_ok=False,
            label="machine-configuration backup",
        )
    except FileNotFoundError as exc:
        raise ValueError("machine-configuration transaction backup is unavailable") from exc
    assert raw is not None
    backup = json.loads(raw.decode("utf-8"))
    if not isinstance(backup, dict):
        raise ValueError("machine-configuration transaction backup is invalid")
    if (
        backup.get("schema_version") != MACHINE_CONFIGURATION_BACKUP_SCHEMA
        or backup.get("transaction_id") != transaction_id
    ):
        raise ValueError("machine-configuration transaction backup is invalid")
    prior = backup.get("prior_machine_configuration")
    if prior is not None and not isinstance(prior, Mapping):
        raise ValueError("machine-configuration transaction backup is invalid")
    normalized_prior = dict(prior) if prior is not None else None
    prior_revision = (
        machine_configuration_revision(normalized_prior)
        if normalized_prior is not None
        else _MISSING_REVISION
    )
    if prior_revision != backup.get("prior_revision") or prior_revision != receipt.get(
        "prior_revision"
    ):
        raise ValueError(
            "machine-configuration backup revision does not match its receipt"
        )
    return {**backup, "prior_machine_configuration": normalized_prior}


def _rollback_plan(
    *,
    transaction_id: str,
    receipt: Mapping[str, Any],
    backup: Mapping[str, Any],
    current: Mapping[str, Any] | None,
) -> dict[str, Any]:
    current_revision = (
        machine_configuration_revision(current)
        if current is not None
        else _MISSING_REVISION
    )
    applied_revision = str(receipt.get("applied_revision") or "")
    target_revision = str(backup.get("prior_revision") or "")
    if current_revision == target_revision:
        action, allowed, reason = "unchanged", True, "already_rolled_back"
    elif current_revision != applied_revision:
        action, allowed, reason = "blocked", False, "current_revision_changed"
    else:
        action = "delete" if target_revision == _MISSING_REVISION else "restore"
        allowed, reason = True, "exact_applied_revision_matches"
    identity = {
        "transaction_id": transaction_id,
        "current_revision": current_revision,
        "applied_revision": applied_revision,
        "target_revision": target_revision,
        "action": action,
    }
    return {
        "ok": True,
        "schema_version": MACHINE_CONFIGURATION_ROLLBACK_PLAN_SCHEMA,
        "status": "preview",
        **identity,
        "reason": reason,
        "rollback_allowed": allowed,
        "writes_required": int(action in {"delete", "restore"}),
        "plan_revision": _digest(identity),
    }


def plan_machine_configuration_rollback(
    *,
    runtime_root: Path,
    transaction_id: str,
    registry: MachineConfigurationRegistry,
) -> dict[str, Any]:
    safe_id = _safe_transaction_id(transaction_id)
    receipt = _read_transaction(runtime_root, safe_id)
    backup = _read_backup(runtime_root, safe_id, receipt, registry=registry)
    current = read_stored_machine_configuration(runtime_root)
    return _rollback_plan(
        transaction_id=safe_id,
        receipt=receipt,
        backup=backup,
        current=current,
    )


def rollback_machine_configuration(
    *,
    runtime_root: Path,
    transaction_id: str,
    registry: MachineConfigurationRegistry,
    execute: bool = False,
    expected_plan_revision: str | None = None,
    now: datetime | None = None,
    writer: JsonWriter = atomic_write_json,
) -> dict[str, Any]:
    preview = plan_machine_configuration_rollback(
        runtime_root=runtime_root,
        transaction_id=transaction_id,
        registry=registry,
    )
    if not execute:
        return preview
    safe_id = _safe_transaction_id(transaction_id)
    root = _runtime_root(runtime_root)
    store_path = machine_configuration_store_path(root)
    _ensure_unlinked_dir_chain(
        root, store_path.parent, create=True, label="machine configuration"
    )
    _ensure_unlinked_regular_leaf(store_path, label="machine configuration")
    _ensure_unlinked_regular_leaf(
        store_path.with_name(f"{store_path.name}.lock"),
        label="machine configuration lock",
    )
    with exclusive_file_lock(store_path, operation="rollback_machine_configuration"):
        receipt = _read_transaction(root, safe_id)
        backup = _read_backup(root, safe_id, receipt, registry=registry)
        current = read_stored_machine_configuration(root)
        plan = _rollback_plan(
            transaction_id=safe_id,
            receipt=receipt,
            backup=backup,
            current=current,
        )
        require_expected_configuration_plan_revision(
            expected_plan_revision=expected_plan_revision,
            actual_plan_revision=str(plan["plan_revision"]),
            subject="machine-configuration rollback",
        )
        if not plan["rollback_allowed"]:
            raise ValueError(
                "machine-configuration rollback is blocked by a newer revision"
            )
        if plan["action"] == "unchanged":
            return {
                **plan,
                "schema_version": MACHINE_CONFIGURATION_ROLLBACK_RECEIPT_SCHEMA,
                "status": "unchanged",
                "rollback_id": None,
                "readback_verified": True,
            }

        prior = backup.get("prior_machine_configuration")
        rollback_id = _new_rollback_id()
        rollback_path = root / _transaction_ref(rollback_id)
        try:
            _restore_prior_state(
                runtime_root=root, store_path=store_path, prior=prior, writer=writer
            )
            readback = read_stored_machine_configuration(root)
            if readback != prior:
                raise RuntimeError(
                    "machine-configuration rollback readback did not match backup"
                )
            result = {
                "ok": True,
                "schema_version": MACHINE_CONFIGURATION_ROLLBACK_RECEIPT_SCHEMA,
                "status": "rolled_back",
                "rollback_id": rollback_id,
                "rollback_ref": _transaction_ref(rollback_id),
                "transaction_id": safe_id,
                "plan_revision": plan["plan_revision"],
                "restored_revision": plan["target_revision"],
                "rolled_back_at": _now_iso(now),
                "readback_verified": True,
            }
            _secure_write(rollback_path, result, writer=writer, runtime_root=root)
            return result
        except Exception as exc:
            try:
                _restore_prior_state(
                    runtime_root=root,
                    store_path=store_path,
                    prior=current,
                    writer=writer,
                )
            except Exception as restore_exc:
                raise RuntimeError(
                    "machine-configuration rollback failed and applied state could not be restored"
                ) from restore_exc
            raise RuntimeError(
                "machine-configuration rollback failed; applied state was restored"
            ) from exc


__all__ = [
    "MACHINE_CONFIGURATION_BACKUP_SCHEMA",
    "MACHINE_CONFIGURATION_INSPECTION_SCHEMA",
    "MACHINE_CONFIGURATION_ROLLBACK_PLAN_SCHEMA",
    "MACHINE_CONFIGURATION_ROLLBACK_RECEIPT_SCHEMA",
    "MACHINE_CONFIGURATION_TRANSACTION_SCHEMA",
    "MACHINE_CONFIGURATION_UPDATE_PLAN_SCHEMA",
    "MAX_MACHINE_CONFIGURATION_BYTES",
    "MAX_MACHINE_CONFIG_INPUT_BYTES",
    "configure_machine_configuration",
    "inspect_machine_configuration",
    "machine_configuration_store_path",
    "plan_machine_configuration_rollback",
    "plan_machine_configuration_update",
    "read_bounded_machine_config_json",
    "read_machine_configuration",
    "read_stored_machine_configuration",
    "rollback_machine_configuration",
]
