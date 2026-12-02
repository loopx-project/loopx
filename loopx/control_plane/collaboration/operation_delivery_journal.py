"""Retain Goal Channel delivery evidence outside the sender runtime snapshot."""

from __future__ import annotations

from collections.abc import Mapping
from functools import cached_property
import json
import os
from pathlib import Path
import stat
from uuid import uuid4

from ...file_lock import exclusive_file_lock
from ...paths import (
    OPERATION_DELIVERY_JOURNAL_DIR_ENV, _is_redirected_path, operation_delivery_journal_roots,
    operation_delivery_route_directory,
)
from ..runtime.document_io import atomic_write_private_json, fsync_state_directory
from .action_store_common import (
    ActionConflictError, JsonDict, _canonical_digest, _opaque_id, current_utc_now, is_str_dict,
)

_SCHEMA = "loopx_operation_delivery_journal_v0"
_MAX_BYTES = 131_072
_WRITE_UNAVAILABLE = (
    "operation delivery journal is not writable. "
    f"Set {OPERATION_DELIVERY_JOURNAL_DIR_ENV} to a writable persistent directory outside the runtime snapshot"
)


class OperationDeliveryJournalUnavailable(ValueError):
    """The original operation's journal cannot be safely opened for delivery."""


class OperationDeliveryJournalRouteConflict(OperationDeliveryJournalUnavailable):
    blocker = "delivery_outcome_unknown"

    def __init__(self) -> None:
        super().__init__("retain and move the existing operation delivery journal before changing its directory")


def _require_writable_directory(directory: Path) -> None:
    try:
        for candidate in (directory, *directory.parents):
            try:
                mode = candidate.stat().st_mode
            except FileNotFoundError:
                continue
            if stat.S_ISDIR(mode) and os.access(
                candidate, os.W_OK | os.X_OK, effective_ids=os.access in os.supports_effective_ids,
            ):
                return
            break
    except OSError as exc:
        raise OperationDeliveryJournalUnavailable(_WRITE_UNAVAILABLE) from exc
    raise OperationDeliveryJournalUnavailable(_WRITE_UNAVAILABLE)


