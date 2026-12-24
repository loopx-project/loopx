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


def _slice_user_todos_counts(raw: object) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    return {
        key: raw[key]
        for key in ("open", "open_count")
        if key in raw
    }


def _slice_supervisor_attention_queue(raw: object) -> object:
    if not isinstance(raw, Mapping):
        return raw
    raw_items = raw.get("items")
    if not isinstance(raw_items, (list, tuple)):
        return dict(raw)
    projected_items: list[object] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            projected_items.append(item)
            continue
        projected: dict[str, Any] = {
            key: item[key]
            for key in ("goal_id", "status", "waiting_on", "severity", "recommended_action")
            if key in item
        }
        user_todos = _slice_user_todos_counts(item.get("user_todos"))
        if user_todos is not None:
            projected["user_todos"] = user_todos
        raw_asset = item.get("project_asset")
        if isinstance(raw_asset, Mapping):
            asset_user_todos = _slice_user_todos_counts(raw_asset.get("user_todos"))
            if asset_user_todos is not None:
                projected["project_asset"] = {"user_todos": asset_user_todos}
        projected_items.append(projected)
    return {"items": projected_items}


def _status_slice(status_payload: Mapping[str, Any]) -> dict[str, Any]:
    sliced = {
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
    if "attention_queue" in sliced:
        sliced["attention_queue"] = _slice_supervisor_attention_queue(sliced["attention_queue"])
    return sliced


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
    if isinstance(goal, Mapping):
        coordination = goal.get("coordination")
        if isinstance(coordination, Mapping):
            goal_value: Any = {
                "coordination": {
                    key: coordination[key]
                    for key in ("supervisor", "registered_agents")
                    if key in coordination
                }
            }
        elif "coordination" in goal:
            goal_value = {"coordination": coordination}
        else:
            goal_value = {}
    else:
        goal_value = goal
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
            status_payload=_status_slice(status_payload),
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
        status_payload=_status_slice(status_payload), latest_runs=[*recent, *latest_runs],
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
