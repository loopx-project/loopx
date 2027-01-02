"""Scoped source codec for the TypeScript-owned replan evidence view."""
from __future__ import annotations

import hashlib
import json
import shlex
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..runtime.json_clone import clone_json_mapping, clone_json_value
from ..runtime.time import now_utc_iso, parse_timestamp
from ..runtime.agent_evidence_history import goal_history_runs
from ...paths import validate_goal_id_path_segment
from ..goals.acceptance_readback import has_acceptance_readback
from .work_item_regular_file_io import read_regular_file_text

_MAX_GOAL_STATE_BYTES = 16 * 1024 * 1024

if TYPE_CHECKING:
    from ..runtime.run_index_source import RunIndexSnapshot, RunIndexSourceRevision


_BLOCKED_REVIEW_ACK_FIELDS = (
    "goal_id", "agent_id", "generated_at", "goal_ref", "todo_id", "turn_instance_id",
    "settlement_identity", "replan_obligation_id", "autonomous_replan_ack",
)


def _blocked_review_ack_rows(
    runs: Iterable[Mapping[str, Any]], *, goal_id: str, agent_id: str,
) -> Iterable[dict[str, Any]]:
    for run in runs:
        if (run.get("goal_id", goal_id) == goal_id and run.get("agent_id") == agent_id
                and "autonomous_replan_ack" in run and "settlement_identity" in run):
            yield {key: run[key] for key in _BLOCKED_REVIEW_ACK_FIELDS if key in run}


# Inputs to replan_evidence_rows only. Never retain whole runs or other lanes.
_REPLAN_RUN_FIELDS = (
    *_BLOCKED_REVIEW_ACK_FIELDS, "progress_observation", "classification", "delivery_outcome",
    "health_check", "recommended_action", "quota_spend_commit", "agent_vision", "json_path",
    "turn_journal_key", "work_lane_obligation_id",
)


@dataclass(frozen=True, slots=True)
class ScopedReplanIndex:
    """Keep append positions from the full index, independently of the display limit."""

    goal_id: str
    agent_id: str
    index_path: Path
    revision: RunIndexSourceRevision
    entries: tuple[tuple[int, dict[str, Any]], ...]

    @classmethod
    def from_index(
        cls, goal_id: str, agent_id: str, path: Path,
        revision: RunIndexSourceRevision, snapshot: RunIndexSnapshot,
    ) -> ScopedReplanIndex | None:
        if snapshot.undecodable_count:
            return None  # A tolerant status cannot supply a strict evidence read.
        entries = tuple(
            (pos, clone_json_value({key: run[key] for key in _REPLAN_RUN_FIELDS if key in run}))
            for pos, run in enumerate(snapshot.records)
            if run.get("agent_id") == agent_id and run.get("goal_id", goal_id) == goal_id
        )
        return cls(goal_id, agent_id, path, revision, entries)


class ReplanRunHistory(dict[str, Any]):
    """Carry local index observations alongside the JSON-serializable status view."""

    __slots__ = ("scoped_index",)

    def __init__(self, payload: Mapping[str, Any], scoped_index: ScopedReplanIndex) -> None:
        super().__init__(payload)
        self.scoped_index = scoped_index

    def __deepcopy__(self, memo: dict[int, Any]) -> ReplanRunHistory:
        existing = memo.get(id(self))
        if existing is not None:
            return cast(ReplanRunHistory, existing)
        scoped = self.scoped_index
        cloned_scoped = memo.get(id(scoped))
        if cloned_scoped is None:
            cloned_scoped = replace(scoped, entries=clone_json_value(scoped.entries, memo=memo))
            memo[id(scoped)] = cloned_scoped
        cloned = ReplanRunHistory({}, cloned_scoped)
        memo[id(self)] = cloned
        cloned.update(clone_json_mapping(self, memo=memo))
        return cloned


def _current_index(status: Mapping[str, Any], goal_id: str, agent_id: str | None) -> ScopedReplanIndex | None:
    from ..runtime.run_index_source import run_index_source_revision, turn_history_source

    history = status.get("run_history")
    if not agent_id or not isinstance(history, Mapping) or not status.get("registry") or not status.get("runtime_root"):
        return None
    path = _goal_index_path(status, goal_id)
    # A local observation cannot override an invalid caller history.
    goal_history_runs(history, goal_id)
    source = turn_history_source.get()
    if source is not None:
        # Reopen and verify the original bytes only when a reader needs evidence.
        snapshot = source.verified(path)
        if snapshot is None or snapshot.source_revision is None:
            return None
        return ScopedReplanIndex.from_index(goal_id, agent_id, path, snapshot.source_revision, snapshot)
    if isinstance(history, ReplanRunHistory):
        scoped = history.scoped_index
        if (scoped.goal_id, scoped.agent_id, scoped.index_path) == (goal_id, agent_id, path):
            return scoped if scoped.revision == run_index_source_revision(path) else None
    return None


