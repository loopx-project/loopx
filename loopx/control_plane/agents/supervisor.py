"""Python facade for TypeScript-owned peer supervisor policy."""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
import json
from pathlib import Path
from typing import Any

from ...paths import validate_goal_id_path_segment
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..todos.text import normalize_todo_claimed_by

PEER_SUPERVISOR_SCHEMA_VERSION = "peer_supervisor_v0"
SUPERVISOR_CONTRACT_SCHEMA_VERSION = "peer_supervisor_contract_v0"
SUPERVISOR_DECISION_SCHEMA_VERSION = "supervisor_decision_v0"
SUPERVISOR_OBSERVATION_SCHEMA_VERSION = "supervisor_observation_v0"
SUPERVISED_PEER_ALERTS_SCHEMA_VERSION = "supervised_peer_alerts_v0"
MAX_SUPERVISED_PEER_ALERTS = 3
_JOURNALS_PER_PEER = 12
_PEER_ALERT_RUN_KEYS: tuple[str, ...] = (
    "agent_id",
    "classification",
    "result_kind",
    "delivery_outcome",
    "status",
    "turn_key",
    "settlement_effect_id",
    "_source",
    "_recorded_at_ms",
    "generated_at",
    "recorded_at",
    "updated_at",
    "completed_at",
    "timestamp",
)
_ATTENTION_GOAL_SCALAR_KEYS: tuple[str, ...] = (
    "goal_id",
    "status",
    "waiting_on",
    "severity",
    "recommended_action",
)
_USER_TODO_COUNT_KEYS: tuple[str, ...] = ("open", "open_count")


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


