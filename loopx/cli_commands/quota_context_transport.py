"""Transport argv binding and bounded page rendering for quota context captures."""
from __future__ import annotations

import argparse
import json
import os
import shlex
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ..control_plane.turn_driver.decision_capture import (
    CONTEXT_CAPTURE_PAGE_GUIDANCE,
    context_capture_read_command,
)
from ..control_plane.turn_driver.native_selection_layout import selection_prefix_has_pointers


def _capture_selection_transport_template(payload: dict[str, Any], args: argparse.Namespace, *,
                                          capture_root: Path,
                                          selection_output_limit_allowed: bool | None = None) -> str | None:
    """Derive display argv without editing the captured decision."""
    interaction = payload.get("interaction_contract")
    if not isinstance(interaction, dict):
        return None
    cli = interaction.get("cli_channel")
    if not isinstance(cli, dict):
        return None
    selection = cli.get("selection_command")
    if not isinstance(selection, dict):
        return None
    presentation = {**payload, "interaction_contract": {**interaction,
        "cli_channel": {**cli, "selection_command": dict(selection)}}}
    bind_capture_selection_transport(
        presentation,
        args,
        capture_root=capture_root,
        selection_output_limit_allowed=selection_output_limit_allowed,
    )
    rendered = presentation["interaction_contract"]["cli_channel"]["selection_command"].get("command_args_template")
    return rendered if isinstance(rendered, str) else None


def bind_capture_selection_transport(payload: dict[str, Any], args: argparse.Namespace, *,
                                     capture_root: Path | None = None,
                                     capture_directory: Path | None = None,
                                     selection_output_limit_allowed: bool | None = None) -> None:
    """Retain caller display/capture options in the existing selection command.

    Only transport argv is composed here; the typed quota owner still selects the
    action and owns admission. Each selection invocation allocates a new capture.
    """
    root = getattr(args, "decision_output_root", None)
    # A prepared reference binds one immutable directory. Same-Turn
    # selection uses its parent to create a fresh sibling capture.
    if capture_directory is not None and getattr(args, "prepared_capture_reference", False):
        capture_root = capture_directory.parent
    if root is None and capture_root is None:
        return
    interaction = payload.get("interaction_contract")
    cli = interaction.get("cli_channel") if isinstance(interaction, dict) else None
    selection = cli.get("selection_command") if isinstance(cli, dict) else None
    if not isinstance(selection, dict):
        return
    template = selection.get("command_args_template")
    if not isinstance(template, str):
        return
    # A saved capture can still carry the old boolean selectors. Rebind only
    # the presented command to the current CLI; the original bytes stay intact.
    words = [word for word in shlex.split(template) if word not in {"--turn-envelope", "--complete-turn"}]
    options: dict[str, str] = {}
    # A saved guard already carries its capture root. Preserve it unless this
    # caller explicitly selects another; otherwise use the validated cache.
    if root is not None or "--decision-output-root" not in words:
        selected_root = root if root is not None else capture_root
        assert selected_root is not None
        options["--decision-output-root"] = str(Path(selected_root).expanduser().absolute())
    if getattr(args, "decision_handoff_socket", None):
        options["--decision-handoff-socket"] = args.decision_handoff_socket
    # Selection is part of the same Turn, including a caller's explicit opt-out.
    if getattr(args, "context_delivery", None) is not None:
        options["--context-delivery"] = args.context_delivery
    if getattr(args, "delta_delivery", None) is not None:
        options["--delta-delivery"] = args.delta_delivery
    if getattr(args, "codex_context_dir", None):
        options["--codex-context-dir"] = args.codex_context_dir
    if getattr(args, "codex_context_root", None):
        options["--codex-context-root"] = args.codex_context_root
    if selection_output_limit_allowed is None:
        selection_output_limit_allowed = not (
            getattr(args, "context_delivery", None) == "off"
            and getattr(args, "delta_delivery", None) != "auto"
        )
    if selection_output_limit_allowed and getattr(args, "max_page_output_bytes", None) is not None:
        options["--max-page-output-bytes"] = str(args.max_page_output_bytes)
    replaced = set(options)
    if not selection_output_limit_allowed:
        replaced.add("--max-page-output-bytes")
    if replaced & {"--codex-context-dir", "--codex-context-root"}:
        replaced.update(("--codex-context-dir", "--codex-context-root"))
    for option in replaced:
        while option in words:
            index = words.index(option)
            del words[index:index + 2]
    for option, value in options.items():
        words.extend((option, value))
    selection["command_args_template"] = shlex.join(words)