def _goal_index_path(status: Mapping[str, Any], goal_id: str) -> Path:
    goal = validate_goal_id_path_segment(goal_id)
    return Path(str(status["runtime_root"])) / "goals" / goal / "runs" / "index.jsonl"


def _source_text(value: Any) -> str | None:
    """Keep decision input complete; publication owns its own redaction."""
    text = str(value or "").strip()
    return text or None


def replan_history_from_status(status: Mapping[str, Any], goal_id: str) -> list[dict[str, Any]]:
    history = status.get("run_history")
    if not isinstance(history, Mapping):
        raise ValueError("replan context requires the run_history source")
    snapshot = goal_history_runs(history, goal_id)
    # A real host route supplies both authorities. Pure snapshot callers stay
    # pure; live replan/handoff reads are independent of the display limit.
    if status.get("registry") and status.get("runtime_root"):
        from ...history import load_index_snapshot

        return load_index_snapshot(_goal_index_path(status, goal_id), include_artifact_status=False).records
    return snapshot


def replan_evidence_rows(runs: Iterable[Mapping[str, Any]] | ScopedReplanIndex, *, goal_id: str, agent_id: str | None,
    include_decisions: bool = False, history_newest_first: bool | None = None,
) -> list[dict[str, Any]]:
    from .progress_observation import normalize_progress_observation

    if history_newest_first is not None and not isinstance(history_newest_first, bool):
        raise ValueError("history_newest_first must be a boolean or unknown")
    # Carrier order is an IO fact. Keep the wire
    # rows in their original order so ordinary evidence/reference parity holds.
    # Arbitrary iterables supply no causal positions unless the caller knows
    # their order; real indexes are append ordered, compact history is newest first.
    indexed: Iterable[tuple[int, Mapping[str, Any]]]
    newest_position = None
    if isinstance(runs, ScopedReplanIndex):
        indexed = runs.entries
    else:
        if include_decisions and history_newest_first is True:
            runs = list(runs)
            newest_position = len(runs) - 1
        indexed = enumerate(runs)
    ordered_history = include_decisions and history_newest_first is not None
    rows = []
    for position, run in indexed:
        if not isinstance(run, Mapping):
            raise ValueError("replan history row must be an object")
        # Legacy compact records may omit the enclosing Goal id. Agent attribution
        # is never guessed: another or unattributed lane cannot supply scoped proof.
        run_goal = run.get("goal_id", goal_id)
        run_agent = run.get("agent_id")
        if run_goal != goal_id or (agent_id and run_agent != agent_id):
            continue
        timestamp = parse_timestamp(run.get("generated_at"))
        if timestamp is None:
            raise ValueError("replan evidence has an invalid generated_at timestamp")
        progress = run.get("progress_observation")
        if "progress_observation" in run:
            if not isinstance(progress, Mapping):
                raise ValueError("replan evidence progress_observation must be an object")
            if progress.get("schema_version") != "typed_progress_observation_v0":
                raise ValueError("unsupported replan evidence progress_observation schema_version")
            progress = normalize_progress_observation(progress)
        row: dict[str, Any] = {
            "goal_id": run_goal,
            "agent_id": run_agent,
            "generated_at": str(run["generated_at"]),
            "observed_at": timestamp.timestamp(),
            "progress_observation": progress,
        }
        for key in ("classification", "delivery_outcome", "health_check", "recommended_action", "todo_id", "work_lane_obligation_id"):
            text = _source_text(run.get(key))
            if text:
                row[key] = text
        history_position = newest_position - position if newest_position is not None else position
        if "settlement_identity" in run or "quota_spend_commit" in run or (include_decisions and "agent_vision" in run):
            # Transport facts, not a Python eligibility decision. Complete-text
            # digests prevent a shared display prefix from erasing distinct tails.
            # This private wire metadata is excluded from public reference identity.
            source: dict[str, Any] = {
                "goal_id": run_goal,
                "agent_id": run_agent,
                "todo_id": run.get("todo_id"),
                "turn_instance_id": run.get("turn_instance_id"),
                "work_lane_obligation_id": run.get("work_lane_obligation_id"),
            }
            # Facts only: the typed replan owner qualifies the prior decision
            # and orders subsequent observations. Do not classify research
            # progress or infer adoption from prose in this transport codec.
            if include_decisions:
                from ..goals.goal_vision_read_model import parse_vision_todo_delta_entries

                if ordered_history:
                    source["history_position"] = history_position
                if "turn_journal_key" in run:
                    source["turn_journal_key"] = run["turn_journal_key"]
                source["json_path"] = run.get("json_path")
                source["agent_vision"] = run.get("agent_vision")
                vision = run.get("agent_vision")
                source["planned_todo_ids"] = list(dict.fromkeys(
                    todo_id for _, todo_id in parse_vision_todo_delta_entries(
                        vision.get("todo_delta") if isinstance(vision, Mapping) else None
                    )
                ))
                source["autonomous_replan_ack"] = run.get("autonomous_replan_ack")
                source["replan_obligation_id"] = run.get("replan_obligation_id")
            for key, fields in (("settlement_identity", (
                "schema_version", "goal_id", "agent_id", "todo_id", "turn_instance_id", "effect_id",
                "binding_kind", "binding_id", "replan_obligation_id", "request_subject", "work_lane_obligation_id")),
                ("quota_spend_commit", ("schema_version", "effect_id"))):
                value = run.get(key)
                if isinstance(value, Mapping):
                    source[key] = {field: value[field] for field in fields if field in value}
                elif key == "settlement_identity" and value is not None:
                    # Preserve the presence of a malformed identity without forwarding its contents.
                    source[key] = {}
                else:
                    source[key] = None
            for key in ("recommended_action", "health_check", "delivery_outcome"):
                value = run.get(key)
                source[key + "_digest"] = hashlib.sha256(value.encode()).hexdigest() if isinstance(value, str) else None
            row["_source_facts"] = source
        elif ordered_history and progress is not None:
            # An older typed observation can still have a known index position.
            row["_source_facts"] = {"history_position": history_position}
        # Unsettled notes also carry lifetime identity, never an inferred settlement or order.
        if run.get("goal_ref") is not None:
            row.setdefault("_source_facts", {})["goal_ref"] = run["goal_ref"]
        rows.append(row)
    return rows


