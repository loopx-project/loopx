"""File-backed quota delivery for identified native Turn sessions."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from typing import Any

from .codex_context import NativeContextPreparation, captured_file_context_directory, prepare_codex_context


REMOTE_CONTEXT_RECOVERY_CLASSIFICATION = "remote_context_recovery_required"


def requires_remote_context_recovery(candidate: Mapping[str, Any] | None) -> bool:
    """Return True only for an explicit typed remote context-recovery wait/stop signal."""
    if not isinstance(candidate, Mapping):
        return False
    return (
        str(candidate.get("result_kind") or "").strip() in {"wait", "user_action_required"}
        and str(candidate.get("classification") or "").strip() == REMOTE_CONTEXT_RECOVERY_CLASSIFICATION
    )


def prepare_session_file_context(
    payload: dict[str, Any], *, root: Path, host: str, session_scope: str,
    native_session: str, identity: Mapping[str, Any], surface: str, capture_id: str,
    continuity_generation: str | None = None, max_page_output_bytes: int | None = None,
    progressive_enabled: bool = True,
    prune_root: Callable[[Path], None] | None = None,
) -> tuple[NativeContextPreparation, Path]:
    """Use quota's private cursor and immutable recovery for an identified host session."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cursor = captured_file_context_directory(root, host=host, session=session_scope,
        goal_id=identity["goal_id"], agent_id=identity["agent_id"])
    if prune_root is not None:
        prune_root(root)
    offer = Path(mkdtemp(prefix="context-", dir=root))
    # Model input wraps Quota's already-projected work. The Inbox has its
    # own raw source and uses the same progressive pass before file comparison.
    prepared = prepare_codex_context(payload, directory=cursor, capture_directory=offer,
        goal_id=identity["goal_id"], agent_id=identity["agent_id"], surface=surface,
        capture_id=capture_id, captured_file_session=native_session, continuity_generation=continuity_generation,
        progressive_enabled=progressive_enabled and surface != "managed_model_input",
        include_initial_read_plan=surface == "managed_model_input", max_page_output_bytes=max_page_output_bytes)
    return prepared, offer


def _file_delta_wire(delta: Mapping[str, Any], *, remote_sandbox: bool) -> dict[str, Any]:
    wire = {key: delta[key] for key in ("schema_version", "mode", "continuity_basis", "ancestry")}
    for side in ("target", "base"):
        wire[side] = {key: delta[side][key] for key in ("capture_id", "context_digest")}
    wire["changes"] = delta["changes"]
    if not remote_sandbox:
        wire["recovery"] = {"command": delta["recovery"]["command"]}
    return wire


InboxDelivery = Callable[[dict, int], tuple[dict, dict | None] | None]


def managed_session_inbox_delivery(
    view: dict, output_bytes: int, *, root: Path, host: str, native_session: str, session_id: str,
    identity: Mapping[str, Any], policy: Mapping[str, Any], capture_id: str, epoch: str,
    goal_instance_id: str | None, prune_root: Callable[[Path], None] | None = None,
    progressive_enabled: bool = True, delta_enabled: bool = True,
) -> tuple[dict, dict | None] | None:
    """Offer an exact Inbox comparison and its current recovery from a single host read."""
    from ..effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError
    from ..quota.error_codes import QuotaDecisionTransportError
    from .native_context_profile import private_capture_supported

    if (not private_capture_supported() or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"
            or not (session_id and native_session and capture_id and epoch)):
        return None
    # Keep both immutable files and the mutable cursor separate from model inputs.
    scope = json.dumps(["managed_inbox", session_id, native_session, goal_instance_id])
    generation = sha256(json.dumps([epoch, policy, progressive_enabled], sort_keys=True).encode()).hexdigest()
    try:
        if not delta_enabled:
            if not progressive_enabled:
                return None
            from ..runtime.private_permissions import require_private_path
            from .decision_capture import capture_progressive_context

            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            require_private_path(root, directory=True)
            if prune_root is not None:
                prune_root(root)
            _, reference, _ = capture_progressive_context(
                view, directory=Path(mkdtemp(prefix="context-", dir=root)), surface="managed_inbox",
                scope={key: identity[key] for key in ("goal_id", "agent_id")},
                max_page_output_bytes=output_bytes)
            return reference, None
        prepared, _ = prepare_session_file_context(view, root=root, host=host,
            native_session=native_session, session_scope=scope, identity=identity, surface="managed_inbox",
            capture_id=capture_id, continuity_generation=generation, max_page_output_bytes=output_bytes,
            progressive_enabled=progressive_enabled,
            prune_root=prune_root)
        if not prepared.published_natively:
            return None
        delivery = prepared.delivery
        recovery = delivery["recovery"]
        if delivery.get("mode") != "delta" or delivery.get("continuity_basis") != "captured_file":
            return recovery, None
        wire = _file_delta_wire(delivery, remote_sandbox=False)
        wire["base"]["sha256"] = delivery["baseline_reference"]["sha256"]
        wire["recovery"]["sha256"] = recovery["sha256"]
        wire["instruction"] = (
            "This compares files, not observed reads. Use only with the fully read base SHA-256. "
            "If the base is missing, incomplete, compacted or uncertain, read the current Inbox view "
            "via recovery.command through EOF and verify recovery.sha256 before work. "
            "For supporting_material_pointer rows select the full row from the current context_details source "
            "before use, including this Turn's peer token. Apply each page's shared_item_guidance. "
            "value replaces, from copies from the immutable base, edit patches that copy, values assigns "
            "fields, changed/items recurse, removed deletes keys and length sets array length."
        )
        return recovery, wire
    except (OSError, ValueError, KeyError, TypeError, RecursionError, QuotaDecisionTransportError,
            EffectRuntimeRemoteError, EffectRuntimeStartupError):
        # The scoped Inbox read already occurred. Only its presentation can fall back.
        return None