def _slice_user_todo_counts(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    return {key: raw[key] for key in _USER_TODO_COUNT_KEYS if key in raw}


def _slice_attention_queue(
    attention_queue: object,
    *,
    goal_id: str | None,
) -> dict[str, Any] | None:
    if not isinstance(attention_queue, Mapping):
        return None
    raw_items = attention_queue.get("items")
    if not isinstance(raw_items, (list, tuple)):
        return {}
    sliced_items: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        if goal_id is not None and str(item.get("goal_id") or "") != goal_id:
            continue
        row: dict[str, Any] = {
            key: item[key] for key in _ATTENTION_GOAL_SCALAR_KEYS if key in item
        }
        project_asset = item.get("project_asset")
        if isinstance(project_asset, Mapping):
            user_todos = _slice_user_todo_counts(project_asset.get("user_todos"))
            if user_todos is not None:
                row["project_asset"] = {"user_todos": user_todos}
        top_user_todos = _slice_user_todo_counts(item.get("user_todos"))
        if top_user_todos is not None:
            row["user_todos"] = top_user_todos
        sliced_items.append(row)
        if goal_id is not None:
            break
    return {"items": sliced_items}


def _status_slice(
    status_payload: Mapping[str, Any],
    *,
    goal_id: str | None = None,
) -> dict[str, Any]:
    sliced: dict[str, Any] = {
        key: status_payload[key]
        for key in (
            "ok",
            "agent_management_projection",
            "contract_errors_total_count",
            "contract_errors",
            "contract_warnings_total_count",
            "contract_warnings",
        )
        if key in status_payload
    }
    if "attention_queue" in status_payload:
        attention = _slice_attention_queue(status_payload.get("attention_queue"), goal_id=goal_id)
        if attention is not None:
            sliced["attention_queue"] = attention
    return sliced


def _peer_alert_status_slice(status_payload: Mapping[str, Any]) -> dict[str, Any]:
    projection = status_payload.get("agent_management_projection")
    if not isinstance(projection, Mapping):
        return {}
    agents = projection.get("agents")
    if not isinstance(agents, (list, tuple)):
        return {"agent_management_projection": {}}
    compact_agents = [
        {
            key: item[key]
            for key in ("agent_id", "stale_claim_hint")
            if key in item
        }
        for item in agents
        if isinstance(item, Mapping)
    ]
    return {"agent_management_projection": {"agents": compact_agents}}


def _peer_alert_runs_slice(
    runs: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    supervised_agents: list[str] | tuple[str, ...],
) -> list[dict[str, Any]]:
    allowed = {
        normalized
        for agent in supervised_agents
        if (normalized := normalize_todo_claimed_by(agent))
    }
    if not allowed:
        return []
    sliced: list[dict[str, Any]] = []
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        if normalize_todo_claimed_by(run.get("agent_id")) not in allowed:
            continue
        sliced.append({key: run[key] for key in _PEER_ALERT_RUN_KEYS if key in run})
    return sliced


def _goal_coordination_slice(goal: Mapping[str, Any] | None) -> Any:
    if not isinstance(goal, Mapping):
        return goal
    coordination = goal.get("coordination")
    if not isinstance(coordination, Mapping):
        return {}
    return {
        "coordination": {
            key: coordination[key]
            for key in ("supervisor", "registered_agents")
            if key in coordination
        }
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
    goal_value = _goal_coordination_slice(goal)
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
    peer_offset: int = 0,
    peer_order_digest: str | None = None,
) -> dict[str, Any]:
    """Build one read-only public-safe supervisor input over existing projections."""

    if isinstance(peer_offset, bool) or not isinstance(peer_offset, int) or peer_offset < 0:
        raise ValueError("peer_offset must be a non-negative integer")
    return dict(
        _call_policy(
            "build_supervisor_observation_packet",
            goal_id=goal_id,
            supervisor=dict(supervisor),
            status_payload=_status_slice(status_payload, goal_id=goal_id),
            evidence_logs={str(k): dict(v) for k, v in evidence_logs.items()},
            peer_offset=peer_offset,
            peer_order_digest=peer_order_digest,
        )["result"]
    )


def _recent_peer_turn_journal_runs(root: Path, goal_id: str, peers: list[str]) -> list[dict[str, Any]]:
    """Read each supervised identity's own window before the policy merges durable outcomes."""
    turns = root / "goals" / validate_goal_id_path_segment(goal_id) / "turns"
    snapshots = []
    for path in turns.glob("*.json"):
        try:
            if not path.is_symlink():
                snapshots.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    remaining = dict.fromkeys(peers, _JOURNALS_PER_PEER)
    rows = []
    for stamp, path in sorted(snapshots, reverse=True):
        if not remaining:
            break
        try:
            doc = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or doc.get("status") not in ("failed", "committed", "scheduler_action_required"):
            continue
        receipt = doc.get("receipt")
        lineage = receipt.get("lineage") if isinstance(receipt, dict) else None
        if not isinstance(lineage, dict) or lineage.get("goal_id") != goal_id:
            continue
        peer = normalize_todo_claimed_by(lineage.get("agent_id"))
        if not peer or peer not in remaining:
            continue
        rows.append({
            "agent_id": peer, "status": doc.get("status"), "result_kind": doc.get("result_kind"),
            "turn_key": doc.get("turn_key") or receipt.get("turn_key"),
            "settlement_effect_id": receipt.get("settlement_effect_id"),
            "_source": "turn_journal", "_recorded_at_ms": stamp // 1_000_000,
        })
        remaining[peer] -= 1
        if not remaining[peer]:
            del remaining[peer]
    return rows


def project_supervised_peer_alerts(
    *, goal: Mapping[str, Any] | None, current_agent_id: str | None,
    status_payload: Mapping[str, Any], latest_runs: list[dict[str, Any]] | tuple[dict[str, Any], ...],
) -> dict[str, Any] | None:
    """Only the configured supervisor needs peer I/O."""
    supervisor = peer_supervisor_for_goal(goal) if current_agent_id else None
    if not supervisor or normalize_todo_claimed_by(current_agent_id) != supervisor["agent_id"]:
        return None
    goal_id = str((goal or {}).get("id") or "").strip()
    raw_root = str(status_payload.get("runtime_root") or "").strip()
    recent = _recent_peer_turn_journal_runs(
        Path(raw_root).expanduser(), goal_id, supervisor["supervised_agents"],
    ) if raw_root and goal_id else []
    result = _call_policy(
        "project_supervised_peer_alerts", supervisor=supervisor, current_agent_id=current_agent_id,
        status_payload=_peer_alert_status_slice(status_payload),
        latest_runs=_peer_alert_runs_slice([*recent, *latest_runs], supervisor["supervised_agents"]),
    ).get("result")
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
