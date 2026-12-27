"""Core Python adapter over the TypeScript Managed Operator single authority.

Persists Goal-level defaults (`goal.policy.managed_operators`) and per-session
overrides/effective turn snapshots (`<session_dir>/managed_operators.json`),
re-verifies capabilities and authorization on every Managed Session Turn dispatch
without restarting Workbench Daemon or Core, and projects `configured`,
`pending_next_turn`, and `effective` states plus `launch_fingerprint`.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
from typing import Any
import uuid

from ..agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ..control_plane.capability_hooks import TurnContextHookRegistration
from ..control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..control_plane.projects.registry_codec import (
    ProjectRegistryProtocolError,
    load_registry,
    mutate_project_registry,
)
from ..control_plane.turn_driver.managed_operator_policy import (
    resolve_goal_managed_stride_override as resolve_goal_managed_stride_override,
)
from ..file_lock import exclusive_file_lock

MANAGED_OPERATOR_SESSION_STORE_SCHEMA = "loopx_managed_operator_session_store_v0"
MANAGED_OPERATOR_CAPABILITY_ID = "managed-session-operators"
MANAGED_OPERATOR_HOOK_ID = "managed-operators.context"
_MAX_RECENT_TURNS = 16
_LOCAL_PATH_RE = re.compile(r"(?:/Users/|/home/|/tmp/|/private/|/var/folders/|file://)\S+")


def _as_dict(value: object) -> dict[str, Any]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sanitize_public_summary(text: object, limit: int = 220) -> str:
    raw = " ".join(str(text or "").split()).strip()
    if not raw:
        return ""
    redacted = _LOCAL_PATH_RE.sub("<local-path>", raw)
    return redacted[:limit]


def _atomic_write_private_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(dict(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    tmp_path = path.with_name(f".{path.name}.tmp.{os.getpid()}.{secrets.token_hex(4)}")
    tmp_path.write_text(serialized, encoding="utf-8")
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)


def _call_ts(op: str, params: Mapping[str, Any]) -> dict[str, Any]:
    try:
        res = effect_runtime_result(op, dict(params))
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    return _as_dict(res)


def managed_operator_catalog() -> dict[str, Any]:
    """Return the structured preset, autoFold, and metaDecisionOperators catalog."""
    return _call_ts("turn_driver.managed_operators.catalog", {})


def _extract_patch_fields(body: Mapping[str, Any]) -> tuple[dict[str, Any], bool, bool]:
    allowed_envelope = {
        "goal_id",
        "goalId",
        "dry_run",
        "dryRun",
        "reset",
        "inherit_goal_default",
        "inheritGoalDefault",
        "daemon_capabilities",
        "daemonCapabilities",
        "preset",
        "autoFold",
        "auto_fold",
        "autoFoldThresholds",
        "auto_fold_thresholds",
        "metaDecisionOperators",
        "meta_decision_operators",
        "strideParameters",
        "stride_parameters",
        "stagnationParameters",
        "stagnation_parameters",
    }
    unknown = set(body) - allowed_envelope
    if unknown:
        raise ValueError(f"unsupported managed operator request fields: {', '.join(sorted(unknown))}")
    dry_run_val = body.get("dry_run") if "dry_run" in body else body.get("dryRun", False)
    if not isinstance(dry_run_val, bool):
        raise ValueError("dry_run must be a boolean")
    reset_val = (
        body.get("reset")
        if "reset" in body
        else body.get("inherit_goal_default")
        if "inherit_goal_default" in body
        else body.get("inheritGoalDefault", False)
    )
    if not isinstance(reset_val, bool):
        raise ValueError("reset/inheritGoalDefault must be a boolean")
    patch_keys = {
        "preset",
        "autoFold",
        "auto_fold",
        "autoFoldThresholds",
        "auto_fold_thresholds",
        "metaDecisionOperators",
        "meta_decision_operators",
        "strideParameters",
        "stride_parameters",
        "stagnationParameters",
        "stagnation_parameters",
    }
    patch = {k: body[k] for k in patch_keys if k in body}
    if reset_val and patch:
        raise ValueError("cannot combine reset/inheritGoalDefault with operator patch fields")
    if not reset_val and not patch:
        raise ValueError("provide preset, autoFold, or metaDecisionOperators to configure")
    return patch, reset_val, dry_run_val


def read_goal_managed_operators(
    *,
    registry_path: Path | None,
    goal_id: str,
    include_catalog: bool = True,
) -> dict[str, Any]:
    """Read Goal-level structured Auto-Fold & Meta-Decision Operator configuration."""
    normalized_goal_id = str(goal_id or "").strip()
    if not normalized_goal_id:
        raise ValueError("goal_id is required")
    if registry_path is None or not registry_path.is_file():
        raise KeyError("goal_id was not found in the active LoopX registry")
    goal = load_goal_from_registry(registry_path, normalized_goal_id)
    if goal is None:
        raise KeyError("goal_id was not found in the active LoopX registry")
    policy = _as_dict(goal.get("policy"))
    configured = _call_ts("turn_driver.managed_operators.resolve", {"goal_policy": policy})
    out: dict[str, Any] = {
        "ok": True,
        "schema_version": "loopx_managed_operator_readback_v0",
        "scope": "goal",
        "goal_id": normalized_goal_id,
        "goal_instance_id": goal.get("goal_instance_id"),
        "state": "configured",
        "explicitly_configured": "managed_operators" in policy and policy.get("managed_operators") is not None,
        "configured": configured,
        "configured_fingerprint": configured.get("configured_fingerprint"),
    }
    if include_catalog:
        out["catalog"] = managed_operator_catalog()
    return out


def configure_goal_managed_operators(
    *,
    registry_path: Path | None,
    goal_id: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and atomically persist Goal-level structured operator settings."""
    normalized_goal_id = str(goal_id or "").strip()
    if not normalized_goal_id:
        raise ValueError("goal_id is required")
    if registry_path is None or not registry_path.is_file():
        raise KeyError("goal_id was not found in the active LoopX registry")
    goal = load_goal_from_registry(registry_path, normalized_goal_id)
    if goal is None:
        raise KeyError("goal_id was not found in the active LoopX registry")

    patch, reset, dry_run = _extract_patch_fields(body)
    current_policy = _as_dict(goal.get("policy"))
    if reset:
        resolved = _call_ts("turn_driver.managed_operators.resolve", {})
        persistable: dict[str, Any] | None = None
    else:
        resolved = _call_ts(
            "turn_driver.managed_operators.resolve",
            {
                "goal_policy": current_policy,
                "patch": patch,
                "patch_target": "goal_policy",
            },
        )
        persistable = _as_dict(resolved.get("persistable"))

    if not dry_run:
        def _reducer(payload: dict[str, Any]) -> dict[str, Any]:
            goals = payload.get("goals")
            if not isinstance(goals, list):
                raise KeyError("goal_id was not found in the active LoopX registry")
            target = next(
                (row for row in goals if isinstance(row, dict) and str(row.get("id") or "") == normalized_goal_id),
                None,
            )
            if target is None:
                raise KeyError("goal_id was not found in the active LoopX registry")
            raw_pol = target.get("policy")
            pol = dict(raw_pol) if isinstance(raw_pol, Mapping) else {}
            if persistable is None:
                pol.pop("managed_operators", None)
            else:
                pol["managed_operators"] = persistable
            if pol:
                target["policy"] = pol
            else:
                target.pop("policy", None)
            return target

        updated_goal = mutate_project_registry(
            registry_path,
            operation="configure_goal_managed_operators",
            reducer=_reducer,
        )
        goal_instance_id = updated_goal.get("goal_instance_id")
    else:
        goal_instance_id = goal.get("goal_instance_id")

    return {
        "ok": True,
        "schema_version": "loopx_managed_operator_readback_v0",
        "scope": "goal",
        "applied": not dry_run,
        "dry_run": dry_run,
        "goal_id": normalized_goal_id,
        "goal_instance_id": goal_instance_id,
        "state": "configured",
        "explicitly_configured": persistable is not None,
        "configured": resolved,
        "configured_fingerprint": resolved.get("configured_fingerprint"),
    }


