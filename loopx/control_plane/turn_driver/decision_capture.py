"""Private original-capture and presentation IO; TS owns binding validation."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
from typing import Any

from ...hosts.capabilities import host_supports_capability
from ..content_digest import BARE_SHA256_PATTERN
from ..runtime.file_paths import open_regular_capture as open_regular_capture
from ..quota.error_codes import QuotaCommandValidationError
from ..quota.turn_envelope import COMPLETE_TURN_DECISION_VERSION, bind_turn_decision_capture
from .native_context_profile import (
    NATIVE_CONTEXT_HISTORY_TOKENS as NATIVE_CONTEXT_HISTORY_TOKENS,
    NATIVE_CONTEXT_LARGE_OUTPUT_BYTES as NATIVE_CONTEXT_LARGE_OUTPUT_BYTES,
    NATIVE_CONTEXT_OUTPUT_ENV as NATIVE_CONTEXT_OUTPUT_ENV,
    NATIVE_CONTEXT_PAGE_BYTES as NATIVE_CONTEXT_PAGE_BYTES,
    NATIVE_CONTEXT_PAGE_OUTPUT_BYTES as NATIVE_CONTEXT_PAGE_OUTPUT_BYTES,
    native_context_page_budget as native_context_page_budget,
    private_capture_supported as private_capture_supported,
)
from .native_selection_layout import PREFIX_SELECTION_SCHEMA, prefix_selection_document

Payload = dict[str, object]
PayloadView = Mapping[str, object]
SelectionPaths = list[list[str | int]] | Payload


class _SelectionLayoutUnavailable(ValueError):
    pass


def _as_mapping(value: object) -> PayloadView:
    return value if isinstance(value, Mapping) else {}


def _read_physical_bytes(
    value: str, *, max_bytes: int | None, private_uid: int | None,
    symlink_error: str, size_error: str, private_error: str,
    stat_size_error: str | None = None, exact_size: bool = False,
    length_mismatch_error: str | None = None,
) -> tuple[Path, bytes]:
    path = Path(value).expanduser().absolute()
    # Parent aliases such as macOS /tmp are normal capture locations.
    # Resolve those once, but never follow a substituted final file.
    path = path.parent.resolve(strict=True) / path.name
    if path.is_symlink():
        raise ValueError(symlink_error)
    with os.fdopen(open_regular_capture(path), "rb") as stream:
        info = os.fstat(stream.fileno())
        if max_bytes is not None and info.st_size > max_bytes:
            raise ValueError(stat_size_error or size_error)
        if private_uid is not None and (info.st_uid != private_uid or info.st_mode & 0o077):
            raise ValueError(private_error)
        if exact_size:
            raw = stream.read(info.st_size + 1)
        else:
            assert max_bytes is not None
            raw = stream.read(max_bytes + 1)
    if exact_size and len(raw) != info.st_size:
        raise ValueError(length_mismatch_error or size_error)
    if max_bytes is not None and len(raw) > max_bytes:
        raise ValueError(size_error)
    return path, raw


def _lookup_path(root: object, path: Iterable[object], *, missing_message: str | None = None) -> object:
    value = root
    for key in path:
        if isinstance(value, Mapping) and type(key) is str and key in value:
            value = value[key]
        elif isinstance(value, list) and type(key) is int and 0 <= key < len(value):
            value = value[key]
        elif missing_message is not None:
            raise ValueError(missing_message)
        else:
            raise KeyError(key)
    return value


def _selection_addresses(value: object) -> tuple[list[list[str | int]], bool]:
    if isinstance(value, list):
        return value, False
    if (isinstance(value, Mapping) and set(value) == {"schema_version", "paths"}
            and value["schema_version"] == PREFIX_SELECTION_SCHEMA and isinstance(value["paths"], list)):
        return value["paths"], True
    raise ValueError("reader selection layout is unsupported; use the original capture recovery command")


def private_capture_uid() -> int:
    """Fail closed until this IO boundary has a qualified non-POSIX ACL reader.

    POSIX mode bits cannot establish Windows privacy. Check before creating or
    reading private captures, and before evaluating bounded settlement commands.
    """
    if not private_capture_supported():
        raise ValueError("private capture validation is unsupported on this platform; "
                         "use the same Turn command without --max-page-output-bytes")
    getuid = getattr(os, "getuid", None)
    uid = getuid() if callable(getuid) else None
    if not isinstance(uid, int):
        raise ValueError("private capture validation is unsupported on this platform; "
                         "use the same Turn command without --max-page-output-bytes")
    return uid


def _decision_json(payload: PayloadView) -> str:
    return json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n"


def decision_capture_sha256(payload: PayloadView) -> str:
    """Digest the exact original-capture encoding of a checked observation."""
    return hashlib.sha256(_decision_json(payload).encode("utf-8")).hexdigest()


def write_decision_capture(
    path: Path, payload: PayloadView, *, publish: Callable[[str, Path], None] = os.link,
    expected_sha256: str | None = None,
) -> str:
    """Publish complete private JSON once and return its exact byte digest.

    Check any staged digest before publication. Independent readers verify the
    original bytes on every read.
    """
    raw = _decision_json(payload).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Turn decision capture bytes changed before publication")
    descriptor, temporary = tempfile.mkstemp(prefix=".decision-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        publish(temporary, path)
        return digest
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_turn_observation_text(path: Path) -> str:
    with os.fdopen(open_regular_capture(path), encoding="utf-8", newline="") as source:
        return source.read()


MAX_HOST_RESULT_CORRECTIONS = 3
RESULT_KIND_GUIDANCE = "Set the top-level JSON field 'result_kind' (not 'status') to a supported result_kind value."
MISSING_EXECUTION_EVIDENCE_GUIDANCE = (
    "Material results require the top-level JSON field 'work_evidence' "
    "(1-8 short public-safe strings from work already completed in this turn; "
    "'validation_evidence' is optional). Use canonical field names and keep the "
    "intended material result_kind."
)


class InvalidCorrectionFormat(ValueError):
    """A malformed correction with a static diagnosis, never the raw reply."""


@dataclass(frozen=True)
class LocalChatHostRunner:
    """An in-process managed chat whose native client can read local capture files."""

    run: Callable[[Mapping[str, Any]], dict[str, Any]]
    remediate_contract: (
        Callable[[Mapping[str, Any], Mapping[str, Any], str], dict[str, Any] | None] | None
    ) = None

    def __call__(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return self.run(request)


@dataclass(frozen=True)
class StagedTurnDecisionCapture:
    """Validated private IO, published only after the native start is admitted."""

    plan: Payload
    path: Path
    observation: Payload
    existed: bool
    expected_byte_digest: str | None = None

    def publish(self) -> Payload:
        if self.path.is_symlink():
            raise ValueError("Turn decision capture must not be a symlink")
        if self.path.exists():
            # Python considers True == 1; original JSON evidence must retain
            # its value types as well as its content. Object key order is IO.
            text = read_turn_observation_text(self.path)
            # Compact objects start with a quoted key (or are empty). Pretty
            # captures can go straight to their order-independent comparison.
            if (not (text.startswith('{"') or text == "{}\n") or text != _decision_json(self.observation)) and (
                    json.dumps(json.loads(text), sort_keys=True, allow_nan=False)
                    != json.dumps(self.observation, sort_keys=True, allow_nan=False)):
                raise ValueError("Turn decision capture changed before publication")
            if (self.expected_byte_digest is not None
                    and hashlib.sha256(text.encode("utf-8")).hexdigest() != self.expected_byte_digest):
                raise ValueError("Original Turn decision capture bytes changed; restore the original observation")
        elif self.existed:
            raise ValueError("Original Turn decision capture is missing; restore the original observation")
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_decision_capture(self.path, self.observation, expected_sha256=self.expected_byte_digest)
        return self.plan


def stage_turn_decision_capture(
    plan: PayloadView, *, journal_path: Path, decision: PayloadView | None, existing_journal: bool,
    local_capture_reader: bool = False,
) -> StagedTurnDecisionCapture:
    """Validate under the journal lock before admission, without publishing IO.

    Existing journals must retain their original reference. A missing legacy
    observation cannot be reconstructed from today's guard. Already committed
    journals remain readable through ordinary no-effect replay.
    """
    from ..quota.turn_envelope import COMPLETE_TURN_PLAN_SCHEMA_VERSION, turn_plan_host_source

    current = plan.get("schema_version") == COMPLETE_TURN_PLAN_SCHEMA_VERSION
    envelope = _as_mapping(turn_plan_host_source(plan) if current else plan["turn_envelope"])
    transaction = _as_mapping(plan["transaction"])
    path = journal_path.parent / "decisions" / journal_path.name
    capture = _as_mapping(envelope.get("detail_ref")).get("captured_decision")
    if existing_journal and not capture:
        raise ValueError("This Turn journal has no original decision capture; preserve it and "
                         "recover its pending effects before starting a fresh Turn")
    if path.is_symlink():
        raise ValueError("Turn decision capture must not be a symlink")
    existed = path.exists()
    host = plan.get("host")
    host_kind = host.get("kind") if isinstance(host, Mapping) else None
    reader_admitted = current and (
        local_capture_reader or host_kind == "generic-cli"
        or host_kind == "oar"
        or (isinstance(host_kind, str) and host_kind in ("codex-cli", "codex-app-server", "dsh")
            and host_supports_capability(host_kind, "local_file_pointer_read"))
    )
    expected_byte_digest: str | None = None
    text = read_turn_observation_text(path) if existed else None
    if text is not None:
        if current and isinstance(capture, Mapping) and "sha256" in capture:
            raw_digest = capture["sha256"]
            if (not isinstance(raw_digest, str)
                    or hashlib.sha256(text.encode("utf-8")).hexdigest() != raw_digest):
                raise ValueError("Original Turn decision capture bytes changed; restore the original observation")
            expected_byte_digest = raw_digest
        loaded = json.loads(text)
        observation: Payload = dict(loaded) if isinstance(loaded, Mapping) else {}
    elif existing_journal or capture:
        raise ValueError("Original Turn decision capture is missing; restore the original "
                         "observation, do not rerun the guard to replace it")
    else:
        if decision is None:
            raise ValueError("New Turn requires its full original decision")
        observation = dict(decision)
    from ...command_invocation import current_loopx_cli_argv

    turn_key = str(transaction["turn_key"])
    bound = bind_turn_decision_capture(
        observation, None if current else envelope, captured_decision_path=str(path),
        turn_instance_id=str(transaction.get("turn_instance_id") or turn_key),
        turn_key=turn_key,
        # New journals have a real immutable source and executable reader.
        # Legacy journals retain their recorded delivery/recovery route.
        reader_argv=current_loopx_cli_argv() if not existing_journal else None,
        complete_host_request={k: v for k, v in envelope.items() if k != "work_contract"} if current else None,
    )
    restored: Payload = ({**plan, "source_decision_hash": bound["source_decision_hash"], "detail_ref": bound["detail_ref"]}
                         if current else {**plan, "turn_envelope": bound})
    if observation.get("schema_version") == "loopx_turn_envelope_v1":
        restored["work_contract"] = observation
    else:
        # Historical observations retain their original input contract. Never
        # pair an old capture with a freshly observed complete decision.
        restored.pop("work_contract", None)
    if expected_byte_digest is None and reader_admitted and not existing_journal and private_capture_supported():
        expected_byte_digest = (
            hashlib.sha256(text.encode("utf-8")).hexdigest() if text is not None
            else decision_capture_sha256(observation)
        )
    if expected_byte_digest is not None:
        # Prepare the original-reader commitment with the plan. Publication
        # verifies those exact bytes before this request can reach the Host.
        detail = _as_mapping(restored["detail_ref"])
        restored["detail_ref"] = {**detail, "captured_decision": {
            **_as_mapping(detail.get("captured_decision")), "sha256": expected_byte_digest,
        }}
    return StagedTurnDecisionCapture(restored, path, observation, existed, expected_byte_digest)


def prepare_turn_decision_capture(
    plan: PayloadView, *, journal_path: Path, decision: PayloadView | None, existing_journal: bool,
) -> Payload:
    """Retain the existing immediate publication API for original-capture callers."""
    return stage_turn_decision_capture(
        plan, journal_path=journal_path, decision=decision, existing_journal=existing_journal).publish()


_HANDOFF_CAPTURE_ROOT_LIMIT = 4096


def _handoff_capture_root_file(endpoint: Path) -> Path:
    return endpoint.with_name(endpoint.name + ".capture-root")


def bind_handoff_capture_root(socket_path: str, capture_root: Path) -> None:
    """Publish the current Host's transport destination beside its private socket."""
    endpoint = validate_handoff_socket(socket_path)
    raw = os.fsencode(capture_root)
    if capture_root.resolve() != capture_root or len(raw) > _HANDOFF_CAPTURE_ROOT_LIMIT:
        raise ValueError("decision handoff requires a physical absolute capture root")
    binding = _handoff_capture_root_file(endpoint)
    with os.fdopen(os.open(binding, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)


def _validate_handoff_capture_root(endpoint: Path, requested_root: Path) -> None:
    try:
        _, bound_root = _read_physical_bytes(
            str(_handoff_capture_root_file(endpoint)), max_bytes=_HANDOFF_CAPTURE_ROOT_LIMIT,
            private_uid=os.getuid(), symlink_error="capture root binding must not be a symlink",
            size_error="invalid capture root binding size",
            private_error="capture root binding must be private to the Host user")
        if not bound_root:
            raise ValueError("invalid capture root binding size")
    except FileNotFoundError:
        return  # Earlier Hosts still validate the capture when accepting it.
    except (OSError, ValueError) as exc:
        raise QuotaCommandValidationError(f"invalid decision handoff binding; no guard was run: {exc}") from exc
    try:
        if requested_root.resolve(strict=True) != requested_root:
            raise ValueError("capture root must remain a physical absolute directory")
    except (OSError, ValueError, RuntimeError) as exc:
        raise QuotaCommandValidationError(f"invalid decision handoff root; no guard was run: {exc}") from exc
    if bound_root != os.fsencode(requested_root):
        raise QuotaCommandValidationError(
            "decision handoff capture root differs from the current Host wake; no guard was run. "
            "Use the --decision-output-root named by the current wake.")


def validate_handoff_socket(value: str, *, capture_root: Path | None = None) -> Path:
    """A caller-owned local transport."""
    path = Path(value)
    try:
        if (os.name != "posix" or not hasattr(socket, "AF_UNIX") or not path.is_absolute()
                or path.resolve(strict=True) != path or not stat.S_ISSOCK(path.stat().st_mode)
                or path.parent.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()):
            raise OSError("expected a same-user socket in a private physical directory")
    except FileNotFoundError as exc:
        # A resumed session can remember an earlier wake's private endpoint.
        # Reject before any guard runs and name the current-wake remedy.
        raise QuotaCommandValidationError(
            "invalid decision handoff socket: the endpoint no longer exists; it belonged "
            "to a Host wake that has ended. No guard was run. Rerun with the "
            "--decision-output-root and --decision-handoff-socket named by the current "
            "wake, or without both when the current wake names none") from exc
    except OSError as exc:
        raise QuotaCommandValidationError(f"invalid decision handoff socket: {exc}") from exc
    if capture_root is not None:
        _validate_handoff_capture_root(path, capture_root)
    return path


CODE_MODE_EXEC_RESULT_FORWARDER = "text(result.exit_code === 0 ? result.output : result)"
CONTEXT_CAPTURE_CODE_MODE_GUIDANCE = (
    "In code-mode, forward exec_command results with `" + CODE_MODE_EXEC_RESULT_FORWARDER + "`. "
    "Keep a running command's session_id and finish it with write_stdin; "
    "for a yielded functions.exec cell_id use functions.wait. "
    "Running output or empty stdout does not prove completion; preserve failures. "
)

_CONTEXT_CAPTURE_PAGE_START = (
    "Follow next_command through eof and combine content in byte-offset order. "
    + CONTEXT_CAPTURE_CODE_MODE_GUIDANCE +
    "The reader verifies the original capture SHA-256; keep its returned digest and byte cursors. "
    "Do not hash or retype the packet. "
)
_CONTEXT_CAPTURE_PAGE_END = (
    "Legacy default pages can be batched to save round trips; start with at most two "
    "and inspect every output. A host may truncate inside valid JSON or omit a whole output. "
    "Consume all model-visible content in UTF-8 byte-offset order with complete coverage through total_bytes. "
    "If a range or output is missing, truncated or uncertain, reread the affected range "
    "of this same capture with fewer pages or a smaller --page-bytes; do not trust a preview or EOF alone. "
    "Do not rerun admission or ask the owner. File existence and page EOF are not retention proof."
)
CONTEXT_CAPTURE_SELECTION_GUIDANCE = (
    "Batch known pointers with one --select per path. Skip listing. "
    "For unknown pointers --list the nearest known parent, adding --list-depth 2 as needed. "
    "Expand only relevant branches. Respect the combined output budget and avoid parent/child overlap. "
    "A missing pointer rejects the batch. Inspect its parent in this capture before retrying. "
)

# A durable capture is a source library, not an instruction to import it all.
CONTEXT_CAPTURE_NAVIGATION_GUIDANCE = (
    "The full decision is saved locally. Read the sections you need and skip unrelated pages. "
    + CONTEXT_CAPTURE_SELECTION_GUIDANCE +
    "Read applicable goals, acceptance criteria, constraints and stop conditions before dependent work, "
    "the current operation/settlement contract before effects, and supporting evidence as verification requires. "
    "An index cannot prove reading or fresh authority. Keep the original Turn/capture/effect IDs. "
    "After compaction recover only missing required facts from this capture. Never repeat admission or effects for recovery. "
    "File deltas may use unread bases and cannot prove retained input. Selected/index reads cannot prove full retention. "
)

# Native paging verifies capture bytes; the existing codec separately declares
# its continuity basis. Generic/off readers retain their original obligations
# without claiming that a native input observer exists.
CONTEXT_CAPTURE_PAGE_GUIDANCE = _CONTEXT_CAPTURE_PAGE_START + (
    "For --max-page-output-bytes, read one output per call if retained-history limits are unknown. "
) + _CONTEXT_CAPTURE_PAGE_END
CONTEXT_CAPTURE_READ_GUIDANCE = (
    "Follow next_command through eof and combine content in byte-offset order. "
    + CONTEXT_CAPTURE_CODE_MODE_GUIDANCE +
    "Small batches can save model round trips; start with at most two default pages "
    "and inspect every output. A host may truncate inside valid JSON or omit a whole output. "
    "Check each model-visible content's UTF-8 byte length against next_offset (total_bytes at eof), "
    "complete coverage and the original SHA-256. If incomplete, reread the affected range "
    "of this same capture with fewer pages or a smaller --page-bytes; do not trust a preview or EOF alone. "
    "Do not rerun admission or ask the owner. File existence and page EOF are not retention proof."
)


def context_capture_read_command(
    path: Path, digest: str, *, offset: int = 0, page_bytes: int | None = None,
    max_page_output_bytes: int | None = None, select: list[str] | None = None,
    selection_sha256: str | None = None, list_fields: bool = False, list_depth: int | None = None,
    initial_read: bool = False, reference_file: Path | None = None,
    reader_argv: list[str] | None = None, compact: bool = False, output_format: str = "json",
) -> str:
    from ...command_invocation import loopx_cli_argv
    from ...install_contract import render_host_cli_command

    if page_bytes is None and not compact:
        page_bytes = NATIVE_CONTEXT_PAGE_BYTES
        if max_page_output_bytes is None:
            max_page_output_bytes = NATIVE_CONTEXT_PAGE_OUTPUT_BYTES
    route = reader_argv if reader_argv is not None else loopx_cli_argv()
    return render_host_cli_command([
        *route, "--format", output_format, "quota", "context-read",
        *(["--reference-file", str(reference_file)] if reference_file is not None
          else ["--capture-file", str(path), "--capture-sha256", digest]),
        *(["--offset", str(offset)] if offset or not compact else []),
        *(["--page-bytes", str(page_bytes)] if page_bytes is not None else []),
        *(["--initial-read"] if initial_read else []), *(["--list"] if list_fields else []),
        *(["--list-depth", str(list_depth)] if list_depth is not None else []),
        *(arg for pointer in select or [] for arg in ("--select", pointer)),
        *(["--selection-sha256", selection_sha256] if selection_sha256 is not None else []),
        *(["--max-page-output-bytes", str(max_page_output_bytes)] if max_page_output_bytes is not None else []),
    ])


def write_context_read_reference(
    path: Path, digest: str, *, selection: PayloadView | None = None, navigation: PayloadView | None = None,
    observed_read: PayloadView | None = None, selection_paths: SelectionPaths | None = None,
    reference_file: Path | None = None, reader_argv: list[str] | None = None,
) -> Path:
    """Immutable reader IO metadata.

    A short filename locates the document; only its complete stored digests are
    checked. A collision or replaced document fails closed, never overwrites.
    """
    payload: Payload = {"schema_version": "context_capture_read_reference_v1", "path": str(path), "sha256": digest, **{
        k: v for k, v in (("reader_argv", reader_argv), ("selection", selection),
                          ("navigation", navigation), ("observed_read", observed_read)) if v is not None}}
    if selection is not None and selection_paths is not None:
        from ..effect_runtime import MAX_REQUEST_BYTES

        # A large descriptor can still use the older selector replay route.
        with_paths: Payload = {**payload, "selection_paths": selection_paths}
        if len(_decision_json(with_paths).encode("utf-8")) <= MAX_REQUEST_BYTES:
            payload = with_paths
        elif isinstance(selection_paths, Mapping):
            raise _SelectionLayoutUnavailable("packed selection reference exceeds the existing transport limit")
    suffix = ("." + hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()[:16]
              if selection is not None or navigation is not None else "")
    if reference_file is not None and selection is not None:
        reference_file = reference_file.with_name(reference_file.name + suffix)
    reference = reference_file or path.with_name(path.stem + suffix + ".reader.json")
    try:
        write_decision_capture(reference, payload)
    except FileExistsError:
        existing = read_context_read_reference(str(reference))[1]
        existing_path = existing.get("path")
        if isinstance(existing_path, str) and existing_path != payload["path"]:
            # Readers resolve parent aliases, while retaining the exact leaf.
            # Compare that same spelling without rewriting immutable metadata
            # or treating a different leaf (including a hardlink) as identical.
            orig, curr = Path(existing_path).expanduser().absolute(), path.expanduser().absolute()
            if orig.parent.resolve(strict=True) / orig.name == curr.parent.resolve(strict=True) / curr.name:
                existing["path"] = payload["path"]
        if json.dumps(existing, sort_keys=True) != json.dumps(payload, sort_keys=True):
            raise ValueError("original reader reference changed; restore it without rerunning admission") from None
    return reference


def read_context_read_reference(value: str) -> tuple[Path, Payload]:
    """Read one private physical descriptor; the caller verifies capture bytes."""
    from ..effect_runtime import MAX_REQUEST_BYTES

    path, raw = _read_physical_bytes(
        value, max_bytes=MAX_REQUEST_BYTES, private_uid=private_capture_uid(),
        symlink_error="reader reference must be a physical file, not a symlink",
        size_error="reader reference exceeds the existing transport limit",
        private_error="reader reference must be a private regular file owned by this user",
        stat_size_error="reader reference must be a private regular file owned by this user")
    payload = json.loads(raw)
    if (not isinstance(payload, dict) or payload.get("schema_version") != "context_capture_read_reference_v1"
            or not isinstance(payload.get("path"), str) or not isinstance(payload.get("sha256"), str)
            or BARE_SHA256_PATTERN.fullmatch(payload["sha256"]) is None
            or ("selection" in payload and not isinstance(payload["selection"], dict))
            or ("selection_paths" in payload and "selection" not in payload)):
        raise ValueError("reader reference is incomplete or unsupported")
    if "selection_paths" in payload:
        _selection_addresses(payload["selection_paths"])
    if "reader_argv" in payload:
        from ...command_invocation import validate_context_reader_route

        # A compact reference may inherit one exact CLI override. Arbitrary
        # executable strings are not interpreted by the reader.
        validate_context_reader_route(payload["reader_argv"])
    return path, payload


def read_context_capture_file(
    value: str, digest: str, *, private: bool = False, allow_oversized: bool = False,
    byte_budget: int | None = None,
) -> tuple[Path, bytes, Payload]:
    """One bounded physical-file/hash check for readers and native observations."""
    from ..effect_runtime import MAX_REQUEST_BYTES

    if not isinstance(digest, str) or BARE_SHA256_PATTERN.fullmatch(digest) is None or not value:
        raise ValueError("context-read requires the original capture file and its exact SHA-256")
    limit = None if allow_oversized else MAX_REQUEST_BYTES
    size_error = "capture must be a regular JSON file within the existing transport size limit"
    if byte_budget is not None:
        if type(byte_budget) is not int or byte_budget <= 0:
            raise ValueError("capture byte budget must be a positive integer")
        if limit is None or byte_budget < limit:
            limit = byte_budget
            size_error = f"decision capture exceeds the {limit}-byte retained input budget"
    path, raw = _read_physical_bytes(
        value, max_bytes=limit,
        private_uid=private_capture_uid() if private else None,
        symlink_error="context-read requires the physical original capture path, not a symlink",
        size_error=size_error,
        private_error="native context requires a private capture owned by this user",
        exact_size=True,
        length_mismatch_error="capture digest mismatch; restore the original capture, do not rerun admission")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("capture digest mismatch; restore the original capture, do not rerun admission")
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("capture must contain a complete JSON object")
    return path, raw, payload


def capture_cursor_matches(page: PayloadView, *, end: int, total: int) -> bool:
    """Require the reader's explicit terminal null or the next UTF-8 byte offset."""
    if type(page.get("total_bytes")) is not int or page["total_bytes"] != total:
        return False
    if end == total:
        return page.get("eof") is True and "next_offset" in page and page["next_offset"] is None
    cursor = page.get("next_offset")
    return end < total and page.get("eof") is False and type(cursor) is int and cursor == end


def capture_page_range(page: PayloadView, *, raw: bytes, digest: str) -> tuple[int, int] | None:
    """Verify reported page bytes, independently of a host's retention claim."""
    if ("selection_sha256" in page or "selected_pointers" in page
            or page.get("schema_version") != "context_capture_page_v1" or page.get("sha256") != digest):
        return None
    start, content = page.get("offset"), page.get("content")
    if type(start) is not int or start < 0 or not isinstance(content, str) or page.get("ok") is not True:
        return None
    data = content.encode("utf-8")
    end = start + len(data)
    if not data or not capture_cursor_matches(page, end=end, total=len(raw)) or raw[start:end] != data:
        # Valid page JSON and a correct cursor can still carry the wrong body.
        return None
    return start, end


def capture_context_projection(
    payload: PayloadView, *, directory: Path, read_guidance: str = CONTEXT_CAPTURE_READ_GUIDANCE,
    filename: str = "projection.json", max_page_output_bytes: int | None = None,
) -> Payload:
    """Save the full projection independently of the optional presentation codec."""
    from ...command_invocation import current_loopx_cli_argv

    if filename not in ("projection.json", "required-context.json", "delivery.json"):
        raise ValueError("unsupported captured context filename")
    projection = directory / filename
    digest = write_decision_capture(projection, payload)
    page_bytes, output_bytes = native_context_page_budget(max_page_output_bytes)
    return {
        "path": str(projection), "sha256": digest,
        "instruction": "Complete JSON for this captured view. Use it when required content is missing or uncertain; "
            "compaction alone does not require replay within an existing work Turn. " + read_guidance,
        "command": context_capture_read_command(projection, digest,
            page_bytes=page_bytes, max_page_output_bytes=output_bytes, reader_argv=current_loopx_cli_argv()),
    }


def capture_context_recovery(
    value: PayloadView,
    *,
    runtime_root: Path,
    index_and_select: bool = True,
    before_allocate: Callable[[Path, Path, PayloadView], None] | None = None,
) -> Payload:
    """Publish exact write-time facts through the existing generic file reader.

    This does not present a delta, advance a native baseline or rerun admission.
    A failed publication leaves the rejected operation and any earlier effects
    unchanged; retry that same operation after repairing its private transport.
    """
    try:
        from ..runtime.private_permissions import protect_private_path, require_private_path

        # This is a write-once recovery file, not native continuity. Reuse the
        # cross-platform private IO owner without enabling a native baseline.
        runtime_root = runtime_root.expanduser().resolve()
        runtime_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = runtime_root / "context-delivery"
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            try:
                require_private_path(root, directory=True)  # Never repair an existing leaf.
            except OSError as error:
                raise ValueError("machine context transport requires a private physical directory owned by this user") from error
        else:
            protect_private_path(root, directory=True)
        if before_allocate is not None:
            try:
                before_allocate(root, runtime_root, value)
            except Exception:  # noqa: BLE001 - best-effort pre-allocation pruning is non-blocking.
                pass
        directory = Path(tempfile.mkdtemp(prefix="recovery-", dir=root))
        protect_private_path(directory, directory=True)
        reference = capture_context_projection(value, directory=directory, filename="required-context.json")
        protect_private_path(Path(str(reference["path"])))
        if not index_and_select:
            return {key: reference[key] for key in ("path", "sha256", "command")}
        path, digest = Path(str(reference["path"])), str(reference["sha256"])
        return {"path": str(path), "sha256": digest,
            "index_command": context_capture_read_command(path, digest, list_fields=True, list_depth=2),
            "select_command": context_capture_read_command(path, digest, select=["<pointer>"])}
    except (OSError, ValueError) as error:
        return {"available": False, "error_kind": type(error).__name__,
            "instruction": "Repair the private context transport, then retry the original unchanged operation "
                "to obtain its current recovery reference. Do not rerun admission, substitute an old capture, "
                "or repeat an already committed effect."}


def capture_progressive_context(
    payload: PayloadView, *, directory: Path, surface: str = "quota_packet", scope: PayloadView | None = None,
    selection_command_args_template: str | None = None, captured_decision: Mapping[str, str] | None = None,
    replan_reader_argv: list[str] | None = None, max_page_output_bytes: int | None = None,
    include_initial_read_plan: bool = False, initial_read: bool = False,
    include_vision_detail: bool = False, include_goal_acceptance_detail: bool = False,
    include_agent_todos_detail: bool = False,
) -> tuple[PayloadView, Payload, PayloadView | None]:
    """Publish the complete current source before optional stateless presentation.

    The typed owner applies the shrink guard. This neither creates a native
    journal nor requires/adopts an execution Turn. All recovery is same-capture.
    A caller may supply the exact decision it just verified for staged reads.
    """
    from ..quota.turn_envelope import prepare_progressive_context

    source = capture_context_projection(payload, directory=directory, max_page_output_bytes=max_page_output_bytes)
    optional: Payload = {k: v for k, v in (
        ("selection_command_args_template", selection_command_args_template),
        ("captured_decision", dict(captured_decision) if captured_decision is not None else None),
        ("replan_reader_argv", replan_reader_argv),
    ) if v is not None}
    transaction = prepare_progressive_context(payload, surface=surface, scope=scope, source_reference={
        "path": source["path"], "sha256": source["sha256"], "source_path": source["path"],
        "command_template": f"{source['command']} --select '<pointer>'", **optional,
    }, include_initial_read_plan=include_initial_read_plan, initial_read=initial_read,
        include_vision_detail=include_vision_detail,
        include_goal_acceptance_detail=include_goal_acceptance_detail,
        include_agent_todos_detail=include_agent_todos_detail)
    raw_nav = transaction.get("navigation_plan")
    navigation: PayloadView | None = raw_nav if isinstance(raw_nav, Mapping) else None
    if not transaction["projected"]:
        return payload, source, navigation
    raw_required = transaction["context"]
    required: Payload = dict(raw_required) if isinstance(raw_required, Mapping) else {}
    reference = capture_context_projection(
        required, directory=directory, filename="required-context.json", max_page_output_bytes=max_page_output_bytes)
    return required, reference, navigation


def _optional_delivery_mapping(value: object) -> PayloadView | None:
    if value is None or isinstance(value, Mapping):
        return value
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)) and not value:
        return {}
    raise TypeError("optional context delivery field must be a mapping or empty sequence")


