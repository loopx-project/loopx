"""Opt-in local transport capture; quota and envelope owners remain unchanged."""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import socket
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..control_plane.effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError
from ..control_plane.quota.error_codes import QuotaCommandValidationError, QuotaDecisionTransportError
from ..control_plane.quota.turn_envelope import (
    COMPLETE_TURN_DECISION_VERSION, TURN_ENVELOPE_SCHEMA_VERSION,
)
from ..control_plane.scheduler.execution_context import (
    SchedulerRuntimeProfile, scheduler_runtime_profile_for_execution_context,
)
from ..control_plane.turn_driver.decision_capture import (
    context_index_fields as _context_index_fields,
    write_initial_context_read_reference,
    validate_handoff_socket, context_capture_read_command,
    write_context_read_reference,
    private_capture_supported,
    private_capture_uid as private_capture_uid,
    read_context_capture_file,
    open_regular_capture as open_regular_capture,
)
from ..control_plane.turn_driver.native_context_profile import (
    NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES, NATIVE_CONTEXT_PAGE_BYTES, context_delivery_for_arguments,
    native_context_page_budget as native_context_page_budget,
)
from .context_delivery_retention import (
    maybe_prune_context_delivery_root,
    protected_context_delivery_names,
)
from .quota_context_reader import (
    budgeted_ready_opening,
    _capture_selection_transport_template,
    bind_capture_selection_transport as bind_capture_selection_transport,
    _native_context_read_bytes as _native_context_read_bytes,
    _native_context_reference,
    _native_navigation_fits,
    _native_output_bytes,
    model_context_reference as model_context_reference,
    read_context_capture as read_context_capture,
)

MAX_INLINE_WORK_RESPONSE_BYTES = 9000
_LOG = logging.getLogger(__name__)


def native_context_activation(args: argparse.Namespace) -> dict[str, Any]:
    try:
        activation = context_delivery_for_arguments(args)
        if activation.get("captured_file_host") and args.quota_command != "should-run":
            raise ValueError(
                "This command requires a supported declared run mode with lifecycle hooks. "
                "Use --context-delivery off here, or use quota should-run for Antigravity context delivery.")
        return activation
    except ValueError as exc:
        raise QuotaCommandValidationError(str(exc)) from exc


