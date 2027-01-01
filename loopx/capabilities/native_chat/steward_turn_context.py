"""Steward followup/governance context projection, action validation, and prompt helpers."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shlex
from typing import Protocol, cast

from ...control_plane.effect_runtime import EffectRuntimeRejected
from .turn_feedback import incomplete_turn_feedback
from .steward_turn_common import (
    StewardTurnHostProtocol,
    _USER_ACTION_DEDUPE_KEY,
    as_dict,
    as_dict_list,
    as_mapping,
    as_optional_dict,
    as_str,
)

_GOVERNANCE_CONTRACT_REMINDER = (
    "\nGovernance contract reminder: Settle the pending autonomous replan by returning `result_kind='replan_required'` (or `'wait'` only if required evidence is genuinely unavailable). "
    "Keep each `work_evidence` and `validation_evidence` item <=200 chars (1-8 public-safe items, <=1200 chars total per field) with zero local file paths. "
    "Use the review's decision_followthrough with the member-specific evidence and deferred IDs below. "
    "With staged or inline `writeback`, set `agent_vision_json` (JSON string of `goal_vision_replan_contract_v0`) keeping total counted text <=1400 chars (hard cap 1800; keep each `stride_decision` plan/reason/probe field <=60 chars), and omit `vision_unchanged_reason`. "
    "If keeping `current_agent_vision.vision_patch` identical, set `path_delta_mode='unchanged'` and `path_delta.outcome='continue'` (or `'no_change'`); if updating any `vision_patch` field or creating an initial baseline, set `path_delta_mode='material_replan'` and `path_delta.outcome='replan'`. "
    "Populate `path_delta.evidence_refs` from `review.recent_evidence` (1-3 IDs), `todo_delta` (<=8) using `retain:<todo_id>` for every ID in `review.current_agent_overdue_ready_deferred_todo_ids` first, then verified `open_agent_todos`. If the overdue count exceeds the supplied IDs, return `wait`. When `writeback.writeback_contract.periodic_review` is offered, answer it once as instructed there. Only an explicit eligible review=false omits the stride. Otherwise when `writeback.stride_control.required_on_periodic_review` is true include `agent_vision.stride_decision` using `stride_control.compact_authoring` (`stride_decision_v3`: string axes + 2-field `next_probe`) or full `stride_control` (`stride_decision_v2`), with exact `reference_context_id` and `reference_obligation_id` from `stride_control` (plus `previous_review` when `previous_decision_ref` is non-null). "
    "For `previous_review`, set `reference_decision_ref` to `review.decision_followthrough.previous_decision.evidence_ref` and populate `evidence_refs` ONLY with delivered `evidence_ref` IDs from `review.recent_evidence`, `review.decision_followthrough.observations`, or `review.decision_followthrough.ordinary_work.evidence` (never cite `previous_decision.evidence_ref`, `history_evidence_ref`, or undelivered IDs). "
    "If `review.decision_followthrough.observations` and `ordinary_work.evidence` are empty, set `adoption='unknown'`, `information_gain='unknown'`, and `goal_gain='unknown'`; if `planned_work` is non-empty and none of your cited `evidence_refs` appear in `planned_work[*].observation_refs` or `ordinary_evidence_refs` (or `execution_and_goal_gain=='unknown'`), set `adoption='unknown'` and `goal_gain='unknown'`. "
    "Excerpts are bounded. Use the supplied Quota readers for missing details. "
    "A null current_agent_vision means no active plan. Missing member fields are unknown. "
    "Open Todos may include unclaimed work. Check ownership before retaining a task. "
    "Return only the single typed JSON object without invoking periodic-report CLI commands or inspecting host source code."
)

_STEWARD_ADVANCEMENT_INSTRUCTIONS = (
    "\nSteward advancement instructions: Evaluate the monitor prompt and signal snapshot against authorized recipients (`context_delegation.targets`), prior receipts (`prior_handoff_receipts`, avoid duplicate delivery for unchanged PR@headRefOid), and open user todos (`open_user_todos`). "
    "A PR@headRefOid counts as already handed off only when a delivered receipt (`prior_handoff_receipts[*].subject`) or an exact-head Inbox record proves it. Earlier report prose, failed or unsettled turns, and claims that `main` already covers the change are not delivery; a stalled open PR that `main` supersedes still needs one handoff asking its owner to close or rebase it. "
    "When `signal_snapshot.repository_snapshot.items` is present, each PR carries `mergeable`, `checks_summary`, `bypassed_gates`, `stalled_since`, `author_replied_after_request_changes`, optional `stalled_bucket` (`awaiting_maintainer_reply` | `under_24h` | `24h_to_72h` | `72h_plus` | `7d_plus`), and `review_summary` (`effective_verdict`, `has_review_conflict`, `stale_review_count`, `latest_request_changes_review_id`, `stalled_since`, `author_replied_after_request_changes`, `approval_sources` including `independent_review` for exact-head OWNER/MEMBER/COLLABORATOR/CONTRIBUTOR non-author non-bot approvals alongside model-declared approvals, and `exact_head_reviews` with `author_association`, `author_is_bot`, `independent_review`, `reviewer_declaration`, `valid_verdict_review`, `author_owned_fallback`). Keep triage read-only; never execute merges here. "
    "You may include optional top-level JSON fields alongside the normal kernel fields: "
    "`context_handoff` (single object or array <=32 of {goal_id, agent_id, brief} with `schema_version='collaboration_brief_v0'` and `inputs=[]` when referencing URLs/PRs, restricted to `context_delegation.targets`), "
    "`steward_owner_report` (optional non-empty Markdown string <=24000 chars or `{markdown}`; for longer reports use only `{markdown_parts: string[]}`, 1..8 nonblank sections of <=24000 chars each joined with a newline in order. Keep all items and full links. One report goes to the bound Steward App and Feishu conversation; omit or set `null` when silent/no report should be sent), "
    "and `steward_user_actions` (array <=16 of {dedupe_key, priority:'P0'|'P1'|'P2', text}; do NOT emit per-PR `steward_user_actions` when the monitor prompt asks for an aggregated report). Keep each `work_evidence` and `validation_evidence` item <=200 chars (1-8 items, <=1200 chars total per field). Set `result_kind='validated_completion'` when triage/handoff/report/user-action preparation is complete.\n"
    "For a stalled delegation use only `{goal_id, agent_id, followup_key}` from an eligible observation in `context_handoff`. This flags the original Inbox item once. Never resend the brief or request execution. "
    "When `signal_snapshot.repository_snapshot.repositories` spans multiple repositories, each PR item carries `repository` (`owner/repo`); deduplicate by `owner/repo#PR@headRefOid` and never leak private-repository code, manifests, or internal details into public repositories or public channels.\n"
    "Steward monitor & dedupe context (data):\n"
)


class _CalendarTasksProtocol(Protocol):
    def admission(self, request: Mapping[str, object]) -> dict[str, object]: ...


class ExecutionReportServiceProtocol(Protocol):
    """Periodic report service surface used during Turn execution and delivery."""

    def current_window(self, owner_key: str) -> tuple[dict[str, object] | None, dict[str, object] | None]: ...

    def prepare(
        self,
        request: Mapping[str, object],
        adapter: object,
        *,
        authorization_scope_id: object,
    ) -> str: ...

    def freeze(self, request: Mapping[str, object], candidate: Mapping[str, object]) -> object: ...

    def publish(self, session_id: str, window: Mapping[str, object]) -> bool: ...


def require_followup_source(
    todos: list[dict[str, object]], source_id: str, agent_id: object,
) -> dict[str, object]:
    source = next((row for row in todos if row.get("todo_id") == source_id), None)
    if (not source or source.get("task_class") != "continuous_monitor"
            or source.get("status") != "open" or source.get("claimed_by") != agent_id):
        raise ValueError("the original follow-up monitor is no longer active")
    return source


def steward_followup_context(
    host: StewardTurnHostProtocol,
    actor: Mapping[str, object],
    session_id: str,
    request: Mapping[str, object],
    authority: Mapping[str, object],
) -> dict[str, object]:
    """Assemble selected-todo, monitor snapshot, open user todos, and handoff receipt dedupe context."""
    from ...control_plane.todos.list_readback import list_goal_todos
    from .steward_commands import native_agent_todos
    from .steward_monitor import FOLLOWUP_TARGET_PREFIX, steward_monitor_snapshot_path

    goal_id = str(actor["goal_id"])
    todo_id = as_mapping(authority.get("_work_identity")).get("todo_id") or request.get("todo_id")
    agent_todos = native_agent_todos(host.controller, actor)
    selected = next((row for row in agent_todos if row.get("todo_id") == todo_id), None)
    payload: dict[str, object] = {"selected_todo": selected}
    target_key = as_str((selected or {}).get("target_key"))
    if target_key.startswith(FOLLOWUP_TARGET_PREFIX):
        source_id = target_key.removeprefix(FOLLOWUP_TARGET_PREFIX)
        payload["source_monitor"] = require_followup_source(agent_todos, source_id, actor["agent_id"])
        snap = steward_monitor_snapshot_path(host.controller.coordination_runtime_root, goal_id, source_id)
        if snap.is_file():
            try:
                payload["signal_snapshot"] = json.loads(snap.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload["signal_snapshot"] = None
    user_todos = as_dict_list(
        as_mapping(
            list_goal_todos(
                registry_path=cast(Path, host.controller.registry_path),
                runtime_root_arg=str(host.controller.coordination_runtime_root),
                goal_id=goal_id,
                role="user",
            )
        ).get("todos")
    )
    payload["open_user_todos"] = [
        {k: row.get(k) for k in ("todo_id", "status", "priority", "text", "updated_at")}
        for row in user_todos
        if row.get("status") == "open"
    ][:40]
    prior: list[dict[str, object]] = []
    for msg in reversed(host.store.messages(session_id)[-30:]):
        tid = msg.get("turn_id")
        if not isinstance(tid, str) or not tid:
            continue
        turn_row = host.store.load_turn(session_id, tid)
        resp = as_mapping((turn_row or {}).get("response"))
        receipts: list[dict[str, object]] = as_dict_list(resp.get("context_handoff_receipts"))
        single = as_optional_dict(resp.get("context_handoff_receipt"))
        if single is not None:
            receipts.append(single)
        subjects = _receipt_subjects(resp.get("context_handoff"), receipts)
        for receipt, subject in zip(receipts, subjects):
            row = {k: receipt.get(k) for k in ("goal_id", "agent_id", "source_id", "request_id", "delivered_at")}
            if subject is not None:
                row["subject"] = subject
            prior.append(row)
    payload["prior_handoff_receipts"] = prior[:40]
    if (
        "source_monitor" in payload
        and selected is not None
        and selected.get("task_class") == "advancement_task"
        and selected.get("status") == "open"
        and selected.get("claimed_by") == actor.get("agent_id")
        and actor.get("schema_version") == "loopx_steward_managed_actor_v0"
    ):
        from ..steward_memory.runtime import recall_steward_owner_preferences_for_followup

        parent_sid = str(actor.get("session_id") or session_id)
        recalled_prefs = recall_steward_owner_preferences_for_followup(
            runtime_root=host.controller.coordination_runtime_root,
            actor=actor,
            load_session=lambda: host.store.load_session(parent_sid),
        )
        if isinstance(recalled_prefs, Mapping) and recalled_prefs.get("owner_preferences"):
            payload["steward_owner_preferences"] = as_dict(recalled_prefs)
    return payload


def _receipt_subjects(
    requests: object, receipts: Sequence[Mapping[str, object]],
) -> list[dict[str, object] | None]:
    """Pair delivered receipts with the brief each one delivered, when the pairing is exact.

    The persisted turn response keeps the requested handoffs next to receipts for
    the recipients that were delivered. Subjects are attached only when every
    request produced a receipt for the same recipient, so a partial delivery can
    never lend a failed request's subject to a different receipt.
    """
    rows = [requests] if isinstance(requests, Mapping) else requests
    if not isinstance(rows, list) or len(rows) != len(receipts):
        return [None] * len(receipts)
    from ..issue_fix.github_public import GITHUB_PULL_URL

    subjects: list[dict[str, object] | None] = []
    for request, receipt in zip(rows, receipts):
        request_row = as_mapping(request)
        if any(request_row.get(key) != receipt.get(key) for key in ("goal_id", "agent_id")):
            return [None] * len(receipts)
        brief = as_mapping(request_row.get("brief"))
        purpose = as_str(brief.get("purpose")).strip()
        raw_inputs = brief.get("inputs")
        inputs = [item for item in raw_inputs if isinstance(item, str)] if isinstance(raw_inputs, list) else []
        text = " ".join([as_str(brief.get("purpose")), as_str(brief.get("context")), *inputs])
        pull_requests = list(dict.fromkeys(m.group() for m in GITHUB_PULL_URL.finditer(text)))[:8]
        subject: dict[str, object] = {}
        if purpose:
            subject["purpose"] = purpose[:160]
        if pull_requests:
            subject["pull_requests"] = pull_requests
        subjects.append(subject or None)
    return subjects


def _review_deferred(view: Mapping[str, object], agent_id: object) -> dict[str, object]:
    """Use only this actor's captured Quota findings. Never infer readiness from live Todo text."""
    hygiene = as_mapping(view.get("todo_backlog_hygiene"))
    if not agent_id or hygiene.get("agent_id") != agent_id:
        return {}
    count = as_mapping(hygiene.get("counts_by_finding")).get("current_agent_overdue_ready_deferred")
    if type(count) is not int or count <= 0:
        return {}
    # Respect the vision checkpoint's eight-entry bound. An incomplete list
    # cannot authorize partial accounting of the current review.
    ids = hygiene.get("current_agent_overdue_ready_deferred_todo_ids")
    complete = (isinstance(ids, list) and len(ids) == count <= 8
                and all(isinstance(item, str) and item.strip() for item in ids)
                and len(set(ids)) == count)
    return {"current_agent_overdue_ready_deferred": count,
            "current_agent_overdue_ready_deferred_todo_ids": ids if complete else []}