def project_captured_context(
    payload: Payload, *, directory: Path | None, request: PayloadView | None,
    goal_id: str, agent_id: str, surface: str, capture_id: str, captured_recovery: PayloadView | None = None,
    include_vision_detail: bool = False, include_goal_acceptance_detail: bool = False,
    include_agent_todos_detail: bool = False,
) -> Payload:
    """Adapt an admitted capture to the shared TS presentation owner.

    The caller-owned rendezvous may supply a continuity observation. It must
    either confirm intact final input or explicitly select native lifecycle
    assumptions. Unsupported ordinary CLI clients never supply this request. Every
    opt-in attempt saves the complete projected JSON for same-capture recovery.

    A native caller may pass its already-published recovery reference, never a
    reference supplied in the external request.
    """
    if request is None or directory is None:
        return payload
    from ..effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError
    from ..quota.turn_envelope import prepare_context_delivery

    try:
        recovery = (dict(captured_recovery) if captured_recovery is not None
                    else capture_context_projection(payload, directory=directory))
        scope = request.get("scope")
        if not isinstance(scope, dict) or scope.get("goal_id") != goal_id or scope.get("agent_id") != agent_id:
            return payload
        raw_baseline = request.get("baseline")
        raw_retained = request.get("retained")
        raw_continuity = request.get("continuity")
        if "native_input" in request:
            from .codex_input_trace import codex_context_in_active_input

            # An optional native observation can only narrow the caller's
            # retention claim. It never mints an ACK or enables tracing, and a
            # malformed/stale observation must not fall back to that claim.
            obs, native_session = request["native_input"], scope.get("session_id")
            if (not isinstance(obs, dict) or not isinstance(raw_baseline, dict)
                    or not isinstance(native_session, str)
                    or not codex_context_in_active_input(obs, baseline=raw_baseline, session_id=native_session)):
                raw_retained = None
                raw_continuity = None
        delivery = dict(prepare_context_delivery(
            payload, scope={str(k): str(v) for k, v in scope.items()}, capture_id=capture_id, surface=surface,
            baseline=_optional_delivery_mapping(raw_baseline),
            retained=_optional_delivery_mapping(raw_retained),
            continuity=_optional_delivery_mapping(raw_continuity),
            include_vision_detail=include_vision_detail,
            include_goal_acceptance_detail=include_goal_acceptance_detail,
            include_agent_todos_detail=include_agent_todos_detail))
        delivery["recovery"] = recovery
        return delivery
    except (OSError, ValueError, TypeError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
        # The original full payload is already available. An unavailable optional
        # codec/capture must not convert safe full delivery into an execution gate.
        return payload


def context_index_fields(payload: PayloadView, children: Sequence[PayloadView]) -> list[Payload]:
    """Serialize metadata for TS-verified addresses, preserving Python JSON values."""
    fields: list[Payload] = []
    for child in children:
        raw_path = child["path"]
        if not isinstance(raw_path, Iterable) or isinstance(raw_path, (str, bytes)):
            raise TypeError("selection child path must be an iterable")
        value = _lookup_path(payload, raw_path)
        kind = ("object" if isinstance(value, dict) else "array" if isinstance(value, list)
                else "null" if value is None else "boolean" if isinstance(value, bool)
                else "string" if isinstance(value, str) else "number")
        fields.append({"pointer": child["pointer"], "type": kind,
            "bytes": len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")),
            **({"count": len(value)} if isinstance(value, (dict, list)) else {})})
    return fields


def _pointer_token(key: str | int) -> str:
    return str(key).replace("~", "~0").replace("/", "~1")


def context_selection_transport(
    payload: PayloadView, select: list[str] | None, *, list_fields: bool, list_depth: int | None,
) -> PayloadView:
    """Supply the address shape for the TS selector. Values are read from the verified original."""
    # Root discovery also derives initial navigation from real decision values.
    # Leave malformed requests to the typed owner, including error ordering.
    if not select or list_fields and "" in select or not all(isinstance(pointer, str) for pointer in select):
        return payload
    paths: dict[str | None, object] = {}
    for pointer in select:
        branch = paths
        for token in pointer.split("/")[1:]:
            if isinstance(nxt := branch.setdefault(token, {}), dict):
                branch = nxt
        # None cannot collide with a JSON object key (including the empty key).
        branch[None] = True
    result: Payload = {}
    pending: list[tuple[Mapping[str, object] | list[object], Payload | list[object], dict[str | None, object], int]] = [
        (payload, result, paths, 0)]
    while pending:
        source, target, branch, depth = pending.pop()
        if list_fields and None in branch:
            depth = max(depth, list_depth or 1)
        if depth <= 0 and not any(key is not None for key in branch):
            continue
        for key, value in (source.items() if isinstance(source, Mapping) else enumerate(source)):
            token = _pointer_token(key)
            if depth <= 0 and token not in branch:
                continue
            if isinstance(value, (dict, list)):
                raw_sub = branch.get(token)
                # Length matters when validating array indices or listing children.
                child: Payload | list[object] = {} if isinstance(value, dict) else [0] * len(value)
                pending.append((value, child, raw_sub if isinstance(raw_sub, dict) else {}, depth - 1))
                entry: object = child
            else:
                # Every scalar has the same address behavior. A one-byte marker
                # also prevents short scalar arrays growing during transport.
                # Original types, precision and byte counts stay at the renderer.
                entry = 0
            if isinstance(target, dict) and isinstance(key, str):
                target[key] = entry
            elif isinstance(target, list) and isinstance(key, int):
                target[key] = entry
    return result


_GOAL_SOURCE_PREFIX = ["interaction_contract", "agent_channel", "work_context", "sources"]
_GOAL_NARRATIVE_PRESENTATION = (
    "The generated frontmatter objective appears once under ## Objective. "
    "Use --select on the same capture at this pointer for verbatim source text."
)


def _first_read_goal_text(payload: PayloadView, path: Sequence[object], value: object) -> str | None:
    # Only render the typed selector's registered Goal text leaf. The source,
    # enclosing containers, exact detail reads and unknown shapes stay literal.
    if (not isinstance(value, str) or list(path[:4]) != _GOAL_SOURCE_PREFIX
            or len(path) != 7 or type(path[4]) is not int or list(path[5:]) != ["content", "text"]):
        return None
    interaction = _as_mapping(payload.get("interaction_contract"))
    sources = _as_mapping(_as_mapping(interaction.get("agent_channel")).get("work_context")).get("sources")
    if not isinstance(sources, list) or not (0 <= path[4] < len(sources)):
        return None
    source = _as_mapping(sources[path[4]])
    content = _as_mapping(source.get("content"))
    if (interaction.get("schema_version") != "loopx_interaction_contract_v0"
            or source.get("source") != "goal_state" or content.get("ok") is False
            or content.get("read_complete") is False or not content.get("state_file")
            or not (content.get("full_source") is True or content.get("excluded_todo_regions"))):
        return None
    from ..goals.active_state_metadata import goal_narrative_without_objective_mirror

    text = goal_narrative_without_objective_mirror(value)
    # Allow room for the presentation notice and immutable selection metadata.
    return text if text is not None and len(value) - len(text) > len(_GOAL_NARRATIVE_PRESENTATION) + 96 else None


_OPENING_CONTEXT_INSTRUCTION_PRESENTATION = (
    "This native opening omits large suggested outcome bodies; "
    "read applicable parent pointers from recovery.command before dependent work."
)


def _context_selection_bytes(
    payload: PayloadView, selections: Sequence[PayloadView], *, list_fields: bool, list_depth: int | None,
    present_goal_narrative: bool, text_append: PayloadView | None = None,
    opening_context_instruction: str | None = None, prefix_layout: bool = False,
) -> tuple[bytes, list[str]]:
    """Render TS-verified addresses from the original, digest-checked values."""
    if text_append is not None and (list_fields or not isinstance(text_append, dict)):
        raise ValueError("observed text append requires a selected value")
    presentation = context_vision_audit_view(payload)
    views: list[Payload] = []
    presented: list[str] = []
    append_rendered = False
    for item in selections:
        path, pointer = item["path"], str(item["pointer"])
        if not isinstance(path, Iterable) or isinstance(path, (str, bytes)):
            raise TypeError("selection path must be an iterable")
        path_list = list(path)
        # The empty pointer still returns the signed Complete Turn source.
        selected = _lookup_path(presentation if path_list else payload, path_list,
                                missing_message="selected address does not match the original capture")
        if text_append is not None and pointer == text_append.get("pointer"):
            prefix = text_append.get("prefix_bytes")
            raw_text = selected.encode("utf-8") if isinstance(selected, str) else b""
            if type(prefix) is not int or not 0 < prefix < len(raw_text):
                raise ValueError("observed text append is outside the selected value")
            views.append({"pointer": pointer, "value": raw_text[prefix:].decode("utf-8"),
                          "presentation": "append_to_observed_text", "prefix_bytes": prefix})
            presented.append(pointer)
            append_rendered = True
        elif list_fields:
            raw_children = item["children"]
            children = [c for c in raw_children if isinstance(c, Mapping)] if isinstance(raw_children, Sequence) else []
            views.append({"pointer": pointer, "fields": context_index_fields(presentation, children)})
        elif opening_context_instruction is not None and pointer == "/context_details/instruction":
            presented.append(pointer)
            views.append({"pointer": pointer, "value": opening_context_instruction,
                          "presentation": _OPENING_CONTEXT_INSTRUCTION_PRESENTATION})
        else:
            text = _first_read_goal_text(payload, path_list, selected) if present_goal_narrative else None
            views.append({"pointer": pointer, "value": selected} if text is None
                         else {"pointer": pointer, "value": text, "presentation": _GOAL_NARRATIVE_PRESENTATION})
            if text is not None:
                presented.append(pointer)
    if text_append is not None and not append_rendered:
        raise ValueError("observed text append does not match a selected value")
    view_options = {"list_depth": list_depth} if list_depth is not None and list_depth != 1 else {}
    document: PayloadView = (prefix_selection_document(views) if prefix_layout else {
        "schema_version": "context_capture_index_v1" if list_fields else "context_capture_selection_v1",
        "selections": views, **view_options,
    })
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
    return raw, presented


def context_selection_binding(
    select: list[str], *, list_fields: bool, list_depth: int | None, sha256: str,
    presented: bool = False, opening_context_instruction: str | None = None,
) -> Payload:
    return {"select": select, "initial_read": False, "list_fields": list_fields, "list_depth": list_depth,
        "sha256": sha256, **({"present_goal_narrative": True} if presented else {}),
        **({"opening_context_instruction": opening_context_instruction}
           if opening_context_instruction is not None else {})}


def initial_context_selection_bytes(
    payload: PayloadView, selections: Sequence[PayloadView], *,
    text_append: PayloadView | None = None, opening_context_instruction: str | None = None,
) -> tuple[bytes, list[str]]:
    return _context_selection_bytes(payload, selections, list_fields=False, list_depth=None,
        present_goal_narrative=True, text_append=text_append,
        opening_context_instruction=opening_context_instruction)


def write_initial_context_read_reference(
    path: Path, digest: str, payload: PayloadView, selections: Sequence[PayloadView],
    *, observed_read: PayloadView | None = None, opening_context_instruction: str | None = None,
    prefix_layout_minimum_bytes: int | None = None,
) -> tuple[Path, bytes]:
    """Pin the shared rendered selection and return its exact rendered bytes."""
    raw_append = observed_read.get("text_append") if observed_read else None
    text_append = raw_append if isinstance(raw_append, Mapping) else None
    raw, presented = initial_context_selection_bytes(payload, selections, text_append=text_append,
        opening_context_instruction=opening_context_instruction)
    instruction_presented = (opening_context_instruction
        if opening_context_instruction is not None and "/context_details/instruction" in presented else None)
    goal_presented = any(pointer != "/context_details/instruction" for pointer in presented)
    paths = [[k for k in rp if type(k) in (str, int)] for item in selections
        if isinstance(rp := item.get("path"), Sequence) and not isinstance(rp, (str, bytes))]
    pointers = [str(item["pointer"]) for item in selections]

    def pin(content: bytes, addresses: SelectionPaths) -> tuple[Path, bytes]:
        reference = write_context_read_reference(path, digest,
            selection=context_selection_binding(pointers, list_fields=False,
                list_depth=None, sha256=hashlib.sha256(content).hexdigest(), presented=goal_presented,
                opening_context_instruction=instruction_presented),
            selection_paths=addresses, observed_read=observed_read)
        return reference, content

    if prefix_layout_minimum_bytes is not None and len(raw) >= prefix_layout_minimum_bytes:
        packed, _ = _context_selection_bytes(payload, selections, list_fields=False, list_depth=None,
            present_goal_narrative=True, text_append=text_append,
            opening_context_instruction=opening_context_instruction, prefix_layout=True)
        if len(packed) < len(raw):
            try:
                return pin(packed, {"schema_version": PREFIX_SELECTION_SCHEMA, "paths": paths})
            except _SelectionLayoutUnavailable:
                pass  # Keep the existing replayable view if its layout cannot be pinned.
    return pin(raw, paths)


def _pinned_selection_plan(select: list[str] | None, paths: Sequence[object]) -> Payload:
    """Replay TypeScript's resolved addresses from the existing reader reference."""
    if (not isinstance(select, list) or not select or len(select) != len(paths)
            or not all(isinstance(pointer, str) for pointer in select) or len(set(select)) != len(select)):
        raise ValueError("reader selection paths do not match its pinned addresses")
    selections: list[Payload] = []
    for pointer, path in zip(select, paths, strict=True):
        if (not isinstance(path, list)
                or not all(type(key) in (str, int) for key in path)
                or pointer != "".join("/" + _pointer_token(key) for key in path)):
            raise ValueError("reader selection paths do not match its pinned addresses")
        selections.append({"pointer": pointer, "path": path})
    return {"selections": selections}


class ContextSelectionDigestChanged(ValueError):
    """The rendered selection no longer matches its recorded digest."""


def context_vision_audit_view(payload: PayloadView) -> PayloadView:
    # Before planning explicit addresses or replaying a pinned native read,
    # restore the exact named view from the same capture. Its bytes and digest
    # remain the authority, and unrelated historical references stay literal.
    if payload.get("schema_version") != COMPLETE_TURN_DECISION_VERSION:
        return payload
    interaction = payload.get("interaction_contract")
    if not isinstance(interaction, dict):
        return payload
    cli = interaction.get("cli_channel")
    if not isinstance(cli, dict):
        return payload
    audit = cli.get("vision_continuation_audit")
    if not (isinstance(audit, dict) and audit.get("projection_view") == "cli_channel"):
        return payload
    owner = payload.get("vision_continuation_audit")
    if (audit != {"projection_ref": "$.vision_continuation_audit", "projection_view": "cli_channel", "required": True}
            or audit["required"] is not True
            or not isinstance(owner, dict) or owner.get("schema_version") != "vision_continuation_audit_v0"
            or owner.get("required") is not True or "projection_ref" in owner or "projection_view" in owner
            or (isinstance(judge := owner.get("vision_gap_judge"), dict) and "projection_ref" in judge)):
        raise ValueError("CLI Vision audit view requires a complete inline owner in the same capture")
    from ..goals.goal_vision_read_model import cli_vision_audit_view

    return {**payload, "interaction_contract": {**interaction, "cli_channel": {
        **cli, "vision_continuation_audit": cli_vision_audit_view(owner),
    }}}


def context_selection_view(
    payload: Payload, *, select: list[str] | None, initial_read: bool, list_fields: bool, list_depth: int | None,
    expected_sha256: str | None, preserve_selection_order: bool = False, present_goal_narrative: bool | None = None,
    selection_paths: SelectionPaths | None = None, text_append: PayloadView | None = None,
    opening_context_instruction: str | None = None,
) -> tuple[Payload, bytes | None, str | None]:
    """Render the digest-pinned view from a new or previously resolved plan."""
    if text_append is not None and (initial_read or list_fields or expected_sha256 is None):
        raise ValueError("observed text append requires a pinned value selection")
    prefix_layout = False
    if selection_paths is not None:
        if initial_read or list_fields or list_depth is not None or not preserve_selection_order or expected_sha256 is None:
            raise ValueError("reader selection paths require a pinned value selection")
        paths, prefix_layout = _selection_addresses(selection_paths)
        plan = _pinned_selection_plan(select, paths)
    else:
        from ..quota.turn_envelope import _turn_envelope_result

        view = context_vision_audit_view(payload)
        context: PayloadView = view if initial_read else context_selection_transport(
            view, select, list_fields=list_fields, list_depth=list_depth)
        plan_args: Payload = {**({"initial_read": True} if initial_read else {"select": select}),
                              **({"list_depth": list_depth} if list_depth is not None else {})}
        plan = dict(_turn_envelope_result("context_select", context=context, list_fields=list_fields,
            recover_selection_errors=not initial_read, **plan_args,
            **({"preserve_selection_order": True} if preserve_selection_order else {})))
    if plan.get("rejected_selection"):
        return plan, None, None
    presentation = initial_read if present_goal_narrative is None else present_goal_narrative

    def render(rendered_plan: PayloadView, present: bool) -> tuple[bytes, str, list[str]]:
        raw_sels = rendered_plan.get("selections")
        sels = [s for s in raw_sels if isinstance(s, Mapping)] if isinstance(raw_sels, Sequence) else []
        raw, displayed = _context_selection_bytes(payload, sels, list_fields=list_fields,
            list_depth=list_depth, present_goal_narrative=present, text_append=text_append,
            opening_context_instruction=opening_context_instruction, prefix_layout=prefix_layout)
        return raw, hashlib.sha256(raw).hexdigest(), displayed

    raw, digest, displayed = render(plan, presentation)
    if selection_paths is None and preserve_selection_order and expected_sha256 != digest:
        # Historical explicit references may pin canonical output despite
        # retaining caller order. Only the same source and addresses can replay.
        plan = dict(_turn_envelope_result("context_select", context=context, list_fields=list_fields, **plan_args))
        raw, digest, displayed = render(plan, presentation)
    if (expected_sha256 is not None and expected_sha256 != digest
            and initial_read and present_goal_narrative is None and displayed):
        # An unpinned initial cursor may have started before presentation was
        # enabled. Its original digest must still match the literal view.
        raw, digest, displayed = render(plan, False)
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ContextSelectionDigestChanged("selected view digest changed; restore the original selection and reader")
    return {**plan, "presentation_pointers": displayed} if displayed else plan, raw, digest