class OperationDeliveryJournal:
    """Own dispatch authorization for one source runtime's operation cards."""

    def __init__(self, runtime_root: Path) -> None:
        self.runtime_root = runtime_root.expanduser().resolve()
        self._configured_directory = os.environ.get(OPERATION_DELIVERY_JOURNAL_DIR_ENV, "")
        self._route_file = operation_delivery_route_directory(self.runtime_root) / "binding.json"

    @cached_property
    def _roots(self) -> tuple[Path, ...]:
        return operation_delivery_journal_roots(self.runtime_root, configured_directory=self._configured_directory)

    @property
    def root(self) -> Path:
        return self._roots[-1]

    def _binding(self) -> tuple[Path, str] | None:
        if self._route_file.resolve() != self._route_file:
            raise OperationDeliveryJournalRouteConflict()
        bound = self._read_document(self._route_file)
        if bound is None:
            return None
        original, identity = bound.get("root"), bound.get("journal_id")
        if not isinstance(original, str) or not isinstance(identity, str) or not identity:
            raise OperationDeliveryJournalRouteConflict()
        path = Path(original)
        if not path.is_absolute() or path not in operation_delivery_journal_roots(
            self.runtime_root, configured_directory=str(path.parent),
        ):
            raise OperationDeliveryJournalRouteConflict()
        return path, identity

    def retained_roots(self) -> tuple[Path, ...]:
        """Keep both the configured and last bound journal out of runtime backups."""
        binding = self._binding()
        roots = (*self._roots, self._route_file.parent)
        return (*roots, binding[0]) if binding is not None else roots

    def _journal_identity(self, root: Path) -> str | None:
        marker = self._read_document(root / ".route-id")
        if marker is None:
            return None
        identity = marker.get("journal_id")
        if not isinstance(identity, str) or not identity or marker != {"journal_id": identity}:
            raise OperationDeliveryJournalRouteConflict()
        return identity

    def _checked_root(self) -> Path:
        try:
            root = self.root
            if _is_redirected_path(root):
                raise OperationDeliveryJournalUnavailable("operation delivery journal directory must be physical")
            if len(self._roots) > 1:
                legacy = self._roots[0]
                try:
                    retained = any(member.suffix == ".json" for member in legacy.iterdir())
                except FileNotFoundError:
                    retained = False
                if retained or _is_redirected_path(legacy):
                    raise OperationDeliveryJournalRouteConflict()
            binding = self._binding()
            identity = self._journal_identity(root)
            if binding is not None:
                original, bound_identity = binding
                if identity != bound_identity or (original != root and os.path.lexists(original)):
                    raise OperationDeliveryJournalRouteConflict()
            return root
        except OSError as exc:
            raise OperationDeliveryJournalUnavailable(_WRITE_UNAVAILABLE) from exc

    def preflight(self) -> None:
        """Check the actual journal route without creating any state."""
        _require_writable_directory(self._checked_root())
        _require_writable_directory(self._route_file.parent)

    def bind_route(self) -> None:
        self.preflight()
        self._route_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with exclusive_file_lock(self._route_file, operation="bind_operation_delivery_journal"):
            root = self._checked_root()
            binding = self._binding()
            if binding is not None and binding[0] == root:
                return
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            identity = self._journal_identity(root)
            if identity is None:
                identity = uuid4().hex
                atomic_write_private_json(root / ".route-id", {"journal_id": identity})
                fsync_state_directory(root)
            atomic_write_private_json(self._route_file, {"root": str(root), "journal_id": identity})
            fsync_state_directory(self._route_file.parent)
            fsync_state_directory(self._route_file.parent.parent)

    def _path(self, proposal: Mapping[str, object]) -> Path:
        key = _opaque_id(proposal.get("idempotency_key"), field="operation idempotency key")
        digest = _canonical_digest({"idempotency_key": key}).removeprefix("sha256:")
        return self._checked_root() / f"{digest}.json"

    @staticmethod
    def _read_document(path: Path) -> JsonDict | None:
        if path.is_symlink():
            raise ValueError("operation delivery journal must be a regular file")
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "rb") as stream:
            mode = os.fstat(stream.fileno()).st_mode
            if not stat.S_ISREG(mode) or (os.name == "posix" and mode & 0o077):
                raise ValueError("operation delivery journal must be a private regular file")
            data = stream.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("operation delivery journal exceeds its size limit")
        entry = json.loads(data)
        if not is_str_dict(entry):
            raise ValueError("operation delivery journal has an invalid record")
        return entry

    def _read(self, path: Path) -> JsonDict | None:
        entry = self._read_document(path)
        if entry is None:
            return None
        if (
            entry.get("schema_version") != _SCHEMA
            or not isinstance(entry.get("request_digest"), str)
            or not isinstance(entry.get("created_at"), str)
            or "dispatch" not in entry
            or entry["dispatch"] is not None and not is_str_dict(entry["dispatch"])
            or not isinstance(entry.get("previous_attempts", []), list)
        ):
            raise ValueError("operation delivery journal has an invalid record")
        _opaque_id(entry.get("proposal_id"), field="delivery journal proposal id")
        return entry

    def _read_bound(self, path: Path, proposal: Mapping[str, object]) -> JsonDict | None:
        entry = self._read(path)
        if entry is not None and any(
            entry[field] != proposal.get(field) for field in ("proposal_id", "request_digest", "created_at")
        ):
            raise ActionConflictError("operation delivery journal does not match the original proposal")
        return entry

    def enroll(self, proposal: Mapping[str, object]) -> tuple[str, str]:
        """Record a new acceptance or recover the same proposal identity."""
        path = self._path(proposal)
        try:
            self.bind_route()
            with exclusive_file_lock(path, operation="enroll_operation_delivery"):
                prior = self._read(path)
                if prior is None:
                    atomic_write_private_json(path, {
                        "schema_version": _SCHEMA,
                        "proposal_id": proposal["proposal_id"],
                        "request_digest": proposal["request_digest"],
                        "created_at": proposal["created_at"],
                        "dispatch": None,
                    })
                    fsync_state_directory(path.parent)
                    return str(proposal["proposal_id"]), str(proposal["created_at"])
                if prior["request_digest"] != proposal["request_digest"]:
                    raise ActionConflictError("operation delivery key already belongs to another request")
                return str(prior["proposal_id"]), str(prior["created_at"])
        except OSError as exc:
            raise OperationDeliveryJournalUnavailable(_WRITE_UNAVAILABLE) from exc

    def dispatch(self, proposal: Mapping[str, object]) -> JsonDict | None:
        entry = self._read_bound(self._path(proposal), proposal)
        dispatch = entry["dispatch"] if entry is not None else None
        return dispatch if is_str_dict(dispatch) else None

    def start(self, proposal: Mapping[str, object], binding: JsonDict, *, started_at: str) -> str:
        path = self._path(proposal)
        with exclusive_file_lock(path, operation="start_operation_delivery_journal"):
            entry = self._read_bound(path, proposal)
            if entry is None:
                raise ActionConflictError("operation delivery requires reconciliation")
            self.bind_route()
            previous = entry["dispatch"]
            if is_str_dict(previous):
                no_write = previous.get("no_write")
                if (
                    not is_str_dict(no_write)
                    or not isinstance(no_write.get("evidence"), str)
                    or not no_write["evidence"]
                    or previous.get("message_id") is not None
                    or any(previous.get(field) != value for field, value in binding.items())
                ):
                    raise ActionConflictError("operation delivery requires reconciliation")
                attempts = entry.get("previous_attempts")
                entry["previous_attempts"] = [*attempts, previous] if isinstance(attempts, list) else [previous]
            attempt_id = uuid4().hex
            entry["dispatch"] = {**binding, "attempt_id": attempt_id, "started_at": started_at, "message_id": None}
            # Leave space for the locator or terminal no-write observation before calling Lark.
            if len(json.dumps(entry, ensure_ascii=False, indent=2).encode("utf-8")) > _MAX_BYTES - 1024:
                raise ActionConflictError("operation delivery journal has reached its size limit")
            atomic_write_private_json(path, entry)
            return attempt_id

    def record_rejection(self, proposal: Mapping[str, object], attempt_id: str, evidence: str) -> None:
        path = self._path(proposal)
        evidence = _opaque_id(evidence, field="delivery no-write evidence")
        with exclusive_file_lock(path, operation="record_operation_delivery_rejection"):
            entry = self._read_bound(path, proposal)
            dispatch = entry["dispatch"] if entry is not None else None
            if entry is None or not is_str_dict(dispatch) or (
                dispatch.get("attempt_id") != attempt_id or dispatch.get("message_id") is not None
            ):
                raise ActionConflictError("operation delivery rejection conflicts with prior evidence")
            prior = dispatch.get("no_write")
            if prior is not None:
                if not is_str_dict(prior) or prior.get("evidence") != evidence:
                    raise ActionConflictError("operation delivery rejection conflicts with prior evidence")
                return
            dispatch["no_write"] = {"evidence": evidence, "observed_at": current_utc_now()}
            atomic_write_private_json(path, entry)

    def record_locator(
        self, proposal: Mapping[str, object], message_id: str, *,
        attempt_id: str | None = None, verified_binding: JsonDict | None = None,
    ) -> None:
        path = self._path(proposal)
        message_id = _opaque_id(message_id, field="operation delivery message id")
        with exclusive_file_lock(path, operation="record_operation_delivery_locator"):
            entry = self._read_bound(path, proposal)
            if entry is None:
                if verified_binding is not None:
                    return  # Legacy readback grants no new dispatch authority.
                raise ActionConflictError("operation delivery journal is unavailable")
            dispatch = entry["dispatch"]
            if not is_str_dict(dispatch):
                if verified_binding is None:
                    raise ActionConflictError("operation delivery was not dispatched")
                dispatch = dict(verified_binding)
            if dispatch.get("message_id") not in (None, message_id) or (
                verified_binding is None and (attempt_id is None or dispatch.get("attempt_id") != attempt_id)
            ) or "no_write" in dispatch or (
                verified_binding is not None
                and any(dispatch.get(field) != value for field, value in verified_binding.items())
            ):
                raise ActionConflictError("operation delivery locator conflicts with prior evidence")
            if dispatch.get("message_id") is None:
                dispatch["message_id"] = message_id
                observation = "verified_at" if verified_binding is not None else "acknowledged_at"
                dispatch[observation] = current_utc_now()
                entry["dispatch"] = dispatch
                atomic_write_private_json(path, entry)