def _session_operator_sidecar_path(session_dir: Path) -> Path:
    return session_dir / "managed_operators.json"


def _empty_session_record(session: Mapping[str, Any], goal_instance_id: Any) -> dict[str, Any]:
    return {
        "schema_version": MANAGED_OPERATOR_SESSION_STORE_SCHEMA,
        "session_id": str(session.get("session_id") or ""),
        "goal_id": str(session.get("goal_id") or ""),
        "goal_instance_id": goal_instance_id,
        "managed_agent_id": str(session.get("managed_agent_id") or ""),
        "session_override": None,
        "last_configured": None,
        "explicitly_configured": False,
        "adopted_snapshot": None,
        "recent_turns": [],
        "last_refresh_after_turn_id": None,
        "last_refresh_for_turn_id": None,
        "last_refresh_generation": None,
        "last_refresh_payload": None,
        "updated_at": None,
    }


def read_session_managed_operator_record(
    session_dir: Path,
    session: Mapping[str, Any],
    *,
    current_goal_instance_id: Any,
) -> dict[str, Any]:
    """Read per-session sidecar state, discarding stale state across Goal recreation."""
    path = _session_operator_sidecar_path(session_dir)
    base = _empty_session_record(session, current_goal_instance_id)
    if not path.is_file():
        return base
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return base
    if not isinstance(loaded, Mapping):
        return base
    if (
        str(loaded.get("session_id") or "") != base["session_id"]
        or str(loaded.get("goal_id") or "") != base["goal_id"]
        or str(loaded.get("managed_agent_id") or "") != base["managed_agent_id"]
        or loaded.get("goal_instance_id") != current_goal_instance_id
    ):
        return base
    return {
        **base,
        "session_override": _as_dict(loaded.get("session_override")) or None,
        "last_configured": _as_dict(loaded.get("last_configured")) or None,
        "explicitly_configured": loaded.get("explicitly_configured") is True,
        "adopted_snapshot": _as_dict(loaded.get("adopted_snapshot")) or None,
        "recent_turns": [
            dict(row) for row in (loaded.get("recent_turns") or []) if isinstance(row, Mapping)
        ][-_MAX_RECENT_TURNS:],
        "last_refresh_after_turn_id": (
            str(loaded["last_refresh_after_turn_id"])
            if isinstance(loaded.get("last_refresh_after_turn_id"), str)
            and loaded["last_refresh_after_turn_id"]
            else None
        ),
        "last_refresh_for_turn_id": (
            str(loaded["last_refresh_for_turn_id"])
            if isinstance(loaded.get("last_refresh_for_turn_id"), str)
            and loaded["last_refresh_for_turn_id"]
            else None
        ),
        "last_refresh_generation": (
            str(loaded["last_refresh_generation"])
            if isinstance(loaded.get("last_refresh_generation"), str)
            and loaded["last_refresh_generation"]
            else None
        ),
        "last_refresh_payload": _as_dict(loaded.get("last_refresh_payload")) or None,
        "updated_at": loaded.get("updated_at"),
    }