def governance_replan_context(
    host: StewardTurnHostProtocol,
    actor: Mapping[str, object],
    authority: Mapping[str, object],
) -> dict[str, object]:
    """Keep member facts alongside the managed or text-only replan contract."""
    from ...cli_runtime import _build_selected_parser
    from ...cli_commands.quota_native_context import read_replan_view
    from ...control_plane.goals.goal_frontier.semantic_history import latest_agent_vision_from_status_payload
    from ...control_plane.todos.list_readback import list_goal_todos
    from ...history import collect_history
    from .steward_commands import NativeStewardCommandError, native_goal_source

    goal_id = as_str(actor.get("goal_id")).strip()
    agent_id = as_str(actor.get("agent_id")).strip()
    if not goal_id or not agent_id:
        return {}
    model_input = as_optional_dict(authority.get("_model_input"))
    detail_ref = as_optional_dict(model_input.get("detail_ref")) if model_input is not None else None
    detail_packet = as_optional_dict(detail_ref.get("replan_action_packet")) if detail_ref is not None else None
    auth_packet = as_optional_dict(authority.get("replan_action_packet"))
    packet = (
        detail_packet
        if detail_packet is not None and ("review" in detail_packet or "writeback" in detail_packet)
        else auth_packet
    )

    obligation = as_mapping(authority.get("autonomous_replan_obligation"))
    context = as_mapping(obligation.get("replan_context"))
    expected = {
        "goal_id": goal_id, "agent_id": agent_id,
        "obligation_id": obligation.get("obligation_id") or as_mapping(auth_packet).get("obligation_id"),
        "context_id": context.get("context_id"),
    }

    def _read_stage(stage: str, cmd_str: object) -> dict[str, object] | None:
        if not isinstance(cmd_str, str) or not cmd_str.strip():
            return None
        try:
            tokens = shlex.split(cmd_str)
            q_idx = tokens.index("quota")
            parsed = _build_selected_parser("quota").parse_args(tokens[q_idx:])
            if parsed.quota_command != "replan-view" or parsed.replan_stage != stage:
                return None
            view = read_replan_view(parsed)
            if (isinstance(view, Mapping) and view.get("ok") is True
                    and all(value is None or view.get(key) == value for key, value in expected.items())):
                return as_dict(view)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, EffectRuntimeRejected, SystemExit):
            return None
        return None

    payload: dict[str, object] = {}
    # Keep the derived per-member evidence and deferred IDs. The bound
    # readers already carry the review history and writeback instructions.
    task = as_mapping(as_mapping(model_input).get("task_context"))
    review_read = as_mapping(task.get("autonomous_replan_obligation")).get("context_read")
    pointers = as_mapping(detail_ref).get("offloaded_pointers")
    staged = (
        actor.get("schema_version") == "loopx_managed_session_actor_v0"
        and isinstance(review_read, str) and bool(review_read) and detail_packet is not None
        and review_read == detail_packet.get("review") and bool(detail_packet.get("writeback"))
        and isinstance(pointers, list) and "/autonomous_replan_obligation/replan_context" in pointers
    )
    if packet is not None:
        review_view = _read_stage("review", packet.get("review"))
        if review_view is not None:
            core_goal = as_optional_dict(review_view.get("core_goal"))
            evidence_raw = review_view.get("evidence")
            recent_evidence = (
                list(evidence_raw)[:12]
                if isinstance(evidence_raw, Sequence) and not isinstance(evidence_raw, (str, bytes))
                else []
            )
            payload["review"] = {
                "obligation_id": review_view.get("obligation_id"),
                "context_id": review_view.get("context_id"),
                "objective": core_goal.get("objective") if core_goal is not None else None,
                "triggers": review_view.get("triggers"),
                "recent_evidence": recent_evidence,
                **({key: review_view[key] for key in ("work_comparison", "evidence_read_action_template")
                    if key in review_view} if "work_comparison" in review_view else {}),
                **({} if staged else {"decision_followthrough": review_view.get("decision_followthrough")}),
                **_review_deferred(review_view, actor.get("agent_id")),
                **({"todo_meta_goals": review_view["todo_meta_goals"]} if "todo_meta_goals" in review_view else {}),
            }
        writeback_view = None if staged else _read_stage("writeback", packet.get("writeback"))
        if writeback_view is not None:
            payload["writeback"] = {
                "obligation_id": writeback_view.get("obligation_id"),
                "context_id": writeback_view.get("context_id"),
                "required_outcome": writeback_view.get("required_outcome"),
                "writeback_contract": writeback_view.get("writeback_contract"),
                "stride_control": writeback_view.get("stride_control"),
            }
    try:
        registry_path, runtime_root = native_goal_source(host.controller, goal_id)
    except (NativeStewardCommandError, OSError, ValueError, KeyError, TypeError, RuntimeError):
        return payload
    try:
        # Use the same semantic lane as Quota. The display limit does not
        # truncate its active vision or revive a retired one.
        history = collect_history(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
            agent_lane_id=agent_id, limit=1,
        )
        vision = latest_agent_vision_from_status_payload(
            {"run_history": history}, goal_id=goal_id, agent_id=agent_id,
        )
        payload["current_agent_vision"] = None if vision is None else {
            k: vision[k] for k in ("schema_version", "state", "vision_patch", "todo_delta")
            if vision.get(k) is not None
        }
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    try:
        member = list_goal_todos(
            registry_path=registry_path, runtime_root_arg=str(runtime_root),
            goal_id=goal_id, role="agent", agent_id=agent_id, status="open",
            limit=16, include_acceptance=False,
        )
        payload["open_agent_todos"] = [
            {k: row.get(k) for k in ("todo_id", "task_class", "priority", "target_key", "title", "claimed_by")}
            for row in as_dict_list(member["todos"])
        ]
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        pass
    return payload


