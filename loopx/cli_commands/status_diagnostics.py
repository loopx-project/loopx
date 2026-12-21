from __future__ import annotations

import argparse
import importlib
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.coordination.local_authority import (
        LocalCoordinationAuthorityUnavailable,
    )
    from ..control_plane.effect_runtime import effect_runtime_request_scope
    from ..control_plane.handoff.handoff_fragments import render_handoff_transport
    from ..control_plane.handoff.project_agent_context import (
        build_project_agent_handoff,
    )
    from ..control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
    from ..diagnose import collect_diagnosis, render_diagnosis_markdown
    from ..handoff_budget import build_handoff_interface_budget
    from ..review_packet import (
        build_review_packet,
        render_review_packet_markdown,
    )
    from ..status import collect_status

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "LocalCoordinationAuthorityUnavailable": (
        "..control_plane.coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "effect_runtime_request_scope": (
        "..control_plane.effect_runtime",
        "effect_runtime_request_scope",
    ),
    "render_handoff_transport": (
        "..control_plane.handoff.handoff_fragments",
        "render_handoff_transport",
    ),
    "build_project_agent_handoff": (
        "..control_plane.handoff.project_agent_context",
        "build_project_agent_handoff",
    ),
    "StaleCanonicalQuotaSourceError": (
        "..control_plane.todos.quota_selection",
        "StaleCanonicalQuotaSourceError",
    ),
    "collect_diagnosis": ("..diagnose", "collect_diagnosis"),
    "render_diagnosis_markdown": ("..diagnose", "render_diagnosis_markdown"),
    "build_handoff_interface_budget": (
        "..handoff_budget",
        "build_handoff_interface_budget",
    ),
    "build_review_packet": ("..review_packet", "build_review_packet"),
    "render_review_packet_markdown": (
        "..review_packet",
        "render_review_packet_markdown",
    ),
    "collect_status": ("..status", "collect_status"),
}


def _ensure_lazy_exports(*names: str) -> None:
    module_cache: dict[str, Any] = {}
    module_globals = globals()
    for name in names:
        if name in module_globals:
            continue
        module_name, attr_name = _LAZY_EXPORTS[name]
        module = module_cache.get(module_name)
        if module is None:
            module = importlib.import_module(module_name, __package__)
            module_cache[module_name] = module
        module_globals[name] = getattr(module, attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EXPORTS:
        _ensure_lazy_exports(name)
        return globals()[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]

_STATUS_CANONICAL_SOURCE_MAX_ATTEMPTS = 2


def _attach_agent_lane_for_attempt(
    payload: dict[str, object],
    *,
    agent_id: str,
    attempt: int,
    max_attempts: int = _STATUS_CANONICAL_SOURCE_MAX_ATTEMPTS,
) -> bool:
    """Attach agent-lane actions, retrying stale canonical snapshots up to the ceiling."""
    from .status import attach_agent_lane_next_actions
    _ensure_lazy_exports("StaleCanonicalQuotaSourceError")

    try:
        attach_agent_lane_next_actions(
            payload,
            agent_id=agent_id,
            propagate_stale_canonical_source=True,
        )
    except StaleCanonicalQuotaSourceError:
        if attempt + 1 < max_attempts:
            return False
        raise
    return True


def _annotate_status_collection_error(
    payload: dict[str, object], exc: BaseException
) -> None:
    """Attach typed error fields for known status-collection failures."""
    _ensure_lazy_exports(
        "LocalCoordinationAuthorityUnavailable",
        "StaleCanonicalQuotaSourceError",
    )
    if isinstance(exc, LocalCoordinationAuthorityUnavailable):
        payload["error_code"] = exc.code
        payload["authority_read"] = exc.payload
    elif isinstance(exc, StaleCanonicalQuotaSourceError):
        payload["code"] = exc.code
        payload["error_code"] = exc.code
        payload["retry_attempts"] = _STATUS_CANONICAL_SOURCE_MAX_ATTEMPTS


def review_packet_handoff_only_payload(
    payload: dict[str, object],
) -> dict[str, object]:
    """Project a full review packet into its handoff-only payload shape."""
    result: dict[str, object] = {
        "ok": bool(payload.get("ok")),
        "goal_id": payload.get("goal_id"),
        "handoff_only": True,
    }
    if not payload.get("ok"):
        result["error"] = payload.get("error")
        return result
    handoff_text = str(payload.get("project_agent_handoff") or "")
    raw_contract = payload.get("handoff_delivery_contract")
    agent_contract = raw_contract
    if isinstance(raw_contract, dict):
        agent_contract = {
            "mode": raw_contract.get("mode"),
            "instruction": raw_contract.get("instruction"),
            "minimum_scale": raw_contract.get("minimum_scale"),
            "must_include": raw_contract.get("must_include"),
            "if_blocked": raw_contract.get("if_blocked"),
        }
    handoff_budget = payload.get("handoff_interface_budget")
    if not isinstance(handoff_budget, dict):
        _ensure_lazy_exports("build_handoff_interface_budget")
        handoff_budget = build_handoff_interface_budget(handoff_text)
    result.update(
        {
            "kind": payload.get("kind"),
            "status": payload.get("status"),
            "waiting_on": payload.get("waiting_on"),
            "project_agent_command": payload.get("project_agent_command"),
            "project_agent_handoff": handoff_text,
            "handoff_text": handoff_text,
            "operator_gate_approved_handoff": payload.get(
                "operator_gate_approved_handoff"
            ),
            "connected_delivery_handoff": payload.get("connected_delivery_handoff"),
            "handoff_delivery_contract": agent_contract,
            "handoff_interface_budget": handoff_budget,
            "line_count": handoff_budget.get("line_count"),
            "char_count": handoff_budget.get("char_count"),
            "within_budget": handoff_budget.get("within_budget"),
        }
    )
    fragment_texts = payload.get("project_agent_handoff_fragments")
    if isinstance(fragment_texts, list) and fragment_texts:
        result["project_agent_handoff_fragments"] = fragment_texts
        result["handoff_fragment_manifest"] = payload.get(
            "handoff_fragment_manifest"
        )
    return result


def handle_diagnose_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int:
    """Execute the `loopx diagnose` CLI command."""
    _ensure_lazy_exports("collect_diagnosis", "render_diagnosis_markdown")
    try:
        payload = collect_diagnosis(
            registry_path=registry_path,
            runtime_root_override=runtime_root_arg,
            limit=max(1, args.limit),
            goal_id=args.goal_id,
            agent_id=args.agent_id,
            available_capabilities=args.available_capabilities,
        )
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_agent_diagnosis_packet_v0",
            "packet_kind": "agent_reasoning_evidence_packet",
            "agent_must_reason": True,
            "registry": str(registry_path),
            "runtime_root": runtime_root_arg,
            "error": str(exc),
            "selected": {
                "machine_signal": "diagnosis_collection_failed",
                "machine_signals_are_not_final_verdict": True,
                "recommended_action": (
                    "The agent should repair LoopX installation, registry path, or status collection "
                    "before making a delivery decision."
                ),
                "agent_reasoning_checklist": [
                    "Run or repair `loopx doctor`.",
                    "Verify the project registry path or connect the project.",
                    "Do not claim autonomous readiness until status and quota can be read.",
                ],
            },
        }
    print_payload(payload, output_format(args), render_diagnosis_markdown)
    return 0 if payload.get("ok") else 1


