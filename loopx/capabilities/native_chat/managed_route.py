"""Verify reviewed work against settled replans without issuing new segment identities."""
from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from datetime import datetime
from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .managed_history import ManagedHistory

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "ReceiptBoundReplayPhase": ("loopx.control_plane.effect_program", "ReceiptBoundReplayPhase"),
    "SettlementIdentity": ("loopx.control_plane.effect_program", "SettlementIdentity"),
    "parse_vision_todo_delta_entries": (
        "loopx.control_plane.goals.goal_vision_read_model",
        "parse_vision_todo_delta_entries",
    ),
    "parse_timestamp": ("loopx.control_plane.runtime.time", "parse_timestamp"),
    "load_turn_journal": ("loopx.control_plane.turn_driver.journal_store", "load_turn_journal"),
    "turn_journal_path": ("loopx.control_plane.turn_driver.journal_store", "turn_journal_path"),
    "reviewed_work": ("loopx.control_plane.turn_driver.loop_controller", "reviewed_work"),
    "admitted_replan_obligation_and_packet": (
        "loopx.control_plane.turn_driver.replan_successor",
        "admitted_replan_obligation_and_packet",
    ),
    "interpret_turn_journal_projection": (
        "loopx.control_plane.turn_driver.turn_journal_runtime",
        "interpret_turn_journal_projection",
    ),
    "ManagedHistory": ("loopx.capabilities.native_chat.managed_history", "ManagedHistory"),
    "managed_history": ("loopx.capabilities.native_chat.managed_history", "managed_history"),
    "ADVANCEMENT_PROGRESS_STEP_PREFIX": (
        "loopx.capabilities.native_chat.managed_retry",
        "ADVANCEMENT_PROGRESS_STEP_PREFIX",
    ),
    "_owned_execution": ("loopx.capabilities.native_chat.managed_retry", "_owned_execution"),
    "choice_operation": ("loopx.capabilities.native_chat.managed_retry", "choice_operation"),
    "completed_native_execution": ("loopx.capabilities.native_chat.managed_retry", "completed_native_execution"),
    "replan_operation": ("loopx.capabilities.native_chat.managed_retry", "replan_operation"),
    "native_goal_source": ("loopx.capabilities.native_chat.steward_commands", "native_goal_source"),
    "is_advancement_attempt_suffix": (
        "loopx.capabilities.native_chat.steward_monitor_turns",
        "is_advancement_attempt_suffix",
    ),
}

# Historical sessions wrote .progress.7 followed by a hashed revision.
# This is a decoder for those receipts, not a limit on current work.
_LEGACY_LENGTH = 8
_REPORT_CLIENT_RE = re.compile(r"^managed\.report\.cadence_[a-f0-9]{64}(?:\.admission-retry)?$")


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    if name == "_LAST":
        return f"{_resolve('ADVANCEMENT_PROGRESS_STEP_PREFIX')}{_LEGACY_LENGTH - 1}"
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS) | {"_LAST"})


def owns_replan(actor: dict[str, Any], turn: dict[str, Any], obligation: str) -> bool:
    client = turn.get("client_turn_id")
    if not isinstance(client, str):
        return False
    operation = _resolve("replan_operation")(obligation)
    # A replan may itself have been retried after a quiet wait.
    prefix = "managed." + operation + ".review."
    if client.startswith(prefix):
        attempt = client[len(prefix):].split(".", 1)[0]
        if not attempt.isascii() or not attempt.isdigit() or attempt.startswith("0"):
            return False
        operation += ".review." + attempt
    return bool(_resolve("_owned_execution")(actor, turn, operation, None))


