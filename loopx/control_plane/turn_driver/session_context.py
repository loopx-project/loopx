"""File-backed quota delivery for identified native Turn sessions."""
from __future__ import annotations

from collections.abc import Callable, Mapping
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
    prune_root: Callable[[Path], None] | None = None,
) -> tuple[NativeContextPreparation, Path]:
    """Use quota's private cursor and immutable recovery for an identified host session."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    cursor = captured_file_context_directory(root, host=host, session=session_scope,
        goal_id=identity["goal_id"], agent_id=identity["agent_id"])
    if prune_root is not None:
        prune_root(root)
    offer = Path(mkdtemp(prefix="context-", dir=root))
    # The managed packet already contains quota's progressive opening. A second
    # progressive pass over the instruction wrapper would address the wrong source.
    prepared = prepare_codex_context(payload, directory=cursor, capture_directory=offer,
        goal_id=identity["goal_id"], agent_id=identity["agent_id"], surface=surface,
        capture_id=capture_id, captured_file_session=native_session, continuity_generation=continuity_generation,
        progressive_enabled=False if surface == "managed_model_input" else None,
        include_initial_read_plan=False, max_page_output_bytes=max_page_output_bytes)
    return prepared, offer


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
                return full
            wire = {
                "schema_version": delta["schema_version"],
                "mode": delta["mode"],
                "continuity_basis": delta["continuity_basis"],
                "ancestry": delta["ancestry"],
                "target": {"capture_id": delta["target"]["capture_id"], "context_digest": delta["target"]["context_digest"]},
                "base": {"capture_id": delta["base"]["capture_id"], "context_digest": delta["base"]["context_digest"]},
                "changes": delta["changes"],
                **({} if remote_sandbox else {"recovery": {"command": delta["recovery"]["command"]}}),
            }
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
                    "If compacted or missing facts, use recovery.command with --select /instructions, "
                    "--select /request/task_context or --select /request/detail_ref as needed. "
                    "Use detail_ref.context_read for required offloaded sources from this Turn. "
                    "Return the required result JSON.\n"
                )
            warm = warm_header + json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
            return warm if len(warm.encode()) < len(full.encode()) else full
        except (OSError, ValueError, KeyError, QuotaDecisionTransportError):
            return full

    return deliver
