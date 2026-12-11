"""Signal-monitor observation, snapshot persistence, and follow-up re-arming."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import inspect
import math
from pathlib import Path
from typing import Protocol, cast

from ...chat_store import _atomic_write_json
from ...control_plane.runtime.time import now_utc
from ..issue_fix.github_public import _REPO_PATTERN
from .steward_commands import NativeStewardCommandError, native_command
from .steward_monitor_turns import (
    FOLLOWUP_TARGET_PREFIX,
    StewardAcquireLeaseFn,
    StewardControllerProtocol,
    StewardNativeCommandFn,
    StewardReadTodosFn,
    StewardReleaseLeaseFn,
    _coerce_dict,
    is_exhausted_zero_write_followup_todo,
    is_terminal_rearmable_followup_todo,
    read_steward_monitor_scope,
    steward_monitor_snapshot_path,
)


class _SessionScopeFn(Protocol):
    def __call__(self, actor: Mapping[str, object]) -> list[str] | None: ...


def _github_repo_slug(task_repository: object) -> str | None:
    """Extract an owner/repo slug from a canonical git:github.com task repository."""
    if not isinstance(task_repository, str):
        return None
    raw = task_repository.strip()
    if not raw.startswith("git:github.com/"):
        return None
    slug = raw.removeprefix("git:github.com/")
    return slug if _REPO_PATTERN.fullmatch(slug) else None


def _signal_scope_uses_stalled_age(signal_scope: Mapping[str, object] | None) -> bool:
    """Return True when signal_scope filters PRs by positive min_stalled_hours."""
    if not isinstance(signal_scope, Mapping):
        return False
    pr_filter = signal_scope.get("pr_filter")
    if not isinstance(pr_filter, Mapping):
        return False
    min_stalled_hours = pr_filter.get("min_stalled_hours")
    return (
        isinstance(min_stalled_hours, (int, float))
        and not isinstance(min_stalled_hours, bool)
        and math.isfinite(float(min_stalled_hours))
        and float(min_stalled_hours) > 0
    )


def _accepts_backfill_comments(fn: Callable[..., object]) -> bool:
    """Return True if an injected PR observer accepts the backfill_comments keyword."""
    params = inspect.signature(fn).parameters
    return "backfill_comments" in params or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in params.values()
    )


def _read_pending_inbox_items(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    include_inbox: bool,
) -> list[dict[str, object]]:
    if not include_inbox:
        return []
    from ...control_plane.collaboration.inbox import pending as inbox_pending

    try:
        inbox_raw = inbox_pending(runtime_root, goal_id=goal_id, agent_id=agent_id)
        return [
            {"request_id": row["request_id"], "source_id": row.get("source_id")}
            for row in inbox_raw
            if isinstance(row, dict) and row.get("request_id")
        ]
    except (OSError, ValueError) as exc:
        raise RuntimeError("steward monitor inbox signal temporarily unavailable") from exc


def _normalize_repo_slug(raw_slug: object) -> str | None:
    """Validate a canonical owner/repo slug (rejecting path traversal segments)."""
    if not isinstance(raw_slug, str):
        return None
    slug = raw_slug.strip()
    if not _REPO_PATTERN.fullmatch(slug):
        return None
    owner, repo = slug.split("/", 1)
    if owner in {".", ".."} or repo in {".", ".."}:
        return None
    return slug


def _configured_repository_slugs(
    todo: Mapping[str, object],
    signal_scope: Mapping[str, object] | None,
) -> tuple[list[str], bool]:
    """Resolve ordered GitHub owner/repo slugs and whether signal_scope.repositories was explicit."""
    if isinstance(signal_scope, Mapping):
        raw_repos = signal_scope.get("repositories")
        if isinstance(raw_repos, Sequence) and not isinstance(raw_repos, (str, bytes)):
            slugs: list[str] = []
            seen: set[str] = set()
            for entry in raw_repos:
                slug = _normalize_repo_slug(entry)
                if slug is None:
                    raise ValueError(f"invalid signal_scope.repositories entry: {entry!r}")
                if slug not in seen:
                    seen.add(slug)
                    slugs.append(slug)
            if not slugs:
                raise ValueError("signal_scope.repositories must be a non-empty list")
            return sorted(slugs), True
    repo_slug = _github_repo_slug(todo.get("task_repository"))
    return ([repo_slug], False) if repo_slug else ([], False)


def _observe_single_repository(
    repo_slug: str,
    observe_github_prs: Callable[..., dict[str, object]],
    *,
    backfill_comments: bool,
) -> dict[str, object]:
    if backfill_comments and _accepts_backfill_comments(observe_github_prs):
        return observe_github_prs(repo_slug, backfill_comments=True)
    return observe_github_prs(repo_slug)


def _pr_sort_key(item: Mapping[str, object]) -> tuple[str, int, str]:
    repo = str(item.get("repository") or "")
    raw_number = item.get("number")
    number = raw_number if isinstance(raw_number, int) and not isinstance(raw_number, bool) else -1
    head = str(item.get("headRefOid") or "")
    return (repo, number, head)


def _read_repository_snapshot(
    todo: Mapping[str, object],
    signal_scope: Mapping[str, object] | None,
    observe_github_prs: Callable[..., dict[str, object]],
) -> dict[str, object] | None:
    repo_slugs, explicit_repositories = _configured_repository_slugs(todo, signal_scope)
    if not repo_slugs:
        return None
    backfill_comments = _signal_scope_uses_stalled_age(signal_scope)
    if not explicit_repositories and len(repo_slugs) == 1:
        return _observe_single_repository(
            repo_slugs[0],
            observe_github_prs,
            backfill_comments=backfill_comments,
        )
    aggregated_items: list[dict[str, object]] = []
    repository_statuses: list[dict[str, object]] = []
    any_unavailable = False
    any_truncated = False
    latest_observed_at: str | None = None
    for slug in repo_slugs:
        snapshot = _observe_single_repository(
            slug,
            observe_github_prs,
            backfill_comments=backfill_comments,
        )
        if not isinstance(snapshot, Mapping):
            any_unavailable = True
            repository_statuses.append({"repository": slug, "status": "unavailable", "truncated": False, "count": 0})
            continue
        status = str(snapshot.get("status") or "ok")
        truncated = snapshot.get("truncated") is True
        raw_items = snapshot.get("items")
        obs_at = snapshot.get("observed_at")
        if isinstance(obs_at, str) and obs_at and (latest_observed_at is None or obs_at > latest_observed_at):
            latest_observed_at = obs_at
        if status == "unavailable" or truncated or not isinstance(raw_items, list):
            if status == "unavailable" or not isinstance(raw_items, list):
                any_unavailable = True
            if truncated:
                any_truncated = True
            repository_statuses.append(
                {
                    "repository": slug,
                    "status": "unavailable" if (status == "unavailable" or not isinstance(raw_items, list)) else status,
                    "truncated": truncated,
                    "count": len(raw_items) if isinstance(raw_items, list) else 0,
                }
            )
            continue
        count = 0
        for raw_item in raw_items:
            if isinstance(raw_item, Mapping):
                aggregated_items.append({**{str(k): v for k, v in raw_item.items()}, "repository": slug})
                count += 1
        repository_statuses.append(
            {
                "repository": slug,
                "status": status,
                "truncated": False,
                "count": count,
            }
        )
    aggregated_items.sort(key=_pr_sort_key)
    result: dict[str, object] = {
        "status": "unavailable" if any_unavailable else "ok",
        "truncated": any_truncated,
        "repositories": repo_slugs,
        "repository_statuses": repository_statuses,
        "items": [] if any_unavailable else aggregated_items,
    }
    if len(repo_slugs) == 1:
        result["repository"] = repo_slugs[0]
    if latest_observed_at is not None:
        result["observed_at"] = latest_observed_at
    return result


_MAX_DELEGATION_SCAN_ROWS = 120
_DELEGATION_PAGE_SIZE = 12


def _extract_open_user_gate_goal_ids(context: Mapping[str, object]) -> list[str]:
    """Identify authorized Goals currently exposing an open Owner user_gate."""
    raw_goals = context.get("goals")
    if not isinstance(raw_goals, Sequence) or isinstance(raw_goals, (str, bytes)):
        return []
    closed_statuses = {"done", "completed", "cancelled", "superseded"}
    gate_kinds = {"user_gate", "user_action", "approval_required", "owner_gate"}
    flagged: set[str] = set()
    for raw_goal in raw_goals:
        if not isinstance(raw_goal, Mapping):
            continue
        gid = raw_goal.get("goal_id")
        if not isinstance(gid, str) or not gid.strip():
            continue
        attention = raw_goal.get("attention")
        raw_items: object = (
            attention.get("items")
            if isinstance(attention, Mapping)
            else attention
        )
        if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
            continue
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            status = str(item.get("status") or "").strip().lower()
            if status in closed_statuses:
                continue
            kind = str(item.get("kind") or "").strip().lower()
            task_class = str(item.get("task_class") or "").strip().lower()
            action_kind = str(item.get("action_kind") or "").strip().lower()
            role = str(item.get("role") or "").strip().lower()
            if (
                kind in gate_kinds
                or task_class == "user_action"
                or action_kind == "user_gate"
                or role == "user"
            ):
                flagged.add(gid.strip())
                break
    return sorted(flagged)


def _read_delegation_snapshot(
    *,
    runtime_root: Path,
    registry_path: Path | None,
    actor: Mapping[str, object],
    context: Mapping[str, object],
    signal_scope: Mapping[str, object] | None,
    session_scope_for_actor: _SessionScopeFn,
    observed_at: str,
) -> dict[str, object] | None:
    """Collect outgoing steward delegation receipts via manager_context.tracking.

    Fails closed by returning status='unavailable' on transient read errors so
    observeStewardSignalMonitor never overwrites the last verified hash or wakes
    the model spuriously.
    """
    if not isinstance(signal_scope, Mapping) or not isinstance(
        signal_scope.get("delegation_filter"), Mapping
    ):
        return None
    if not isinstance(registry_path, Path):
        return {
            "status": "unavailable",
            "truncated": False,
            "items": [],
            "error": "delegation_tracking_unavailable",
        }
    from ..manager_context.inspection import handoff_receipt_readbacks
    from ..manager_context.tracking import query as tracking_query

    query_fn = cast(Callable[..., Mapping[str, object]], tracking_query)
    readbacks_fn = cast(
        Callable[[Path, Path, Sequence[Mapping[str, object]]], Sequence[Mapping[str, object]]],
        handoff_receipt_readbacks,
    )

    actor_goal_id = str(actor.get("goal_id") or "")
    try:
        scoped_goals = session_scope_for_actor(actor)
        if scoped_goals is None:
            raw_goals = context.get("goals")
            scoped_goals = [
                str(row["goal_id"])
                for row in (raw_goals if isinstance(raw_goals, Sequence) else [])
                if isinstance(row, Mapping) and isinstance(row.get("goal_id"), str)
            ]
        target_goal_ids = sorted(
            {gid for gid in scoped_goals if isinstance(gid, str) and gid and gid != actor_goal_id}
        )
        open_user_gate_goal_ids = _extract_open_user_gate_goal_ids(context)
        if not target_goal_ids:
            return {
                "status": "ok",
                "truncated": False,
                "observed_at": observed_at,
                "open_user_gate_goal_ids": open_user_gate_goal_ids,
                "coverage": {"scan_complete": True, "unreadable": 0},
                "items": [],
            }
        items: list[dict[str, object]] = []
        offset = 0
        matched = 0
        scan_complete = True
        unreadable = 0
        latest_observed_at = observed_at
        while offset < _MAX_DELEGATION_SCAN_ROWS:
            page_result = query_fn(
                runtime_root,
                registry_path,
                goal_ids=target_goal_ids,
                owner_scope=True,
                channel_id=None,
                offset=offset,
                limit=_DELEGATION_PAGE_SIZE,
            )
            if not isinstance(page_result, Mapping):
                raise TypeError("delegation tracking query returned invalid payload")
            raw_rows = page_result.get("rows")
            if not isinstance(raw_rows, list):
                raise TypeError("delegation tracking rows must be a list")
            raw_matched = page_result.get("matched")
            matched = raw_matched if isinstance(raw_matched, int) and not isinstance(raw_matched, bool) else 0
            coverage = page_result.get("coverage")
            if isinstance(coverage, Mapping):
                if coverage.get("scan_complete") is False:
                    scan_complete = False
                raw_unreadable = coverage.get("unreadable")
                if isinstance(raw_unreadable, int) and raw_unreadable > unreadable:
                    unreadable = raw_unreadable
            obs_at = page_result.get("observed_at")
            if isinstance(obs_at, str) and obs_at:
                latest_observed_at = obs_at
            enriched = readbacks_fn(runtime_root, registry_path, raw_rows)
            for row in enriched:
                if isinstance(row, Mapping):
                    items.append({str(k): v for k, v in row.items()})
            offset += len(raw_rows)
            if not raw_rows or offset >= matched:
                break
        return {
            "status": "ok",
            "truncated": matched > _MAX_DELEGATION_SCAN_ROWS,
            "observed_at": latest_observed_at,
            "open_user_gate_goal_ids": open_user_gate_goal_ids,
            "coverage": {"scan_complete": scan_complete, "unreadable": unreadable},
            "items": items,
        }
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return {
            "status": "unavailable",
            "truncated": False,
            "items": [],
            "error": "delegation_tracking_unavailable",
        }


def _persist_signal_snapshot(
    *,
    runtime_root: Path,
    goal_id: str,
    todo: Mapping[str, object],
    signal_scope: Mapping[str, object] | None,
    observed_at: str,
    observation: Mapping[str, object],
    repo_snapshot: dict[str, object] | None,
    inbox_items: list[dict[str, object]],
) -> None:
    persisted_repo_snapshot = repo_snapshot
    if isinstance(repo_snapshot, Mapping) and "scoped_repository_items" in observation:
        raw_items = observation["scoped_repository_items"]
        if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
            raise TypeError("scoped_repository_items must be a sequence")
        persisted_repo_snapshot = {**repo_snapshot, "items": list(raw_items)}
    snapshot_path = steward_monitor_snapshot_path(
        runtime_root, goal_id, str(todo["todo_id"])
    )
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(
        snapshot_path,
        {
            "schema_version": "steward_signal_monitor_snapshot_v0",
            "goal_id": goal_id,
            "todo_id": todo["todo_id"],
            "target_key": todo.get("target_key"),
            "monitor_text": todo.get("text"),
            "task_repository": todo.get("task_repository"),
            **({"signal_scope": signal_scope} if signal_scope is not None else {}),
            "result_hash": observation["result_hash"],
            "material_change": observation["material_change"],
            **(
                {"approval_source_buckets": observation["approval_source_buckets"]}
                if isinstance(observation.get("approval_source_buckets"), Mapping)
                else {}
            ),
            **(
                {"delegation_buckets": observation["delegation_buckets"]}
                if isinstance(observation.get("delegation_buckets"), Mapping)
                else {}
            ),
            **(
                {"delegation_summary": observation["delegation_summary"]}
                if isinstance(observation.get("delegation_summary"), Mapping)
                else {}
            ),
            "observed_at": observed_at,
            "repository_snapshot": persisted_repo_snapshot,
            "inbox_items": inbox_items,
        },
    )


def _build_followup_successor_args(
    actor: Mapping[str, object],
    todo: Mapping[str, object],
    *,
    target_key: str,
    agent_id: str,
    read_todos: StewardReadTodosFn,
) -> list[str]:
    followup_key = f"{FOLLOWUP_TARGET_PREFIX}{todo['todo_id']}"
    if any(
        row.get("target_key") == followup_key and row.get("status") == "open"
        for row in read_todos(actor)
    ):
        return []
    summary = " ".join(str(todo.get("text") or target_key).split())[:180]
    priority = str(todo.get("priority") or "P1")
    return [
        "--next-agent-todo",
        f"[{target_key}] 信号变更跟进：{summary}",
        "--next-action-kind",
        "triage",
        "--next-continuation-policy",
        "same_agent_non_delivery",
        "--next-claimed-by",
        agent_id,
        "--next-target-key",
        followup_key,
        "--next-agent-priority",
        priority,
    ]


def collect_signal_monitor(
    controller: StewardControllerProtocol,
    *,
    actor: Mapping[str, object],
    context: Mapping[str, object],
    todo: Mapping[str, object],
    session_scope_for_actor: _SessionScopeFn,
    read_todos: StewardReadTodosFn,
    observe_github_prs: Callable[..., dict[str, object]],
) -> tuple[dict[str, object], list[str]]:
    """Evaluate a scoped signal monitor, persist its snapshot, and emit follow-up args."""
    target_key = str(todo.get("target_key") or "")
    goal_id = str(actor["goal_id"])
    agent_id = str(actor["agent_id"])
    runtime_root = controller.coordination_runtime_root
    bindings = controller.project_contexts.conversation_bindings
    signal_scope = read_steward_monitor_scope(runtime_root, goal_id, target_key)
    include_portfolio = (
        True if signal_scope is None else signal_scope.get("include_portfolio", True) is True
    )
    include_inbox = (
        True if signal_scope is None else signal_scope.get("include_inbox", True) is True
    )
    portfolio = (
        bindings._core(
            "collaboration.steward.monitor.observation",
            {
                "context": _coerce_dict(context),
                "goal_ids": session_scope_for_actor(actor),
                "actor_goal_id": goal_id,
                "previous_hash": None,
            },
        )
        if include_portfolio
        else None
    )
    inbox_items = _read_pending_inbox_items(
        runtime_root, goal_id=goal_id, agent_id=agent_id, include_inbox=include_inbox
    )
    repo_snapshot = _read_repository_snapshot(todo, signal_scope, observe_github_prs)
    observed_at = now_utc().isoformat()
    raw_registry_path = getattr(controller, "registry_path", None)
    delegation_snapshot = _read_delegation_snapshot(
        runtime_root=runtime_root,
        registry_path=raw_registry_path if isinstance(raw_registry_path, Path) else None,
        actor=actor,
        context=context,
        signal_scope=signal_scope,
        session_scope_for_actor=session_scope_for_actor,
        observed_at=observed_at,
    )
    signal_request: dict[str, object] = {
        "portfolio_observation": portfolio,
        "inbox_items": inbox_items,
        "repository_snapshot": repo_snapshot,
        "previous_hash": todo.get("result_hash"),
    }
    if delegation_snapshot is not None:
        signal_request["delegation_snapshot"] = delegation_snapshot
    if signal_scope is not None:
        signal_request["signal_scope"] = signal_scope
        signal_request["observed_at"] = observed_at
    observation = bindings._core(
        "collaboration.steward.monitor.signal_observation", signal_request
    )
    if observation.get("observation_incomplete") is True:
        raise RuntimeError("steward monitor external signal source temporarily unavailable")
    _persist_signal_snapshot(
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo=todo,
        signal_scope=signal_scope,
        observed_at=observed_at,
        observation=observation,
        repo_snapshot=repo_snapshot,
        inbox_items=inbox_items,
    )
    successor_args = (
        _build_followup_successor_args(
            actor,
            todo,
            target_key=target_key,
            agent_id=agent_id,
            read_todos=read_todos,
        )
        if observation.get("material_change")
        else []
    )
    return observation, successor_args


def _resolve_followup_journal_runtime_root(
    controller: StewardControllerProtocol,
    actor: Mapping[str, object],
) -> tuple[Path | None, bool]:
    """Return (runtime_root, lookup_failed) for native Turn journal reconciliation."""
    raw_registry = getattr(controller, "registry_path", None)
    raw_runtime_root = getattr(controller, "coordination_runtime_root", None)
    goal_id = actor.get("goal_id")
    if (
        isinstance(raw_registry, Path)
        and isinstance(raw_runtime_root, Path)
        and isinstance(goal_id, str)
        and goal_id
    ):
        from .steward_commands import native_goal_source

        try:
            _, goal_root = native_goal_source(controller, goal_id)
            return goal_root, False
        except (OSError, ValueError, RuntimeError):
            return raw_runtime_root, False
    if isinstance(raw_runtime_root, Path):
        return raw_runtime_root, False
    return None, False


def rearm_exhausted_followup_if_needed(
    controller: StewardControllerProtocol,
    *,
    actor: Mapping[str, object],
    monitor_todo: Mapping[str, object],
    poll_turn_instance_id: str,
    read_todos: StewardReadTodosFn,
    acquire_lease: StewardAcquireLeaseFn,
    release_lease: StewardReleaseLeaseFn,
    run_command: StewardNativeCommandFn = native_command,
    allow_terminal_rearm: bool = False,
) -> bool:
    """Touch an exhausted zero-write (or reconciled terminal zero-write on new signal/manual run) follow-up Todo so later monitor ticks re-dispatch."""
    followup_key = f"{FOLLOWUP_TARGET_PREFIX}{monitor_todo['todo_id']}"
    followup = next(
        (
            row
            for row in read_todos(actor)
            if row.get("target_key") == followup_key and row.get("status") == "open"
        ),
        None,
    )
    if followup is None:
        return False
    journal_root, journal_root_failed = _resolve_followup_journal_runtime_root(controller, actor)
    if journal_root_failed:
        return False
    eligible = is_exhausted_zero_write_followup_todo(
        controller.store, actor, followup, runtime_root=journal_root
    )
    if not eligible and allow_terminal_rearm:
        eligible = is_terminal_rearmable_followup_todo(
            controller.store,
            actor,
            followup,
            runtime_root=journal_root,
        )
    if not eligible:
        return False
    rearm_key = f"rearm-followup.{poll_turn_instance_id}"
    rearm_note = f"rearm-followup:{poll_turn_instance_id}"
    if str(followup.get("note") or "") == rearm_note:
        return False
    conflicts = {"todo_lease_conflict", "version_mismatch"}
    lease: dict[str, object] | None = None
    try:
        raw_lease = acquire_lease(actor, followup, rearm_key)["lease"]
        if not isinstance(raw_lease, Mapping):
            raise ValueError("followup task lease unavailable")
        lease = _coerce_dict(raw_lease)
        run_command(
            controller,
            [
                "todo",
                "update",
                "--goal-id",
                str(actor["goal_id"]),
                "--role",
                "agent",
                "--agent-id",
                str(actor["agent_id"]),
                "--todo-id",
                followup["todo_id"],
                "--update-operation-id",
                rearm_key,
                "--note",
                rearm_note,
                "--task-lease-idempotency-key",
                rearm_key,
                "--task-lease-expected-version",
                str(lease["version"]),
                "--execute",
            ],
        )
    except NativeStewardCommandError as exc:
        if exc.payload.get("error_code") in conflicts:
            return False
        raise
    finally:
        if lease is not None:
            try:
                release_lease(actor, followup, lease)
            except NativeStewardCommandError as exc:
                # A renewed lease belongs to its current generation. Preserve the update's outcome.
                if exc.payload.get("error_code") not in conflicts:
                    raise
    return True