def _inline_replan_execution(
    store: Any, actor: dict[str, Any], turn: dict[str, Any],
) -> tuple[Mapping[str, Any], str] | None:
    """Extract the unique committed inline governance replan payload from a report or advancement Turn."""
    client = turn.get("client_turn_id")
    request = turn.get("loopx_request")
    if (
        store is None
        or not isinstance(client, str)
        or turn.get("status") != "completed"
        or turn.get("session_id") != actor.get("session_id")
        or turn.get("origin") != "native_loopx"
        or turn.get("loopx_execution") is not True
        or not isinstance(request, Mapping)
    ):
        return None
    if _REPORT_CLIENT_RE.fullmatch(client):
        if request.get("work_kind") != "report":
            return None
        expected_prefix = "managed-session.report."
    elif client.startswith("managed.advancement."):
        if request.get("work_kind") != "native_turn" or turn.get("_automatic_continuation") is not True:
            return None
        expected_prefix = "managed-session.advancement."
    else:
        return None
    req_actor = request.get("actor")
    if not isinstance(req_actor, Mapping) or any(
        req_actor.get(field) != actor.get(field)
        for field in ("session_id", "goal_id", "agent_id", "goal_instance_id")
    ):
        return None
    base_turn_instance_id = request.get("turn_instance_id")
    if not isinstance(base_turn_instance_id, str) or not base_turn_instance_id.startswith(expected_prefix):
        return None
    events_after = getattr(store, "events_after", None)
    if not callable(events_after):
        return None
    committed: list[Mapping[str, Any]] = []
    keys: set[str] = set()
    try:
        events = events_after(str(actor["session_id"]), str(turn["turn_id"]), None)
    except (OSError, ValueError):
        return None
    for event in events:
        if not isinstance(event, Mapping) or event.get("kind") != "native_loopx.replan_result":
            continue
        payload = event.get("payload")
        if (
            isinstance(payload, Mapping)
            and payload.get("status") == "committed"
            and payload.get("result_kind") == "replan_required"
            and isinstance(payload.get("resume_turn_key"), str)
        ):
            committed.append(payload)
            keys.add(payload["resume_turn_key"])
    if len(keys) != 1 or not committed:
        return None
    return committed[-1], base_turn_instance_id + ".replan"


def _reviewed_work(
    controller: Any, actor: dict[str, Any], turn: dict[str, Any], *,
    target: str | None = None, inline_replan: bool = False, store: Any = None,
) -> set[str]:
    """Read the original, settled replan. A Chat reply alone has no planning authority."""
    from ...cli_commands.turn_settlement_probes import read_original_settlement

    request = turn["loopx_request"]
    replan_turn_instance_id = request["turn_instance_id"]
    if inline_replan:
        extracted = _inline_replan_execution(store, actor, turn)
        if extracted is None:
            return set()
        execution, replan_turn_instance_id = extracted
    else:
        execution = _resolve("completed_native_execution")(turn)
    if not execution or not isinstance(execution.get("resume_turn_key"), str):
        return set()
    interrupted = execution if execution.get("ok") is False else None
    if not interrupted and (execution.get("result_kind") != "replan_required" or execution.get("status") != "committed"):
        return set()
    goal, agent, key = actor["goal_id"], actor["agent_id"], execution["resume_turn_key"]
    registry, root = _resolve("native_goal_source")(controller, goal)
    journal = _resolve("load_turn_journal")(_resolve("turn_journal_path")(root, goal_id=goal, turn_key=key))
    if not journal or journal.get("status") != "committed" or journal.get("result_kind") != "replan_required":
        return set()
    receipt = journal["receipt"]
    obligation = receipt["lineage"].get("replan_obligation_id")
    if not isinstance(obligation, str):
        return set()
    if key != receipt.get("turn_key") or (not inline_replan and not owns_replan(actor, turn, obligation)):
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
        item != target for _, item in _resolve("parse_vision_todo_delta_entries")(proposed.get("todo_delta"))
    ):
        return set()
    proof = _resolve("interpret_turn_journal_projection")(journal, goal_id=goal, agent_id=agent, turn_key=key)
    if proof["journal_status"] != "committed" or not all(proof[k] is True for k in (
        "journal_consistent", "turn_key_matches", "goal_matches", "owner_matches",
    )):
        return set()
    plan = journal["plan"]
    identity = _resolve("SettlementIdentity")(goal, agent, None, replan_turn_instance_id, replan_obligation_id=obligation)
    if plan["transaction"]["settlement_plan"]["identity"] != identity.as_dict():
        return set()
    admitted, _ = _resolve("admitted_replan_obligation_and_packet")(plan)
    if admitted["obligation_id"] != obligation:
        return set()
    settled = read_original_settlement(
        runtime_root=root, registry_path=registry, goal_ref=plan.get("goal_ref"), settlement_identity=identity,
    )
    row = settled.writeback_run
    if (settled.replay_phase != _resolve("ReceiptBoundReplayPhase").SETTLED or settled.delivery.failure is not None
            or not settled.spend_run or not row or row.get("settlement_identity") != identity.as_dict()):
        return set()
    saved = row["agent_vision"]
    if not isinstance(saved, Mapping):
        return set()
    if any(proposed.get(k) != saved.get(k) for k in ("path_delta", "stride_decision", "todo_delta")):
        return set()
    return _resolve("reviewed_work")(
        execution, row, actor=actor, turn_instance_id=replan_turn_instance_id,
        context=admitted["replan_context"]["context_id"], interrupted=interrupted,
    )


