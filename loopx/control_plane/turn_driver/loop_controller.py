"""Public Python value objects and transport for the typed Turn controller.

Receipt qualification and ordered continuation live in loop_controller.ts.
The exported classes retain their existing Python API; no model, scheduler or
settlement effect is executed by this boundary.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple

from ..effect_program import SettlementIdentity
from ..effect_runtime import (
    effect_runtime_projection_result,
    effect_runtime_request_scope,
    source_number_tokens,
)
from ..quota.effective_action import EffectiveAction
from .driver import _historical_route_text
from .transaction import LoopXTurnResultKind
from .turn_contract_generated import LoopDisposition as LoopDisposition

LOOP_CONTROLLER_DISPOSITION_SCHEMA_VERSION = "loop_turn_loop_disposition_v0"
BOUNDED_TURN_BUDGET_SCHEMA_VERSION = "loop_bounded_turn_budget_v0"
VALIDATED_TURN_RECEIPT_SCHEMA_VERSION = "loop_validated_turn_receipt_v0"


def _controller_result(operation: str, **facts: Any) -> dict[str, Any]:
    decision = facts.get("decision")
    if isinstance(decision, Mapping):
        facts["decision"] = dict(decision)
        if "contract_binding" not in decision:
            # Recorded v0 decisions retain their original scalar codec. New
            # complete sources use their exact number tokens below.
            facts["historical_route_text"] = _historical_route_text(decision)
    # JSON numbers erase Python's int/float distinction and round large ints.
    # These are exact scalar codec facts, not precomputed admission decisions.
    source = facts.get({"receipt": "execution", "pending_after_failure": "execution", "disposition": "receipt"}.get(operation, "journal"))
    if isinstance(source, Mapping):
        failure = source.get("host_failure")
        scalars = {"host_attempt_count": source.get("host_attempt_count"),
                   "failure_attempt": failure.get("attempt") if isinstance(failure, Mapping) else None,
                   "observed_attempt": facts.get("observed_attempt"),
                   "observed_max_attempts": facts.get("observed_max_attempts")}
        facts["integer_facts"] = {
            key: str(value) if type(value) is int else None for key, value in scalars.items()
        }
    request = {"operation": operation, **facts}
    if isinstance(decision, Mapping) and "contract_binding" in decision:
        tokens = source_number_tokens(decision)
        if tokens:
            request["decision_source_number_tokens"] = tokens
    journal = facts.get("journal")
    if isinstance(journal, Mapping):
        tokens = source_number_tokens(journal)
        if tokens:
            request["source_number_tokens"] = tokens
    payload = effect_runtime_projection_result("turn.controller", request)
    if not isinstance(payload, dict):
        raise RuntimeError("TypeScript Turn controller returned an invalid response")
    if payload.get("ok") is False and isinstance(payload.get("message"), str):
        if payload.get("error_type") == "TypeError":
            raise TypeError(payload["message"])
        if payload.get("error_type") == "ValueError":
            raise ValueError(payload["message"])
    value = payload.get("value")
    if payload.get("ok") is not True or not isinstance(value, dict):
        raise RuntimeError("TypeScript Turn controller returned an invalid response")
    for record in (value, value.get("host_failure"), value.get("retry_continuation")):
        if isinstance(record, dict) and isinstance(record.get("attempt"), str):
            record["attempt"] = int(record["attempt"])
    return value


class ValidatedTurnReceipt:
    """A controller view qualified from one complete Turn execution.

    Material results are admitted only when the public execution proves the
    M7 typed settlement receipt sequence, one stable effect identity, durable
    writeback and spend, and a completed scheduler handoff. Todo completion
    additionally retains its durable continuation outcome so a local Todo
    completion cannot be confused with Goal terminal closure.
    """

    __slots__ = (
        "lineage",
        "host_failure",
        "task_failure",
        "result_kind",
        "settlement_effect_id",
        "status",
        "todo_completion",
        "turn_key",
    )

    def __init__(
        self,
        *,
        result_kind: LoopXTurnResultKind,
        status: str,
        lineage: Mapping[str, str],
        turn_key: str | None,
        host_failure: Mapping[str, Any] | None = None,
        task_failure: Mapping[str, Any] | None = None,
        settlement_effect_id: str | None = None,
        todo_completion: Mapping[str, Any] | None = None,
    ) -> None:
        self.result_kind = result_kind
        self.status = status
        self.lineage = {
            "goal_id": str(lineage.get("goal_id") or ""),
            "agent_id": str(lineage.get("agent_id") or ""),
            "todo_id": str(lineage.get("todo_id") or ""),
            **({"request_binding_id": lineage["request_binding_id"]} if lineage.get("request_binding_id") else {}),
        }
        self.turn_key = turn_key
        self.host_failure = dict(host_failure or {}) or None
        self.task_failure = dict(task_failure or {}) or None
        self.settlement_effect_id = settlement_effect_id
        self.todo_completion = dict(todo_completion or {}) or None

    @classmethod
    def from_execution(
        cls, execution_payload: Mapping[str, Any], *, request_identity: SettlementIdentity | None = None,
        interrupted: Mapping[str, Any] | None = None, original_task: Mapping[str, Any] | None = None,
        retirement: Mapping[str, Any] | None = None,
    ) -> ValidatedTurnReceipt:
        value = _controller_result("receipt", execution=(
            dict(execution_payload) if isinstance(execution_payload, Mapping) else {}
        ), **({"request_identity": request_identity.as_dict()} if request_identity is not None else {}),
           **({"original_task": dict(original_task)} if original_task is not None else {}),
           **({"retirement": dict(retirement)} if retirement is not None else {}),
           **_interrupted_facts(interrupted))
        return cls._from_qualified(value)

    @classmethod
    def _from_qualified(cls, value: Mapping[str, Any]) -> ValidatedTurnReceipt:
        return cls(
            result_kind=LoopXTurnResultKind(value["result_kind"]),
            status=value["status"], lineage=value["lineage"], turn_key=value["turn_key"],
            settlement_effect_id=value["settlement_effect_id"],
            host_failure=value.get("host_failure"), task_failure=value.get("task_failure"),
            todo_completion=value.get("todo_completion"),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": VALIDATED_TURN_RECEIPT_SCHEMA_VERSION,
            "result_kind": self.result_kind.value,
            "status": self.status,
            "lineage": dict(self.lineage),
            "turn_key": self.turn_key,
            "settlement_effect_id": self.settlement_effect_id,
            **({"task_failure": dict(self.task_failure)} if self.task_failure else {}),
            **(
                {"host_failure": dict(self.host_failure)}
                if self.host_failure
                else {}
            ),
            **(
                {"todo_completion": dict(self.todo_completion)}
                if self.todo_completion
                else {}
            ),
        }


class BoundedTurnBudget:
    """A provider-neutral bounded Turn budget tied to one lineage.

    Construction enforces strict integer domains (booleans are rejected) and a
    sane range, so the transition never guesses an unbounded continuation.
    """

    __slots__ = ("completed_turns", "lineage", "max_turns")

    def __init__(
        self,
        *,
        lineage: Mapping[str, str],
        max_turns: int,
        completed_turns: int,
    ) -> None:
        if type(max_turns) is not int:
            raise ValueError("bounded turn budget max_turns must be an int")
        if type(completed_turns) is not int:
            raise ValueError("bounded turn budget completed_turns must be an int")
        if max_turns <= 0:
            raise ValueError("bounded turn budget max_turns must be > 0")
        if completed_turns < 0:
            raise ValueError("bounded turn budget completed_turns must be >= 0")
        if completed_turns > max_turns:
            raise ValueError(
                "bounded turn budget completed_turns must be <= max_turns"
            )
        self.lineage = {
            "goal_id": str(lineage.get("goal_id") or ""),
            "agent_id": str(lineage.get("agent_id") or ""),
            "todo_id": str(lineage.get("todo_id") or ""),
        }
        if not all(self.lineage.values()):
            raise ValueError("bounded turn budget is missing goal/agent/todo lineage")
        self.max_turns = max_turns
        self.completed_turns = completed_turns

    def to_mapping(self) -> dict[str, Any]:
        return {
            "schema_version": BOUNDED_TURN_BUDGET_SCHEMA_VERSION,
            "lineage": dict(self.lineage),
            "max_turns": self.max_turns,
            "completed_turns": self.completed_turns,
        }

    def _transport(self) -> dict[str, Any]:
        return {**self.to_mapping(), "max_turns": str(self.max_turns), "completed_turns": str(self.completed_turns)}

    @property
    def remaining(self) -> int:
        return self.max_turns - self.completed_turns


def continuation_candidates(
    rows: Sequence[dict[str, Any]], agent: str, guard: Mapping[str, Any], *,
    reserved_prefixes: tuple[str, ...] = (),
) -> dict[str, dict[str, Any]]:
    """Adapt the full snapshot without transporting Todo text or capability payloads."""
    from ..work_items.planning_inventory import actionable_advancement

    by_id = {r["todo_id"]: r for r in rows if isinstance(r.get("todo_id"), str)}
    summary = guard.get("agent_todo_summary")
    selected = guard.get("selected_todo")
    facts = []
    for row in rows:
        deps = row.get("depends_on")
        facts.append({
            **{k: row.get(k) for k in ("todo_id", "status", "claimed_by", "task_class", "resume_ready",
                                       "action_kind", "priority", "created_at")},
            "actionable": actionable_advancement(row, agent),
            "reserved": str(row.get("target_key") or "").startswith(reserved_prefixes),
            "dependencies": [d.get("todo_id") if isinstance(d, Mapping) else d
                             for d in deps if isinstance(d, (str, Mapping))] if isinstance(deps, list) else [],
        })
    result = _controller_result(
        "continuation_candidates", agent=agent, rows=facts,
        selected=selected.get("todo_id") if isinstance(selected, Mapping) else None,
        summary={lane: [r.get("todo_id") for r in items if isinstance(r, Mapping)]
                 for lane, items in summary.items() if isinstance(items, list)} if isinstance(summary, Mapping) else {},
    )
    return {key: by_id[key] for key in result["ids"]}


def selection_facts(execution: Mapping[str, Any]) -> dict[str, Any]:
    """Omit provider output while preserving an invalid or absent choice as such."""
    if "agent_selection" not in execution:
        return {}
    selection = execution["agent_selection"]
    return {"agent_selection": ({key: selection.get(key) for key in ("todo_id", "host_invoked")}
                                if isinstance(selection, Mapping) else None)}


def _execution_facts(execution: Mapping[str, Any]) -> dict[str, Any]:
    """Transport receipt facts only, without the provider response or task text."""
    facts = {k: execution[k] for k in (
        "schema_version", "ok", "status", "dry_run", "replayed", "execution_mode", "result_kind",
        "receipt", "effects", "scheduler", "quota_slot_spend_count",
    ) if k in execution}
    settlement = execution.get("settlement_result")
    if isinstance(settlement, Mapping):
        facts["settlement_result"] = {k: settlement.get(k) for k in ("ok", "failure", "receipts")}
    if "host_failure" in execution:
        facts["host_failure"] = None  # Preserve presence without the provider response.
    facts.update(selection_facts(execution))
    facts.update(turn_start_hook_facts(execution))
    return facts


def pending_after_failure(execution: Mapping[str, Any], *, resuming: bool) -> dict[str, Any]:
    """Send recovery facts only. Provider output and task text stay local."""
    facts = {k: execution[k] for k in (
        "error_code", "effects", "result_kind", "resume_turn_key", "validation_stage",
        "journal_observation", "recovery_decision", "host_failure",
    ) if k in execution}
    for key, field in (("validation", "status"), ("recovery", "planned")):
        source = execution.get(key)
        if isinstance(source, Mapping):
            facts[key] = {field: source.get(field)}
    return _controller_result("pending_after_failure", execution=facts, resuming=resuming)


def _interrupted_facts(failure: Mapping[str, Any] | None) -> dict[str, Any]:
    return {} if failure is None else {"interrupted": interrupted_execution_facts(failure)}


def interrupted_execution_facts(failure: Mapping[str, Any]) -> dict[str, Any]:
    """Use the same bounded invocation evidence for admission and receipt readback."""
    facts = _execution_facts(failure)
    facts.update((key, failure[key]) for key in (
        "resume_turn_key", "mode", "effects_scope", "journal_observation", "error_code",
    ) if key in failure)
    return facts


def reviewed_work(
    execution: Mapping[str, Any], writeback: Mapping[str, Any], *,
    actor: Mapping[str, Any], turn_instance_id: str, context: str,
    interrupted: Mapping[str, Any] | None = None,
) -> set[str] | None:
    """Qualify one original review receipt and its settled decision with the shared owners."""
    from ..work_items.replan_context_codec import replan_evidence_rows

    lane = {key: actor[key] for key in ("goal_id", "agent_id")}
    rows = replan_evidence_rows([writeback], **lane, include_decisions=True)
    if len(rows) != 1:
        return None
    result = _controller_result(
        "reviewed_work", execution=_execution_facts(execution), actor=lane, row=rows[0],
        turn_instance_id=turn_instance_id, context=context,
        **_interrupted_facts(interrupted),
    )
    # An authenticated review may have no actionable work. An unproven
    # invocation cannot supply either a history answer or scheduling targets.
    return set(result["todo_ids"]) if result.get("settled") is True else None


def turn_start_hook_facts(execution: Mapping[str, Any], *, retry: bool = False) -> dict[str, Any]:
    """Omit provider context. A damaged dispatch must remain distinct from an absent one."""
    field = "turn_start_capability_hook_dispatch"
    if field not in execution:
        return {}
    dispatch = execution[field]
    if not isinstance(dispatch, Mapping):
        return {field: None}

    def row_facts(row: Any) -> dict[str, Any]:
        if not isinstance(row, Mapping):
            return {}
        facts = {k: row.get(k) for k in ("local_private_state_mutated", "external_writes_performed")}
        if retry:
            facts.update({k: row.get(k) for k in ("schema_version", "phase", "status")})
            facts["has_error"] = row.get("error_code") is not None
            if isinstance(row.get("agent_read_required"), bool):
                facts["agent_read_required"] = row["agent_read_required"]
            readback = row.get("readback")
            if isinstance(readback, Mapping):
                facts["readback"] = {k: readback.get(k) for k in ("ok", "state_written", "todo_write_performed")}
                if isinstance(readback.get("degraded"), bool):
                    facts["readback"]["degraded"] = readback["degraded"]
        return facts

    results = dispatch.get("results")
    hook = {k: dispatch[k] for k in ("schema_version", "phase", "uncertain_local_effects") if k in dispatch}
    hook["results"] = [row_facts(row) for row in results] if isinstance(results, list) else None
    if retry:
        hook.update({k: dispatch.get(k) for k in ("registered_count", "invoked_count")})
        hook["failures"] = [] if dispatch.get("failures") == [] else None
    return {field: hook}


class ScheduledTurnCheck(NamedTuple):
    """Keep a later settlement distinct from the invocation that selected the work."""

    execution: Mapping[str, Any]
    exhausted: bool = False
    stop_observation: Mapping[str, Any] | None = None
    recovered_progress: Mapping[str, Any] | None = None
    review_observation: Mapping[str, Any] | None = None
    watch_observation: Mapping[str, Any] | None = None

    def facts(self) -> dict[str, Any]:
        result = (interrupted_execution_facts(self.execution) if "status" not in self.execution
                  else _execution_facts(self.execution))
        check: dict[str, Any] = {"execution": result, "exhausted": self.exhausted}
        if "journal_observation" in self.execution:
            result["journal_observation"] = self.execution["journal_observation"]
        if self.stop_observation:
            check["stop_observation"] = self.stop_observation
        failed_stop = self.stop_observation and self.execution.get("status") == "failed"
        if self.watch_observation or self.review_observation or failed_stop:
            result.update({k: self.execution[k] for k in (
                "mode", "host", "resume_turn_key", "host_failure", "validation_stage", "validation", "admission",
            ) if k in self.execution})
        if failed_stop:
            result.update(turn_start_hook_facts(self.execution, retry=True))
        elif self.execution.get("status") == "failed" and "host_failure" in self.execution:
            result["host_failure"] = self.execution["host_failure"]
        result.update({k: self.execution[k] for k in ("error_code", "quota_reset_seconds") if k in self.execution})
        if self.watch_observation:
            check["watch_observation"] = self.watch_observation
        if self.review_observation:
            if "effects_scope" in self.execution:
                result["effects_scope"] = self.execution["effects_scope"]
            check["review_observation"] = self.review_observation
        if self.recovered_progress:
            result.update({k: self.execution.get(k) for k in ("mode", "effects_scope", "resume_turn_key")})
            check["recovered_progress"] = _execution_facts(self.recovered_progress)
        return check


def executor_window(
    source: str, target: str, transitions: Sequence[tuple[str, str, object]], stop: Any, start: Any,
) -> dict[str, Any]:
    return dict(source=source, target=target, stop=_instant(stop), start=_instant(start),
                transitions=[{"source": a, "target": b, "at": _instant(at)} for a, b, at in transitions])


def _instant(value: object) -> str | None:
    from ..runtime.time import parse_timestamp

    stamp = parse_timestamp(value)
    return stamp.isoformat(timespec="microseconds") if stamp else None


def direct_progress_eligible(
    progress: Mapping[str, Any], *, stop: Any, start: Any, end: Any, upper: Any, following: bool,
    source: str, target: str, transitions: Sequence[tuple[str, str, object]], actor: Mapping[str, Any],
    todo_id: str, prior: ScheduledTurnCheck | None, indexed: bool,
) -> bool:
    """Use exact, fixed-width UTC times. Millisecond rounding can reverse adjacent Turns."""
    return _controller_result(
        "direct_progress", progress=_progress_facts(progress), todo_id=todo_id,
        actor={key: actor.get(key) for key in ("goal_id", "agent_id")},
        end=_instant(end), upper=_instant(upper), following=following, indexed=indexed,
        **executor_window(source, target, transitions, stop, start),
        **(prior.facts() if prior else {}),
    )["eligible"] is True


def scheduled_turn_followups(
    decision: Mapping[str, Any], executions: Sequence[ScheduledTurnCheck], *,
    actor: Mapping[str, Any], obligation: str | None = None, wait_count: int = 0,
    review_history: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Submit adjacent receipt facts once per current Quota snapshot, preserving order."""
    if not executions:
        return []
    from ..quota.live_decision_turn_reads import review_delegations

    result = _controller_result(
        "scheduled_followup", decision=decision, obligation=obligation, wait_count=wait_count,
        pending_delegation=review_delegations(decision, actor.get("agent_id", "")) if obligation else None,
        actor={key: actor.get(key) for key in ("goal_id", "agent_id")},
        checks=[check.facts() for check in executions],
        **(review_history or {}),
    )
    followups = result.get("followups", [])
    if not isinstance(followups, list):
        raise RuntimeError("TypeScript Turn controller returned invalid followups")
    if review_history is not None and followups:
        review_history["host_failure_count"] = result["host_failure_count"]
    return followups