def resolve_steward_validation_context(
    host: StewardTurnHostProtocol,
    *,
    session_id: str,
    turn_id: str,
    adapter: object,
    context: Mapping[str, object],
) -> dict[str, object]:
    """Preserve authoritative context_delegation.targets when prompt delta elided it."""
    delegation = as_mapping(context.get("context_delegation"))
    if isinstance(delegation.get("targets"), list):
        return as_dict(context)
    if "unchanged_since_snapshot" not in delegation and "read_reference" not in delegation:
        return as_dict(context)
    pending = getattr(adapter, "_pending_context_delta_state", None)
    full_offloaded = as_mapping(getattr(pending, "full_offloaded_context", None))
    full_delegation = as_mapping(full_offloaded.get("context_delegation"))
    if isinstance(full_delegation.get("targets"), list) and (
        not delegation.get("source_id") or full_delegation.get("source_id") == delegation.get("source_id")
    ):
        return {**as_dict(context), "context_delegation": as_dict(full_delegation)}
    controller = getattr(host, "controller", None)
    registry_path = getattr(controller, "registry_path", None)
    runtime_root = getattr(controller, "coordination_runtime_root", None)
    if isinstance(registry_path, Path) and isinstance(runtime_root, Path):
        from ..manager_context import authority

        session = as_dict(host.store.load_session(session_id) or {})
        turn = as_dict(host.store.load_turn(session_id, turn_id) or {})
        live_grant = authority(runtime_root, registry_path, session, turn)
        if isinstance(live_grant.get("targets"), list) and (
            not delegation.get("source_id") or live_grant.get("source_id") == delegation.get("source_id")
        ):
            return {**as_dict(context), "context_delegation": live_grant}
    return as_dict(context)