def handle_review_packet_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int:
    """Execute the `loopx review-packet` CLI command."""
    _ensure_lazy_exports("effect_runtime_request_scope", "collect_status")
    selected_format = output_format(args, "review_packet_format")
    try:
        with effect_runtime_request_scope():
            for attempt in range(_STATUS_CANONICAL_SOURCE_MAX_ATTEMPTS):
                status_payload = collect_status(
                    registry_path=registry_path,
                    runtime_root_override=runtime_root_arg,
                    limit=max(0, args.limit),
                    include_task_graph=not args.handoff_only,
                    goal_id=args.goal_id,
                    available_capabilities=args.available_capabilities,
                    agent_lane_id=args.agent_id,
                )
                if args.agent_id:
                    if not _attach_agent_lane_for_attempt(
                        status_payload,
                        agent_id=args.agent_id,
                        attempt=attempt,
                    ):
                        continue
                break
        if args.handoff_only:
            _ensure_lazy_exports("build_project_agent_handoff")
            payload = build_project_agent_handoff(
                status_payload, goal_id=args.goal_id, action_kind=args.action_kind,
            )
        else:
            _ensure_lazy_exports("build_review_packet")
            payload = build_review_packet(
                status_payload, goal_id=args.goal_id, action_kind=args.action_kind,
                review_url=args.review_url,
            )
    except Exception as exc:
        payload = {
            "ok": False,
            "goal_id": args.goal_id,
            "error": str(exc),
        }
        _annotate_status_collection_error(payload, exc)
    if args.handoff_only:
        payload = review_packet_handoff_only_payload(payload)
    if args.handoff_only and selected_format != "json" and payload.get("ok"):
        _ensure_lazy_exports("render_handoff_transport")
        fragment_texts = payload.get("project_agent_handoff_fragments")
        if not isinstance(fragment_texts, list):
            fragment_texts = []
        print(
            render_handoff_transport(
                str(payload.get("handoff_text") or ""), fragment_texts
            )
        )
    else:
        _ensure_lazy_exports("render_review_packet_markdown")
        print_payload(payload, selected_format, render_review_packet_markdown)
    return 0 if payload.get("ok") else 1
