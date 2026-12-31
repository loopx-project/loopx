"""Receipt projection and explicit Core links for manager context handoffs.

Receipts describe transport/consumption, never a second mutable work status.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any

from . import _read, _root, evidence_goal_scope
from ...control_plane.collaboration.inbox import (
    _entry as _entry,
    _matches_registered_chat_route,
    _registered_chat_route,
    _request_lock,
    _write,
    _now as _now,
    _receipt as _receipt,
    record_read as record_read,
    entry_paths,
    read_inbox_transaction,
)
from ...control_plane.collaboration.goal_instance_scope import (
    CollaborationGoalScope,
    CollaborationLifecycleRejected,
    collaboration_goal_scope,
    decide_collaboration_lifecycle,
    observe_collaboration_goal,
    scope_for_caller_goal_ref,
)
from ...control_plane.collaboration.links import read_linked_work
from ...control_plane.content_digest import (
    BARE_SHA256_PATTERN,
)
from ...control_plane.effect_runtime import effect_runtime_request_scope, effect_runtime_result

_LifecycleDecisionCache = dict[
    tuple[Any, str, str, str], tuple[bool, dict[str, Any] | None]
]


def _lifecycle_cache_key(
    scope: Any,
    record: dict[str, Any],
) -> tuple[Any, str, str, str] | None:
    """Build a canonical cache key for pure `history_inspect` lifecycle checks."""
    if not isinstance(scope, CollaborationGoalScope):
        return None
    try:
        caller_key = json.dumps(
            scope.caller_goal_ref,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        )
        current_key = json.dumps(
            scope.current_goal_ref,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        )
        record_key = json.dumps(
            record.get("goal_ref") if isinstance(record, dict) else None,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        return None
    return (scope.profile_id, caller_key, current_key, record_key)


def _decide_history_inspect(
    scope: Any,
    record: dict[str, Any],
    cache: _LifecycleDecisionCache,
) -> None:
    """Reuse `history_inspect` decisions across entries sharing exact Goal refs."""
    # TS `collaboration.goal_instance.decide` for `history_inspect` depends solely
    # on `(profile_id, caller_goal_ref, current_goal_ref, record_goal_ref)`.
    key = _lifecycle_cache_key(scope, record)
    if key is not None and key in cache:
        allowed, rejected_decision = cache[key]
        if not allowed:
            assert rejected_decision is not None
            raise CollaborationLifecycleRejected(rejected_decision)
        return
    try:
        decide_collaboration_lifecycle(
            scope,
            operation="history_inspect",
            record=record,
        )
    except CollaborationLifecycleRejected as exc:
        if key is not None:
            cache[key] = (False, exc.decision)
        raise
    if key is not None:
        cache[key] = (True, None)


def _verify_goal_group(
    root: Any,
    registry_path: Any,
    gid: str,
    group_rows: list[tuple[int, dict[str, Any]]],
    lifecycle_cache: _LifecycleDecisionCache,
) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """Validate matching entries for one `goal_id` under one Goal lifetime fence."""
    verified: list[tuple[int, dict[str, Any]]] = []
    unreadable = 0
    try:
        with collaboration_goal_scope(
            registry_path,
            goal_id=gid,
            agents=(),
            caller_goal_ref=None,
        ) as base_scope:
            for scan_index, row in group_rows:
                try:
                    goal_scope = scope_for_caller_goal_ref(
                        base_scope,
                        row.get("goal_ref"),
                    )
                    entry = _entry(
                        root,
                        row["goal_id"],
                        row["agent_id"],
                        row["request_id"],
                        scope=goal_scope,
                    )
                    _decide_history_inspect(goal_scope, entry, lifecycle_cache)
                    if any(entry.get(field) != row.get(field) for field in (
                        "request_id", "goal_id", "agent_id", "source_id", "source_kind", "source_channel", "goal_ref",
                    )):
                        raise ValueError("handoff receipt identity changed")
                    verified.append((scan_index, entry))
                except (OSError, ValueError, KeyError, TypeError):
                    unreadable += 1
    except (OSError, ValueError, KeyError, TypeError):
        return [], len(group_rows)
    return verified, unreadable


def _original_route(root, row, session_id, channel_id, source_store):
    from ...control_plane.collaboration.source_chat_observation import _source_chat_root, is_source_chat_host

    if not session_id or row.get("source_kind") == "peer":
        return False
    route = _registered_chat_route(root, row["request_id"])
    if (not route or not _matches_registered_chat_route(route, row)
            or route["session_id"] != session_id or route["channel_id"] != channel_id):
        return False
    if source_store is None:
        return _source_chat_root(root, route) == root.resolve()
    return is_source_chat_host(root, route, source_store)


def _return_replies(request, state, statuses):
    """Join delivery times to validated revisions from this same Inbox read."""
    if "request_control" not in request:
        return statuses
    revisions = {row["result_key"]: row["request_revision"] for row in state.get("result_revisions") or []}
    return [
        {**reply, "request_revision": revisions.get(reply.get("result_key", reply["phase"]))}
        for reply in statuses
    ]


def _receipt_pages(root, rows, *, owner_scope, related_todo_id, include_checked_outputs):
    # One scoped inventory per observation. Bound each existing receipt read,
    # keeping the revision, agenda and return state together for each request.
    for start in range(0, len(rows), 12):
        page = rows[start:start + 12]
        snapshot = read_inbox_transaction(root, {
            "operation": "receipt_states", "rows": page, "include_agenda": True,
            "include_requester_disposition": owner_scope,
            **({"checked_output_todo_id": related_todo_id} if include_checked_outputs else {}),
        })
        yield from zip(page, snapshot["items"], snapshot["agenda_items"], snapshot["return_items"], strict=True)


def query(
    root,
    registry_path,
    *,
    goal_ids,
    owner_scope,
    channel_id=None,
    source_session_id=None,
    source_store=None,
    request_id=None,
    agent_id=None,
    related_todo_id=None,
    include_checked_outputs=False,
    offset=0,
    limit=8,
    monitor_goals=None,
):
    """External callers see only requests from their exact audience, never raw text."""
    if monitor_goals is not None and (not source_session_id or not channel_id or offset != 0
                                      or related_todo_id is not None or agent_id or request_id):
        raise ValueError("monitor observation requires the original session and channel without page filters")
    observation = nullcontext()
    if include_checked_outputs and related_todo_id is None:
        raise ValueError("Checked outputs require a selected Task")
    if related_todo_id is not None:
        from ...control_plane.todos.contract import TODO_ID_PATTERN

        if (owner_scope is not True or len(goal_ids) != 1 or not isinstance(related_todo_id, str)
                or not TODO_ID_PATTERN.fullmatch(related_todo_id)):
            raise ValueError("Task lookup requires owner access, one Goal and one valid Todo id")
        observation = observe_collaboration_goal(registry_path, goal_id=next(iter(goal_ids)), agents=())
    if request_id is not None and not BARE_SHA256_PATTERN.fullmatch(request_id):
        raise ValueError("invalid context request id")
    if not owner_scope and not channel_id:
        raise ValueError("handoff audience required")
    if (
        type(offset) is not int
        or offset < 0
        or type(limit) is not int
        or not 1 <= limit <= 12
    ):
        raise ValueError("invalid context page")
    # Legacy entries have no channel. Recover only provider-owned provenance,
    # never infer audience from Goal identity or a model-authored field.
    ingress_paths = (
        [] if owner_scope else sorted((_root(root) / "ingress").glob("*.json"))
    )
    legacy_channels: dict[Any, set[Any]] | None = None

    def _legacy_channels() -> dict[Any, set[Any]]:
        nonlocal legacy_channels
        if legacy_channels is None:
            loaded: dict[Any, set[Any]] = {}
            for ingress_path in ingress_paths[:2000]:
                try:
                    item = _read(ingress_path)
                    loaded.setdefault(item.get("source_id"), set()).add(
                        item.get("channel")
                    )
                except (OSError, ValueError, TypeError):
                    continue
            legacy_channels = loaded
        return legacy_channels

    unreadable = 0
    candidates_by_goal: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    paths = entry_paths(root, request_id)
    for scan_index, path in enumerate(paths[:2000]):
        try:
            row = _read(path)
            gid = row.get("goal_id")
            if gid not in goal_ids:
                continue
            if agent_id is not None and row.get("agent_id") != agent_id:
                continue
            if request_id and row.get("request_id") != request_id:
                continue
            if source_session_id is not None and not _original_route(
                root, row, source_session_id, channel_id, source_store,
            ):
                continue
            if not owner_scope:
                audience = row.get("source_channel")
                if audience != channel_id and not (
                    audience is None
                    and len(ingress_paths) <= 2000
                    and _legacy_channels().get(row.get("source_id")) == {channel_id}
                ):
                    continue
            if not isinstance(gid, str):
                raise TypeError("invalid context goal id")
            candidates_by_goal.setdefault(gid, []).append((scan_index, row))
        except (OSError, ValueError, KeyError, TypeError):
            unreadable += 1

    matched_rows: list[tuple[int, dict[str, Any]]] = []
    lifecycle_cache: _LifecycleDecisionCache = {}
    with effect_runtime_request_scope(), observation as current:
        # Hold each Goal's lifetime fence once per matched Goal and reuse pure
        # history_inspect decisions so lock-hold time stays bounded to O(unique refs).
        for gid, group_rows in candidates_by_goal.items():
            verified, group_unreadable = _verify_goal_group(
                root, registry_path, gid, group_rows, lifecycle_cache
            )
            matched_rows.extend(verified)
            unreadable += group_unreadable
        matched_rows.sort(key=lambda item: item[0])
        rows = [row for _, row in matched_rows]
        rows.sort(
            key=lambda row: (row.get("delivered_at") or "", row["request_id"]), reverse=True
        )
        projected, todos_cache = [], {}
        core_read_goals = set(evidence_goal_scope(root, channel_id, registry_path=registry_path) or []) if not owner_scope else set()
        if current is not None:
            # Only send identities to the bounded link reader. The full receipt
            # and Core work projections below still run for just one page.
            selected = []
            for start in range(0, len(rows), 128):
                batch = rows[start:start + 128]
                links = read_inbox_transaction(root, {
                    "operation": "receipt_states", "goal_id": current.goal_id, "related_todo_id": related_todo_id,
                    "rows": [{k: row[k] for k in ("request_id", "goal_id", "agent_id", "goal_ref") if k in row}
                             for row in batch],
                }, scope=current)
                unreadable += links["unreadable"]
                selected.extend(row for row, matches in zip(batch, links["matches"], strict=True) if matches)
            rows = selected
        selected_rows = rows if monitor_goals is not None else rows[offset : offset + limit]
        for row, state, agenda, return_statuses in _receipt_pages(
            root, selected_rows, owner_scope=owner_scope, related_todo_id=related_todo_id,
            include_checked_outputs=include_checked_outputs,
        ):
            read, read_error = _receipt(root, "reads", row)
            decision, decision_error = _receipt(root, "decisions", row)
            work = read_linked_work(root, registry_path, row, todos_cache,
                                    include_core_details=owner_scope or row["goal_id"] in core_read_goals)
            if related_todo_id is not None and not any(
                todo["todo_id"] == related_todo_id for todo in work["linked_todos"]
            ):
                raise ValueError("Task links changed during the read. Retry the lookup.")
            warnings = [x for x in (read_error, decision_error) if x] + work["warnings"]
            item = {
                key: row[key]
                for key in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")
                if key in row
            }
            if row.get("source_kind") == "peer":
                item.update(source_kind="peer", source_agent_id=row["source_agent_id"], parent_request_id=row.get("parent_request_id"))
            if owner_scope and row.get("brief"):
                item["brief"] = row["brief"]
            item.update(
                delivery={"status": "delivered", "at": row.get("delivered_at")},
                read={
                    "status": "supplied_to_receiver"
                    if read
                    else "decision_exists_read_receipt_missing"
                    if decision
                    else "not_recorded",
                    "at": read.get("read_at"),
                },
                decision={
                    "status": decision.get("decision", "not_recorded"),
                    "at": decision.get("decided_at"),
                },
                linked_todos=work["linked_todos"],
                evidence_refs=work["evidence_refs"],
                evidence_verification="receiver_linked_reference_not_independent_verification",
                warnings=warnings,
            )
            if work.get("linked_activity"):
                item["linked_activity"] = work["linked_activity"]
            if work["evidence_unavailable"]:
                item["evidence_unavailable"] = True
            item["return_replies"] = _return_replies(row, state, return_statuses)
            if owner_scope:
                item["decision"]["reason"] = decision.get("reason")
            else:
                item["decision"]["reason_visibility"] = "owner_only"
            item.update(_inbox_facts(state, agenda, owner_scope))
            if source_session_id and state.get("followup_key"):
                item["followup_key"] = state["followup_key"]
            # The legacy reader uses a plural lane name for the same decision warning.
            inbox_warnings = [w for w in state["warnings"] if not (
                decision_error == "decisions_unreadable_or_conflicting" and w == "decision_unreadable_or_conflicting"
            )]
            item["warnings"] = list(dict.fromkeys([*warnings, *inbox_warnings]))
            if "request_control" in row:
                controlled = state
                current = controlled.get("readback")
                if current is not None:
                    item.update(request_revision=current["request_revision"], read=current["read"], decision=dict(current["decision"]))
                    if owner_scope:
                        item["brief"] = current["brief"]
                        item["request_control"] = controlled["request_control_view"]
                    else:
                        item["decision"].pop("reason", None)
                        item["decision"]["reason_visibility"] = "owner_only"
                        item["request_control"] = _observation_control(controlled["request_control_view"])
                else:
                    item["request_control"] = None
                    item["read"] = {"status": "unavailable", "at": None}
                    item["decision"] = {"status": "unavailable", "at": None}
            projected.append(item)
    coverage = {
        "scan_complete": len(paths) <= 2000,
        "legacy_audience_scan_complete": owner_scope or len(ingress_paths) <= 2000,
        "unreadable": unreadable,
    }
    if monitor_goals is not None:
        return delegation_snapshot(projected, coverage, monitor_goals)
    return {
        "source": "manager_context_receipts_and_core_todos",
        "observed_at": _now(),
        "rows": projected,
        "matched": len(rows),
        **({"related_todo_id": related_todo_id} if related_todo_id is not None else {}),
        "coverage": coverage,
        "limitations": [
            "Missing historical timestamps remain unknown; file mtime is not an event time.",
            "Read receipt proves CLI provision, not model comprehension.",
            "Adoption and linked Todo completion do not establish the overall request outcome.",
            *(["Links apply to requests. A requester decision applies to a result, not to each linked Todo."]
              if related_todo_id is not None else []),
        ],
    }


def _inbox_facts(state, agenda, owner_scope):
    from ...presentation.local_path_redaction import redact_local_paths

    def safe(value):
        if isinstance(value, str):
            return redact_local_paths(value)
        if isinstance(value, list):
            return [safe(item) for item in value]
        return {key: safe(item) for key, item in value.items()} if isinstance(value, dict) else value

    # A group may observe progress without receiving private purposes, Todo
    # contents, receiver notes, or an action handle from another conversation.
    if agenda and not owner_scope:
        agenda = {key: agenda[key] for key in ("step", "receipt_state", "request_revision", "remaining_work") if key in agenda}
    facts = {"inbox_state": state["kind"], "agenda": safe(agenda)}
    if state.get("followup_key"):
        facts["prior_nudges_in_phase"] = 1
    if state.get("remaining_work"):
        facts["remaining_work"] = safe(state["remaining_work"])
    return facts


def followthrough_page(root, source, *, goals=(), session_id=None, channel_id=None, source_store=None):
    """Project one authorized page through the same observer used by an optional watch."""
    page = source["rows"]
    if not page:
        return page
    session = source_store.load_session(session_id) if source_store is not None and session_id else None
    observation = _observe_delegations(root, session, page, source["observed_at"], source["coverage"], goals)
    if observation["observation_incomplete"] or observation["delegation_summary"]["unknown_count"]:
        source["followthrough_incomplete"] = True
    if observation["observation_incomplete"]:
        return page
    by_request = {
        (item["goal_id"], item["agent_id"], item["request_id"]): item
        for bucket in observation["delegation_buckets"].values() for item in bucket
    }
    for row in page:
        advice = by_request.get((row["goal_id"], row["agent_id"], row["request_id"]))
        if advice:
            row["followthrough"] = {key: advice[key] for key in (
                "bucket", "stall_phase", "skip_reason", "waiting_on_owner_user_gate",
            ) if key in advice}
            if advice["auto_nudge_eligible"] and _original_route(root, row, session_id, channel_id, source_store):
                row["followthrough"]["followup_key"] = advice["followup_key"]
    return page


def _observation_control(view):
    # Keep the current revision clock without exposing the brief or correction reason.
    return {k: view[k] for k in ("control_state", "revision_created_at") if k in view} if isinstance(view, dict) else {}


def delegation_snapshot(page, coverage, goals):
    """Send only decision inputs across the bridge, excluding briefs, messages and Todo text."""
    def select(row, fields):
        return {k: row[k] for k in fields if k in row} if isinstance(row, dict) else {}

    def gate_fields(rows):
        fields = ("todo_id", "status", "task_class", "action_kind", "role", "kind", "blocked_by_user_gate", "updated_at",
                  "global_gate", "blocks_agent")
        return [select(row, fields) for row in rows] if isinstance(rows, list) else []

    targets = {row["goal_id"] for row in page}
    gates = []
    for goal in goals:
        if isinstance(goal, dict) and goal.get("goal_id") in targets:
            attention = goal.get("attention")
            rows = attention.get("items") if isinstance(attention, dict) else attention
            gates.append({"goal_id": goal["goal_id"], "attention": gate_fields(rows)})
    items = []
    for row in page:
        facts = select(row, (
            "goal_id", "agent_id", "request_id", "request_revision", "inbox_state",
            "linked_activity", "evidence_refs", "evidence_unavailable", "prior_nudges_in_phase", "followup_key",
        ))
        for key in ("delivery", "read", "decision"):
            facts[key] = select(row.get(key), ("at", "status"))
        facts["request_control"] = _observation_control(row.get("request_control"))
        facts["agenda"] = select(row.get("agenda"), ("step",))
        facts["linked_todos"] = gate_fields(row.get("linked_todos"))
        facts["return_replies"] = [
            {**select(reply, ("request_revision", "phase", "result_key", "status", "recorded_at", "created_at", "at", "error")),
             "remaining_work": True if reply.get("remaining_work") else None}
            for reply in row.get("return_replies", [])
        ]
        if row.get("remaining_work"):
            facts["remaining_work"] = True
        if row.get("warnings"):
            facts["evidence_unavailable"] = True
        items.append(facts)
    return {"items": items, "coverage": coverage, "goals": gates}


def _observe_delegations(root, session, page, observed_at, coverage, goals):
    from ..native_chat.steward_monitor_scope import session_delegation_filter

    return effect_runtime_result("collaboration.steward.monitor.signal_observation", {
        "signal_scope": {
            "schema_version": "steward_signal_monitor_scope_v0",
            "include_portfolio": False, "include_inbox": False,
            "delegation_filter": session_delegation_filter(root, session),
        },
        "observed_at": observed_at,
        "delegation_snapshot": delegation_snapshot(page, coverage, goals),
    })


def record_followup(root, registry, *, session, request, scope, source_store):
    """Attach one promptless reminder to this conversation's original open request."""
    from ...control_plane.collaboration.links import followup_todos

    key = request["followup_key"]
    request_id = key.split(".", 1)[0]
    goal_id, agent_id = request["goal_id"], request["agent_id"]
    path = _root(root) / "followups" / (key + ".json")
    with _request_lock(root, request_id, scope, path.with_suffix(".lock")):
        original = _entry(root, goal_id, agent_id, request_id, scope=scope, include_peer=False)
        if not _original_route(root, original, session["session_id"], session["channel_id"], source_store):
            raise ValueError("original follow-up route is unavailable")
        identity = {field: original[field] for field in ("request_id", "goal_id", "agent_id", "goal_ref", "source_id")
                    if field in original}
        receipt = {**identity, "followup_key": key}
        replayed = path.exists()
        if not replayed:
            facts = read_inbox_transaction(root, {"operation": "receipt_states", "rows": [original], "include_agenda": True})
            state = facts["items"][0]
            decision, decision_error = _receipt(root, "decisions", original)
            links, link_error = _receipt(root, "links", original)
            if decision_error or link_error or state.get("warnings"):
                raise ValueError("current request evidence unavailable")
            core = followup_todos(scope, root, original, links.get("todo_ids", []))
            cache_key = (goal_id, (original.get("goal_ref") or {}).get("goal_instance_id"))
            work = read_linked_work(root, registry, original, {cache_key: core}, include_core_details=True)
            current = state.get("readback") or {}
            row = {**identity, **work, "delivery": {"at": original.get("delivered_at")},
                   "decision": current.get("decision") or {"status": decision.get("decision"), "at": decision.get("decided_at")},
                   "request_revision": current.get("request_revision"), "request_control": state.get("request_control_view"),
                   "inbox_state": state.get("kind"), "agenda": facts["agenda_items"][0],
                   "remaining_work": state.get("remaining_work"),
                   "return_replies": _return_replies(original, state, facts["return_items"][0])}
            goals = [{"goal_id": goal_id, "attention": [item for item in core.values() if item]}]
            observation = _observe_delegations(root, session, [row], _now(), {}, goals)
            if not any(item.get("followup_key") == key and item.get("auto_nudge_eligible") is True
                       for bucket in observation.get("delegation_buckets", {}).values() for item in bucket):
                raise ValueError("the original request no longer needs this follow-up")
            _write(path, receipt)
        if _read(path) != receipt:
            raise ValueError("original follow-up receipt conflict")
        return {**receipt, "status": "delivered", "replayed": replayed, "priority_changed": False}