def _load_ratchet_incumbent(runtime_root: Path | None, goal_id: str) -> dict[str, Any] | None:
    if runtime_root is None or not goal_id:
        return None
    ratchet_path = runtime_root / "goals" / goal_id / "explore_checkpoint_ratchet.json"
    if not ratchet_path.is_file():
        return None
    try:
        store = json.loads(ratchet_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    nodes = _as_dict(_as_dict(store).get("nodes"))
    for node_id in ("node:checkpoint_ratchet", *sorted(nodes)):
        node = _as_dict(nodes.get(node_id))
        incumbent = _as_dict(node.get("incumbent_checkpoint"))
        if incumbent.get("checkpoint_id"):
            return incumbent
    return None


def _resolve_goal_and_identity(
    *,
    registry_path: Path | None,
    session: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any], bool, Path | None]:
    goal_id = str(session.get("goal_id") or "").strip()
    managed_agent_id = str(session.get("managed_agent_id") or "").strip()
    if not goal_id or not managed_agent_id or session.get("session_mode") != "managed_runtime":
        raise ValueError("managed operators require a managed_runtime Goal session")
    if registry_path is None or not registry_path.is_file():
        return None, {}, False, None
    try:
        registry = load_registry(registry_path)
    except (ProjectRegistryProtocolError, OSError, TypeError, ValueError):
        return None, {}, False, None
    goal = next(
        (g for g in registry.get("goals", []) if isinstance(g, Mapping) and str(g.get("id") or "") == goal_id),
        None,
    )
    if goal is None:
        return None, {}, False, None
    goal_dict = dict(goal)
    registered_agents = registered_agent_ids_for_goal(goal_dict)
    goal_instance_id = goal_dict.get("goal_instance_id")
    instance_valid = (
        managed_agent_id in registered_agents
        and session.get("goal_instance_id") == goal_instance_id
    )
    repo_raw = goal_dict.get("repo")
    workspace_path = Path(str(repo_raw)).expanduser().resolve() if isinstance(repo_raw, str) and repo_raw else None
    return goal_dict, _as_dict(goal_dict.get("policy")), instance_valid, workspace_path