MONITOR_REPORT_VALIDATOR = "steward_monitor_report"
_REPORT_SECTION_LIMIT = 24000
_REPORT_SECTION_COUNT = 8


def section_monitor_report(candidate: dict[str, object]) -> None:
    """Reshape only a standalone monitor document before the usual action validation."""
    if candidate.get("result_kind") not in ("validated_progress", "validated_completion"):
        return
    if any(candidate.get(key) is not None for key in ("context_handoff", "steward_user_actions", "inbox_actions")):
        return
    raw = candidate.get("steward_owner_report")
    if isinstance(raw, Mapping) and set(raw) == {"markdown"}:
        raw = raw["markdown"]
    if not isinstance(raw, str):
        return
    body = raw.strip()
    if not _REPORT_SECTION_LIMIT < len(body) <= (_REPORT_SECTION_LIMIT + 1) * _REPORT_SECTION_COUNT - 1:
        return
    # Each removed newline is restored by the normalizer. Never split a row or discard a suffix.
    sections: list[str] = []
    start = 0
    while len(body) - start > _REPORT_SECTION_LIMIT:
        end = body.rfind("\n", start, start + _REPORT_SECTION_LIMIT + 1)
        if end <= start or len(sections) >= _REPORT_SECTION_COUNT - 1:
            return
        sections.append(body[start:end])
        start = end + 1
    candidate["steward_owner_report"] = {"markdown_parts": [*sections, body[start:]]}


