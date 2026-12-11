"""Python facade for TypeScript-owned peer supervisor policy."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
import json
from pathlib import Path
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

PEER_SUPERVISOR_SCHEMA_VERSION = "peer_supervisor_v0"
SUPERVISOR_CONTRACT_SCHEMA_VERSION = "peer_supervisor_contract_v0"
SUPERVISOR_DECISION_SCHEMA_VERSION = "supervisor_decision_v0"
SUPERVISOR_OBSERVATION_SCHEMA_VERSION = "supervisor_observation_v0"
SUPERVISED_PEER_ALERTS_SCHEMA_VERSION = "supervised_peer_alerts_v0"
MAX_SUPERVISED_PEER_ALERTS = 3
SUPERVISED_PEER_CONSECUTIVE_FAILURE_THRESHOLD = 2


class SupervisorDecisionKind(str, Enum):
    OBSERVE = "observe"
    INJECT = "inject"
    HANDOFF = "handoff"
    DISCARD = "discard"


HOST_CAPABILITIES_BY_DECISION = {
    SupervisorDecisionKind.OBSERVE.value: [],
    SupervisorDecisionKind.INJECT.value: ["session_message_injection"],
    SupervisorDecisionKind.HANDOFF.value: [
        "session_state_fork",
        "workspace_state_transfer",
    ],
    SupervisorDecisionKind.DISCARD.value: ["session_termination"],
}


def _call_policy(operation: str, **params: object) -> dict[str, Any]:
    try:
        result = effect_runtime_result("agent.supervisor.policy", {"operation": operation, **params})
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agent.supervisor.policy returned invalid payload")
    return dict(result)


def _status_slice(status_payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: status_payload[key]
        for key in (
            "ok",
            "attention_queue",
            "agent_management_projection",
            "contract_errors_total_count",
            "contract_errors",
            "contract_warnings_total_count",
            "contract_warnings",
        )
        if key in status_payload
    }


def normalize_peer_supervisor(
    raw: Any,
    *,
    registered_agents: list[str] | tuple[str, ...],
) -> dict[str, Any] | None:
    raw_value = dict(raw) if isinstance(raw, Mapping) else raw
    result = _call_policy(
        "normalize_peer_supervisor",
        raw=raw_value,
        registered_agents=list(registered_agents),
    ).get("result")
    return dict(result) if isinstance(result, Mapping) else None


def peer_supervisor_for_goal(goal: Mapping[str, Any] | None) -> dict[str, Any] | None:
    goal_value = dict(goal) if isinstance(goal, Mapping) else goal
    result = _call_policy("peer_supervisor_for_goal", goal=goal_value).get("result")
    return dict(result) if isinstance(result, Mapping) else None


def build_peer_supervisor_contract(
    *,
    goal_id: str,
    supervisor: Mapping[str, Any],
) -> dict[str, Any]:
    return dict(
        _call_policy(
            "build_peer_supervisor_contract",
            goal_id=goal_id,
            supervisor=dict(supervisor),
        )["result"]
    )


def build_supervisor_observation_packet(
    *,
    goal_id: str,
    supervisor: Mapping[str, Any],
    status_payload: Mapping[str, Any],
    evidence_logs: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Build one read-only public-safe supervisor input over existing projections."""

    return dict(
        _call_policy(
            "build_supervisor_observation_packet",
            goal_id=goal_id,
            supervisor=dict(supervisor),
            status_payload=_status_slice(status_payload),
            evidence_logs={str(k): dict(v) for k, v in evidence_logs.items()},
        )["result"]
    )


def _recent_peer_turn_journal_runs(status_payload: Mapping[str, Any], goal_id: str) -> list[dict[str, Any]]:
    turns_dir = (Path(raw).expanduser() / "goals" / goal_id / "turns") if (raw := str(status_payload.get("runtime_root") or "").strip()) and goal_id else None
    if turns_dir is None or not turns_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(turns_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:12]:
        try:
            mtime_ms = int(path.stat().st_mtime * 1000)
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        receipt = doc.get("receipt") if isinstance(doc, Mapping) and isinstance(doc.get("receipt"), Mapping) else {}
        lineage = receipt.get("lineage") if isinstance(receipt.get("lineage"), Mapping) else None
        agent_id = lineage.get("agent_id") if isinstance(lineage, Mapping) else None
        if isinstance(doc, Mapping) and doc.get("status") != "in_progress" and isinstance(agent_id, str) and agent_id.strip():
            rows.append({"agent_id": agent_id.strip(), "status": doc.get("status"), "result_kind": doc.get("result_kind"), "turn_key": doc.get("turn_key") or receipt.get("turn_key"), "settlement_effect_id": receipt.get("settlement_effect_id"), "_source": "turn_journal", "_recorded_at_ms": mtime_ms})
    return rows


def project_supervised_peer_alerts(
    *, goal: Mapping[str, Any] | None, current_agent_id: str | None,
    status_payload: Mapping[str, Any], latest_runs: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> dict[str, Any] | None:
    """Project O(1)-bounded health alerts for supervised peers of the current supervisor."""
    supervisor = peer_supervisor_for_goal(goal) if current_agent_id else None
    if not isinstance(supervisor, Mapping):
        return None
    goal_id = str((goal or {}).get("id") or "").strip() if isinstance(goal, Mapping) else ""
    durable = [dict(r) for r in latest_runs if isinstance(r, Mapping)]
    raw_rt = str(status_payload.get("runtime_root") or "").strip()
    db_mtimes = [int(p.stat().st_mtime * 1000) for p in (Path(raw_rt).expanduser() / "authority" / "sqlite-v0").glob("*.sqlite")] if raw_rt and (Path(raw_rt).expanduser() / "authority" / "sqlite-v0").is_dir() else []
    if durable and db_mtimes:
        durable[0].setdefault("_authority_mtime_ms", max(db_mtimes))
    combined = [*_recent_peer_turn_journal_runs(status_payload, goal_id), *durable]
    result = _call_policy("project_supervised_peer_alerts", supervisor=dict(supervisor), current_agent_id=str(current_agent_id), status_payload=_status_slice(status_payload), latest_runs=combined).get("result")
    return dict(result) if isinstance(result, Mapping) else None


def normalize_supervisor_decision(
    raw: Mapping[str, Any],
    *,
    supervisor: Mapping[str, Any],
) -> dict[str, Any]:
    raw_value = dict(raw) if isinstance(raw, Mapping) else raw
    return dict(
        _call_policy(
            "normalize_supervisor_decision",
            raw=raw_value,
            supervisor=dict(supervisor),
        )["result"]
    )


def build_supervisor_prompt(
    *,
    goal_id: str,
    active_state: str,
    supervisor: Mapping[str, Any],
    cli_bin: str = "loopx",
) -> dict[str, Any]:
    return dict(
        _call_policy(
            "build_supervisor_prompt",
            goal_id=goal_id,
            active_state=active_state,
            supervisor=dict(supervisor),
            cli_bin=cli_bin,
        )["result"]
    )


def render_supervisor_observation_markdown(payload: dict[str, Any]) -> str:
    return str(_call_policy("render_supervisor_observation_markdown", payload=dict(payload))["markdown"])


def render_supervisor_prompt_markdown(payload: dict[str, Any]) -> str:
    return str(_call_policy("render_supervisor_prompt_markdown", payload=dict(payload))["markdown"])
