"""Verify reviewed work against settled replans without issuing new segment identities."""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ...control_plane.runtime.time import parse_timestamp

if TYPE_CHECKING:
    from .managed_history import ManagedHistory

# Historical sessions wrote .progress.7 followed by a hashed revision.
# This is a decoder for those receipts, not a limit on current work.
_LEGACY_LENGTH = 8


def _legacy_last() -> str:
    from .managed_retry import ADVANCEMENT_PROGRESS_STEP_PREFIX

    return f"{ADVANCEMENT_PROGRESS_STEP_PREFIX}{_LEGACY_LENGTH - 1}"


def owns_replan(actor: dict[str, Any], turn: Mapping[str, Any], obligation: str) -> bool:
    from .managed_retry import _owned_execution, replan_operation

    client = turn.get("client_turn_id")
    if not isinstance(client, str):
        return False
    operation = replan_operation(obligation)
    # A replan may itself have been retried after a quiet wait.
    prefix = "managed." + operation + ".review."
    if client.startswith(prefix):
        attempt = client[len(prefix):].split(".", 1)[0]
        if not attempt.isascii() or not attempt.isdigit() or attempt.startswith("0"):
            return False
        operation += ".review." + attempt
    return bool(_owned_execution(actor, turn, operation, None))


def settled_review(
    controller: Any, actor: dict[str, Any], turn: Mapping[str, Any], *, target: str | None = None,
) -> tuple[set[str], Mapping[str, Any], Mapping[str, Any]] | None:
    """Read the original, settled replan. A Chat reply alone has no planning authority."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement
    from ...control_plane.effect_program import SettlementIdentity
    from ...control_plane.goals.goal_vision_read_model import parse_vision_todo_delta_entries
    from ...control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
    from ...control_plane.turn_driver.loop_controller import reviewed_work
    from ...control_plane.turn_driver.replan_successor import admitted_replan_obligation_and_packet
    from ...control_plane.turn_driver.turn_journal_runtime import interpret_turn_journal_projection
    from .managed_progress import _settled
    from .managed_retry import completed_native_execution
    from .project_context import native_goal_source

    request = turn["loopx_request"]
    execution = completed_native_execution(turn)
    if not execution or not isinstance(execution.get("resume_turn_key"), str):
        return None
    interrupted = execution if execution.get("ok") is False else None
    if not interrupted and (execution.get("result_kind") != "replan_required" or execution.get("status") != "committed"):
        return None
    goal, agent, key = actor["goal_id"], actor["agent_id"], execution["resume_turn_key"]
    registry, root = native_goal_source(controller, goal)
    journal = load_turn_journal(turn_journal_path(root, goal_id=goal, turn_key=key))
    if not journal or journal.get("status") != "committed" or journal.get("result_kind") != "replan_required":
        return None
    receipt = journal["receipt"]
    obligation = receipt["lineage"].get("replan_obligation_id")
    if not isinstance(obligation, str):
        return None
    if key != receipt.get("turn_key") or not owns_replan(actor, turn, obligation):
        return None
    if interrupted:
        from ...control_plane.turn_driver.execution_readback import empty_turn_effects, execution_payload

        if (turn.get("_automatic_continuation") is not True or journal["host"]["kind"] != request.get("host")
                or (journal["plan"].get("goal_ref") or {}).get("goal_instance_id") != actor.get("goal_instance_id")):
            return None
        execution = execution_payload(journal["plan"], journal, execute=True, replayed=True, effects=empty_turn_effects())
    elif execution.get("receipt") != receipt or journal.get("settlement_result") != execution.get("settlement_result"):
        return None
    proposed = journal["host_result"]["agent_vision"]
    if not isinstance(proposed, Mapping):
        return None
    # Eliminate unrelated journals before the more expensive settlement read.
    # A match is only a hint. The typed decision and durable proof still apply.
    if target is not None and all(
        item != target for _, item in parse_vision_todo_delta_entries(proposed.get("todo_delta"))
    ):
        return None
    proof = interpret_turn_journal_projection(journal, goal_id=goal, agent_id=agent, turn_key=key)
    if proof["journal_status"] != "committed" or not all(proof[k] is True for k in (
        "journal_consistent", "turn_key_matches", "goal_matches", "owner_matches",
    )):
        return None
    plan = journal["plan"]
    identity = SettlementIdentity(goal, agent, None, request["turn_instance_id"], replan_obligation_id=obligation)
    if plan["transaction"]["settlement_plan"]["identity"] != identity.as_dict():
        return None
    admitted, _ = admitted_replan_obligation_and_packet(plan)
    if admitted["obligation_id"] != obligation:
        return None
    settled = read_original_settlement(
        runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=identity,
    )
    row = settled.writeback_run
    if not row or not _settled(settled, identity):
        return None
    saved = row["agent_vision"]
    if not isinstance(saved, Mapping):
        return None
    if any(proposed.get(k) != saved.get(k) for k in ("path_delta", "stride_decision", "todo_delta")):
        return None
    targets = reviewed_work(
        execution, row, actor=actor, turn_instance_id=request["turn_instance_id"],
        context=admitted["replan_context"]["context_id"], interrupted=interrupted,
    )
    return None if targets is None else (targets, execution, journal)


def _reviewed_work(
    controller: Any, actor: dict[str, Any], turn: dict[str, Any], *, target: str | None = None,
) -> set[str]:
    review = settled_review(controller, actor, turn, target=target)
    return review[0] if review else set()


def _indexed_turn(store: Any, sid: str, ref: Mapping[str, Any]) -> tuple[dict[str, Any], datetime]:
    """The history index locates a receipt. Recheck the original attempt before using it."""
    row = store.load_turn(sid, ref["id"])
    completed = parse_timestamp(row["completed_at"])
    if (not completed or completed < ref["start"] or parse_timestamp(row["created_at"]) != ref["start"]
            or row["turn_id"] != ref["id"] or row["client_turn_id"] != ref["client"]):
        raise ValueError("managed turn history changed during review")
    return row, completed


def _reviewed_targets(store: Any, controller: Any, actor: dict[str, Any],
                      review: Mapping[str, Any], todo: str) -> tuple[set[str], datetime] | None:
    row, completed = _indexed_turn(store, actor["session_id"], review)
    targets = _reviewed_work(controller, actor, row, target=todo)
    return (targets, completed) if targets else None


def reviewed_after_wait(
    store: Any, controller: Any, actor: dict[str, Any], index: ManagedHistory | None,
    turn: Mapping[str, Any], todo: str, *, following: Mapping[str, Any] | None = None,
) -> bool:
    """Use only the latest review in this gap. Never borrow authority from a later slot."""
    if not index or not index.replans:
        return False
    try:
        end = parse_timestamp(following["created_at"]) if following is not None else None
        if following is not None and not end:
            return False
        review = next((r for r in reversed(index.replans) if not end or r["start"] < end), None)
        ended = parse_timestamp(turn.get("completed_at"))
        if not review or not ended or review["start"] <= ended:
            return False
        plan = _reviewed_targets(store, controller, actor, review, todo)
        return plan is not None and todo in plan[0] and (not end or plan[1] < end)
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        return False


def _legacy_successor(revision: str) -> str:
    # At most one successor per exhausted segment, even across multiple replans.
    return "advancement." + hashlib.sha256((revision + ".reviewed").encode()).hexdigest()[:40]


def persisted_revisions(
    store: Any, controller: Any, actor: dict[str, Any], revisions: dict[str, str],
    *, index: ManagedHistory | None = None,
) -> dict[str, str]:
    """Follow only already-used legacy identities with a proven intervening replan.

    Never reset an unqualified successor to an earlier revision. Replans
    alone do not issue new identities, even at the historical boundary.
    """
    if not revisions:
        return {}
    sid = actor["session_id"]
    if index is None:
        from .managed_history import managed_history

        index = managed_history(store, sid, revisions)
    plans: dict[str, tuple[set[str], datetime]] = {}

    def reviewed_between(todo: str, ended: datetime, started: datetime) -> bool:
        for replan in reversed(index.replans):
            if replan["start"] <= ended:
                break
            key = replan["id"]
            if replan["start"] >= started:
                continue
            if key not in plans:
                plan = _reviewed_targets(store, controller, actor, replan, todo)
                if not plan:
                    continue
                plans[key] = plan
            targets, completed = plans[key]
            if todo in targets and completed < started:
                return True
        return False

    def confirmed(todo: str, revision: str, started: datetime) -> bool:
        from .managed_goal_continuation import _next_advancement
        from .managed_retry import _owned_execution, choice_operation, completed_native_execution

        last = index.last.get((todo, revision))
        if not last:
            return False
        turn, ended = _indexed_turn(store, sid, last)
        choices = turn["loopx_request"].get("advancement_choices")
        if choices is not None and (not isinstance(choices, dict) or choices.get(todo) != revision):
            return False
        base = choice_operation(choices) if choices else revision
        if not _owned_execution(actor, turn, base + _legacy_last(), choices, todo_id=None if choices else todo):
            return False
        if not reviewed_between(todo, ended, started):
            return False
        matched = False

        def retained(_operation: str, original: Mapping[str, Any], exhausted: bool, recovery: Mapping[str, Any] | None) -> None:
            nonlocal matched
            result = recovery or completed_native_execution(original) or {}
            matched = (exhausted and original["turn_id"] == turn["turn_id"]
                       and result["receipt"]["lineage"]["todo_id"] == todo)

        _next_advancement(
            store, actor, base=base, todo_ids=set(choices) if choices else {todo}, controller=controller,
            choices=choices, on_retained=retained, max_turns=_LEGACY_LENGTH, decision_for=lambda *_: None, index=index,
        )
        return matched

    result = {}
    for todo, revision in revisions.items():
        while True:
            following = _legacy_successor(revision)
            started = index.first.get((todo, following))
            if not started:
                result[todo] = revision
                break
            try:
                if confirmed(todo, revision, started):
                    revision = following
                    continue
            except (KeyError, OSError, RuntimeError, ValueError, TypeError):
                # An unreadable original is not evidence of a new route.
                pass
            break
    return result