def _observed_read_presentation(fields: dict[str, Any], text_append: dict[str, Any] | None = None) -> dict[str, Any]:
    appended = text_append["pointer"] if text_append is not None else None
    instruction = "These unchanged fields still apply. "
    if appended is not None:
        instruction += "For append_to_observed_text, append value to the previously delivered text. "
    return {"previously_delivered_fields": [pointer for pointer in fields if pointer != appended],
        "field_recovery": instruction + "If needed or uncertain, append --select "
            "and the field pointer to recovery.command for its complete current body."}


def _page_output_size(page: dict[str, Any]) -> int:
    # Match cli_runtime.print_payload exactly, including print's newline.
    return len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) + len(os.linesep)


_MIN_CONTEXT_READ_OUTPUT_BYTES = _page_output_size({"ok": False})


def _fit_context_read_failure(limit: int, *frames: dict[str, Any]) -> dict[str, Any]:
    for frame in frames:
        if _page_output_size(frame) <= limit:
            return frame
    return {"ok": False}


def _selected_probe_instruction(capture: dict[str, Any],
                                pointers: Iterable[str]) -> tuple[set[str], str] | None:
    if capture.get("normal_delivery_allowed") is not True:
        return None
    interaction = capture.get("interaction_contract")
    channel = interaction.get("agent_channel") if isinstance(interaction, dict) else None
    work = channel.get("work_context") if isinstance(channel, dict) else None
    probe = work.get("next_probe_instruction") if isinstance(work, dict) else None
    if not isinstance(probe, dict) or not isinstance(probe.get("source_pointer"), str):
        return None
    text = probe.get("text")
    if not isinstance(text, str) or not text or text.splitlines() != [text]:
        return None
    required = {"/normal_delivery_allowed", probe["source_pointer"]}
    return (required, text) if required.issubset(pointers) else None


def _with_next_probe_instruction(page: dict[str, Any], probe: tuple[set[str], str] | None,
                                 output_limit: int | None,
                                 fit: Callable[[int], dict[str, Any]] | None = None) -> dict[str, Any]:
    if probe is None:
        return page
    required, text = probe
    if not selection_prefix_has_pointers(page["content"], required):
        return page
    opening = {**page, "next_probe_instruction": text}
    opening_size = _page_output_size(opening)
    if output_limit is None or opening_size <= output_limit:
        return opening
    if fit is not None:
        # A full first page can reserve the instruction bytes. Its cursor
        # still addresses the same selection, and the next page gets the
        # original output budget. Keep the longer page if evidence would clip.
        reserved = opening_size - _page_output_size(page)
        try:
            shorter = fit(output_limit - reserved)
        except ValueError:
            return page
        if selection_prefix_has_pointers(shorter["content"], required):
            return {**shorter, "next_probe_instruction": text}
    return page