def _reviewed_targets(store: Any, controller: Any, actor: dict[str, Any],
                      review: Mapping[str, Any], todo: str) -> tuple[set[str], datetime] | None:
    # The discovery index only locates the original review.
    row = store.load_turn(actor["session_id"], review["id"])
    parse = _resolve("parse_timestamp")
    completed = parse(row["completed_at"])
    if (not completed or completed < review["start"] or parse(row["created_at"]) != review["start"]
            or row["turn_id"] != review["id"]):
        return None
    targets = _reviewed_work(
        controller, actor, row, target=todo, inline_replan=bool(review.get("inline_replan")), store=store,
    )
    return (targets, completed) if targets else None


def reviewed_after_wait(
    store: Any, controller: Any, actor: dict[str, Any], index: ManagedHistory | None,
    turn: Mapping[str, Any], todo: str,
) -> bool:
    """Only consult the latest review. Never scan past a superseding plan."""
    if not index or not index.replans:
        return False
    review = index.replans[-1]
    try:
        ended = _resolve("parse_timestamp")(turn.get("completed_at"))
        if not ended or review["start"] <= ended:
            return False
        plan = _reviewed_targets(store, controller, actor, review, todo)
        return plan is not None and todo in plan[0]
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        return False


def _verified_legacy_end(store: Any, controller: Any, actor: dict[str, Any], turn: dict[str, Any],
               todo: str, revision: str, index: ManagedHistory) -> bool:
    """Require the existing controller's entire history, including any recovered final receipt."""
    from .managed_goal_continuation import _next_advancement

    choices = turn["loopx_request"].get("advancement_choices")
    if choices is not None and (not isinstance(choices, dict) or choices.get(todo) != revision):
        return False
    base = _resolve("choice_operation")(choices) if choices else revision
    if not _resolve("_owned_execution")(actor, turn, base + _resolve("_LAST"), choices, todo_id=None if choices else todo):
        return False
    matched = False

    def retained(_operation: str, original: Mapping[str, Any], exhausted: bool, recovery: Mapping[str, Any] | None) -> None:
        nonlocal matched
        result = recovery or _resolve("completed_native_execution")(original) or {}
        matched = (exhausted and original["turn_id"] == turn["turn_id"]
                   and result["receipt"]["lineage"]["todo_id"] == todo)

    _next_advancement(
        store, actor, base=base, todo_ids=set(choices) if choices else {todo}, controller=controller,
        choices=choices, on_retained=retained, max_turns=_LEGACY_LENGTH, decision_for=lambda *_: None, index=index,
    )
    return matched


def _legacy_successor(revision: str) -> str:
    # At most one successor per exhausted segment, even across multiple replans.
    return "advancement." + hashlib.sha256((revision + ".reviewed").encode()).hexdigest()[:40]


def _last_slot(ref: Mapping[str, Any]) -> bool:
    client = str(ref["client"])
    _, marker, suffix = client.partition(_resolve("_LAST"))
    return bool(marker) and _resolve("is_advancement_attempt_suffix")(suffix)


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
    parse_ts = _resolve("parse_timestamp")
    sid = actor["session_id"]
    if index is None:
        index = _resolve("managed_history")(store, sid, revisions)
    plans: dict[str, tuple[set[str], datetime]] = {}

    def confirmed(todo: str, revision: str, started: datetime) -> bool:
        last = index.last.get((todo, revision))
        if not last or not _last_slot(last):
            return False
        limit = store.load_turn(sid, last["id"])
        ended = parse_ts(limit["completed_at"])
        if not ended:
            return False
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
                return _verified_legacy_end(store, controller, actor, limit, todo, revision, index)
        return False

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
