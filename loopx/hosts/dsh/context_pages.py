"""Temporary, line-addressed reads of an admitted Turn's original context."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ...control_plane.quota.turn_envelope import COMPLETE_TURN_HOST_REQUEST_SCHEMA
from ...control_plane.runtime.document_io import atomic_write_state_text
from ...control_plane.turn_driver.decision_capture import (
    context_selection_view,
    decision_capture_sha256,
    read_context_capture_file,
)
from ...control_plane.turn_driver.journal_store import TURN_KEY_RE


# The native SDK clips long individual lines. A 768-byte window leaves room
# for JSON escaping (including backslashes in the source) and line numbers.
_SOURCE_BYTES_PER_LINE = 768
_LINES_PER_READ = 4

DSH_CAPTURE_READ_INSTRUCTION = (
    "For required additional detail, use DSH read with detail_ref.dsh_read.file_path. "
    "Start at initial.offset for the shared first-read selection. Use original.offset "
    "for facts outside that selection. Offsets in these two ranges are 1-based lines. "
    "Read up to max_lines_per_read lines at a time within the chosen range, and join "
    "each JSON line's decoded content in byte-offset order. Finish the needed range "
    "before depending on it. These pages come from the original observation identified "
    "by detail_ref.captured_decision and are available during this attempt. If a read "
    "is missing or clipped, recover using detail_ref.full_decision for this same "
    "capture when available. Verify Goal/Agent/Turn and source_decision_hash. "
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


@contextmanager
def dsh_context_pages(
    request: Mapping[str, Any], *, capture_dir: Path,
) -> Iterator[dict[str, Any] | None]:
    """Expose native reads only while this checked, in-process attempt runs."""
    with ExitStack() as cleanup:
        try:
            native_read = _prepare_pages(request, capture_dir, cleanup)
        except (OSError, RuntimeError, ValueError):
            # Delivery is optional. Retain the checked inline task and the
            # original recovery reference if this projection cannot be built.
            native_read = None
        yield native_read


def _prepare_pages(
    request: Mapping[str, Any], capture_dir: Path, cleanup: ExitStack,
) -> dict[str, Any] | None:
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
    digest = decision_capture_sha256(observation)
    path, raw, document = read_context_capture_file(str(path), digest, private=True)
    directory = cleanup.enter_context(TemporaryDirectory(
        prefix=".dsh-context-", dir=path.parent, ignore_cleanup_errors=True,
    ))
    return _write_pages(Path(directory), raw, digest, document)
