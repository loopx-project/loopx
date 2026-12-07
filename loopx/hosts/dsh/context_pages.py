"""Temporary, line-addressed reads of an admitted Turn's original context."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager, suppress
from itertools import islice
from pathlib import Path
from typing import Any
from uuid import uuid4

from ...command_invocation import current_loopx_cli_argv
from ...control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA
from ...control_plane.runtime.document_io import atomic_write_state_text
from ...control_plane.turn_driver.decision_capture import (
    context_capture_read_command,
    context_selection_view,
    decision_capture_sha256,
    private_capture_uid,
    read_context_capture_file,
)
from ...control_plane.turn_driver.journal_store import TURN_KEY_RE
from ...control_plane.turn_driver.native_context_profile import native_context_page_budget
from ...file_lock import _open_lock_descriptor, _try_acquire_kernel_lock, _try_exclusive_lock
from ..dsh_capabilities import DSH_CONTEXT_READ_OUTPUT_BYTES


# The native SDK clips long individual lines. A 768-byte window leaves room
# for JSON escaping (including backslashes in the source) and line numbers.
_SOURCE_BYTES_PER_LINE = 768
_LINES_PER_READ = 4
_MAX_REAP_ENTRIES = 48

DSH_CAPTURE_RECOVERY_INSTRUCTION = (
    "For specific missing facts, run detail_ref.full_decision with --select '<pointer>' once "
    "per known field in the same command. For unknown pointers, use --list on the nearest known parent. "
    "If a pointer is rejected, follow recovery_command for the same capture and correct the selection. "
    "Use this same verified reader if DSH pages are missing or clipped. "
    "Follow next_command until the needed selection is complete. "
    "Check Goal/Agent/Turn and source_decision_hash against detail_ref.captured_decision. "
)
DSH_CAPTURE_READ_INSTRUCTION = (
    "To browse captured context, use DSH read with detail_ref.dsh_read.file_path. "
    "Start at initial.offset for the shared first-read selection. Use original.offset "
    "for facts outside that selection. Offsets in these two ranges are 1-based lines. "
    "Read up to max_lines_per_read lines at a time within the chosen range, and join "
    "each JSON line's decoded content in byte-offset order. Finish the needed range "
    "before depending on it. These pages come from the original observation identified "
    "by detail_ref.captured_decision and are available during this attempt. "
)


def _page_lines(raw: bytes) -> list[str]:
    lines = []
    offset = 0
    while offset < len(raw):
        end = min(offset + _SOURCE_BYTES_PER_LINE, len(raw))
        while end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        page = {"offset": offset, "content": raw[offset:end].decode("utf-8")}
        lines.append(json.dumps(page, ensure_ascii=False, separators=(",", ":")))
        offset = end
    return lines


def _write_pages(
    directory: Path, raw: bytes, digest: str, document: dict[str, Any],
) -> dict[str, Any]:
    _, initial, initial_digest = context_selection_view(
        document, select=None, initial_read=True, list_fields=False, list_depth=None,
        expected_sha256=None, present_goal_narrative=False,
    )
    if not initial or initial_digest is None:
        raise ValueError("original Turn has no initial context selection")
    first = _page_lines(initial)
    full = _page_lines(raw)
    body = '{"initial":[\n' + ",\n".join(first) + '\n],"original":[\n' + ",\n".join(full) + "\n]}\n"
    path = directory / "decision.json"
    atomic_write_state_text(path, body, create_only=True, private=True)
    read_context_capture_file(str(path), hashlib.sha256(body.encode("utf-8")).hexdigest(), private=True)
    return {
        "file_path": str(path),
        "max_lines_per_read": _LINES_PER_READ,
        "initial": {"offset": 2, "line_count": len(first), "sha256": initial_digest},
        "original": {"offset": len(first) + 3, "line_count": len(full), "sha256": digest},
    }


def _remove_attempt(directory: Path, lock: Path) -> None:
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        if directory.exists():
            return  # A child disappeared, but the attempt still needs cleanup.
    except OSError:
        return  # Keep the lock marker so a later attempt can retry cleanup.
    with suppress(OSError):
        lock.unlink(missing_ok=True)


def _reap_abandoned_attempts(root: Path) -> None:
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != private_capture_uid() or info.st_mode & 0o077:
        raise ValueError("DSH pages require a private staging directory")
    with os.scandir(root) as entries:
        for entry in islice(entries, _MAX_REAP_ENTRIES):
            name, suffix = os.path.splitext(entry.name)
            if (suffix != ".lock" or len(name) != 32
                    or any(character not in "0123456789abcdef" for character in name)):
                continue
            with suppress(OSError):
                lock = root / entry.name
                descriptor = _open_lock_descriptor(lock, flags=os.O_RDWR)
                with os.fdopen(descriptor, "r+", encoding="utf-8") as owner:
                    if _try_acquire_kernel_lock(owner):
                        _remove_attempt(root / name, lock)


def reclaim_abandoned_context_pages(capture_dir: Path) -> None:
    """Reap unlocked page copies without creating a staging directory."""
    with suppress(OSError, RuntimeError, ValueError):
        _reap_abandoned_attempts(capture_dir / ".dsh-context")


@contextmanager
def _attempt_directory(capture_dir: Path) -> Iterator[Path]:
    root = capture_dir / ".dsh-context"
    root.mkdir(mode=0o700, exist_ok=True)
    _reap_abandoned_attempts(root)
    directory = root / uuid4().hex
    # Acquire the sibling lock before publishing the directory. Only this
    # projection depends on the attempt lifetime; the source stays separate.
    with _try_exclusive_lock(directory, preserve_holder=True) as held:
        if held is None:
            raise RuntimeError("DSH context staging is busy")
        lock, descriptor = held
        # A concurrent sweep can unlink the marker between open and lock acquisition.
        if not os.path.samestat(os.fstat(descriptor), lock.lstat()):
            raise RuntimeError("DSH context staging lock was replaced")
        directory.mkdir(mode=0o700)
        try:
            yield directory
        finally:
            _remove_attempt(directory, lock)


@contextmanager
def dsh_context_pages(
    request: Mapping[str, Any], *, capture_dir: Path,
) -> Iterator[tuple[str, dict[str, Any] | None] | None]:
    """Keep verified recovery available when optional native pages cannot be staged."""
    original = _original_capture(request, capture_dir)
    if original is None:
        yield None
        return
    path, digest = original
    page_bytes, output_bytes = native_context_page_budget(DSH_CONTEXT_READ_OUTPUT_BYTES)
    reader = context_capture_read_command(
        path, digest, page_bytes=page_bytes, max_page_output_bytes=output_bytes,
        reader_argv=current_loopx_cli_argv(),
    )
    with ExitStack() as cleanup:
        try:
            path, raw, document = read_context_capture_file(str(path), digest, private=True)
            directory = cleanup.enter_context(_attempt_directory(path.parent))
            native_read = _write_pages(directory, raw, digest, document)
        except (OSError, RuntimeError, ValueError):
            # Keep the original expected digest even when the file is missing
            # or changed. The recovery reader must refuse replacement bytes.
            native_read = None
        yield reader, native_read


def _original_capture(request: Mapping[str, Any], capture_dir: Path) -> tuple[Path, str] | None:
    if request.get("schema_version") != COMPLETE_TURN_HOST_REQUEST_SCHEMA:
        return None
    observation = request["work_contract"]
    detail = request.get("detail_ref")
    capture = detail.get("captured_decision") if isinstance(detail, Mapping) else None
    key = request.get("turn_key")
    match = TURN_KEY_RE.fullmatch(key) if isinstance(key, str) else None
    if match is None or not isinstance(capture, Mapping):
        return None
    path = capture_dir / f"{match.group('digest')}.json"
    turn_instance_id = capture.get("turn_instance_id")
    if (
        capture.get("path") != str(path)
        or capture.get("turn_key") != key
        or not isinstance(turn_instance_id, str)
        or not turn_instance_id
        or request.get("turn_instance_id", turn_instance_id) != turn_instance_id
        or capture.get("goal_id") != observation.get("goal_id")
        or capture.get("agent_id") != observation["agent_identity"]["agent_id"]
    ):
        return None
    return path, decision_capture_sha256(observation)


def render_dsh_session_prompt(
    request: Mapping[str, Any],
    authority: Mapping[str, Any],
    *,
    native_id: str,
    capture_dir: Path,
    context_root: Path,
    detail_read_instruction: str | None,
    fallback_prompt: str,
) -> str:
    """Offer an optional file delta only after OAR attests the native session."""
    from tempfile import mkdtemp

    from ...cli_commands.quota_capture import native_context_capture_view
    from ...control_plane.quota.error_codes import QuotaDecisionTransportError
    from ...control_plane.turn_driver.codex_context import (
        captured_file_context_directory,
        prepare_codex_context,
    )
    from ...control_plane.turn_driver.host_candidate import render_prompt
    from ...control_plane.turn_driver.native_context_profile import private_capture_supported

    original = _original_capture(request, capture_dir)
    if original is None or not private_capture_supported():
        return fallback_prompt
    path, digest = original
    try:
        _, _, document = read_context_capture_file(str(path), digest, private=True)
        identity = authority["_work_identity"]
        session_scope = json.dumps(
            [native_id, identity.get("todo_id"), request.get("goal_ref")], sort_keys=True,
        )
        context_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        cursor = captured_file_context_directory(
            context_root,
            host="dsh",
            session=session_scope,
            goal_id=identity["goal_id"],
            agent_id=identity["agent_id"],
        )
        offer = Path(mkdtemp(prefix="context-", dir=context_root))
        prepared = prepare_codex_context(
            document,
            directory=cursor,
            capture_directory=offer,
            goal_id=identity["goal_id"],
            agent_id=identity["agent_id"],
            surface="complete_turn",
            # Different admitted Turns can have byte-identical decisions.
            # Keep the Turn identity separate from each reader's file digest.
            capture_id=request["turn_key"].removeprefix("sha256:"),
            captured_file_session=native_id,
            include_initial_read_plan=False,
            max_page_output_bytes=DSH_CONTEXT_READ_OUTPUT_BYTES,
        )
        if prepared.delivery.get("mode") != "delta" or prepared.delivery.get("continuity_basis") != "captured_file":
            return fallback_prompt
        view = native_context_capture_view(
            prepared.delivery, offer, progressive_enabled=False,
            max_page_output_bytes=DSH_CONTEXT_READ_OUTPUT_BYTES,
            reader_argv=current_loopx_cli_argv(),
        )
        delta_read = {
            "mode": "delta",
            "continuity_basis": "captured_file",
            "command": view["command"],
            "baseline_reference": view["baseline_reference"],
            "recovery": view["recovery"],
        }
    except (OSError, ValueError, KeyError, QuotaDecisionTransportError):
        return fallback_prompt
    model_input = authority["_model_input"]
    detail = {**model_input["detail_ref"], "dsh_file_delta": delta_read}
    updated = {**authority, "_model_input": {**model_input, "detail_ref": detail}}
    return render_prompt(updated, detail_read_instruction=(
        (detail_read_instruction or "")
        + "Optional detail_ref.dsh_file_delta gives a saved-file comparison for this verified session. "
        "Read the baseline and delta before applying changes, or use its recovery command to read the current capture. "
    ))
