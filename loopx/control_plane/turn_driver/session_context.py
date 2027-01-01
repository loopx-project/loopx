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

from ..runtime.startup_timing import turn_stage
from ..goals.goal_ref_validation import GOAL_INSTANCE_ID
from .codex_context import NativeContextPreparation, captured_file_context_directory, prepare_codex_context


@turn_stage("session_context")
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


def _file_delta_wire(delta: Mapping[str, Any]) -> dict[str, Any]:
    wire = {key: delta[key] for key in ("schema_version", "mode", "continuity_basis", "ancestry")}
    for side in ("target", "base"):
        wire[side] = {key: delta[side][key] for key in ("capture_id", "context_digest")}
    wire["changes"] = delta["changes"]
    wire["recovery"] = {"command": delta["recovery"]["command"]}
    return wire


InboxDelivery = Callable[[dict[str, Any], int], tuple[dict[str, Any], dict[str, Any] | None] | None]


def _identified_session(identity: Mapping[str, Any], session_id: str, native_session: str,
                        capture_id: str, epoch: str, goal_instance_id: str | None) -> bool:
    required: tuple[object, ...] = (
        identity.get("goal_id"), identity.get("agent_id"), session_id, native_session, capture_id, epoch,
    )
    if goal_instance_id is not None:
        required += (goal_instance_id,)
    return all(isinstance(value, str) and value.strip() for value in required)