def collect_managed_operator_dispatch_capabilities(
    *,
    registry_path: Path | None,
    runtime_root: Path | None,
    session: Mapping[str, Any],
    goal: Mapping[str, Any] | None,
    goal_instance_valid: bool,
    workspace_path: Path | None,
    record: Mapping[str, Any],
    configured: Mapping[str, Any],
    permission_mode: str | None = None,
    local_reader: bool = True,
    retry_or_repair: bool = False,
    daemon_capabilities: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Re-verify optional capability installation and per-dispatch authorization."""
    goal_id = str(session.get("goal_id") or "")
    managed_agent_id = str(session.get("managed_agent_id") or "")
    goal_instance_id = goal.get("goal_instance_id") if isinstance(goal, Mapping) else session.get("goal_instance_id")
    daemon_caps = _as_dict(daemon_capabilities)

    resolved_workspace = workspace_path
    if resolved_workspace is None:
        raw_ws = session.get("managed_workspace_path")
        if isinstance(raw_ws, str) and raw_ws.strip():
            resolved_workspace = Path(raw_ws).expanduser().resolve()

    workspace_exists = bool(resolved_workspace is not None and resolved_workspace.is_dir())
    workspace_authorized = workspace_exists and daemon_caps.get("workspace_authorized") is not False

    resolved_perm = permission_mode
    if not resolved_perm:
        if isinstance(daemon_caps.get("permission_mode"), str) and daemon_caps["permission_mode"]:
            resolved_perm = str(daemon_caps["permission_mode"])
        elif _as_dict(session.get("managed_permission")).get("required_mode") == "unrestricted_explicit":
            resolved_perm = "unrestricted_explicit"
        else:
            resolved_perm = "workspace_write"

    # 1. turn_memory_provider_v1 availability + machine-local consent recheck
    tm_installed = False
    tm_recall_auth = False
    tm_capture_auth = False
    tm_provider_id: str | None = None
    try:
        from .agent_turn_recall.catalog_entry import agent_turn_recall_installed

        tm_installed = bool(agent_turn_recall_installed())
    except Exception:
        tm_installed = False

    if runtime_root is not None and goal_id and managed_agent_id:
        try:
            from .turn_memory.contract import configured_binding

            recall_b = configured_binding(
                runtime_root,
                goal_id,
                managed_agent_id,
                "recall",
                registry_path=registry_path,
                goal_instance_id=goal_instance_id,
            )
            capture_b = configured_binding(
                runtime_root,
                goal_id,
                managed_agent_id,
                "managed_turn",
                registry_path=registry_path,
                goal_instance_id=goal_instance_id,
            )
            tm_recall_auth = recall_b is not None
            tm_capture_auth = capture_b is not None
            tm_provider_id = (
                recall_b.extension_id
                if recall_b is not None
                else capture_b.extension_id
                if capture_b is not None
                else None
            )
        except Exception:
            tm_recall_auth = False
            tm_capture_auth = False

    # 2. checkpoint_ratchet workflow + Git workspace availability
    ratchet_installed = False
    try:
        from .deep_research.catalog_entry import research_workflows_installed

        ratchet_installed = bool(research_workflows_installed())
    except Exception:
        ratchet_installed = False
    git_available = bool(resolved_workspace is not None and (resolved_workspace / ".git").exists())

    # 3. Stagnation selective reset & T_gated troubleshooting signal
    ops = _as_dict(configured.get("metaDecisionOperators"))
    stag_params = _as_dict(configured.get("stagnationParameters"))
    incumbent = _load_ratchet_incumbent(runtime_root, goal_id)
    stagnation_eval = _call_ts(
        "turn_driver.managed_operators.stagnation_refresh",
        {
            "enabled": ops.get("stagnationSelectiveReset") is True,
            "no_progress_turn_threshold": stag_params.get("noProgressTurnThreshold"),
            "max_failed_facts": stag_params.get("maxFailedFacts"),
            "recent_turns": list(record.get("recent_turns") or []),
            "last_refresh_after_turn_id": record.get("last_refresh_after_turn_id"),
            "incumbent_checkpoint": incumbent,
            "retry_or_repair": retry_or_repair,
        },
    )

    # 4. workerSessionRetrieval T_gated availability & authorization
    retrieval_available = local_reader
    retrieval_unavailable_reason: str | None = None if local_reader else "remote_sandbox_local_reader_unavailable"
    if "session_retrieval_provider_available" in daemon_caps:
        retrieval_available = bool(daemon_caps["session_retrieval_provider_available"]) and local_reader
        if not retrieval_available and isinstance(daemon_caps.get("session_retrieval_unavailable_reason"), str):
            retrieval_unavailable_reason = str(daemon_caps["session_retrieval_unavailable_reason"])

    retrieval_authorized = goal_instance_valid and workspace_authorized and local_reader
    retrieval_denial_reason: str | None = (
        None if local_reader else "remote_sandbox_local_retrieval_denied"
    )
    if daemon_caps.get("session_retrieval_authorized") is False:
        retrieval_authorized = False
        retrieval_denial_reason = str(
            daemon_caps.get("session_retrieval_denial_reason") or "session_retrieval_unauthorized"
        )

    gate_triggered = bool(stagnation_eval.get("troubleshooting_active"))
    gate_reason = (
        "consecutive_no_progress_stagnation"
        if stagnation_eval.get("stagnation_detected") is True
        else "cross_turn_troubleshooting"
        if gate_triggered
        else None
    )

    goal_profile = _as_dict(goal.get("execution_profile")) if isinstance(goal, Mapping) else {}
    goal_explicit_replan_cadence: int | str | None = None
    raw_goal_turns = goal_profile.get("replan_after_effective_turns")
    if isinstance(raw_goal_turns, int) and not isinstance(raw_goal_turns, bool) and raw_goal_turns >= 1:
        goal_explicit_replan_cadence = raw_goal_turns
    elif "replan_after_completed_todos" in goal_profile and goal_profile.get("replan_after_completed_todos") is not None:
        goal_explicit_replan_cadence = "completed_todos_override"

    caps: dict[str, Any] = {
        "goal_instance_valid": goal_instance_valid,
        "workspace_authorized": workspace_authorized,
        "permission_mode": resolved_perm,
        **(
            {"goal_explicit_replan_cadence": goal_explicit_replan_cadence}
            if goal_explicit_replan_cadence is not None
            else {}
        ),
        "session_retrieval_provider_available": retrieval_available,
        "session_retrieval_authorized": retrieval_authorized,
        "session_retrieval_gate_triggered": gate_triggered,
        "session_retrieval_gate_reason": gate_reason,
        **(
            {"session_retrieval_unavailable_reason": retrieval_unavailable_reason}
            if retrieval_unavailable_reason
            else {}
        ),
        **(
            {"session_retrieval_denial_reason": retrieval_denial_reason}
            if retrieval_denial_reason
            else {}
        ),
        "turn_memory_provider_installed": tm_installed,
        "turn_memory_recall_authorized": tm_recall_auth,
        "turn_memory_capture_authorized": tm_capture_auth,
        "turn_memory_provider_id": tm_provider_id,
        "ratchet_workflow_installed": ratchet_installed,
        "ratchet_workspace_git_available": git_available,
        "stagnation_consecutive_no_progress": stagnation_eval.get("consecutive_no_progress_turns", 0),
        "stagnation_reset_triggered": stagnation_eval.get("should_refresh_prefix") is True,
        "stagnation_refresh_summary": stagnation_eval.get("checkpoint_context_refresh"),
    }
    return caps, stagnation_eval


def _executor_identity_for_session(session: Mapping[str, Any], permission_mode: str) -> dict[str, Any]:
    return {
        "agent_id": session.get("agent_id"),
        "executor_endpoint_id": session.get("executor_endpoint_id") or session.get("agent_id"),
        "adapter_kind": session.get("adapter_kind"),
        "agent_model_id": session.get("agent_model_id"),
        "agent_reasoning_effort": session.get("agent_reasoning_effort"),
        "agent_service_tier": session.get("agent_service_tier"),
        "permission_mode": permission_mode,
    }


def _session_identity(session: Mapping[str, Any], goal_instance_id: Any) -> dict[str, Any]:
    return {
        "session_id": session.get("session_id"),
        "goal_id": session.get("goal_id"),
        "goal_instance_id": goal_instance_id,
        "managed_agent_id": session.get("managed_agent_id"),
    }


def inspect_session_managed_operators(
    *,
    store: Any,
    registry_path: Path | None,
    runtime_root: Path | None,
    session_id: str,
    daemon_capabilities: Mapping[str, Any] | None = None,
    include_catalog: bool = True,
) -> dict[str, Any]:
    """Read back `configured`, `pending_next_turn`, `effective`, and `launch_fingerprint`."""
    session = store.load_session(session_id)
    if session is None or session.get("status") == "closed":
        raise KeyError("chat session was not found")
    goal, goal_policy, instance_valid, workspace_path = _resolve_goal_and_identity(
        registry_path=registry_path,
        session=session,
    )
    current_instance_id = goal.get("goal_instance_id") if goal is not None else session.get("goal_instance_id")
    session_dir = store._session_dir(session_id)
    record = read_session_managed_operator_record(
        session_dir,
        session,
        current_goal_instance_id=current_instance_id,
    )
    configured = _call_ts(
        "turn_driver.managed_operators.resolve",
        {
            "goal_policy": goal_policy,
            **(
                {"session_override": record["session_override"]}
                if record.get("session_override") is not None
                else {}
            ),
        },
    )
    caps, _ = collect_managed_operator_dispatch_capabilities(
        registry_path=registry_path,
        runtime_root=runtime_root,
        session=session,
        goal=goal,
        goal_instance_valid=instance_valid,
        workspace_path=workspace_path,
        record=record,
        configured=configured,
        daemon_capabilities=daemon_capabilities,
    )
    explicitly_configured = bool(
        record.get("explicitly_configured")
        or ("managed_operators" in goal_policy and goal_policy.get("managed_operators") is not None)
    )
    evaluated = _call_ts(
        "turn_driver.managed_operators.evaluate_effective",
        {
            "configured": configured,
            "explicitly_configured": explicitly_configured,
            "active_turn_id": session.get("active_turn_id"),
            "adopted_snapshot": record.get("adopted_snapshot"),
            "capabilities": caps,
            "overlay_live_capabilities": daemon_capabilities is not None or not session.get("active_turn_id"),
            "session_identity": _session_identity(session, current_instance_id),
            "executor_identity": _executor_identity_for_session(session, str(caps["permission_mode"])),
        },
    )
    out: dict[str, Any] = {
        "ok": True,
        "schema_version": "loopx_managed_operator_readback_v0",
        "scope": "session",
        "session_id": session_id,
        "goal_id": session.get("goal_id"),
        "managed_agent_id": session.get("managed_agent_id"),
        "goal_instance_id": current_instance_id,
        "active_turn_id": session.get("active_turn_id"),
        "state": evaluated["state"],
        "configured": evaluated["configured"],
        "pending_next_turn": evaluated["pending_next_turn"],
        "effective": evaluated["effective"],
        "launch_fingerprint": evaluated["launch_fingerprint"],
    }
    if include_catalog:
        out["catalog"] = managed_operator_catalog()
    return out


def inspect_session_launch_fingerprint(
    *,
    store: Any,
    registry_path: Path | None,
    runtime_root: Path | None,
    session_id: str,
    daemon_capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Read back the effective launch fingerprint and `configured`/`pending_next_turn`/`effective` breakdown."""
    inspected = inspect_session_managed_operators(
        store=store,
        registry_path=registry_path,
        runtime_root=runtime_root,
        session_id=session_id,
        daemon_capabilities=daemon_capabilities,
        include_catalog=False,
    )
    fp_obj = _as_dict(inspected.get("launch_fingerprint"))
    return {
        "ok": True,
        **fp_obj,
        "session_id": session_id,
        "goal_id": inspected["goal_id"],
        "managed_agent_id": inspected["managed_agent_id"],
        "goal_instance_id": inspected["goal_instance_id"],
        "active_turn_id": inspected["active_turn_id"],
        "configured": inspected["configured"],
        "pending_next_turn": inspected["pending_next_turn"],
        "effective": inspected["effective"],
    }


def configure_session_managed_operators(
    *,
    store: Any,
    registry_path: Path | None,
    runtime_root: Path | None,
    session_id: str,
    body: Mapping[str, Any],
    daemon_capabilities: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Save Managed Session operator toggles for hot-apply on the next Turn without Daemon restart."""
    session = store.load_session(session_id)
    if session is None or session.get("status") == "closed":
        raise KeyError("chat session was not found")
    goal, goal_policy, instance_valid, _workspace_path = _resolve_goal_and_identity(
        registry_path=registry_path,
        session=session,
    )
    if not instance_valid or goal is None:
        raise RuntimeError("The registered Agent's original managed conversation is unavailable.")

    patch, inherit_goal_default, dry_run = _extract_patch_fields(body)
    current_instance_id = goal.get("goal_instance_id")
    session_dir = store._session_dir(session_id)
    sidecar = _session_operator_sidecar_path(session_dir)
    lock_path = sidecar.with_suffix(".lock")

    with exclusive_file_lock(lock_path, operation="configure_session_managed_operators"):
        record = read_session_managed_operator_record(
            session_dir,
            session,
            current_goal_instance_id=current_instance_id,
        )
        if inherit_goal_default:
            resolved = _call_ts("turn_driver.managed_operators.resolve", {"goal_policy": goal_policy})
            next_override = None
            next_explicit = "managed_operators" in goal_policy and goal_policy.get("managed_operators") is not None
        else:
            resolved = _call_ts(
                "turn_driver.managed_operators.resolve",
                {
                    "goal_policy": goal_policy,
                    **(
                        {"session_override": record["session_override"]}
                        if record.get("session_override") is not None
                        else {}
                    ),
                    "patch": patch,
                    "patch_target": "session_override",
                },
            )
            next_override = _as_dict(resolved.get("persistable"))
            next_explicit = True

        if not dry_run:
            updated_record = {
                **record,
                "goal_instance_id": current_instance_id,
                "session_override": next_override,
                "last_configured": resolved,
                "explicitly_configured": next_explicit,
                "updated_at": _now_iso(),
            }
            _atomic_write_private_json(sidecar, updated_record)

    if dry_run:
        caps, _ = collect_managed_operator_dispatch_capabilities(
            registry_path=registry_path,
            runtime_root=runtime_root,
            session=session,
            goal=goal,
            goal_instance_valid=instance_valid,
            workspace_path=_workspace_path,
            record=record,
            configured=resolved,
            daemon_capabilities=daemon_capabilities,
        )
        evaluated = _call_ts(
            "turn_driver.managed_operators.evaluate_effective",
            {
                "configured": resolved,
                "explicitly_configured": next_explicit,
                "active_turn_id": session.get("active_turn_id"),
                "adopted_snapshot": record.get("adopted_snapshot"),
                "capabilities": caps,
                "overlay_live_capabilities": daemon_capabilities is not None or not session.get("active_turn_id"),
                "session_identity": _session_identity(session, current_instance_id),
                "executor_identity": _executor_identity_for_session(session, str(caps["permission_mode"])),
            },
        )
        return {
            "ok": True,
            "schema_version": "loopx_managed_operator_readback_v0",
            "scope": "session",
            "applied": False,
            "dry_run": True,
            "session_id": session_id,
            "goal_id": session.get("goal_id"),
            "managed_agent_id": session.get("managed_agent_id"),
            "goal_instance_id": current_instance_id,
            "active_turn_id": session.get("active_turn_id"),
            "state": evaluated["state"],
            "configured": evaluated["configured"],
            "pending_next_turn": evaluated["pending_next_turn"],
            "effective": evaluated["effective"],
            "launch_fingerprint": evaluated["launch_fingerprint"],
        }

    readback = inspect_session_managed_operators(
        store=store,
        registry_path=registry_path,
        runtime_root=runtime_root,
        session_id=session_id,
        daemon_capabilities=daemon_capabilities,
        include_catalog=False,
    )
    return {
        **readback,
        "applied": True,
        "dry_run": False,
    }


def rotate_managed_adapter_prefix(adapter: object) -> str | None:
    """Refresh a polluted native conversation prefix on stagnation selective reset."""
    inner_session = getattr(adapter, "session", None)
    if inner_session is not None and hasattr(inner_session, "context_generation"):
        new_gen = secrets.token_hex(12)
        inner_session.context_generation = new_gen
        if hasattr(inner_session, "_primed_turn_prompt_mode"):
            inner_session._primed_turn_prompt_mode = None
        return new_gen
    if hasattr(adapter, "context_generation"):
        try:
            new_gen = uuid.uuid4().hex
            setattr(adapter, "context_generation", new_gen)
            return new_gen
        except AttributeError:
            return None
    return None


def adopt_session_managed_operators_for_turn(
    *,
    store: Any,
    registry_path: Path | None,
    runtime_root: Path | None,
    session_id: str,
    turn_id: str,
    turn_instance_id: str,
    workspace_path: Path | None,
    permission_mode: str,
    local_reader: bool,
    retry_or_repair: bool = False,
    adapter: object | None = None,
) -> dict[str, Any] | None:
    """Hot-apply latest Goal + Session operator toggles at Managed Session Turn dispatch."""
    session = store.load_session(session_id)
    if (
        not isinstance(session, Mapping)
        or session.get("session_mode") != "managed_runtime"
        or not session.get("managed_agent_id")
    ):
        return None
    goal, goal_policy, instance_valid, reg_workspace = _resolve_goal_and_identity(
        registry_path=registry_path,
        session=session,
    )
    current_instance_id = goal.get("goal_instance_id") if goal is not None else session.get("goal_instance_id")
    effective_ws = workspace_path or reg_workspace
    session_dir = store._session_dir(session_id)
    sidecar = _session_operator_sidecar_path(session_dir)
    lock_path = sidecar.with_suffix(".lock")

    with exclusive_file_lock(lock_path, operation="adopt_session_managed_operators"):
        record = read_session_managed_operator_record(
            session_dir,
            session,
            current_goal_instance_id=current_instance_id,
        )
        configured = _call_ts(
            "turn_driver.managed_operators.resolve",
            {
                "goal_policy": goal_policy,
                **(
                    {"session_override": record["session_override"]}
                    if record.get("session_override") is not None
                    else {}
                ),
            },
        )
        has_goal_managed_policy = (
            "managed_operators" in goal_policy and goal_policy.get("managed_operators") is not None
        )
        explicitly_configured = bool(record.get("explicitly_configured") or has_goal_managed_policy)
        has_any_configured_or_prior = bool(
            configured.get("active") is True
            or explicitly_configured
            or record.get("adopted_snapshot") is not None
            or sidecar.is_file()
        )
        if not has_any_configured_or_prior:
            return None

        caps, stagnation_eval = collect_managed_operator_dispatch_capabilities(
            registry_path=registry_path,
            runtime_root=runtime_root,
            session=session,
            goal=goal,
            goal_instance_valid=instance_valid,
            workspace_path=effective_ws,
            record=record,
            configured=configured,
            permission_mode=permission_mode,
            local_reader=local_reader,
            retry_or_repair=retry_or_repair,
        )

        evaluated = _call_ts(
            "turn_driver.managed_operators.evaluate_effective",
            {
                "configured": configured,
                "explicitly_configured": explicitly_configured,
                "active_turn_id": turn_id,
                "adopted_snapshot": record.get("adopted_snapshot"),
                "capabilities": caps,
                "session_identity": _session_identity(session, current_instance_id),
                "executor_identity": _executor_identity_for_session(session, permission_mode),
                "adopt_for_turn": {
                    "turn_id": turn_id,
                    "turn_instance_id": turn_instance_id,
                    "adopted_at": _now_iso(),
                },
            },
        )
        effective = _as_dict(evaluated.get("effective"))
        meta_ops = _as_dict(effective.get("metaDecisionOperators"))
        stag_eff = _as_dict(meta_ops.get("stagnationSelectiveReset"))
        same_turn_reentry = (
            stag_eff.get("active") is True
            and record.get("last_refresh_for_turn_id") == turn_id
            and record.get("last_refresh_payload") is not None
        )
        prefix_rotated_generation: str | None = None
        next_refresh_anchor = record.get("last_refresh_after_turn_id")
        next_refresh_turn_id = record.get("last_refresh_for_turn_id")
        next_refresh_payload: dict[str, Any] | None = (
            _as_dict(record.get("last_refresh_payload")) or None
        )
        if same_turn_reentry:
            prefix_rotated_generation = record.get("last_refresh_generation")
        elif stag_eff.get("active") is True and stagnation_eval.get("should_refresh_prefix") is True:
            if adapter is not None:
                prefix_rotated_generation = rotate_managed_adapter_prefix(adapter)
            next_refresh_anchor = stagnation_eval.get("refresh_anchor_turn_id")
            next_refresh_turn_id = turn_id
            next_refresh_payload = _as_dict(stagnation_eval.get("checkpoint_context_refresh")) or None
        else:
            next_refresh_turn_id = None
            next_refresh_payload = None

        updated_record = {
            **record,
            "goal_instance_id": current_instance_id,
            "last_configured": configured,
            "adopted_snapshot": effective,
            "last_refresh_after_turn_id": next_refresh_anchor,
            "last_refresh_for_turn_id": next_refresh_turn_id,
            "last_refresh_generation": prefix_rotated_generation if next_refresh_turn_id else None,
            "last_refresh_payload": next_refresh_payload,
            "updated_at": _now_iso(),
        }
        _atomic_write_private_json(sidecar, updated_record)

    auto_fold_eff = _as_dict(effective.get("autoFold"))
    ratchet_eff = _as_dict(meta_ops.get("ratchetGate"))
    tm_eff = _as_dict(meta_ops.get("turnMemory"))
    retrieval_eff = _as_dict(meta_ops.get("sessionRetrievalGated"))
    stride_eff = _as_dict(meta_ops.get("stride"))

    fold_active = auto_fold_eff.get("active") is True
    ratchet_active = ratchet_eff.get("active") is True

    goal_research = (
        _as_dict(_as_dict(goal_policy.get("turn_execution")).get("research_mode"))
        or _as_dict(goal_policy.get("research_mode"))
    )
    research_mode_json: dict[str, Any] | None = None
    if ratchet_active:
        default_profile = {
            "metric": "verified_turn_pass",
            "unit": "pass_ratio",
            "higher_is_better": True,
            "comparison_scope": "goal:managed_ratchet_gate",
            "input_revision": "goal_baseline_v0",
            "evaluation_ref": "validator:independent_task_check",
        }
        research_mode_json = {
            "settle_trigger": "validated_progress_or_completion",
            "fork_on_verification_failure": True,
            "fork_on_incumbent_regression": True,
            **goal_research,
            **(
                {}
                if goal_research.get("profiles_path") or goal_research.get("authoritative")
                else {"authoritative": default_profile}
            ),
            "enabled": True,
        }

    refresh_payload = (
        next_refresh_payload
        if stag_eff.get("active") is True and next_refresh_payload is not None
        else None
    )
    retrieval_gated_active = (
        retrieval_eff.get("active") is True and retrieval_eff.get("gateTriggered") is True
    )

    return {
        "readback": evaluated,
        "effective": effective,
        "launch_fingerprint": _as_dict(evaluated.get("launch_fingerprint")),
        "fold_mode": "high_watermark" if fold_active else "off",
        "semantic_unit_fold_json": (
            _as_dict(auto_fold_eff.get("semanticUnitFold")) if fold_active else None
        ),
        "research_mode": ratchet_active,
        "research_mode_json": research_mode_json,
        "turn_memory_enabled": tm_eff.get("active") is True,
        "stride": {
            "explicit": bool(
                record.get("explicitly_configured")
                or record.get("session_override") is not None
                or ("managed_operators" in goal_policy and goal_policy.get("managed_operators") is not None)
            ),
            "active": stride_eff.get("active") is True,
            "replan_cadence_count": stride_eff.get("replanCadenceCount"),
            "yardstick_enabled": stride_eff.get("yardstickEnabled") is True,
        },
        "prefix_rotated_generation": prefix_rotated_generation,
        "checkpoint_context_refresh": refresh_payload,
        "session_retrieval_gated_triggered": retrieval_gated_active,
        "session_retrieval_gate_reason": retrieval_eff.get("gateReason") if retrieval_gated_active else None,
    }


def record_session_managed_turn_outcome(
    *,
    store: Any,
    registry_path: Path | None,
    session_id: str,
    turn_id: str,
    turn_instance_id: str,
    result: Mapping[str, Any],
) -> None:
    """Append bounded, public-safe turn outcome for stagnation & T_gated detection."""
    session = store.load_session(session_id)
    if (
        not isinstance(session, Mapping)
        or session.get("session_mode") != "managed_runtime"
        or not session.get("managed_agent_id")
    ):
        return
    goal, goal_policy, _valid, _ws = _resolve_goal_and_identity(
        registry_path=registry_path,
        session=session,
    )
    current_instance_id = goal.get("goal_instance_id") if goal is not None else session.get("goal_instance_id")
    session_dir = store._session_dir(session_id)
    sidecar = _session_operator_sidecar_path(session_dir)
    has_goal_policy = "managed_operators" in goal_policy and goal_policy.get("managed_operators") is not None
    if not sidecar.is_file() and not has_goal_policy:
        return

    lock_path = sidecar.with_suffix(".lock")
    with exclusive_file_lock(lock_path, operation="record_session_managed_turn_outcome"):
        record = read_session_managed_operator_record(
            session_dir,
            session,
            current_goal_instance_id=current_instance_id,
        )
        host_res = _as_dict(result.get("host_result"))
        validation = _as_dict(result.get("validation"))
        route = _as_dict(result.get("route"))
        selected_todo = _as_dict(route.get("selected_todo"))
        receipt = _as_dict(result.get("receipt"))
        lineage = _as_dict(receipt.get("lineage"))
        todo_id = str(
            result.get("todo_id")
            or lineage.get("todo_id")
            or selected_todo.get("todo_id")
            or route.get("selected_todo_id")
            or ""
        ).strip() or None
        result_kind = str(
            result.get("result_kind")
            or host_res.get("result_kind")
            or result.get("status")
            or ""
        ).strip()
        delivery_outcome = str(
            result.get("delivery_outcome")
            or host_res.get("delivery_outcome")
            or ""
        ).strip() or None
        validation_passed = validation.get("status") != "failed" and result_kind != "validation_failed"
        summary = _sanitize_public_summary(
            host_res.get("summary") or validation.get("summary") or result.get("summary") or ""
        )
        recent = [
            row for row in (record.get("recent_turns") or [])
            if isinstance(row, Mapping) and row.get("turn_id") != turn_id
        ]
        recent.append({
            "turn_id": turn_id,
            "turn_instance_id": turn_instance_id,
            "todo_id": todo_id,
            "result_kind": result_kind,
            "delivery_outcome": delivery_outcome,
            "validation_passed": validation_passed,
            "summary": summary,
            "recorded_at": _now_iso(),
        })
        updated_record = {
            **record,
            "goal_instance_id": current_instance_id,
            "recent_turns": recent[-_MAX_RECENT_TURNS:],
            "updated_at": _now_iso(),
        }
        _atomic_write_private_json(sidecar, updated_record)


def managed_operator_public_session_summary(
    session_dir: Path,
    payload: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Fast sidecar projection for `ChatStore.public_session` when session operators exist."""
    if payload.get("session_mode") != "managed_runtime" or payload.get("managed_agent_id") is None:
        return None
    sidecar = _session_operator_sidecar_path(session_dir)
    if not sidecar.is_file():
        return None
    record = read_session_managed_operator_record(
        session_dir,
        payload,
        current_goal_instance_id=payload.get("goal_instance_id"),
    )
    if (
        not record.get("explicitly_configured")
        and record.get("adopted_snapshot") is None
        and record.get("session_override") is None
    ):
        return None
    if record.get("session_override") is not None:
        configured = _call_ts(
            "turn_driver.managed_operators.resolve",
            {"session_override": record["session_override"]},
        )
    elif isinstance(record.get("last_configured"), Mapping) and record["last_configured"]:
        configured = dict(record["last_configured"])
    else:
        configured = _call_ts("turn_driver.managed_operators.resolve", {})
    evaluated = _call_ts(
        "turn_driver.managed_operators.evaluate_effective",
        {
            "configured": configured,
            "explicitly_configured": bool(
                record.get("explicitly_configured") or configured.get("source") != "default"
            ),
            "active_turn_id": payload.get("active_turn_id"),
            "adopted_snapshot": record.get("adopted_snapshot"),
            "session_identity": _session_identity(payload, payload.get("goal_instance_id")),
        },
    )
    adopted = _as_dict(record.get("adopted_snapshot")) or None
    return {
        "schema_version": "loopx_managed_operator_session_summary_v0",
        "state": evaluated.get("state"),
        "preset": configured.get("preset"),
        "autoFold": configured.get("autoFold"),
        "metaDecisionOperators": configured.get("metaDecisionOperators"),
        "configured_fingerprint": configured.get("configured_fingerprint"),
        "effective_fingerprint": adopted.get("effective_fingerprint") if adopted else None,
        "launch_fingerprint": adopted.get("launch_fingerprint") if adopted else None,
        "adopted_turn_id": adopted.get("adopted_turn_id") if adopted else None,
    }


def managed_operator_turn_context_registration(
    managed_operator_context: Mapping[str, Any] | None,
) -> TurnContextHookRegistration | None:
    """Register bounded Turn context hook for `checkpoint_context_refresh` and `T_gated` retrieval."""
    if not isinstance(managed_operator_context, Mapping):
        return None
    refresh = _as_dict(managed_operator_context.get("checkpoint_context_refresh")) or None
    retrieval_gated = managed_operator_context.get("session_retrieval_gated_triggered") is True
    gate_reason = managed_operator_context.get("session_retrieval_gate_reason")
    effective = _as_dict(managed_operator_context.get("effective"))
    launch_fp = _as_dict(managed_operator_context.get("launch_fingerprint"))

    if not refresh and not retrieval_gated and not effective.get("adopted"):
        return None

    def produce() -> Mapping[str, Any]:
        readback_slot: dict[str, Any] = {
            "effective_fingerprint": effective.get("effective_fingerprint"),
            "launch_fingerprint": launch_fp.get("launch_fingerprint"),
            "auto_fold_mode": _as_dict(effective.get("autoFold")).get("effectiveMode"),
            "checkpoint_context_refresh_triggered": refresh is not None,
            "session_retrieval_gated_triggered": retrieval_gated,
            "degraded_operators": list(effective.get("degraded_operators") or []),
        }
        context_fields: dict[str, Any] = {}
        instructions: list[str] = []
        if refresh is not None:
            context_fields["checkpoint_context_refresh"] = refresh
            instructions.append(
                "Stagnation selective reset (`checkpoint_context_refresh`) refreshed the prior conversation prefix: "
                "anchor on `checkpoint_context_refresh.preserved_best_artifact` and avoid repeating "
                "`checkpoint_context_refresh.failed_facts`."
            )
        if retrieval_gated:
            context_fields["session_retrieval_gated"] = {
                "mode": "t_gated",
                "trigger_reason": gate_reason or "cross_turn_troubleshooting",
                "advisory_only": True,
            }
            instructions.append(
                "On-demand historical session retrieval (`T_gated`) is armed for troubleshooting: "
                "use `loopx-context session locate` (and `--execute` with the returned binding ref for "
                "`timeline`, `search`, or `read_slice`) only within your authorized Goal scope."
            )
        return {
            "readback": {"managed_operators": readback_slot},
            "context_fields": context_fields,
            "instructions": instructions,
            "result_fields": {},
        }

    return TurnContextHookRegistration(
        hook_id=MANAGED_OPERATOR_HOOK_ID,
        capability_id=MANAGED_OPERATOR_CAPABILITY_ID,
        readback_slots=("managed_operators",),
        producer=produce,
        max_result_bytes=8192,
    )