def native_context_capture_view(projected: dict[str, Any], directory: Path, *,
                                context_directory: str | None = None,
                                progressive_enabled: bool = True, hook_session: str | None = None,
                                captured_recovery: dict[str, Any] | None = None,
                                metadata: dict[str, Any] | None = None,
                                max_page_output_bytes: int | None = None,
                                first_read_page_bytes: int | None = None,
                                page_attached: bool = False,
                                include_work_opening: bool = False,
                                include_vision_detail: bool = False,
                                reader_argv: list[str] | None = None,
                                initial_read_plan: dict[str, Any] | None = None,
                                navigation_plan: dict[str, Any] | None = None) -> dict[str, Any]:
    """Publish the cheaper readable native transport for an already-decided view.

    TS owns valid deltas and their bindings. This IO adapter can only fall back
    to the already-published current full capture; it never reconstructs content,
    admits work or treats saved bytes as retained model input.
    """
    from ..control_plane.turn_driver.decision_capture import write_decision_capture
    from ..control_plane.turn_driver.native_selection_layout import native_opening_prefix_threshold

    if max_page_output_bytes is not None and max_page_output_bytes <= 0:
        raise QuotaDecisionTransportError("Native context output limit must be positive.")
    page_bytes, output_bytes = (
        native_context_page_budget()
        if max_page_output_bytes is None
        else native_context_page_budget(max_page_output_bytes)
    )
    # The generated opening crosses a tool boundary even when returned as a
    # command. Keep its inferred budget out of bulk and selection recovery.
    first_output_bytes = (output_bytes if max_page_output_bytes is not None
        else min(output_bytes, NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES))
    first_page_bytes = (min(page_bytes, first_output_bytes) if first_read_page_bytes is None
        else first_read_page_bytes)
    first_read_budget = first_page_bytes, first_output_bytes
    typed = projected.get("schema_version") == "context_delivery_v1"
    mode = projected["mode"] if typed else "full"
    ancestry = projected.get("ancestry", 0)
    publish_wire = captured_recovery is None and not (typed and mode == "full")
    wire = directory / "delivery.json"
    wire_payload = projected
    if (publish_wire and context_directory is None and mode == "delta"
            and projected.get("continuity_basis") == "captured_file"):
        # Standalone file navigation already supplies both complete reader
        # commands. Preserve their exact file bindings inside the change tree's
        # envelope without repeating the commands and reader instructions.
        wire_payload = dict(projected)
        for key in ("recovery", "baseline_reference"):
            pointer = projected.get(key)
            if isinstance(pointer, dict):
                wire_payload[key] = {name: value for name, value in pointer.items()
                    if name not in ("command", "instruction")}
    raw = _native_output_bytes(wire_payload) if publish_wire else b""
    reference = ({"path": str(wire), "sha256": hashlib.sha256(raw).hexdigest()}
        if publish_wire else captured_recovery or projected["recovery"])
    from ..control_plane.effect_runtime import MAX_REQUEST_BYTES

    current = captured_recovery or (projected.get("recovery") if typed else None) or reference
    if typed or captured_recovery is not None:
        try:
            verified_path, current_raw, current_document = read_context_capture_file(
                current["path"], current["sha256"], allow_oversized=(typed and mode == "delta"),
            )
        except (OSError, ValueError) as exc:
            raise QuotaDecisionTransportError(
                "Current context capture is unreadable; restore its original bytes without rerunning admission."
            ) from exc
    else:
        verified_path, current_raw, current_document = Path(current["path"]), raw, json.loads(raw)
    if initial_read_plan is not None and initial_read_plan.get("capture") != {
            key: current[key] for key in ("path", "sha256")}:
        raise QuotaDecisionTransportError("Native read plan does not match the current immutable capture.")
    if not publish_wire:
        raw = current_raw

    from ..control_plane.quota.turn_envelope import _turn_envelope_result

    # The same pure TS selector plans initial navigation and the optional index
    # once for current facts, not once per full/delta transport candidate.
    field_index = None
    initial_read_pointers = None
    initial_read_reference = None
    initial_read_content = b""
    # A stateless attached page retains its ordinary reader recipe even
    # when the optional pinned selection cannot be published.
    stateless_first_read = progressive_enabled and page_attached and captured_recovery is not None

    def pin_initial_selection(plan: dict[str, Any], *, opening_context_instruction: str | None = None,
                              prefix_layout_minimum_bytes: int | None = None) -> None:
        nonlocal initial_read_pointers, initial_read_reference, initial_read_content
        selections = plan["selections"]
        initial_read_pointers = [item["pointer"] for item in selections]
        try:
            initial_read_reference, initial_read_content = write_initial_context_read_reference(
                Path(current["path"]), current["sha256"], current_document, selections,
                opening_context_instruction=opening_context_instruction,
                prefix_layout_minimum_bytes=prefix_layout_minimum_bytes)
        except OSError:
            # Read-only capture roots keep the existing initial recipe;
            # metadata is optional and never a read/authority receipt.
            pass

    # A stateless projection can supply the initial selection, including for
    # attached pages. Without a plan, preserve ordinary reader recovery.
    stateless_navigation = (
        progressive_enabled and initial_read_plan is None
        and ((not page_attached and context_directory is None) or include_vision_detail or navigation_plan is not None)
    )
    if stateless_navigation:
        try:
            navigation_plan = navigation_plan if navigation_plan is not None else _turn_envelope_result(
                "context_select", context=current_document,
                select=[""], list_fields=True, include_initial_read_plan=True,
                normal_work_initial_read=not include_vision_detail,
                **({"include_vision_detail": True} if include_vision_detail else {}))
        except (EffectRuntimeRemoteError, EffectRuntimeStartupError):
            pass
        else:
            selection = navigation_plan.get("initial_read_plan")
            if selection is not None:
                initial_read_plan = {"initial": True, "plan": selection,
                    "inline_opening": navigation_plan.get("inline_opening"),
                    "settlement_detail_select": navigation_plan.get("settlement_detail_select")}
            else:
                field_index = _context_index_fields(current_document, navigation_plan["selections"][0]["children"])
                initial_read_pointers = navigation_plan.get("initial_read_pointers")

    # A possible split does not mean the opening fits. Pin the cheapest
    # ordinary layout first, including for selection and replan decisions.
    prefix_threshold = native_opening_prefix_threshold(initial_read_plan, first_output_bytes
        if (context_directory is not None or typed) and include_work_opening and not page_attached and not include_vision_detail
        else None)
    if progressive_enabled and initial_read_plan is not None:
        try:
            initial, plan = initial_read_plan["initial"], initial_read_plan["plan"]
            if initial:
                pin_initial_selection(plan, opening_context_instruction=initial_read_plan.get("opening_context_instruction"),
                    prefix_layout_minimum_bytes=prefix_threshold)
            else:
                field_index = _context_index_fields(current_document, plan["selections"][0]["children"])
        except (EffectRuntimeRemoteError, EffectRuntimeStartupError):
            # Optional discovery cannot invalidate the immutable file reference.
            pass
    elif progressive_enabled and not stateless_first_read and not stateless_navigation:
        try:
            plan = _turn_envelope_result("context_select", context=current_document, select=[""], list_fields=True)
        except (EffectRuntimeRemoteError, EffectRuntimeStartupError):
            pass
        else:
            field_index = _context_index_fields(current_document, plan["selections"][0]["children"])
            initial_read_pointers = plan.get("initial_read_pointers")

    def view(kind: str, ref: dict[str, Any], body: bytes) -> dict[str, Any]:
        return _native_context_reference(projected, ref, mode=kind, current=current,
            current_document=current_document, total_bytes=len(body), metadata=metadata,
            field_index=field_index, initial_read_pointers=initial_read_pointers,
            progressive_enabled=progressive_enabled,
            initial_read_reference=initial_read_reference,
            page_bytes=page_bytes, output_bytes=output_bytes, first_read_budget=first_read_budget,
            page_attached=page_attached, first_read_requested=stateless_first_read,
            include_vision_detail=include_vision_detail, reader_argv=reader_argv)

    if typed and mode == "delta":
        result = None
        delta_cost = None
        delta_error = None
        try:
            result = view(mode, reference, raw)
            delta_cost = _native_context_read_bytes(result, raw,
                page_bytes=page_bytes, output_bytes=output_bytes, reader_argv=reader_argv)
        except (QuotaDecisionTransportError, ValueError) as exc:
            result, delta_error = None, exc
        if len(current_raw) <= MAX_REQUEST_BYTES:
            try:
                full = view("full", current, current_raw)
                # Every full page contains the original bytes plus JSON framing.
                # This lower bound avoids paging a large body when delta wins already.
                if delta_cost is None or len(_native_output_bytes(full)) + len(current_raw) <= delta_cost:
                    full_cost = _native_context_read_bytes(full, current_raw,
                        page_bytes=page_bytes, output_bytes=output_bytes, stop_after=delta_cost,
                        reader_argv=reader_argv)
                    if delta_cost is None or full_cost <= delta_cost:
                        result, publish_wire, ancestry = full, False, 0
            except (QuotaDecisionTransportError, ValueError):
                pass  # An optional full alternative cannot break a readable delta.
        if result is None:
            assert delta_error is not None
            raise delta_error
    else:
        result = view(mode, reference, raw)

    # A guard exposes only a small reference, after its immutable target exists.
    # Do not publish an unused delta or register two competing pending views.
    if publish_wire:
        write_decision_capture(wire, wire_payload)
    from ..control_plane.turn_driver.codex_context import register_native_context_view

    observed = register_native_context_view(context_directory,
        {**result, "ancestry": ancestry}, hook_session=hook_session)
    opening_observation = None
    if include_work_opening and not page_attached and initial_read_plan and initial_read_plan.get("inline_opening"):
        result["inline_opening"] = initial_read_plan["inline_opening"]
    if progressive_enabled and include_work_opening and not page_attached and initial_read_plan:
        if selectors := initial_read_plan.get("settlement_detail_select"):
            source = initial_read_plan.get("settlement_detail_source", current)
            result["settlement_detail_command"] = context_capture_read_command(
                Path(source["path"]), source["sha256"], select=selectors, page_bytes=first_page_bytes,
                max_page_output_bytes=first_output_bytes, reader_argv=reader_argv)
    if (progressive_enabled and observed and "first_read_command" in result
            and observed["pointer_bytes"] <= first_output_bytes // 4):
        first = Path(observed["path"])
        result["first_read_reference"] = str(first)
        result["first_read_command"] = context_capture_read_command(Path(current["path"]), current["sha256"],
            reference_file=first, page_bytes=first_page_bytes,
            max_page_output_bytes=first_output_bytes, reader_argv=reader_argv)
        opening_observation = (initial_read_plan or {}).get("observed_opening")
        if opening_observation is None or opening_observation["path"] != str(first):
            return result
    if not page_attached and initial_read_plan and initial_read_plan.get("linked_opening_detail"):
        return budgeted_ready_opening(result, initial_read_plan, verified_path, current_document, initial_read_content,
            page_bytes=first_page_bytes, output_bytes=first_output_bytes, reader_argv=reader_argv,
            context_directory=context_directory, observation=opening_observation)
    return result


def _present_work_opening(view: dict[str, Any], *, reader_argv: list[str] | None,
                          output_limit: int | None) -> dict[str, Any]:
    """Attach current inline work facts to the same digest-bound recovery view."""
    opening = view.pop("inline_opening", None)
    detail = view.pop("settlement_detail_command", None)
    reference = model_context_reference(view, reader_argv=reader_argv)
    if detail and reference.get("schema_version") == "context_capture_navigation_v1":
        candidate = {**reference, "settlement_detail_command": detail, "instruction": reference["instruction"] + (
            " After the required work reads, use settlement_detail_command for Vision authoring and "
            "the current scheduler action with any required acknowledgement. Keep the initial ordered settlement steps. "
            "Before using a deferred attachment, read its complete details from its supporting_material_pointer "
            "through context_details, or from its original plan field when no pointer is given.")}
        _, budget = native_context_page_budget()
        if len(_native_output_bytes(candidate)) <= min(budget, output_limit if output_limit is not None else budget):
            return candidate
    # The conventional view retains its existing reader when the full opening
    # cannot fit. Never truncate a Todo, permission, or source to fit a ceiling.
    if not opening or reference.get("schema_version") != "context_capture_navigation_v1":
        return reference
    settlement_read = (
        "Before writeback, pass settlement_plan_pointer to recovery.command with --select. "
        "Include other required supporting pointers in the same read. Follow the original ordered steps "
        "and read referenced detail before using it."
        if opening.get("settlement_plan_pointer")
        else "Use first_read_command for additional settlement instructions before writing back."
    )
    candidate = {**reference, **opening, "instruction": (
        "Read work_opening and before_work before advancing this Turn. The required current sources are inline. "
        f"{settlement_read} Use recovery for missing or stale facts. Context grants no authority."
    )}
    _, output_bytes = native_context_page_budget()
    limit = min(MAX_INLINE_WORK_RESPONSE_BYTES, output_bytes, output_limit if output_limit is not None else output_bytes)
    return candidate if len(_native_output_bytes(candidate)) <= limit else reference


def has_captured_vision_detail(payload: dict[str, Any]) -> bool:
    binding = payload.get("contract_binding")
    return (
        payload.get("schema_version") == COMPLETE_TURN_DECISION_VERSION
        and isinstance(binding, dict)
        and binding.get("include_vision_detail") is True
    )


def quota_context_surface(payload: dict[str, Any]) -> str:
    """Transport the captured schema; compatibility flags do not choose a source."""
    version = payload.get("schema_version")
    if version == COMPLETE_TURN_DECISION_VERSION:
        return "complete_turn"
    if "contract_binding" in payload or ("schema_version" in payload and version != TURN_ENVELOPE_SCHEMA_VERSION):
        raise QuotaDecisionTransportError("Unsupported saved quota decision version or mixed Turn binding.")
    return "turn_envelope" if version == TURN_ENVELOPE_SCHEMA_VERSION else "quota_packet"


def _saved_decision_reference(
    directory: Path | None, *, expected_sha256: str | None = None,
) -> dict[str, str] | None:
    """Verify the just-captured private decision file before staging replan views."""
    if directory is None:
        return None
    candidate = directory / "decision.json"
    if not candidate.is_file():
        return None
    import hashlib
    import os
    from ..control_plane.content_digest import BARE_SHA256_PATTERN
    from ..control_plane.effect_runtime import MAX_REQUEST_BYTES
    from ..control_plane.turn_driver.decision_capture import (
        open_regular_capture,
        private_capture_uid,
    )

    if not private_capture_supported():
        return None
    if expected_sha256 is not None and BARE_SHA256_PATTERN.fullmatch(expected_sha256) is None:
        return None
    try:
        uid = private_capture_uid()
        resolved = candidate.expanduser().absolute()
        resolved = resolved.parent.resolve(strict=True) / resolved.name
        if resolved.is_symlink():
            return None
        descriptor = open_regular_capture(resolved)
        with os.fdopen(descriptor, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                metadata.st_uid != uid
                or metadata.st_mode & 0o077
                or metadata.st_size > MAX_REQUEST_BYTES
            ):
                return None
            raw = stream.read(metadata.st_size + 1)
    except (OSError, ValueError):
        return None
    if len(raw) > MAX_REQUEST_BYTES:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        return None
    return {"path": str(resolved), "sha256": digest}


def project_native_quota_context(payload: dict[str, Any], args: argparse.Namespace, *,
                                 capture_directory: Path, capture_id: str, decision_identity: tuple[str, str],
                                 progressive_enabled: bool, reader_argv: list[str] | None,
                                 captured_file_host: str | None = None,
                                 max_page_output_bytes: int | None = None,
                                 registry_path: Path | None = None) -> dict[str, Any]:
    """Prepare one already-decided native view; callers retain receipt failures."""
    from .quota_request import quota_detail_sections_from_args
    from ..control_plane.turn_driver.codex_context import (
        NativeContextSessionUnavailable, captured_file_context_directory,
        codex_context_directory, prepare_codex_context,
    )
    directory = None
    captured_file_session = None
    if captured_file_host is not None:
        from ..thread_agent_binding import ambient_host_thread_id, normalize_thread_id

        try:
            captured_file_session = normalize_thread_id(ambient_host_thread_id(captured_file_host))
            if captured_file_session and all(decision_identity) and private_capture_supported():
                directory = captured_file_context_directory(capture_directory.parent,
                    host=captured_file_host, session=captured_file_session,
                    goal_id=decision_identity[0], agent_id=decision_identity[1])
        except (OSError, ValueError):
            # A missing or unavailable cursor leaves the current capture readable.
            directory = None
    else:
        try:
            directory = codex_context_directory(directory=args.codex_context_dir,
                root=getattr(args, "codex_context_root", None), create=True)
        except NativeContextSessionUnavailable:
            pass
    if (
        directory is not None
        and registry_path is not None
        and getattr(args, "begin_turn", False)
        and all(decision_identity)
        and native_context_activation(args).get("scenario") == "codex_app_ssh_goal"
    ):
        session = os.environ.get("CODEX_THREAD_ID")
        if isinstance(session, str) and session:
            from ..thread_agent_binding import resolve_registry_thread_agent_binding
            from ..control_plane.turn_driver.codex_context import (
                initialize_bound_codex_context_session,
            )

            try:
                binding = resolve_registry_thread_agent_binding(
                    registry_path=registry_path, host_surface="codex-app", thread_id=session,
                )
            except (OSError, ValueError):
                binding = {}
            if (binding.get("status"), binding.get("goal_id"), binding.get("agent_id")) == (
                "bound", decision_identity[0], decision_identity[1],
            ):
                initialize_bound_codex_context_session(directory, session=session)
    detail_sections = quota_detail_sections_from_args(args)
    decision_ref = (
        _saved_decision_reference(capture_directory, expected_sha256=capture_id)
        if progressive_enabled
        and (directory is not None or not bool(getattr(args, "begin_turn", False)))
        and "vision" not in detail_sections
        else None
    )
    max_output_bytes = (
        max_page_output_bytes
        if max_page_output_bytes is not None
        else getattr(args, "max_page_output_bytes", None)
    )
    prepared = prepare_codex_context(payload, directory=directory,
        capture_directory=capture_directory, goal_id=decision_identity[0], agent_id=decision_identity[1],
        surface=quota_context_surface(payload),
        capture_id=capture_id, continuity_generation=getattr(args, "_context_delivery_generation", None),
        captured_file_session=captured_file_session,
        include_work_opening=getattr(args, "quota_command", None) == "should-run" and captured_file_host is None,
        progressive_enabled=progressive_enabled,
        captured_decision=decision_ref,
        max_page_output_bytes=max_output_bytes,
        include_vision_detail="vision" in detail_sections,
        include_goal_acceptance_detail="goal_acceptance" in detail_sections,
        include_agent_todos_detail="agent-todos" in detail_sections)
    recovery = prepared.delivery.get("recovery")
    if (
        captured_file_host == "antigravity-app"
        and isinstance(recovery, dict)
        and isinstance(recovery.get("path"), str)
        and isinstance(recovery.get("sha256"), str)
        and getattr(args, "quota_command", None) == "should-run"
        and (
            getattr(args, "turn_instance_id", None)
            or bool(getattr(args, "begin_turn", False))
        )
    ):
        from ..hosts.agy.thread_activity import record_antigravity_turn_capture

        raw_rt = payload.get("runtime_root")
        record_antigravity_turn_capture(
            payload,
            capture_path=recovery["path"],
            capture_sha256=recovery["sha256"],
            runtime_root=(
                Path(str(raw_rt))
                if isinstance(raw_rt, str) and raw_rt
                else capture_directory.parent.parent
            ),
        )
    view = native_context_capture_view(prepared.delivery, capture_directory,
        context_directory=None if captured_file_host is not None else directory,
        progressive_enabled=progressive_enabled, initial_read_plan=prepared.initial_read_plan,
        metadata={"capture_sha256": capture_id, **({"recovery": recovery} if recovery is not None else {})},
        include_work_opening=getattr(args, "quota_command", None) == "should-run",
        include_vision_detail=progressive_enabled and "vision" in detail_sections,
        max_page_output_bytes=max_output_bytes, reader_argv=reader_argv)
    readable = _present_work_opening(view, reader_argv=reader_argv, output_limit=max_output_bytes)
    if progressive_enabled and directory is not None and view.get("first_read_reference"):
        from ..control_plane.turn_driver.native_selection_layout import SELECTION_DECODING_GUIDANCE

        # A reader may choose its decoder before seeing the first page. Add
        # the hint last so it never displaces an opening or settlement step.
        candidate = {**readable, "instruction": readable["instruction"] + " " + SELECTION_DECODING_GUIDANCE}
        if _native_navigation_fits(candidate, max_output_bytes):
            return candidate
    return readable


def progressive_context_or_current(payload: dict[str, Any], args: argparse.Namespace, *,
                                   runtime_root: Path, directory: Path | None,
                                   reader_argv: list[str] | None,
                                   max_page_output_bytes: int | None = None) -> dict[str, Any]:
    """Optional stateless IO falls back to this complete decided input/receipt."""
    surface = quota_context_surface(payload)
    try:
        return progressive_context_capture_view(payload, args, runtime_root=runtime_root,
            directory=directory, surface=surface,
            reader_argv=reader_argv,
            max_page_output_bytes=max_page_output_bytes)
    except (QuotaDecisionTransportError, OSError, ValueError, EffectRuntimeRemoteError, EffectRuntimeStartupError):
        return payload


def _progressive_context_capture_view_with_initial_reference(
    payload: dict[str, Any], args: argparse.Namespace, *,
    runtime_root: Path, directory: Path | None,
    surface: str = "quota_packet",
    reader_argv: list[str] | None = None,
    captured_decision: dict[str, str] | None = None,
    page_attached: bool = False,
    max_page_output_bytes: int | None = None,
) -> tuple[dict[str, Any], str | None, bool]:
    """Same-capture presentation for every caller, without a native journal.

    A plain read-only should-run remains read-only. Private transport files do
    not admit work, mint a Turn or stand in for observed model consumption.
    """
    from .context_machine import _private_transport_root
    from .quota_context import scheduler_execution_context_from_args
    from .quota_request import quota_detail_sections_from_args
    from ..control_plane.turn_driver.decision_capture import capture_progressive_context

    # Only a fresh stateless source can supply this route. Saved and explicitly
    # captured decisions keep the reader chosen by their existing callers.
    detail_sections = quota_detail_sections_from_args(args)
    include_vision_detail = "vision" in detail_sections or has_captured_vision_detail(payload)
    stage_from_projection = (directory is None and captured_decision is None
        and not include_vision_detail)
    if directory is None:
        root = Path(_private_transport_root(runtime_root))
        try:
            maybe_prune_context_delivery_root(
                root,
                runtime_root=runtime_root.expanduser().resolve(),
                protected_names=lambda: protected_context_delivery_names(
                    root,
                    captured_decision,
                    getattr(args, "capture_file", None),
                    getattr(args, "reference_file", None),
                    payload,
                ),
            )
        except Exception as exc:  # noqa: BLE001 - best-effort pre-allocation pruning is non-blocking.
            _LOG.debug(
                "Best-effort pre-allocation context-delivery pruning failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
        directory = Path(tempfile.mkdtemp(prefix="context-", dir=root))
    if payload.get("schema_version") == COMPLETE_TURN_DECISION_VERSION:
        surface = "complete_turn"
    activation = native_context_activation(args)
    max_output_bytes = (
        max_page_output_bytes
        if max_page_output_bytes is not None
        else getattr(args, "max_page_output_bytes", None)
    )
    transport = _capture_selection_transport_template(
        payload,
        args,
        capture_root=directory.parent,
        selection_output_limit_allowed=bool(activation["enabled"]),
    )
    initial_read = bool(getattr(args, "initial_read", False))
    required, reference, navigation_plan = capture_progressive_context(payload, directory=directory, surface=surface,
        selection_command_args_template=transport, captured_decision=captured_decision,
        replan_reader_argv=reader_argv if stage_from_projection else None,
        max_page_output_bytes=max_output_bytes,
        include_initial_read_plan=not page_attached or initial_read or include_vision_detail,
        initial_read=initial_read,
        include_vision_detail=include_vision_detail,
        include_goal_acceptance_detail="goal_acceptance" in detail_sections,
        include_agent_todos_detail="agent-todos" in detail_sections)
    if (
        getattr(args, "quota_command", None) == "should-run"
        and (getattr(args, "turn_instance_id", None) or getattr(args, "begin_turn", False))
        and scheduler_runtime_profile_for_execution_context(
            scheduler_execution_context_from_args(args)
        ) is SchedulerRuntimeProfile.ANTIGRAVITY_APP
        and isinstance(reference, dict)
        and isinstance(reference.get("path"), str)
        and isinstance(reference.get("sha256"), str)
    ):
        from ..hosts.agy.thread_activity import record_antigravity_turn_capture

        record_antigravity_turn_capture(
            payload,
            capture_path=reference["path"],
            capture_sha256=reference["sha256"],
            runtime_root=runtime_root,
        )
    view = native_context_capture_view(required, directory, captured_recovery=reference,
        metadata={"context_delivery": activation,
            **({"capture_sha256": args.capture_sha256} if getattr(args, "capture_sha256", None) else {})},
        max_page_output_bytes=max_output_bytes,
        first_read_page_bytes=getattr(args, "page_bytes", None) if getattr(args, "initial_read", False) else None,
        page_attached=page_attached, navigation_plan=navigation_plan,
        include_work_opening=getattr(args, "quota_command", None) == "should-run",
        include_vision_detail=include_vision_detail, reader_argv=reader_argv)
    initial_reference = view.get("first_read_reference")
    readable = _present_work_opening(view, reader_argv=reader_argv, output_limit=max_output_bytes)
    # Small results need no extra navigation. The complete original and required
    # captures remain available; never shrink by dropping current obligations.
    chosen = readable if page_attached or len(_native_output_bytes(readable)) < len(_native_output_bytes(required)) else required
    return chosen, initial_reference, include_vision_detail


def progressive_context_capture_view(payload: dict[str, Any], args: argparse.Namespace, *,
                                     runtime_root: Path, directory: Path | None,
                                     surface: str = "quota_packet",
                                     reader_argv: list[str] | None = None,
                                     captured_decision: dict[str, str] | None = None,
                                     page_attached: bool = False,
                                     max_page_output_bytes: int | None = None) -> dict[str, Any]:
    return _progressive_context_capture_view_with_initial_reference(
        payload, args, runtime_root=runtime_root, directory=directory, surface=surface,
        reader_argv=reader_argv, captured_decision=captured_decision, page_attached=page_attached,
        max_page_output_bytes=max_page_output_bytes,
    )[0]


def prepare_quota_capture(args: argparse.Namespace, directory: Path | None) -> Path | None:
    """Validate transport options before allocating a new guard capture."""
    if getattr(args, "scheduler_observation", False):
        from .quota_request import validate_scheduler_observation_request

        validate_scheduler_observation_request(args)
        if directory is not None:
            raise QuotaCommandValidationError("--scheduler-observation does not prepare a capture")
        return None
    if getattr(args, "prepared_capture_reference", False) and (
        args.quota_command != "should-run" or args.format != "json"
        or not getattr(args, "decision_output_dir", None) or not getattr(args, "turn_instance_id", None)
        or getattr(args, "decision_handoff_socket", None)
        or (native_context_activation(args)["enabled"] and not getattr(args, "defer_context_presentation", False))
    ):
        raise QuotaCommandValidationError("prepared capture reference requires an explicit Turn and raw JSON capture")
    if getattr(args, "defer_context_presentation", False) and (
        args.quota_command != "should-run" or args.format != "json"
        or not native_context_activation(args)["enabled"]
        or getattr(args, "decision_handoff_socket", None)
        or not (getattr(args, "decision_output_dir", None) or getattr(args, "decision_output_root", None))
    ):
        raise QuotaCommandValidationError(
            "deferred context presentation requires a native JSON should-run capture without socket handoff")
    if directory is None and (
        getattr(args, "decision_output_dir", None) is not None
        or getattr(args, "decision_output_root", None) is not None
        or getattr(args, "decision_handoff_socket", None) is not None
        or getattr(args, "codex_context_dir", None) is not None
        or getattr(args, "codex_context_root", None) is not None
        or getattr(args, "context_delivery", "off") != "off"
    ):
        from .quota_context import validate_quota_command_context_request

        validate_quota_command_context_request(args)
        return prepare_decision_capture(args)
    return directory


def prepare_decision_capture(args: argparse.Namespace) -> Path | None:
    activation = native_context_activation(args)
    enabled = activation["enabled"]
    codex_location = getattr(args, "codex_context_dir", None) or getattr(args, "codex_context_root", None)
    requested = getattr(args, "decision_output_dir", None)
    root = getattr(args, "decision_output_root", None)
    handoff = getattr(args, "decision_handoff_socket", None)
    if activation.get("captured_file_host"):
        if args.format != "json" or (requested is None and root is None) or codex_location or handoff:
            raise QuotaCommandValidationError(
                "Antigravity context delivery needs JSON and a capture destination without Codex context or socket options")
    elif enabled and not (codex_location or handoff):
        raise QuotaCommandValidationError("context-delivery on requires a native context location or explicit host handoff")
    if enabled and (getattr(args, "codex_context_dir", None) is not None
            or getattr(args, "codex_context_root", None) is not None) and (
            args.format != "json" or (requested is None and root is None)):
        raise QuotaCommandValidationError(
            "native Codex context delivery needs JSON and a capture destination")
    if handoff is not None:
        handoff_root = None
        if root is not None:
            handoff_root = Path(root).expanduser().absolute()
        elif requested is not None:
            handoff_root = Path(requested).expanduser().absolute().parent
        validate_handoff_socket(handoff, capture_root=handoff_root)
        if handoff_root is None:
            raise QuotaCommandValidationError("decision handoff requires an explicit decision capture destination")
    if requested is None and root is None:
        return None
    if requested is not None and root is not None:
        raise QuotaCommandValidationError("choose one decision capture destination")
    if args.quota_command != "should-run" or not (
        getattr(args, "turn_instance_id", None)
        or bool(getattr(args, "begin_turn", False))
    ):
        raise QuotaCommandValidationError(
            "decision capture requires quota should-run and either "
            "--turn-instance-id or --begin-turn"
        )
    try:
        if root is not None:
            parent = Path(root).expanduser().absolute()
            if parent.is_symlink() or not parent.is_dir():
                raise OSError("capture root must be an existing directory, not a symlink")
            return Path(tempfile.mkdtemp(prefix="decision-", dir=parent))
        assert requested is not None  # root is absent; exactly one destination was checked above.
        directory = Path(requested).expanduser().absolute()
        if getattr(args, "prepared_capture_reference", False):
            # Bind the physical parent before admission: the saved selection
            # uses it as an output root, which must not be a symlink.
            directory = Path(os.path.realpath(directory.parent, strict=True)) / directory.name
        # A new directory per invocation prevents overwriting a prior observation,
        # including a prior invocation in the same Turn. Existing symlinks fail too.
        directory.mkdir(mode=0o700)
    except OSError as exc:
        raise QuotaCommandValidationError(
            "decision capture needs a new directory or an existing writable root; "
            f"no guard was run: {exc}"
        ) from exc
    return directory


def capture_decision(directory: Path | None, payload: dict[str, object], *,
                     args: argparse.Namespace | None = None, native_context: bool = False,
                     record_capture: Callable[[dict[str, object], str], None] | None = None) -> str | None:
    if directory is None:
        return None
    from ..control_plane.turn_driver.decision_capture import write_decision_capture

    try:
        digest = write_decision_capture(directory / "decision.json", payload, publish=os.replace)
        if record_capture is not None:
            record_capture(payload, digest)
        detail_ref = payload.get("detail_ref")
        if isinstance(detail_ref, dict) and "full_decision" in detail_ref:
            from ..command_invocation import current_loopx_cli_argv

            write_context_read_reference(directory / "decision.json", digest,
                reader_argv=current_loopx_cli_argv())
    except (OSError, ValueError) as exc:
        raise QuotaDecisionTransportError(
            "Decision capture failed after guard evaluation; the Turn receipt may "
            "already exist. Do not treat this as missing admission or blindly rerun "
            f"the guard. Inspect the existing Turn receipt. Capture directory: {directory}"
        ) from exc
    # A prepared readback keeps the Host's original claim source.
    if (native_context and args is not None and args.quota_command == "should-run"
            and payload.get("ok") is True and not getattr(args, "prepared_capture_reference", False)):
        from ..control_plane.turn_driver.codex_context import record_native_claim_source

        try:
            record_native_claim_source(payload, digest, directory=args.codex_context_dir,
                context_root=getattr(args, "codex_context_root", None))
        except (OSError, ValueError) as exc:
            raise QuotaDecisionTransportError(
                "The decision was saved, but the native Host could not register it. "
                "Read the original decision and receipt before recovering this Turn."
            ) from exc
    return digest


def settlement_capture_failure_view(
    payload: dict[str, object], *, output_bytes: int, error: QuotaDecisionTransportError,
) -> dict[str, object]:
    """Keep the evaluated result controls available when capture fails."""
    omitted = [key for key in ("before", "after") if key in payload]
    view = {key: value for key, value in payload.items() if key not in omitted}
    view["result_delivery_error"] = {
        "error_code": error.error_code,
        "reason": str(error),
        "recommended_action": "Preserve the original result controls and Turn identity. "
            "Repair capture privacy or remove --max-page-output-bytes and read back the "
            "same operation; do not repeat admission or assume it did not commit.",
        "omitted_diagnostics": omitted,
    }
    if (view.get("ok") is True and (view.get("appended") or view.get("idempotent_replay"))
            and view.get("json_path") and "quota_event" in view
            and len(_native_output_bytes(view)) + len(os.linesep) - 1 > output_bytes):
        # The durable spend record already contains the event and its snapshots.
        view.pop("quota_event")
        omitted.append("quota_event")
    return view


def settlement_receipt_status(payload: dict[str, object]) -> str:
    """Project the checkpoint obligation already decided by settlement readback."""
    progress = payload.get("settlement_progress")
    if isinstance(progress, dict) and progress.get("checkpoint_recovery_required") is True:
        return (
            "Quota settled. Vision checkpoint pending. Run settlement_progress.checkpoint_context_command "
            "and follow its instructions for this Turn. Do not repeat task mutations."
        )
    return "Quota settlement recorded."


def budgeted_settlement_result(
    payload: dict[str, object], *, runtime_root: Path, output_bytes: int,
    reader_argv: list[str] | None = None,
    supporting_fields: tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Present one evaluated result with its complete immutable diagnostic.

    This is output IO, not native continuity or another quota decision.
    Unbudgeted callers retain their existing full result.
    """
    from ..control_plane.effect_runtime import MAX_REQUEST_BYTES
    from ..control_plane.turn_driver.decision_capture import write_decision_capture

    def fits(value: dict[str, object]) -> bool:
        # Match the JSON CLI serializer, including print's newline.
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= output_bytes

    if supporting_fields is None and fits(payload):
        return payload
    try:
        uid = private_capture_uid()
        resolved_runtime = runtime_root.expanduser().resolve()
        root = resolved_runtime / "context-delivery"
        root.mkdir(mode=0o700, exist_ok=True)
        metadata = root.lstat()
        if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != uid
                or metadata.st_mode & 0o077):
            raise ValueError("result capture requires a private physical directory owned by this user")
        try:
            maybe_prune_context_delivery_root(
                root,
                runtime_root=resolved_runtime,
                protected_names=lambda: protected_context_delivery_names(root, payload),
            )
        except Exception as exc:  # noqa: BLE001 - best-effort pre-allocation pruning is non-blocking.
            _LOG.debug(
                "Best-effort pre-allocation context-delivery pruning failed: %s",
                type(exc).__name__,
                exc_info=True,
            )
        directory = Path(tempfile.mkdtemp(prefix="settlement-", dir=root))
        saved = directory / "result.json"
        digest = write_decision_capture(saved, payload)
        if saved.stat().st_size > MAX_REQUEST_BYTES:
            raise ValueError(f"complete result exceeds the existing reader limit: {saved}")
        reference = write_context_read_reference(saved, digest)
        details = {"reference_file": str(reference),
            "command": context_capture_read_command(saved, digest, reference_file=reference,
                page_bytes=min(NATIVE_CONTEXT_PAGE_BYTES, output_bytes),
                max_page_output_bytes=output_bytes, reader_argv=reader_argv)}
        deferred = [key for key in (supporting_fields if supporting_fields is not None else ("before", "after")) if key in payload]
        view = {key: value for key, value in payload.items() if key not in deferred}
        result_details = {**details, "deferred_fields": deferred}
        view["result_details"] = result_details
        view["instruction"] = (
            f"{settlement_receipt_status(payload)} Read supporting snapshots in result_details as needed. "
            "Keep all warnings and unresolved controls. Do not repeat admission or spend."
        ) if supporting_fields is not None else (
            "The operation was already evaluated. before/after are complete in the immutable result; "
            "read only needed details with context-read --select. Preserve the original Turn and effect "
            "identity during recovery; do not repeat admission or infer authority from this presentation."
        )
        if "result_details" not in payload and "instruction" not in payload:
            # Optional syntax must never move inline controls behind a second read.
            if supporting_fields is not None and deferred:
                result_details["field_option"] = "--select /<deferred_field>"
                if fits(view):
                    return view
                del result_details["field_option"]
            if fits(view):
                return view
        # Large or unknown controls are mandatory selected reads, never cut text.
        pointers = ["/" + key.replace("~", "~0").replace("/", "~1")
            for key in payload if key not in deferred]
        snapshot_note = ""
        if supporting_fields is not None:
            snapshot_note = " Supporting snapshots remain available in the same immutable result."
        elif deferred:
            snapshot_note = " before/after remain available in the same immutable result."
        view = {"ok": payload.get("ok"), "result_details": details,
            "command": context_capture_read_command(saved, digest, reference_file=reference, select=pointers,
                page_bytes=min(NATIVE_CONTEXT_PAGE_BYTES, output_bytes),
                max_page_output_bytes=output_bytes, reader_argv=reader_argv),
            "instruction": "Read the complete selected result controls before acting. The operation was "
                "already evaluated; preserve its original Turn/effect identity. No execution authority "
                "or context baseline is granted." + snapshot_note}
        if fits(view):
            return view
        raise ValueError(f"result reader metadata exceeds the output budget; complete result: {saved}")
    except (OSError, ValueError) as exc:
        raise QuotaDecisionTransportError(
            "The quota operation was already evaluated, but bounded result delivery failed. "
            "Recover the original operation/receipt; do not repeat admission or assume it did not commit. "
            f"{exc}"
        ) from exc


def handoff_decision(directory: Path | None, socket_path: str | None,
                     context_delivery_enabled: bool = False, *,
                     capture_sha256: str | None) -> tuple[dict[str, Any], str] | None:
    """Withhold the original output until the Host releases these exact bytes.

    No second guard, admission, settlement or retry is performed here. A lost
    acknowledgement leaves the saved decision available for original-identity
    recovery; it must never be silently replaced by a later observation.
    """
    if socket_path is None:
        return None
    if directory is None or capture_sha256 is None:
        raise ValueError("decision handoff requires a captured decision and its published digest")
    path = directory / "decision.json"
    try:
        with os.fdopen(open_regular_capture(path), "rb") as source:
            raw = source.read()
        if hashlib.sha256(raw).hexdigest() != capture_sha256:
            raise ValueError("captured decision changed before handoff")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(120)
            channel.connect(str(validate_handoff_socket(socket_path)))
            channel.sendall(json.dumps({"path": str(path), "sha256": capture_sha256}).encode() + b"\n")
            with channel.makefile("rb") as stream:
                line = stream.readline(1025)
            response = json.loads(line)
            ordinary_release = {"released": True, "sha256": capture_sha256}
            if response not in (ordinary_release, {**ordinary_release, "context_delivery": True}):
                raise ValueError("Host did not release the original decision digest")
        with os.fdopen(open_regular_capture(path), "rb") as source:
            if source.read(len(raw) + 1) != raw:
                raise ValueError("captured decision changed during handoff")
    except (OSError, ValueError) as exc:
        raise QuotaDecisionTransportError(
            "Decision handoff failed after guard evaluation; inspect the original "
            f"Turn receipt and {path}. Do not blindly rerun the guard."
        ) from exc
    if response.get("context_delivery") is not True or not context_delivery_enabled:
        return None
    # Both the supported caller opt-in and explicit Host request are required.
    #  Read one private snapshot, never an arbitrary pathname
    # supplied by a response or a model. Invalid optimization input selects full.
    request_path = directory / "delivery-request.json"
    try:
        from ..control_plane.effect_runtime import MAX_REQUEST_BYTES
        from ..control_plane.turn_driver.decision_capture import private_capture_uid

        uid = private_capture_uid()
        descriptor = os.open(request_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as source:
            metadata = os.fstat(source.fileno())
            if (not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or
                    metadata.st_size > MAX_REQUEST_BYTES or metadata.st_uid != uid):
                return {}, capture_sha256
            raw = source.read(MAX_REQUEST_BYTES + 1)
        if len(raw) > MAX_REQUEST_BYTES:
            return {}, capture_sha256
        request = json.loads(raw)
        return (request if isinstance(request, dict) else {}), capture_sha256
    except (OSError, ValueError, RecursionError):
        return {}, capture_sha256


from .quota_native_context import (  # noqa: E402
    handle_native_context_command as handle_native_context_command,
    handle_replan_view as handle_replan_view,
    project_saved_context_capture as project_saved_context_capture,
    read_replan_view as read_replan_view,
)