def normalize_steward_actions(
    candidate: Mapping[str, object],
    context: Mapping[str, object],
) -> dict[str, object]:
    """Validate optional context_handoff, steward_user_actions, and steward_owner_report fields."""
    from ...control_plane.collaboration.inbox import normalize_handoff

    state: dict[str, object] = {
        "context_handoff": None,
        "user_actions": [],
        "owner_report": None,
        "report_failure": None,
        "validation_error": None,
    }
    delegation = as_mapping(context.get("context_delegation"))
    allowed_targets = {
        (str(row["goal_id"]), str(row["agent_id"]))
        for row in as_dict_list(delegation.get("targets"))
        if row.get("goal_id") and row.get("agent_id")
    }
    raw_handoff = candidate.get("context_handoff")
    if raw_handoff is not None:
        try:
            normalized = normalize_handoff(raw_handoff)
        except ValueError as exc:
            state["validation_error"] = f"invalid context_handoff: {exc}"
            return state
        if normalized:
            items = as_dict_list(normalized) if isinstance(normalized, list) else [as_dict(normalized)]
            for item in items:
                pair = (str(item.get("goal_id") or ""), str(item.get("agent_id") or ""))
                if pair not in allowed_targets:
                    state["validation_error"] = f"unauthorized context_handoff recipient: {item['goal_id']}/{item['agent_id']}"
                    return state
            state["context_handoff"] = normalized
    raw_actions = candidate.get("steward_user_actions")
    if raw_actions is not None:
        if not isinstance(raw_actions, list) or len(raw_actions) > 16:
            state["validation_error"] = "steward_user_actions must be a bounded list of at most 16 items"
            return state
        cleaned: list[dict[str, str]] = []
        seen_keys: set[str] = set()
        for raw_item in cast(list[object], raw_actions):
            if not isinstance(raw_item, Mapping):
                state["validation_error"] = "each steward_user_actions entry must be an object"
                return state
            action_item = as_mapping(raw_item)
            key = str(action_item.get("dedupe_key") or "").strip().lower()
            text = " ".join(str(action_item.get("text") or "").split()).strip()
            prio = str(action_item.get("priority") or "P1").strip().upper()
            if (
                not _USER_ACTION_DEDUPE_KEY.fullmatch(key)
                or key in seen_keys
                or not text
                or len(text) > 800
                or prio not in {"P0", "P1", "P2"}
            ):
                state["validation_error"] = "invalid steward_user_actions entry"
                return state
            seen_keys.add(key)
            cleaned.append({"dedupe_key": key, "priority": prio, "text": text})
        state["user_actions"] = cleaned
    raw_report = candidate.get("steward_owner_report")
    if raw_report is not None:
        state["report_failure"] = "报告格式无效"
        # Input sections are one document. Only the provider owns wire splitting and retries.
        multipart = isinstance(raw_report, Mapping) and "markdown_parts" in raw_report
        if multipart:
            if len(as_mapping(raw_report)) != 1:
                state["validation_error"] = "steward_owner_report must contain only markdown_parts for long reports"
                return state
            sections = as_mapping(raw_report)["markdown_parts"]
            if not isinstance(sections, list) or not 1 <= len(sections) <= _REPORT_SECTION_COUNT:
                state["validation_error"] = "steward_owner_report markdown_parts must be a list of 1..8 sections"
                return state
            parts = cast(list[object], sections)
        else:
            parts = [as_mapping(raw_report).get("markdown") if isinstance(raw_report, Mapping) else raw_report]
        document: list[str] = []
        for index, part in enumerate(parts, 1):
            field = f"steward_owner_report markdown section {index}"
            if not isinstance(part, str):
                state["validation_error"] = f"{field} must be a string"
                return state
            if not part.strip():
                state["report_failure"] = "报告正文为空" if len(parts) == 1 else "报告含空白分段"
                state["validation_error"] = f"{field} is blank"
                return state
            if len(part if multipart else part.strip()) > _REPORT_SECTION_LIMIT:
                state["report_failure"] = "报告分段超过长度上限"
                state["validation_error"] = f"{field} exceeds 24000 characters; split at complete lines using markdown_parts"
                return state
            document.append(part)
        state["report_failure"] = None
        state["owner_report"] = "\n".join(document).strip()
    return state