def _apply_budgeted_opening_section(
    task: dict[str, Any], section: Mapping[str, Any], command: str,
) -> None:
    kind = section.get("kind")
    selector = str(section["selector"])
    if kind == "object_fields":
        target: Any = task
        for segment in section.get("path") or ():
            if not isinstance(target, dict) or segment not in target:
                return
            target = target[segment]
        if not isinstance(target, dict):
            return
        fields = [str(f) for f in (section.get("fields") or ()) if isinstance(f, str) and f in target]
        if not fields:
            return
        if "runnable_candidates" in fields and isinstance(target.get("runnable_candidates"), list):
            target["runnable_candidate_ids"] = [
                item["todo_id"]
                for item in target["runnable_candidates"]
                if isinstance(item, Mapping) and isinstance(item.get("todo_id"), str)
            ]
        if "blocked_items" in fields and isinstance(target.get("blocked_items"), list):
            target["blocked_item_count"] = len(target["blocked_items"])
        for field in fields:
            target.pop(field, None)
        target["offloaded_fields"] = fields
        target["read_before_work_command"] = command + selector
        target["read_instruction"] = (
            f"Read offloaded fields ({', '.join(fields)}) via read_before_work_command before work or replanning. "
            "Follow next_command through EOF. If the pinned read fails, stop dependent work and report the missing evidence."
        )
        return
    if kind == "work_context_source":
        sources = (
            ((task.get("interaction_contract") or {}).get("agent_channel") or {})
            .get("work_context", {})
            .get("sources")
        )
        idx = section.get("index")
        if not isinstance(sources, list) or not isinstance(idx, int) or not (0 <= idx < len(sources)):
            return
        src = sources[idx]
        if not isinstance(src, dict):
            return
        orig = src.get("content")
        stub: dict[str, Any] = {}
        if isinstance(orig, Mapping):
            for key in ("schema_version", "status", "ok", "read_complete", "revision", "provider_revision", "contract_digest"):
                if key in orig:
                    stub[key] = orig[key]
        stub["offloaded"] = True
        stub["read_before_work_command"] = command + selector
        stub["read_instruction"] = (
            "Read this source content via read_before_work_command through EOF before work. "
            "If the pinned read fails, stop dependent work and report the missing evidence."
        )
        src["content"] = stub
        return
    if kind == "task_context_section":
        key = section.get("key")
        if not isinstance(key, str) or key not in task:
            return
        orig = task.get(key)
        stub = (
            {"schema_version": orig["schema_version"]}
            if isinstance(orig, Mapping) and isinstance(orig.get("schema_version"), str)
            else {}
        )
        stub["offloaded"] = True
        stub["read_before_work_command"] = command + selector
        stub["read_instruction"] = (
            f"Read offloaded {key} via read_before_work_command through EOF before dependent decisions. "
            "If the pinned read fails, stop dependent work and report the missing evidence."
        )
        task[key] = stub