def decide_loop_disposition(
    *,
    turn_receipt: ValidatedTurnReceipt | None,
    quota_decision: Mapping[str, Any],
    predecessor_turn_key: str | None = None,
    bounded_turn_budget: BoundedTurnBudget | None = None,
) -> dict[str, Any]:
    """Transport complete facts; the TS owner preserves ordered early returns."""
    with effect_runtime_request_scope():
        return _controller_result(
            "disposition", receipt=turn_receipt.to_mapping() if turn_receipt else None,
            decision=quota_decision, predecessor_turn_key=predecessor_turn_key,
            budget=bounded_turn_budget._transport() if bounded_turn_budget is not None else None,
        )


_DecisionBuilder = Callable[[], Mapping[str, Any] | None]


def _progress_facts(
    execution: Mapping[str, Any], observation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if observation and execution.get("status") == "failed":
        return ScheduledTurnCheck(execution, stop_observation=observation).facts()["execution"]
    if "status" not in execution:
        return interrupted_execution_facts(execution)
    facts = _execution_facts(execution)
    if "todo_completion" in execution:
        facts["todo_completion"] = execution["todo_completion"]
    return facts


def progress_identity(execution: Mapping[str, Any]) -> tuple[str, str, str, str, str] | None:
    """Project only immutable identities for a single TS-qualified progress receipt."""
    try:
        budget = BoundedTurnBudget(lineage=execution["receipt"]["lineage"], max_turns=1, completed_turns=1)
        history = _controller_result("progress_history", executions=[_progress_facts(execution)],
                                     budget=budget._transport())
        record, = history["latest"]
        receipt = ValidatedTurnReceipt._from_qualified(record)
        if (receipt.result_kind is LoopXTurnResultKind.VALIDATED_PROGRESS
                and receipt.turn_key and receipt.settlement_effect_id):
            return (receipt.lineage["goal_id"], receipt.lineage["agent_id"], receipt.lineage["todo_id"],
                    receipt.turn_key, receipt.settlement_effect_id)
    except (ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def resolve_validated_progress_continuation_step(
    *,
    prior_executions: Sequence[Mapping[str, Any]],
    lineage: Mapping[str, str],
    max_turns: int | None = None,
    quota_decision: Mapping[str, Any] | None = None,
    decision_builder: _DecisionBuilder | Mapping[str, _DecisionBuilder] | None = None,
    allow_host_execution_preparation: bool = False,
    on_stop: Callable[[ValidatedTurnReceipt | None, Mapping[str, Any] | None], None] | None = None,
    stop_observation: Mapping[str, Any] | None = None,
    closed_windows: Mapping[str, Mapping[str, Any]] | None = None,
) -> int | None:
    """Resolve the next bounded validated_progress step via the canonical TS controller.

    Prior executions and closed windows are checked in one TypeScript request,
    bounded by ``BoundedTurnBudget``, and—when a full
    ``quota_decision`` is supplied—checked via ``decide_loop_disposition``. Fails closed
    (``None``) on any unqualified receipt, non-progress result, lineage mismatch, or
    exhausted budget. For alternating choices, bind one lazy decision builder
    per Todo and use the final Todo's lineage. No builder runs until every
    receipt and the shared budget have been checked.
    """
    # A managed wake requests exactly one successor. The budget object
    # scopes this controller invocation; the live Quota owner must still
    # admit each selected Todo. Explicit finite budgets keep their semantics.
    quota_bound = max_turns is None
    if max_turns is None:
        max_turns = len(prior_executions) + 1
    if not prior_executions or type(max_turns) is not int or max_turns <= 0:
        return None
    expected_goal = str(lineage.get("goal_id") or "")
    expected_agent = str(lineage.get("agent_id") or "")
    expected_todo = str(lineage.get("todo_id") or "")
    if not (expected_goal and expected_agent and expected_todo):
        return None
    if len(prior_executions) > max_turns:
        return None
    expected_lineage = {
        "goal_id": expected_goal,
        "agent_id": expected_agent,
        "todo_id": expected_todo,
    }
    budget = BoundedTurnBudget(lineage=expected_lineage, max_turns=max_turns, completed_turns=len(prior_executions))
    with effect_runtime_request_scope():
        if any(not isinstance(execution, Mapping) for execution in prior_executions):
            return None
        runs = [
            _progress_facts(run, stop_observation if i == len(prior_executions) - 1
                            else (closed_windows or {}).get(str(run.get("resume_turn_key"))))
            for i, run in enumerate(prior_executions)
        ]
        builders: dict[str, _DecisionBuilder | None]
        args: dict[str, Any] = {}
        if quota_bound and closed_windows:
            args["closed_windows"] = closed_windows
        if stop_observation is not None:
            args["stop_observation"] = stop_observation
        if isinstance(decision_builder, Mapping):
            builders = dict(decision_builder)
            args["todo_ids"] = list(builders)
        else:
            builders = {expected_todo: decision_builder}
        try:
            history = _controller_result("progress_history", executions=runs, budget=budget._transport(), **args)
            if history.get("requires_window") is True:
                if quota_bound and on_stop is not None:
                    on_stop(None, None)
                return None
            latest = [ValidatedTurnReceipt._from_qualified(record) for record in history["latest"]]
            receipts = {r.lineage["todo_id"]: r for r in latest}
            if (not receipts or len(latest) != len(receipts) or receipts.keys() != builders.keys()
                    or expected_todo not in receipts):
                return None
        except (ValueError, KeyError, TypeError):
            return None
        final = receipts[expected_todo]
        if final.status == "stopped" or history.get("exhausted") is True:
            if on_stop is not None:
                on_stop(final, history.get("stop_window"))
            return None
        if history.get("exhausted") is not False:
            return None
        if decision_builder is not None and quota_decision is not None:
            raise ValueError("supply one Quota decision source")
        for tid, receipt in receipts.items():
            builder = builders[tid]
            decision = builder() if builder is not None else quota_decision
            if quota_bound and decision is None:
                return None
            if not _allows_progress_continuation(
                receipt, decision, budget=BoundedTurnBudget(
                    lineage=receipt.lineage, max_turns=max_turns, completed_turns=len(prior_executions),
                ), allow_host_execution_preparation=allow_host_execution_preparation,
            ):
                return None
    return len(prior_executions)


def continuation_decision(decision: Mapping[str, Any]) -> Mapping[str, Any]:
    """Use the same Turn envelope for a bound candidate and ordinary progress."""
    from ..quota.turn_envelope import compose_turn_decision

    if decision.get("schema_version") == "loopx_turn_envelope_v1" or "contract_binding" in decision:
        return decision
    return compose_turn_decision(dict(decision))


def _allows_progress_continuation(
    latest_receipt: ValidatedTurnReceipt, quota_decision: Mapping[str, Any] | None, *,
    budget: BoundedTurnBudget, allow_host_execution_preparation: bool,
) -> bool:
    expected_goal = latest_receipt.lineage["goal_id"]
    expected_agent = latest_receipt.lineage["agent_id"]
    expected_todo = latest_receipt.lineage["todo_id"]
    if latest_receipt.result_kind is LoopXTurnResultKind.REPLAN_REQUIRED and quota_decision is None:
        return False
    if quota_decision is not None:
        from .codex_execution_preparation import compact_execution_preparation_request

        try:
            decision_for_controller = continuation_decision(quota_decision)
            disposition = decide_loop_disposition(
                turn_receipt=latest_receipt,
                quota_decision=decision_for_controller,
                predecessor_turn_key=latest_receipt.turn_key,
                bounded_turn_budget=budget,
            )
        except (ValueError, KeyError, TypeError):
            return False
        effective_disposition = disposition
        if latest_receipt.result_kind is LoopXTurnResultKind.REPLAN_REQUIRED:
            action_block = quota_decision.get("action")
            selected_todo = quota_decision.get("selected_todo") or (
                action_block.get("selected_todo")
                if isinstance(action_block, Mapping)
                else None
            )
            disp_lineage = disposition.get("lineage")
            if not (
                disposition.get("disposition") == LoopDisposition.REPLAN.value
                and isinstance(disp_lineage, Mapping)
                and disp_lineage.get("goal_id") == expected_goal
                and disp_lineage.get("agent_id") == expected_agent
                and disp_lineage.get("todo_id") == expected_todo
                and isinstance(selected_todo, Mapping)
                and selected_todo.get("todo_id") == expected_todo
                and selected_todo.get("claimed_by") in (None, expected_agent)
            ):
                return False
            try:
                effective_disposition = decide_loop_disposition(
                    turn_receipt=None,
                    quota_decision=decision_for_controller,
                    bounded_turn_budget=budget,
                )
            except (ValueError, KeyError, TypeError):
                return False
        if effective_disposition.get("disposition") != LoopDisposition.RUN_NOW.value:
            if not (
                allow_host_execution_preparation
                and effective_disposition.get("disposition") == LoopDisposition.WAIT.value
                and (
                    quota_decision.get("should_run") is True
                    or quota_decision.get("decision") == "run"
                )
                and quota_decision.get("effective_action") == EffectiveAction.NORMAL_RUN.value
            ):
                return False
            prep = compact_execution_preparation_request(quota_decision)
            if not (
                isinstance(prep, Mapping)
                and prep.get("goal_id") == expected_goal
                and prep.get("agent_id") == expected_agent
                and prep.get("todo_id") == expected_todo
            ):
                return False
    return True