def managed_session_inbox_delivery(
    view: dict[str, Any], output_bytes: int, *, root: Path, host: str, native_session: str, session_id: str,
    identity: Mapping[str, Any], policy: Mapping[str, Any], capture_id: str, epoch: str,
    goal_instance_id: str | None, retain_capture: Callable[[Path], None] | None = None,
    progressive_enabled: bool = True, delta_enabled: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    """Offer an exact Inbox comparison and its current recovery from a single host read."""
    from ..effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError
    from ..quota.error_codes import QuotaDecisionTransportError
    from .native_context_profile import private_capture_supported

    if (not private_capture_supported() or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"
            or not _identified_session(identity, session_id, native_session, capture_id, epoch, goal_instance_id)):
        return None
    # Keep both immutable files and the mutable cursor separate from model inputs.
    # Keep one cursor per thread so returning to an earlier lifetime also starts cold.
    scope = json.dumps(["managed_inbox", session_id, native_session])
    generation = sha256(
        json.dumps([epoch, policy, progressive_enabled, goal_instance_id], sort_keys=True).encode()
    ).hexdigest()
    try:
        if not delta_enabled:
            if not progressive_enabled:
                return None
            from ..runtime.private_permissions import require_private_path
            from .decision_capture import capture_progressive_context

            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            require_private_path(root, directory=True)
            offer = Path(mkdtemp(prefix="context-", dir=root))
            _, reference, _ = capture_progressive_context(
                view, directory=offer, surface="managed_inbox",
                scope={key: identity[key] for key in ("goal_id", "agent_id")},
                max_page_output_bytes=output_bytes)
            if retain_capture is not None:
                retain_capture(offer)
            return reference, None
        prepared, offer = prepare_session_file_context(view, root=root, host=host,
            native_session=native_session, session_scope=scope, identity=identity, surface="managed_inbox",
            capture_id=capture_id, continuity_generation=generation, max_page_output_bytes=output_bytes,
            progressive_enabled=progressive_enabled)
        if retain_capture is not None:
            retain_capture(offer)
        if not prepared.published_natively:
            return None
        delivery = prepared.delivery
        recovery = delivery["recovery"]
        if delivery.get("mode") != "delta" or delivery.get("continuity_basis") != "captured_file":
            return recovery, None
        wire = _file_delta_wire(delivery)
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


def _managed_opening(prepared: NativeContextPreparation, instructions: str,
                     packet: Mapping[str, Any], full: str) -> str:
    """Use Quota's opening plan against this invocation's committed recovery."""
    plan = prepared.initial_read_plan or {}
    selector = plan.get("supporting_pointer_list")
    required = plan.get("required_outcomes", [])
    sections = plan.get("required_sections", [])
    recovery = prepared.delivery.get("recovery") or {}
    if (not (selector or required or sections) or not prepared.published_natively or not recovery.get("command")
            or plan.get("capture") != {k: recovery.get(k) for k in ("path", "sha256")}):
        return full
    opening = deepcopy(dict(packet))
    task = opening["task_context"]
    command = recovery["command"] + " --select "
    if selector:
        index = task["context_details"]["unread_context_index"]
        index.pop("pointers")
        index["pointers_command"] = command + selector
    if sections:
        for read in sections:
            parent = task
            *path, field = read["path"]
            for key in path:
                parent = parent[key]
            del parent[field]
            parent.setdefault("offloaded_fields", []).append(field)
        task["read_before_work_command"] = command + " --select ".join(read["selector"] for read in sections)
        task["read_instruction"] = (
            "Read all offloaded_fields via read_before_work_command before work or replanning. "
            "Follow next_command through EOF. Missing evidence blocks dependent work."
        )
    for read in required:
        sources = task["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        content = sources[read["index"]]["content"]
        requirements = content["goal_acceptance_contract"]["outcome_requirements"]
        rows = requirements.pop("outcomes")
        requirements["read_instruction"] = read["instruction"]
        if "selector" in read:
            requirements["read_before_work_command"] = command + read["selector"]
        else:
            requirements["read_command"] = recovery["command"]
            if read["inline"]:
                requirements["opening_outcomes"] = [rows[i] for i in read["inline"]]
    shown = instructions + "Turn request:\n" + json.dumps(
        opening, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return shown if len(shown.encode()) < len(full.encode()) else full


def _matches_cursor_owner(packet: Mapping[str, Any], detail: Mapping[str, Any],
                          identity: Mapping[str, Any], goal_instance_id: str | None) -> bool:
    # Check the file destination before allocating a capture or touching its
    # cursor, including on the first Turn when there is no baseline to compare.
    task = packet.get("task_context", {})
    capture = detail.get("captured_decision", {})
    for source in (packet, task, capture):
        if not isinstance(source, Mapping):
            return False
        if any(key in source and source[key] != identity[key] for key in ("goal_id", "agent_id")):
            return False
        agent = source.get("agent_identity")
        if agent is not None and (not isinstance(agent, Mapping) or agent.get("agent_id") != identity["agent_id"]):
            return False
        if "goal_ref" not in source:
            continue
        ref = source["goal_ref"]
        if not isinstance(ref, Mapping) or ref.get("goal_id") != identity["goal_id"]:
            return False
        instance = ref.get("goal_instance_id")
        if not isinstance(instance, str) or not GOAL_INSTANCE_ID.fullmatch(instance):
            return False
        if goal_instance_id is not None and instance != goal_instance_id:
            return False
        goal_instance_id = instance
    return True


def managed_session_model_delivery(
    *, root: Path, host: str, native_session: str, session_id: str, identity: Mapping[str, Any],
    policy: Mapping[str, Any], capture_id: str, epoch: str,
    retain_capture: Callable[[Path], None] | None = None, goal_instance_id: str | None = None,
) -> Callable[[str, Mapping[str, Any], str], str]:
    """Render warm Turns from quota's exact saved-file delta, with current controls inline."""
    from ..quota.error_codes import QuotaDecisionTransportError
    from ..quota.execution_prompt_rules import ADMITTED_TASK_SCOPE_RULE, STRUCTURED_RESULT_RULE
    from .native_context_profile import private_capture_supported

    def deliver(instructions: str, packet: Mapping[str, Any], full: str) -> str:
        detail = packet.get("detail_ref")
        if (
            not private_capture_supported()
            or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"
            or not isinstance(detail, Mapping)
            or not detail.get("context_read")
        ):
            return full
        if (not _identified_session(identity, session_id, native_session, capture_id, epoch, goal_instance_id)
                or not _matches_cursor_owner(packet, detail, identity, goal_instance_id)):
            return full
        # A new Goal lifetime, grant, prompt contract or compaction starts cold.
        scope = json.dumps([session_id, native_session])
        generation = sha256(
            json.dumps([epoch, policy, instructions, goal_instance_id], sort_keys=True).encode()
        ).hexdigest()
        try:
            prepared, offer = prepare_session_file_context(
                {"instructions": instructions, "request": dict(packet)}, root=root, host=host,
                session_scope=scope, native_session=native_session, identity=identity,
                surface="managed_model_input", capture_id=capture_id, continuity_generation=generation)
            if retain_capture is not None:
                retain_capture(offer)
            delta = prepared.delivery
            if delta.get("mode") != "delta" or delta.get("continuity_basis") != "captured_file":
                return _managed_opening(prepared, instructions, packet, full)
            wire = _file_delta_wire(delta)
            warm_header = (
                "Current controls are in changes. Unchanged fields match base. Use only this Turn's readers for offloaded sources "
                "and staged review. For missing facts or result rules use recovery.command with --select /instructions, "
                "--select /request/detail_ref or the specific /request/task_context child. "
                f"{ADMITTED_TASK_SCOPE_RULE} {STRUCTURED_RESULT_RULE}\n"
            )
            for read in (prepared.initial_read_plan or {}).get("required_outcomes", ()):
                warm_header = warm_header.rstrip() + f" Use recovery.command. {read['instruction']}\n"
            # Compare a delta against the same pinned opening as a cold start.
            # A changed pointer list can dwarf that opening on its own.
            full = _managed_opening(prepared, instructions, packet, full)
            warm = warm_header + json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
            return warm if len(warm.encode()) < len(full.encode()) else full
        except (OSError, ValueError, KeyError, QuotaDecisionTransportError):
            return full

    return deliver