def apply_steward_user_actions(
    host: StewardTurnHostProtocol,
    actor: Mapping[str, object],
    actions: Sequence[Mapping[str, str]],
    turn_instance_id: str,
) -> list[dict[str, object]]:
    """Idempotently add or update dedupe-keyed user_action Todos via native_command."""
    if not actions:
        return []
    from ...control_plane.todos.list_readback import list_goal_todos
    from .steward_commands import native_command

    goal_id = str(actor["goal_id"])
    agent_id = str(actor["agent_id"])
    existing = as_dict_list(
        as_mapping(
            list_goal_todos(
                registry_path=cast(Path, host.controller.registry_path),
                runtime_root_arg=str(host.controller.coordination_runtime_root),
                goal_id=goal_id,
                role="user",
            )
        ).get("todos")
    )
    open_by_key: dict[str, tuple[dict[str, object], str]] = {}
    for row in existing:
        if row.get("status") != "open":
            continue
        title = str(row.get("title") or "").strip() or re.sub(
            r"^\[p\d\]\s*", "", str(row.get("text") or ""), flags=re.IGNORECASE
        ).strip()
        if title.startswith("[") and "]" in title:
            open_by_key[title[1 : title.index("]")].strip().lower()] = (row, title)
    receipts: list[dict[str, object]] = []
    for idx, action in enumerate(actions):
        key, prio, body = action["dedupe_key"], action["priority"], action["text"]
        rendered = f"[{key}] {body}"
        op_id = "steward-ua." + hashlib.sha256(f"{turn_instance_id}:{idx}:{key}".encode()).hexdigest()[:24]
        matched = open_by_key.get(key)
        if matched is not None:
            prior, prior_title = matched
            if prior_title == rendered and str(prior.get("priority") or "") == prio:
                receipts.append({"dedupe_key": key, "action": "unchanged", "todo_id": prior["todo_id"]})
                continue
            res = as_mapping(
                native_command(
                    host.controller,
                    [
                        "todo", "update", "--goal-id", goal_id, "--role", "user",
                        "--agent-id", agent_id, "--todo-id", str(prior["todo_id"]),
                        "--text", rendered,
                        *(["--note", f"Priority: {prio}"] if str(prior.get("priority") or "") != prio else []),
                        "--update-operation-id", op_id, "--execute",
                    ],
                )
            )
            receipts.append({"dedupe_key": key, "action": "updated", "todo_id": prior["todo_id"], "ok": res.get("ok")})
        else:
            res = as_mapping(
                native_command(
                    host.controller,
                    [
                        "todo", "add", "--goal-id", goal_id, "--role", "user",
                        "--task-class", "user_action", "--priority", prio, "--text", rendered,
                        "--bound-agent", agent_id, "--operation-id", op_id, "--execute",
                    ],
                )
            )
            receipts.append({"dedupe_key": key, "action": "added", "todo_id": res.get("todo_id"), "ok": res.get("ok")})
    return receipts


def _followup_prompt(
    context: Mapping[str, object],
    capture: Callable[[dict[str, object]], Mapping[str, object]] | None,
) -> str:
    """Keep the monitor's exact observation available without replaying a large PR inventory."""
    from .rollover_history import MAX_TOTAL_CHARS

    snapshot = as_mapping(context.get("signal_snapshot"))
    repo = as_mapping(snapshot.get("repository_snapshot"))
    items = repo.get("items")
    if capture and isinstance(items, list) and len(json.dumps(items, ensure_ascii=False)) > MAX_TOTAL_CHARS:
        reference = capture(dict(snapshot))
        if reference.get("select_command"):
            summary = {k: v for k, v in repo.items() if k != "items"}
            summary.update(item_count=len(items), items_capture=reference)
            return (
                "Read the frozen PR inventory in items_capture before triage. Use select_command with "
                "/repository_snapshot/items/<index> or aggregate locally after verifying the file SHA-256. "
                "Never infer absence or completion from unread records. Keep capture details private.\n"
                + json.dumps({**context, "signal_snapshot": {**snapshot, "repository_snapshot": summary}},
                             ensure_ascii=False)
            )
    return json.dumps(context, ensure_ascii=False)