def _registered_goal(status: Mapping[str, Any] | None, goal_id: str) -> dict[str, Any] | None:
    if not status or not status.get("registry"):
        return None
    from ...agent_registry import load_goal_from_registry

    return load_goal_from_registry(Path(str(status["registry"])), goal_id)


def _identity_facts(goal: Mapping[str, Any] | None, goal_id: str) -> dict[str, Any]:
    if goal and goal.get("goal_instance_id"):
        return {"goal_ref": {"goal_id": goal_id, "goal_instance_id": goal["goal_instance_id"]}}
    return {}


def goal_context_facts(status: Mapping[str, Any] | None, goal_id: str, acceptance: Mapping[str, Any] | None) -> dict[str, Any]:
    """Read existing Goal sources; source precedence belongs to TypeScript."""
    def goal_text(value: Any) -> str | None:
        if value is not None and not isinstance(value, str):
            raise ValueError("Goal objective must be text")
        return _source_text(value)

    facts: dict[str, Any] = {}
    if status and status.get("registry"):
        from ...materials import goal_state_path
        from ..goals.active_state_metadata import active_state_section_text, split_state_frontmatter

        goal = _registered_goal(status, goal_id)
        if goal:
            facts.update(_identity_facts(goal, goal_id))
            facts["registry_objective"] = goal_text(goal.get("objective"))
            path = goal_state_path(goal)
            if path:
                resolved_path = path.expanduser().resolve()
                facts["goal_read_action"] = "cat -- " + shlex.quote(str(resolved_path))
                state = read_regular_file_text(
                    resolved_path,
                    max_bytes=_MAX_GOAL_STATE_BYTES,
                    label="goal active state",
                    allow_hard_links=True,
                    missing_ok=True,
                )
                if state is not None:
                    metadata, _ = split_state_frontmatter(state)
                    objective = active_state_section_text(state, "Objective") or metadata.get("objective")
                    facts["active_state_objective"] = goal_text(objective)
    if acceptance and has_acceptance_readback(acceptance):
        # This is the acceptance owner's public projection, including its scope.
        # It must never be mistaken for the whole Goal's original objective.
        # Default outcome review exists without executable checks. Carry its
        # current evidence and linked open work into periodic/stall decisions,
        # not only the uncovered-work trigger. Configured checks also need their
        # result/binding/lifetime evidence, not just a summary status. Reuse the
        # same complete readback as ordinary work; no new read or verdict.
        facts["acceptance_contract"] = dict(acceptance)
    return facts