def _render_capture_page(path: Path, text: str, digest: str, *, offset: int, total: int,
                         size: int, output_limit: int | None, instruction: bool,
                         presentation: dict[str, Any] | None = None,
                         next_page_bytes: int | None = None, next_page_output_bytes: int | None = None,
                         select: list[str] | None = None, selection_sha256: str | None = None,
                         list_fields: bool = False, list_depth: int | None = None, initial_read: bool = False,
                         reference_file: Path | None = None, reader_argv: list[str] | None = None,
                         compact_reader: bool = False) -> dict[str, Any]:
    cursor = offset + len(text.encode("utf-8"))
    result: dict[str, Any] = {**(presentation or {}), "ok": True, "schema_version": "context_capture_page_v1", "sha256": digest,
        "offset": offset, "next_offset": cursor if cursor < total else None,
        "total_bytes": total, "eof": cursor == total, "content": text}
    if select is not None:
        result["selection_sha256"] = selection_sha256
        # The new initial view already names addresses in content; its
        # short continuation pins that view's digest. Existing explicit
        # selectors retain their original metadata and continuation.
        if not initial_read:
            result["selected_pointers"] = select
        if list_fields:
            result["list_fields"] = True
        result["read_instruction"] = ("This is selected detail from the original capture, not a complete context read. "
            "Offsets and EOF describe only this selected view. Follow next_command to finish it; "
            "keep both digests. Detail delivery does not establish a full-context baseline or grant authority.")
    elif instruction or (offset == 0 and output_limit is not None):
        # A digest-bound native reference may be read in a fresh shell
        # without its session lookup. Deliver paging obligations with the
        # first bounded page rather than repeating them in file metadata.
        # Historical unbounded readers retain their exact wire shape.
        result["read_instruction"] = CONTEXT_CAPTURE_PAGE_GUIDANCE
    if reference_file is not None and select is not None:
        # Selected pages have never been full-input receipts. Give this
        # compact transport a distinct schema so old observers cannot
        # mistake an omitted digest for a full capture observation.
        result["schema_version"] = "context_capture_selection_page_v1"
        for key in ("sha256", "selection_sha256", "selected_pointers"):
            result.pop(key, None)
        result["reference_file"] = str(reference_file)
        result["read_instruction"] = ("Selected detail only. Follow next_command for contiguous bytes; "
            "the immutable reference pins both complete digests, which the CLI verifies on every page. "
            "Offsets and EOF describe only this selected view. "
            "EOF is not full-context retention, authority or freshness.")
    if compact_reader:
        result.pop("reference_file", None)  # The cursor already locates the immutable selection.
    if cursor < total:
        result["next_command"] = context_capture_read_command(path, digest, offset=cursor,
            page_bytes=next_page_bytes if compact_reader else next_page_bytes or size,
            max_page_output_bytes=next_page_output_bytes or output_limit,
            select=None if initial_read or reference_file is not None else select,
            selection_sha256=selection_sha256 if reference_file is None else None,
            list_fields=list_fields if reference_file is None else False,
            list_depth=list_depth if reference_file is None else None,
            initial_read=initial_read if reference_file is None else False, reference_file=reference_file,
            reader_argv=reader_argv, compact=compact_reader)
    if compact_reader:
        # The opening supplies the recovery instruction. Keep it on the last
        # page, where the now-absent continuation leaves room for it.
        if cursor < total:
            result.pop("read_instruction", None)
        else:
            result["read_instruction"] = "Recovery read complete. Do not rerun admission."
    return result


def validate_compact_recovery_budget(reference: Path, limit: int, reader_argv: list[str]) -> None:
    """Reserve enough for one escaped character and the longest compact cursor."""
    # Use the largest decimal width of the bounded transport. A selected
    # view may grow beyond the source when it repeats requested values.
    from ..control_plane.effect_runtime import MAX_REQUEST_BYTES

    offset = 10 ** len(str(MAX_REQUEST_BYTES))
    selected = reference.with_name(reference.name + "." + "0" * 16)
    for path, selection in ((reference, None), (selected, [""])):
        frame = _render_capture_page(path, "\x00", "0" * 64, offset=offset,
            total=offset * 9, size=1, output_limit=limit, instruction=False, select=selection,
            list_fields=selection is not None,
            reference_file=path, reader_argv=reader_argv, compact_reader=True)
        if _page_output_size(frame) > limit:
            raise ValueError("Output limit cannot fit a recovery page.")
