"""Bind a later reviewed plan to a completed managed progress segment."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime
from typing import Any

from ...control_plane.effect_program import ReceiptBoundReplayPhase, SettlementIdentity
from ...control_plane.goals.goal_vision_read_model import parse_vision_todo_delta_entries
from ...control_plane.runtime.time import parse_timestamp
from ...control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from ...control_plane.turn_driver.loop_controller import DEFAULT_BOUNDED_PROGRESS_MAX_TURNS, reviewed_work
from ...control_plane.turn_driver.replan_successor import admitted_replan_obligation_and_packet
from ...control_plane.turn_driver.turn_journal_runtime import interpret_turn_journal_projection
from .managed_history import ManagedHistory, managed_history
from .managed_retry import (
    ADVANCEMENT_PROGRESS_STEP_PREFIX, _owned_execution, choice_operation, completed_native_execution,
    recent_automatic_turns, replan_operation,
)
from .steward_commands import native_agent_todos, native_goal_source
from .steward_monitor_turns import ADVANCEMENT_ATTEMPT_SUFFIXES, advancement_turn_id

_LAST = f"{ADVANCEMENT_PROGRESS_STEP_PREFIX}{DEFAULT_BOUNDED_PROGRESS_MAX_TURNS - 1}"


def _reviewed_work(
    controller: Any, actor: dict[str, Any], turn: dict[str, Any], *, target: str | None = None,
) -> set[str]:
    """Read the original, settled review. A Chat reply alone has no planning authority."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement

    request = turn["loopx_request"]
    execution = completed_native_execution(turn)
    if not execution or not isinstance(execution.get("resume_turn_key"), str):
        return set()
    interrupted = execution if execution.get("ok") is False else None
    if not interrupted and (execution.get("result_kind") != "replan_required" or execution.get("status") != "committed"):
        return set()
    goal, agent, key = actor["goal_id"], actor["agent_id"], execution["resume_turn_key"]
    registry, root = native_goal_source(controller, goal)
    journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
    if not journal or journal.get("status") != "committed" or journal.get("result_kind") != "replan_required":
        return set()
    receipt = journal["receipt"]
    obligation = receipt["lineage"].get("replan_obligation_id")
    client = turn["client_turn_id"]
    if not isinstance(obligation, str) or not isinstance(client, str):
        return set()
    operation = replan_operation(obligation)
    # A review may itself have been retried after a quiet wait.
    prefix = "managed." + operation + ".review."
    if client.startswith(prefix):
        attempt = client[len(prefix):].split(".", 1)[0]
        if not attempt.isascii() or not attempt.isdigit() or attempt.startswith("0"):
            return set()
        operation += ".review." + attempt
    if key != receipt.get("turn_key") or not _owned_execution(actor, turn, operation, None):
        return set()
    if interrupted:
        from ...control_plane.turn_driver.execution_readback import empty_turn_effects, execution_payload

        if (turn.get("_automatic_continuation") is not True or journal["host"]["kind"] != request.get("host")
                or (journal["plan"].get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
            return set()
        execution = execution_payload(journal["plan"], journal, execute=True, replayed=True, effects=empty_turn_effects())
    elif execution.get("receipt") != receipt or journal.get("settlement_result") != execution.get("settlement_result"):
        return set()
    proposed = journal["host_result"]["agent_vision"]
    if not isinstance(proposed, Mapping):
        return set()
    # Eliminate unrelated journals before the more expensive settlement read.
    # A match is only a hint. The typed decision and durable proof still apply.
    if target is not None and all(
        item != target for _, item in parse_vision_todo_delta_entries(proposed.get("todo_delta"))
    ):
        return set()
    proof = interpret_turn_journal_projection(journal, goal_id=goal, agent_id=agent, turn_key=key)
    if proof["journal_status"] != "committed" or not all(proof[k] is True for k in (
        "journal_consistent", "turn_key_matches", "goal_matches", "owner_matches",
    )):
        return set()
    plan = journal["plan"]
    identity = SettlementIdentity(goal, agent, None, request["turn_instance_id"], replan_obligation_id=obligation)
    if plan["transaction"]["settlement_plan"]["identity"] != identity.as_dict():
        return set()
    admitted, _ = admitted_replan_obligation_and_packet(plan)
    if admitted["obligation_id"] != obligation:
        return set()
    settled = read_original_settlement(
        runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=identity,
    )
    row = settled.writeback_run
    if (settled.replay_phase != ReceiptBoundReplayPhase.SETTLED or settled.delivery.failure is not None
            or not settled.spend_run or not row or row.get("settlement_identity") != identity.as_dict()):
        return set()
    saved = row["agent_vision"]
    if not isinstance(saved, Mapping):
        return set()
    if any(proposed.get(k) != saved.get(k) for k in ("path_delta", "stride_decision", "todo_delta")):
        return set()
    return reviewed_work(
        execution, row, actor=actor, turn_instance_id=request["turn_instance_id"],
        context=admitted["replan_context"]["context_id"], interrupted=interrupted,
    )


def _exhausted(store: Any, controller: Any, actor: dict[str, Any], turn: dict[str, Any],
               todo: str, revision: str, index: ManagedHistory) -> bool:
    """Require the existing controller's entire history, including any recovered final receipt."""
    from .managed_goal_continuation import _next_advancement

    choices = turn["loopx_request"].get("advancement_choices")
    if choices is not None and (not isinstance(choices, dict) or choices.get(todo) != revision):
        return False
    base = choice_operation(choices) if choices else revision
    if not _owned_execution(actor, turn, base + _LAST, choices, todo_id=None if choices else todo):
        return False
    matched = False

    def retained(_operation: str, original: Mapping[str, Any], exhausted: bool, recovery: Mapping[str, Any] | None) -> None:
        nonlocal matched
        result = recovery or completed_native_execution(original) or {}
        matched = (exhausted and original["turn_id"] == turn["turn_id"]
                   and result["receipt"]["lineage"]["todo_id"] == todo)

    _next_advancement(
        store, actor, base=base, todo_ids=set(choices) if choices else {todo}, controller=controller,
        choices=choices, on_retained=retained, decision_for=lambda *_: None, index=index,
    )
    return matched


def _next_segment(revision: str) -> str:
    # At most one successor per exhausted segment, even across multiple reviews.
    return "advancement." + hashlib.sha256((revision + ".reviewed").encode()).hexdigest()[:40]


def _last_slot(ref: Mapping[str, Any]) -> bool:
    return any(ref["client"].endswith(_LAST + suffix) for suffix in ADVANCEMENT_ATTEMPT_SUFFIXES)


def reviewed_revisions(
    store: Any, controller: Any, actor: dict[str, Any], revisions: dict[str, str], history: list[dict[str, Any]],
    *, index: ManagedHistory | None = None,
) -> dict[str, str]:
    """Only a linked review between a proven limit and its next use can open a segment.

    A new segment requires a recent automatic review. For an existing
    segment reconstruct the binding from the original Turns even when message
    pagination drops a receipt. Never fall back to a fresh direct attempt on
    an earlier revision if a later segment exists but cannot be qualified.
    """
    if not revisions:
        return {}
    sid = actor["session_id"]
    if index is None:
        index = managed_history(store, sid, revisions)
    recent = {row["turn_id"] for row in history if row.get("_automatic_continuation") is True}
    plans: dict[str, tuple[set[str], datetime]] = {}

    def confirmed(todo: str, revision: str, started: datetime | None) -> bool:
        last = index.last.get((todo, revision))
        if not last or not _last_slot(last):
            return False
        limit = store.load_turn(sid, last["id"])
        ended = parse_timestamp(limit["completed_at"])
        if not ended:
            return False
        for review in reversed(index.reviews):
            if review["start"] <= ended:
                break
            key = review["id"]
            if started and review["start"] >= started:
                continue
            if not started and key not in recent:
                continue
            if key not in plans:
                row = store.load_turn(sid, key)
                completed = parse_timestamp(row["completed_at"])
                if not completed or completed < review["start"]:
                    continue
                linked = _reviewed_work(controller, actor, row, target=todo)
                if not linked:
                    continue
                plans[key] = linked, completed
            targets, completed = plans[key]
            if todo in targets and (not started or completed < started):
                return _exhausted(store, controller, actor, limit, todo, revision, index)
        return False

    result = {}
    for todo, revision in revisions.items():
        while True:
            following = _next_segment(revision)
            started = index.first.get((todo, following))
            try:
                if confirmed(todo, revision, started):
                    revision = following
                    continue
            except (KeyError, OSError, RuntimeError, ValueError, TypeError):
                # An unreadable original is not evidence of a new route.
                pass
            if not started:
                result[todo] = revision
            break
    return result


def unlinked_segment_review(
    controller: Any, actor: Mapping[str, Any], authority: Mapping[str, Any], result: Mapping[str, Any],
) -> str | None:
    """Check the admitted review before a missing work link can consume its only ACK."""
    from .steward_turn_common import as_dict_list, as_mapping

    obligation = as_mapping(authority.get("autonomous_replan_obligation"))
    boundary = next((
        str(t["todo_id"]) for t in as_dict_list(obligation.get("triggers"))
        if t.get("kind") == "periodic_review_due" and isinstance(t.get("todo_id"), str)
    ), None)
    if not boundary or result.get("result_kind") != "replan_required" or result.get("replan_successor_json"):
        return None
    try:
        vision = as_mapping(json.loads(str(result.get("agent_vision_json") or "{}")))
    except ValueError:
        return None  # Malformed payloads belong to the ordinary schema validator.
    outcome = as_mapping(vision.get("path_delta")).get("outcome")
    if outcome == "stop":
        return None
    if outcome in ("continue", "replan") and vision.get("state") == "vision_patch_proposed":
        entries = vision.get("todo_delta")
        links = {todo for _, todo in parse_vision_todo_delta_entries(entries if isinstance(entries, list) else [])}
        if boundary in links:
            return None
        if links:
            # Suggestions may include work that this session cannot take. Apply
            # the same eligibility check as the upcoming automatic wake.
            from .managed_goal_continuation import _excluded_summary_todo_ids, _is_runnable_advancement_row, _todo_index

            try:
                todos = _todo_index(native_agent_todos(controller, actor))
            except (KeyError, OSError, RuntimeError, TypeError, ValueError):
                return boundary
            excluded = _excluded_summary_todo_ids(dict(authority))
            if any(_is_runnable_advancement_row(
                todos[tid], agent=actor["agent_id"], excluded_ids=excluded, todos_by_id=todos,
            ) for tid in links if tid in todos):
                return None
    return boundary


def segment_review_scope(
    controller: Any, store: Any, actor: dict[str, Any], *, session: Mapping[str, Any] | None = None,
) -> AbstractContextManager[None]:
    """Offer only a proven, current limit to the regular Quota history reader."""
    from ...control_plane.work_items.replan_history_codec import bounded_progress_review

    sid = actor["session_id"]
    try:
        if session is None:
            session = store.load_session(sid)
        if session.get("continue_goal") is not True:
            return nullcontext()
        index = managed_history(store, sid, None)
        candidates = {todo for (todo, _), ref in index.last.items() if _last_slot(ref)}
        if not candidates:
            return nullcontext()
        original = {
            str(row["todo_id"]): advancement_turn_id(row)
            for row in native_agent_todos(controller, actor)
            if row.get("todo_id") in candidates and row.get("status") == "open"
            and row.get("task_class") == "advancement_task" and row.get("claimed_by") == actor["agent_id"]
        }
        history = recent_automatic_turns(store, session, actor, original)
        current = reviewed_revisions(store, controller, actor, original, history, index=index)
        ends = []
        for todo, revision in current.items():
            ref = index.last.get((todo, revision))
            if ref and _last_slot(ref):
                turn = store.load_turn(sid, ref["id"])
                if turn.get("_automatic_continuation") is True and _exhausted(
                    store, controller, actor, turn, todo, revision, index,
                ):
                    ends.append(SettlementIdentity(
                        actor["goal_id"], actor["agent_id"], todo, turn["loopx_request"]["turn_instance_id"],
                    ))
        if ends:
            _, root = native_goal_source(controller, actor["goal_id"])
            return bounded_progress_review(root, actor.get("goal_instance_id"), tuple(ends))
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        # Missing evidence never shortens the configured review window.
        pass
    return nullcontext()