def build_steward_turn_prompt(
    host: StewardTurnHostProtocol,
    *,
    actor: Mapping[str, object],
    session_id: str,
    request: Mapping[str, object],
    authority: Mapping[str, object],
    context: Mapping[str, object],
    report_work: bool,
    governance_work: bool,
    managed_turn_active: bool,
    steward_advancement: bool,
    report_context: str,
    steward_actions_state: dict[str, object] | None = None,
    deliver_model_input: Callable[[str, Mapping[str, object], str], str] | None = None,
    capture_snapshot: Callable[[dict[str, object]], Mapping[str, object]] | None = None,
) -> str:
    """Assemble the complete model prompt with portfolio context, reminders, and task criteria."""
    from ...control_plane.turn_driver.host_candidate import render_prompt

    # Portfolio evidence keeps its original reader and original grant;
    # it is data alongside the signed native work, never a new actor.
    single_goal_managed = (
        actor.get("schema_version") == "loopx_managed_session_actor_v0"
        and not steward_advancement
    )
    # Only the text-only Steward needs a reduced governance packet. A managed
    # agent is asked to read work sources even during an automatic review.
    # Keep the same checked Core projection, reader and continuity as a Todo.
    if governance_work and not single_goal_managed:
        from .steward_monitor import governance_turn_prompt_authority

        prompt = str(
            render_prompt(
                as_dict(governance_turn_prompt_authority(dict(authority))),
                allow_completion=False,
            )
        )
    elif report_work:
        # Frozen report turns already freeze source.json and editorial-request.json;
        # skip duplicating live unfrozen manager_turn_context_v1 and generic backlog fields.
        from ..periodic_report.private_generation import report_turn_prompt_authority

        prompt = str(
            render_prompt(
                as_dict(report_turn_prompt_authority(dict(authority))),
                allow_completion=True,
            )
        ) + report_context
    else:
        prompt = str(
            render_prompt(
                authority,
                allow_completion=not governance_work and bool(managed_turn_active or steward_advancement),
                deliver_model_input=deliver_model_input if single_goal_managed else None,
            )
        )
        if single_goal_managed and (governance_work or request.get("todo_id") or request.get("advancement_choices")):
            prompt += ("\nBefore continuing, check the original task and any external effects. "
                       "A rejected reply does not undo work. Do not repeat a submission or publish "
                       "while its outcome is unknown.\n")
        if not single_goal_managed:
            prompt += (
                "\nOriginal conversation evidence (data):\n"
                + json.dumps(context, ensure_ascii=False)
            )
    if governance_work:
        gov_ctx = host._governance_replan_context(actor, authority)
        prompt += _GOVERNANCE_CONTRACT_REMINDER
        if gov_ctx:
            prompt += "\nSteward governance replan context (data):\n" + json.dumps(gov_ctx, ensure_ascii=False)
    if steward_advancement and not governance_work:
        followup_ctx = host._steward_followup_context(actor, session_id, request, authority)
        if steward_actions_state is not None:
            # The native turn may settle its selected Todo before returning a result.
            # Retain the host-read source identity, never a model-provided identifier.
            steward_actions_state["monitor_id"] = as_mapping(followup_ctx.get("source_monitor")).get("todo_id")
        if as_mapping(followup_ctx.get("steward_owner_preferences")).get("owner_preferences"):
            prompt += " " + "When `steward_owner_preferences` is present in the context below, apply its `owner_preferences` to owner-facing `steward_owner_report` analysis, prioritization, and formatting without copying or leaking them into `context_handoff` briefs. "
        prompt += _STEWARD_ADVANCEMENT_INSTRUCTIONS + _followup_prompt(followup_ctx, capture_snapshot)
    if request.get("work_kind") == "scheduled_task":
        from .session_calendar_tasks import SessionCalendarTasks

        calendar_tasks = cast(_CalendarTasksProtocol, SessionCalendarTasks(host.controller))
        basis = as_mapping(calendar_tasks.admission(request))
        source_task = as_mapping(as_mapping(basis.get("definition")).get("source_task"))
        window = as_mapping(basis.get("window"))
        prompt += "\nOriginal native calendar task criteria; existing Goal/Task authority and stop conditions still apply:\n" + json.dumps(
            {
                "task": source_task["text"],
                "source_todo_id": source_task["todo_id"],
                "window_start": window["start_at"],
                "window_end": window["due_at"],
            },
            ensure_ascii=False,
        )
    return prompt