def _managed_opening(prepared: NativeContextPreparation, instructions: str,
                     packet: Mapping[str, Any], full: str) -> str:
    """Use Quota's opening plan against this invocation's committed recovery."""
    plan = prepared.initial_read_plan or {}
    selector = plan.get("supporting_pointer_list")
    required = plan.get("required_outcomes", [])
    budgeted = plan.get("budgeted_sections", [])
    recovery = prepared.delivery.get("recovery") or {}
    if (not (selector or required or budgeted) or not prepared.published_natively or not recovery.get("command")
            or plan.get("capture") != {k: recovery.get(k) for k in ("path", "sha256")}):
        return full
    opening = deepcopy(dict(packet))
    task = opening["task_context"]
    command = recovery["command"] + " --select "
    if selector:
        index = task["context_details"]["unread_context_index"]
        index.pop("pointers")
        index["pointers_command"] = command + selector
    for read in required:
        sources = task["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        content = sources[read["index"]]["content"]
        requirements = content["goal_acceptance_contract"]["outcome_requirements"]
        count = len(requirements.pop("outcomes"))
        requirements["read_before_work_command"] = command + read["selector"]
        requirements["read_instruction"] = (
            f"Read all {count} outcomes before work. Follow next_command through EOF. "
            "If the pinned read fails, stop dependent work and report the missing evidence."
        )
    for section in budgeted:
        if isinstance(section, Mapping):
            _apply_budgeted_opening_section(task, section, command)
    shown = instructions + "Turn request:\n" + json.dumps(
        opening, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return shown if len(shown.encode()) < len(full.encode()) else full


def managed_session_model_delivery(
    *, root: Path, host: str, native_session: str, session_id: str, identity: Mapping[str, Any],
    policy: Mapping[str, Any], capture_id: str, epoch: str,
    prune_root: Callable[[Path], None] | None = None,
    remote_sandbox: bool = False,
) -> Callable[[str, Mapping[str, Any], str], str]:
    """Render warm Turns from quota's exact saved-file delta, with current controls inline."""
    from ..quota.error_codes import QuotaDecisionTransportError
    from .native_context_profile import private_capture_supported

    def deliver(instructions: str, packet: Mapping[str, Any], full: str) -> str:
        detail = packet.get("detail_ref")
        if (
            not private_capture_supported()
            or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"
            or not isinstance(detail, Mapping)
            or (not remote_sandbox and not detail.get("context_read"))
        ):
            return full
        # A new grant, prompt contract, session, or detected compaction starts cold.
        scope = json.dumps([session_id, native_session])
        generation = sha256(
            json.dumps([epoch, policy, instructions, remote_sandbox], sort_keys=True).encode()
        ).hexdigest()
        try:
            prepared, _ = prepare_session_file_context(
                {"instructions": instructions, "request": dict(packet)}, root=root, host=host,
                session_scope=scope, native_session=native_session, identity=identity,
                surface="managed_model_input", capture_id=capture_id, continuity_generation=generation,
                prune_root=prune_root)
            delta = prepared.delivery
            if delta.get("mode") != "delta" or delta.get("continuity_basis") != "captured_file":
                return full if remote_sandbox else _managed_opening(prepared, instructions, packet, full)
            wire = _file_delta_wire(delta, remote_sandbox=remote_sandbox)
            if remote_sandbox:
                warm_header = (
                    "Continue governed Turn; unchanged fields match the prior in-session Turn. "
                    "Current controls/deltas are in changes. "
                    "The remote managed sandbox cannot access control-plane host files or local LoopX CLI readers; "
                    "do not rely on host-local capture paths. If prior context was compacted or required evidence "
                    "is missing, hold dependent work and return result_kind=\"wait\" with "
                    f"classification=\"{REMOTE_CONTEXT_RECOVERY_CLASSIFICATION}\" so the control plane rotates "
                    "continuity and re-sends the full validated context on the next Turn. "
                    "Return the required result JSON.\n"
                )
            else:
                warm_header = (
                    "Continue governed Turn; unchanged fields match base. Current controls/deltas are in changes. "
                    "For missing facts use recovery.command with --select /instructions, "
                    "--select /request/detail_ref or the specific /request/task_context child. "
                    "Use only this Turn's readers for offloaded sources and staged review. "
                    "Return the required result JSON.\n"
                )
            required = [
                *(read["selector"] for read in ((prepared.initial_read_plan or {}).get("required_outcomes") or [])),
                *(sec["selector"] for sec in ((prepared.initial_read_plan or {}).get("budgeted_sections") or []) if isinstance(sec, Mapping) and isinstance(sec.get("selector"), str)),
            ]
            if not remote_sandbox and required:
                selectors = ", ".join("--select " + sel for sel in required)
                warm_header = warm_header.rstrip() + (
                    " Before work, recover any missing required outcomes or offloaded sections with recovery.command "
                    f"({selectors}). Follow next_command through EOF. Stop dependent work if unavailable.\n"
                )
            # Compare a delta against the same pinned opening as a cold start.
            # A changed pointer list can dwarf that opening on its own.
            if not remote_sandbox:
                full = _managed_opening(prepared, instructions, packet, full)
            warm = warm_header + json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
            return warm if len(warm.encode()) < len(full.encode()) else full
        except (OSError, ValueError, KeyError, QuotaDecisionTransportError):
            return full

    return deliver
