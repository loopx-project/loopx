"""Python facade for TypeScript-owned peer supervisor policy."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from enum import Enum
import json
import os
from pathlib import Path
import re
from threading import Lock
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
_TERMINAL_JOURNAL_STATUSES = frozenset({"failed", "committed", "scheduler_action_required"})
_JOURNAL_SUMMARY_CACHE_MAX_ENTRIES = 16_384
_JOURNAL_FAST_PARSE_MIN_BYTES = 16_384
_JOURNAL_HEAD_WINDOW_BYTES = 512
_JOURNAL_TAIL_WINDOW_BYTES = 16_384
_CANONICAL_JOURNAL_HEAD_RE = re.compile(
    rb'^\{\r?\n'
    rb'  "schema_version": "loopx_turn_journal_v0",\r?\n'
    rb'  "turn_key": "([^"\\]*)",\r?\n'
    rb'  "goal_id": "([^"\\]*)",\r?\n'
    rb'  "status": "([^"\\]+)",\r?\n'
)
_TOP_LEVEL_RESULT_KIND_MARKER = b'\n  "result_kind": '
_TOP_LEVEL_RECEIPT_MARKER = b'\n  "receipt": {'
_FAST_PARSE_FALLBACK = object()
_JSON_DECODER = json.JSONDecoder()
_JOURNAL_SUMMARY_CACHE_LOCK = Lock()
_JOURNAL_SUMMARY_CACHE: OrderedDict[tuple[str, int, int], dict[str, Any] | None] = OrderedDict()


def clear_turn_journal_summary_cache() -> None:
    """Clear the bounded in-process turn-journal summary cache (primarily for tests)."""
    with _JOURNAL_SUMMARY_CACHE_LOCK:
        _JOURNAL_SUMMARY_CACHE.clear()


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


def _try_parse_large_canonical_journal(fh: Any, file_size: int) -> Any:
    """Read only header/tail windows of large canonical turn journals; fall back on any mismatch."""
    head = fh.read(_JOURNAL_HEAD_WINDOW_BYTES)
    header_match = _CANONICAL_JOURNAL_HEAD_RE.match(head)
    if header_match is None:
        return _FAST_PARSE_FALLBACK
    top_turn_key_b, _top_goal_b, status_b = header_match.groups()
    try:
        top_turn_key = top_turn_key_b.decode("utf-8")
        status = status_b.decode("utf-8")
    except UnicodeDecodeError:
        return _FAST_PARSE_FALLBACK
    if status not in _TERMINAL_JOURNAL_STATUSES:
        fh.seek(max(0, file_size - 16))
        if fh.read(16).rstrip().endswith(b"}"):
            return None
        return _FAST_PARSE_FALLBACK
    tail_offset = max(0, file_size - _JOURNAL_TAIL_WINDOW_BYTES)
    fh.seek(tail_offset)
    tail = fh.read(file_size - tail_offset)
    receipt_pos = tail.rfind(_TOP_LEVEL_RECEIPT_MARKER)
    if receipt_pos < 0:
        return _FAST_PARSE_FALLBACK
    try:
        receipt_text = tail[receipt_pos + len(_TOP_LEVEL_RECEIPT_MARKER) - 1 :].decode("utf-8")
        receipt, end_idx = _JSON_DECODER.raw_decode(receipt_text)
    except (UnicodeDecodeError, ValueError):
        return _FAST_PARSE_FALLBACK
    if not isinstance(receipt, dict):
        return _FAST_PARSE_FALLBACK
    tail_after = receipt_text[end_idx:].strip()
    if tail_after == "}":
        after_receipt: dict[str, Any] = {}
    elif tail_after.startswith(","):
        try:
            parsed_after = json.loads("{" + tail_after[1:])
        except ValueError:
            return _FAST_PARSE_FALLBACK
        if not isinstance(parsed_after, dict):
            return _FAST_PARSE_FALLBACK
        after_receipt = parsed_after
    else:
        return _FAST_PARSE_FALLBACK
    lineage = receipt.get("lineage")
    if not isinstance(lineage, dict):
        return None
    goal_id = lineage.get("goal_id")
    peer = normalize_todo_claimed_by(lineage.get("agent_id"))
    if not isinstance(goal_id, str) or not goal_id or not peer:
        return None
    if "result_kind" in after_receipt:
        result_kind = after_receipt["result_kind"]
    else:
        rk_pos = tail.rfind(_TOP_LEVEL_RESULT_KIND_MARKER, 0, receipt_pos)
        if rk_pos < 0:
            return _FAST_PARSE_FALLBACK
        try:
            rk_slice = tail[rk_pos + len(_TOP_LEVEL_RESULT_KIND_MARKER) : receipt_pos].decode("utf-8")
            result_kind, rk_end = _JSON_DECODER.raw_decode(rk_slice)
        except (UnicodeDecodeError, ValueError):
            return _FAST_PARSE_FALLBACK
        if not rk_slice[rk_end:].lstrip().startswith(","):
            return _FAST_PARSE_FALLBACK
    return {
        "goal_id": goal_id,
        "agent_id": peer,
        "status": status,
        "result_kind": result_kind,
        "turn_key": top_turn_key or receipt.get("turn_key"),
        "settlement_effect_id": receipt.get("settlement_effect_id"),
    }


def _parse_turn_journal_summary(path: Path) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            file_size = fh.tell()
            fh.seek(0)
            if file_size > _JOURNAL_FAST_PARSE_MIN_BYTES:
                fast = _try_parse_large_canonical_journal(fh, file_size)
                if fast is not _FAST_PARSE_FALLBACK:
                    return fast
                fh.seek(0)
            doc = json.loads(fh.read())
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("status") not in _TERMINAL_JOURNAL_STATUSES:
        return None
    receipt = doc.get("receipt")
    lineage = receipt.get("lineage") if isinstance(receipt, dict) else None
    if not isinstance(lineage, dict):
        return None
    goal_id = lineage.get("goal_id")
    peer = normalize_todo_claimed_by(lineage.get("agent_id"))
    if not isinstance(goal_id, str) or not goal_id or not peer:
        return None
    return {
        "goal_id": goal_id,
        "agent_id": peer,
        "status": doc.get("status"),
        "result_kind": doc.get("result_kind"),
        "turn_key": doc.get("turn_key") or receipt.get("turn_key"),
        "settlement_effect_id": receipt.get("settlement_effect_id"),
    }


def _read_turn_journal_summary(path: Path, mtime_ns: int, size: int) -> dict[str, Any] | None:
    cache_key = (str(path), mtime_ns, size)
    with _JOURNAL_SUMMARY_CACHE_LOCK:
        if cache_key in _JOURNAL_SUMMARY_CACHE:
            _JOURNAL_SUMMARY_CACHE.move_to_end(cache_key)
            return _JOURNAL_SUMMARY_CACHE[cache_key]
    summary = _parse_turn_journal_summary(path)
    with _JOURNAL_SUMMARY_CACHE_LOCK:
        _JOURNAL_SUMMARY_CACHE[cache_key] = summary
        _JOURNAL_SUMMARY_CACHE.move_to_end(cache_key)
        while len(_JOURNAL_SUMMARY_CACHE) > _JOURNAL_SUMMARY_CACHE_MAX_ENTRIES:
            _JOURNAL_SUMMARY_CACHE.popitem(last=False)
    return summary


def _recent_peer_turn_journal_runs(root: Path, goal_id: str, peers: list[str]) -> list[dict[str, Any]]:
    """Read each supervised identity's own window before the policy merges durable outcomes."""
    turns = root / "goals" / validate_goal_id_path_segment(goal_id) / "turns"
    if not peers or not turns.is_dir():
        return []
    snapshots: list[tuple[int, int, Path]] = []
    try:
        with os.scandir(turns) as iterator:
            for entry in iterator:
                if not entry.name.endswith(".json"):
                    continue
                try:
                    if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                        continue
                    stat_result = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                snapshots.append((stat_result.st_mtime_ns, stat_result.st_size, Path(entry.path)))
    except OSError:
        return []
    remaining = dict.fromkeys(peers, _JOURNALS_PER_PEER)
    rows = []
    for stamp, size, path in sorted(snapshots, key=lambda item: (item[0], item[2]), reverse=True):
        if not remaining:
            break
        summary = _read_turn_journal_summary(path, stamp, size)
        if summary is None or summary["goal_id"] != goal_id:
            continue
        peer = summary["agent_id"]
        if peer not in remaining:
            continue
        rows.append({
            "agent_id": peer, "status": summary["status"], "result_kind": summary["result_kind"],
            "turn_key": summary["turn_key"],
            "settlement_effect_id": summary["settlement_effect_id"],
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