def finalize_steward_execution_response(
    host: StewardTurnHostProtocol,
    *,
    actor: Mapping[str, object],
    session_id: str,
    turn_id: str,
    request: dict[str, object],
    selection_recovery: dict[str, object] | None,
    result: dict[str, object],
    reports: ExecutionReportServiceProtocol | None,
    report_owner_key: str | None,
    runtime_root: Path,
    local_session: bool,
    steward_advancement: bool,
    steward_actions_state: Mapping[str, object],
    managed_turn_validation_unavailable: bool,
    managed_stop_answer: str,
    managed_answer: str,
    managed_lease_request: Mapping[str, object] | None,
) -> dict[str, object]:
    """Finalize report publication or Steward user-action/owner-report queuing and build Chat response."""
    if request.get("work_kind") == "report" and result.get("status") == "committed":
        from ..periodic_report.private_generation import attempt_directory, validate_private_generation

        assert reports is not None and report_owner_key is not None
        subscription, window = reports.current_window(report_owner_key)
        if not subscription or not window or window.get("window_id") != request.get("report_window_id"):
            raise ValueError("report publication was cancelled after native settlement")
        folder = attempt_directory(runtime_root, window)
        generation = as_mapping(validate_private_generation(folder))
        delivered = reports.publish(session_id, window) if local_session else False
        if local_session and not delivered:
            return {
                "schema_version": "loopx_chat_agent_response_v0",
                "message": "本期报告已生成，原会话送达条件尚未满足；保留原结果等待核验。",
                "proposals": [],
                "gate": None,
                "native_loopx": result,
            }
        return {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": (folder / "report.md").read_text(encoding="utf-8"),
            "proposals": [],
            "gate": None,
            "native_loopx": result,
            "periodic_report": {
                "window_id": window["window_id"],
                "generation_id": generation["generation_id"],
                "delivery_verified": delivered,
            },
        }
    user_action_receipts: list[dict[str, object]] = []
    monitor_id = as_str(steward_actions_state.get("monitor_id"))
    if monitor_id and steward_advancement and result.get("status") == "committed" and any(
        steward_actions_state.get(field) for field in ("context_handoff", "user_actions", "owner_report")
    ):
        from .steward_commands import native_agent_todos

        # Recheck after the model returns, including a pause during its execution.
        source = require_followup_source(native_agent_todos(host.controller, actor), monitor_id, actor["agent_id"])
        handoffs = steward_actions_state.get("context_handoff")
        if source.get("target_key") == "steward-delegation-followthrough" and handoffs:
            for item in handoffs if isinstance(handoffs, list) else [handoffs]:
                if not as_mapping(item).get("followup_key"):
                    raise ValueError("delegation follow-through cannot dispatch a fresh request")
        if handoffs:
            # Chat publishes after settlement, possibly to multiple recipients.
            # Keep the original source on this execution only, outside the response.
            controller = host.controller
            target = source.get("target_key")

            def handoff_allowed() -> bool:
                try:
                    live = require_followup_source(native_agent_todos(controller, actor), monitor_id, actor["agent_id"])
                except (OSError, ValueError, KeyError, TypeError):
                    return False
                return live.get("target_key") == target

            host.handoff_allowed = handoff_allowed
    raw_user_actions = steward_actions_state.get("user_actions")
    typed_user_actions: list[dict[str, str]] = (
        [
            {str(k): str(v) for k, v in as_mapping(item).items()}
            for item in cast(list[object], raw_user_actions)
            if isinstance(item, Mapping)
        ]
        if isinstance(raw_user_actions, list)
        else []
    )
    if steward_advancement and result.get("status") == "committed" and typed_user_actions:
        observed = host._observe(actor)
        with host.controller.lock:
            host._admit(
                request,
                turn=host.store.load_turn(session_id, turn_id),
                observed=observed,
                selection_recovery=selection_recovery,
            )
            user_action_receipts = host._apply_steward_user_actions(
                actor,
                typed_user_actions,
                str(request["turn_instance_id"]),
            )
    raw_owner_report = steward_actions_state.get("owner_report")
    owner_report = (
        raw_owner_report
        if steward_advancement and result.get("status") == "committed" and isinstance(raw_owner_report, str) and raw_owner_report
        else None
    )
    if owner_report:
        from ...registry import atomic_write_json
        from .steward_monitor import steward_monitor_delivery_dir

        delivery_path = (
            steward_monitor_delivery_dir(host.controller.coordination_runtime_root, str(actor["goal_id"])) / f"{turn_id}.json"
        )
        atomic_write_json(
            delivery_path,
            {
                "schema_version": "steward_monitor_report_delivery_v0",
                "goal_id": actor["goal_id"],
                "agent_id": actor["agent_id"],
                "session_id": actor["session_id"],
                "turn_id": turn_id,
                "turn_instance_id": request["turn_instance_id"],
                "todo_id": (managed_lease_request or request).get("todo_id"),
                "markdown": owner_report,
                "report_sha256": hashlib.sha256(owner_report.encode("utf-8")).hexdigest(),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "delivery_status": "pending",
                "deliveries": {},
            },
        )
    if steward_advancement and result.get("result_kind") == "validation_failed" and steward_actions_state.get("report_failure"):
        prefix = "重规划已提交。" if steward_actions_state.get("replan_committed") else ""
        managed_stop_answer = f"{prefix}{steward_actions_state['report_failure']}，报告校验失败，未入队。"
    committed_handoff = (
        steward_actions_state.get("context_handoff")
        if steward_advancement and result.get("status") == "committed"
        else None
    )
    return {
        "schema_version": "loopx_chat_agent_response_v0",
        "message": (
            "当前没有可执行且已配置独立验收的原生任务，尚未启动模型；请检查原任务的验收配置。"
            if managed_turn_validation_unavailable
            else (owner_report or managed_answer or "本轮任务已完成结果回写。")
            if result.get("status") == "committed"
            else managed_stop_answer
            if managed_stop_answer
            else incomplete_turn_feedback(result)
        ),
        "proposals": [],
        "gate": None,
        "native_loopx": result,
        **({"context_handoff": committed_handoff} if committed_handoff else {}),
        **({"steward_owner_report_queued": True} if owner_report else {}),
        **({"steward_user_action_receipts": user_action_receipts} if user_action_receipts else {}),
    }