_BACKLOG_TODO_FIELDS = (
    "todo_id", "role", "status", "claimed_by", "task_class", "priority", "reason",
    "archive_state", "resume_when", "resume_condition", "updated_at", "created_at", "excluded_agents",
)


def _backlog_observed_at(status: Mapping[str, Any] | None) -> str | None:
    envelope = status.get("projection_envelope") if status is not None else None
    if not isinstance(envelope, Mapping) or envelope.get("fresh") is not True or envelope.get("complete") is not True:
        return None
    observed_at = envelope.get("observed_at")
    return observed_at if isinstance(observed_at, str) else None


def project_blocked_backlog_trigger(
    *, goal_id: str, agent_id: str, source_status: Mapping[str, Any], todo_items: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    from .replan_history_codec import project_replan_request

    observed_at = _backlog_observed_at(source_status)
    if observed_at is None or not isinstance(source_status.get("run_history"), Mapping):
        return None
    goal_ref = source_status.get("goal_ref")
    if goal_ref is None:
        goal_ref = _identity_facts(_registered_goal(source_status, goal_id), goal_id).get("goal_ref")
    snapshot = _current_index(source_status, goal_id, agent_id)
    runs = ((row for _, row in snapshot.entries) if snapshot is not None
            else replan_history_from_status(source_status, goal_id))
    receipts = _blocked_review_ack_rows(runs, goal_id=goal_id, agent_id=agent_id)
    rows = replan_evidence_rows(receipts, goal_id=goal_id, agent_id=agent_id, include_decisions=True)
    try:
        return cast(dict[str, Any] | None, project_replan_request({
            "operation": "blocked_backlog_review", "goal_id": goal_id, "agent_id": agent_id,
            "goal_ref": goal_ref, "rows": rows,
            "todo_items": [{key: item[key] for key in _BACKLOG_TODO_FIELDS if key in item} for item in todo_items],
            "backlog_observed_at": observed_at,
        }, method="work_item.replan_context")["trigger"])
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None


def project_replan_context(
    *, goal_id: str, agent_id: str | None, runs: Iterable[Mapping[str, Any]],
    obligation: Mapping[str, Any] | None = None, evidence_ref: str | None = None,
    source_status: Mapping[str, Any] | None = None,
    goal_acceptance_contract: Mapping[str, Any] | None = None,
    explore_context: Mapping[str, Any] | None = None,
    history_newest_first: bool | None = None,
    todo_items: Iterable[Mapping[str, Any]] | None = None,
    preferred_todo_id: str | None = None,
    observed_at: str | None = None,
    triaged_backlog_hygiene_digests: Iterable[str] | None = None,
) -> dict[str, Any]:
    from .replan_history_codec import project_replan_request

    prefix = ["loopx"]
    snapshot = None
    if source_status is not None:
        snapshot = _current_index(source_status, goal_id, agent_id)
        if snapshot is None:
            runs = replan_history_from_status(source_status, goal_id)
        history_newest_first = not bool(source_status.get("registry") and source_status.get("runtime_root"))
        for field, option in (("registry", "--registry"), ("runtime_root", "--runtime-root")):
            if source_status.get(field):
                prefix.extend([option, str(source_status[field])])
    todo_fields = (
        "todo_id", "goal_id", "role", "status", "done", "claimed_by", "task_class", "action_kind",
        "priority", "reason", "resume_when", "resume_ready", "resume_condition",
        "updated_at", "created_at", "completed_at", "archive_state", "excluded_agents",
    )
    backlog_observed_at = _backlog_observed_at(source_status) if evidence_ref is None and obligation and agent_id else None
    digests = (
        [str(digest).strip() for digest in triaged_backlog_hygiene_digests if str(digest or "").strip()]
        if triaged_backlog_hygiene_digests is not None
        else []
    )
    try:
        return cast(dict[str, Any], project_replan_request({
            "operation": "resolve" if evidence_ref is not None else "project",
            "goal_id": goal_id, "agent_id": agent_id,
            "obligation": dict(obligation) if obligation is not None else None,
            "rows": replan_evidence_rows(snapshot or runs, goal_id=goal_id, agent_id=agent_id,
                include_decisions=bool(agent_id),
                history_newest_first=history_newest_first),
            **({"settlement_runtime_root": str(Path(str(source_status["runtime_root"])).resolve())}
               if source_status and source_status.get("runtime_root") and source_status.get("registry") else {}),
            # Canonical caller-owned facts only (retaining `done` anchors for
            # in-process TS backlog hygiene triage). TypeScript joins the
            # declared work with the accepted decision and causally later
            # observations.
            **({"todo_items": [{key: item[key] for key in todo_fields if key in item} for item in todo_items],
                "observed_at": observed_at or now_utc_iso(),
               } if agent_id and todo_items is not None else {}),
            **({"backlog_observed_at": backlog_observed_at} if backlog_observed_at is not None else {}),
            **({"triaged_backlog_hygiene_digests": digests} if digests else {}),
            **({"preferred_todo_id": preferred_todo_id} if preferred_todo_id is not None else {}),
            **({"explore_context": explore_context} if explore_context is not None else {}),
            "evidence_ref": evidence_ref,
            "read_prefix": shlex.join(prefix),
            "goal_facts": (goal_context_facts(source_status, goal_id, goal_acceptance_contract) if evidence_ref is None
                           else _identity_facts(_registered_goal(source_status, goal_id), goal_id)),
            "from_full_index": bool(source_status and source_status.get("registry") and source_status.get("runtime_root")),
        }, method="work_item.replan_context"))
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None


def validate_replan_context(context: Any) -> dict[str, Any]:
    try:
        return cast(dict[str, Any], effect_runtime_result("work_item.replan_context.project", {
            "operation": "validate", "context": context,
        }))
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None


def recorded_stride_meta_goal(run: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Presence in a journal row only. TypeScript qualifies identity and evidence."""
    vision = run.get("agent_vision")
    stride = vision.get("stride_decision") if isinstance(vision, Mapping) else None
    meta_goal = stride.get("meta_goal") if isinstance(stride, Mapping) else None
    return meta_goal if isinstance(meta_goal, Mapping) else None


def _meta_goal_source_directory(
    index_path: Path, goal_id: str, todo_id: str, goal_ref: Mapping[str, Any] | None,
) -> Path:
    instance = goal_ref.get("goal_instance_id") if goal_ref is not None else None
    key = hashlib.sha256(json.dumps([goal_id, instance, todo_id]).encode()).hexdigest()
    return index_path.parent / "stride-meta-goal-sources" / key


def mark_todo_stride_meta_goal_source(index_path: Path, run: Mapping[str, Any]) -> None:
    """Index the scope before a qualified refresh appends its history row."""
    meta_goal = recorded_stride_meta_goal(run)
    if meta_goal is None:
        return
    scope = _meta_goal_source_directory(index_path, run["goal_id"], meta_goal["todo_id"], run.get("goal_ref"))
    scope.mkdir(parents=True, exist_ok=True)
    # The marker is a routing hint. Only a committed journal row qualifies a
    # decision, including when a write stops between marking and appending.
    (scope / hashlib.sha256(run["agent_id"].encode()).hexdigest()).touch()


def project_todo_stride_meta_goal(
    *, goal_id: str, agent_id: str | None, todo_id: str, goal_ref: Mapping[str, Any] | None,
    runs: Iterable[Mapping[str, Any]], history_newest_first: bool, runtime_root: Path | None = None,
    **fields: Any,
) -> dict[str, Any]:
    from .replan_history_codec import project_replan_request

    try:
        result = project_replan_request({
            "operation": "todo_meta_goal", "obligation": None, "goal_id": goal_id,
            "agent_id": agent_id, "todo_id": todo_id, "goal_facts": {"goal_ref": goal_ref},
            **({"settlement_runtime_root": str(runtime_root.resolve())} if runtime_root is not None else {}),
            "rows": replan_evidence_rows(runs, goal_id=goal_id, agent_id=agent_id,
                include_decisions=True, history_newest_first=history_newest_first),
            **fields,
        }, method="work_item.replan_context")
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    return cast(dict[str, Any], result)


def todo_stride_meta_goal_index(
    *, runtime_root: Path, goal_id: str, todo_id: str, agent_id: str | None,
    goal_ref: Mapping[str, Any] | None,
) -> Path | None:
    """Locate a recorded source without reading history or deciding if its question is open."""
    goal_id = validate_goal_id_path_segment(goal_id)
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    source = _meta_goal_source_directory(index_path, goal_id, todo_id, goal_ref)
    if agent_id is not None:
        source /= hashlib.sha256(agent_id.encode()).hexdigest()
    return index_path if source.exists() else None


def read_todo_stride_meta_goal(
    *, runtime_root: Path, goal_id: str, todo_id: str, agent_id: str | None = None,
    goal_ref: Mapping[str, Any] | None = None, include_evidence: bool | Literal["latest_verification"] = False,
    yardstick_sources: list[dict[str, Any]] | None = None,
    work_graph: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    index_path = todo_stride_meta_goal_index(runtime_root=runtime_root, goal_id=goal_id,
        todo_id=todo_id, agent_id=agent_id, goal_ref=goal_ref)
    if index_path is None:
        return None

    from ...history import load_index_snapshot

    cues = work_graph.get("work_yardsticks") if work_graph is not None else None
    projection = project_todo_stride_meta_goal(
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id, goal_ref=goal_ref,
        runs=load_index_snapshot(index_path, include_artifact_status=False).records,
        history_newest_first=False, runtime_root=runtime_root, include_evidence=include_evidence,
        **({"yardstick_sources": yardstick_sources} if yardstick_sources else {}),
        **({"work_yardsticks": cues} if isinstance(cues, list) and cues else {}),
    )
    if work_graph is not None and "work_yardsticks" in projection:
        work_graph["work_yardsticks"] = projection["work_yardsticks"]
    return cast(dict[str, Any] | None, projection["current"])


def require_todo_stride_meta_goal_admission(
    agent_vision: Mapping[str, Any] | None, *, agent_id: str, guard_scoped: bool, obligation_id: str | None,
) -> None:
    if recorded_stride_meta_goal({"agent_vision": agent_vision}) is not None and not (
        agent_id and guard_scoped and obligation_id
    ):
        raise ValueError("A Todo meta-goal requires an admitted Stride review")


def qualify_todo_stride_meta_goal_writeback(
    *, agent_vision: Mapping[str, Any] | None, semantic_delta: dict[str, Any],
    status_payload: Mapping[str, Any], agent_todos: Iterable[Mapping[str, Any]],
    goal_id: str, agent_id: str, goal_ref: Mapping[str, Any] | None, settlement_todo_id: str | None,
) -> None:
    if agent_vision is None or semantic_delta.get("accepted") is not True:
        return
    meta_goal = recorded_stride_meta_goal({"agent_vision": agent_vision})
    if meta_goal is None:
        return
    todo_id = str(meta_goal["todo_id"])
    matches = [item for item in agent_todos if item.get("todo_id") == todo_id]
    if len(matches) != 1:
        raise ValueError("The Todo targeted by the meta-goal is missing or ambiguous")
    live_root = status_payload.get("runtime_root") if status_payload.get("registry") else None
    qualified = project_todo_stride_meta_goal(
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id, goal_ref=goal_ref,
        runs=replan_history_from_status(status_payload, goal_id),
        history_newest_first=not bool(live_root), runtime_root=Path(str(live_root)) if live_root else None,
        proposal=agent_vision["stride_decision"], todo_delta=agent_vision.get("todo_delta"),
        path_delta=agent_vision.get("path_delta"),
        todo=matches[0], settlement_todo_id=settlement_todo_id,
    )
    semantic_delta["meta_goal_evidence_refs"] = qualified["evidence_refs"]


def replay_stride_review_evidence(
    *, context: Mapping[str, Any], review: Mapping[str, Any], runs: Iterable[Mapping[str, Any]],
    continuation_todo_id: str | None = None,
) -> dict[str, Any]:
    """Transport complete existing history; return only the cited source facts."""
    from .replan_history_codec import project_replan_request

    previous = context["decision_followthrough"]["previous_decision"]
    try:
        return cast(dict[str, Any], project_replan_request({
            "operation": "review_evidence", "obligation": None, "goal_id": context["goal_id"],
            "agent_id": context["agent_id"], "previous_decision_ref": previous["evidence_ref"],
            "evidence_refs": review.get("evidence_refs", []),
            **({"continuation_todo_id": continuation_todo_id} if continuation_todo_id else {}),
            "goal_facts": {"goal_ref": previous.get("goal_ref")},
            "rows": replan_evidence_rows(runs, goal_id=context["goal_id"], agent_id=context["agent_id"],
                include_decisions=True, history_newest_first=True),
        }, method="work_item.replan_context"))
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
