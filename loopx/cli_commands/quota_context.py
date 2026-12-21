from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypedDict

if TYPE_CHECKING:
    from ..control_plane.capability_hooks import InteractionProjectionHookRegistration
    from ..control_plane.quota.live_decision_contracts import (
        BoundedResearchFrontierProjector,
        ProgressReviewContextReader,
    )
    from ..control_plane.scheduler.execution_context import (
        SchedulerExecutionContextResolution,
        SchedulerRuntimeProfile,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "read_canonical_todos_if_promoted": (
        "..control_plane.coordination.local_authority",
        "read_canonical_todos_if_promoted",
    ),
    "QuotaCommandValidationError": (
        "..control_plane.quota.error_codes",
        "QuotaCommandValidationError",
    ),
    "cached_goal_run_index_is_current": (
        "..control_plane.runtime.status_projection_cache",
        "cached_goal_run_index_is_current",
    ),
    "load_status_projection_cache": (
        "..control_plane.runtime.status_projection_cache",
        "load_status_projection_cache",
    ),
    "resolve_status_projection_cache_runtime_root": (
        "..control_plane.runtime.status_projection_cache",
        "resolve_status_projection_cache_runtime_root",
    ),
    "status_projection_cache_metadata": (
        "..control_plane.runtime.status_projection_cache",
        "status_projection_cache_metadata",
    ),
    "write_status_projection_cache": (
        "..control_plane.runtime.status_projection_cache",
        "write_status_projection_cache",
    ),
    "GUIDED_START_TURN_RUNTIME_PROFILES": (
        "..control_plane.scheduler.execution_context",
        "GUIDED_START_TURN_RUNTIME_PROFILES",
    ),
    "HostSurface": ("..control_plane.scheduler.execution_context", "HostSurface"),
    "SchedulerExecutionContextResolution": (
        "..control_plane.scheduler.execution_context",
        "SchedulerExecutionContextResolution",
    ),
    "SchedulerRuntimeProfile": (
        "..control_plane.scheduler.execution_context",
        "SchedulerRuntimeProfile",
    ),
    "scheduler_execution_context_for_runtime_profile": (
        "..control_plane.scheduler.execution_context",
        "scheduler_execution_context_for_runtime_profile",
    ),
    "scheduler_runtime_profile_for_execution_context": (
        "..control_plane.scheduler.execution_context",
        "scheduler_runtime_profile_for_execution_context",
    ),
    "resolve_scheduler_execution_context": (
        "..control_plane.scheduler.execution_context",
        "resolve_scheduler_execution_context",
    ),
    "APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY": (
        "..control_plane.scheduler.state",
        "APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY",
    ),
    "AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK": (
        "..status",
        "AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK",
    ),
    "collect_status": ("..status", "collect_status"),
    "mint_turn_instance_id": ("..turn_identity", "mint_turn_instance_id"),
    "normalize_turn_instance_id": ("..turn_identity", "normalize_turn_instance_id"),
    "cached_goal_projection_miss_reason": (
        ".quota_cache_freshness",
        "cached_goal_projection_miss_reason",
    ),
    "QUOTA_COMMAND_DETAIL_SECTIONS": (
        ".quota_request",
        "QUOTA_COMMAND_DETAIL_SECTIONS",
    ),
    "quota_detail_sections_from_args": (
        ".quota_request",
        "quota_detail_sections_from_args",
    ),
    "validate_quota_command_request": (
        ".quota_request",
        "validate_quota_command_request",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    module_name, attr_name = _LAZY_IMPORTS[name]
    return getattr(import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_IMPORTS:
        return _resolve(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


QUOTA_SCHEDULER_COMMANDS = frozenset(
    {
        "should-run",
        "monitor-poll",
        "scheduler-ack",
        "scheduler-ack-current",
        "scheduler-fail-current",
        "spend-slot",
    }
)
QUOTA_SCHEDULER_FOLLOWUP_COMMANDS = frozenset(
    {"scheduler-ack", "scheduler-ack-current", "scheduler-fail-current"}
)


@dataclass(frozen=True, slots=True)
class QuotaCommandContext:
    runtime_root: Path
    status_limit: int
    status_goal_id: str | None
    status_payload: dict[str, object]
    cache_metadata: dict[str, object] | None
    scheduler_context: Mapping[str, object] | SchedulerExecutionContextResolution | None
    operator_inbox_urgency_projector: Callable[..., dict[str, object]]
    detail_sections: frozenset[str]
    heartbeat_turn_id: str | None
    reload_status: Callable[[], dict[str, object]] | None = field(default=None, compare=False, repr=False)


class LiveAdmissionInputs(TypedDict):
    registry_path: Path
    runtime_root: Path
    goal_id: str
    agent_id: str | None
    bounded_research_frontier_projector: BoundedResearchFrontierProjector
    progress_review_context_reader: ProgressReviewContextReader
    interaction_projection_hooks: tuple[InteractionProjectionHookRegistration, ...]


def live_admission_inputs(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str | None,
    prefix_hooks: tuple[InteractionProjectionHookRegistration, ...] = (),
) -> LiveAdmissionInputs:
    """Bind the scope and its read-only providers once for Quota and Turn admission.

    Pass readers, never their results. Each decision still sees fresh evidence.
    Ingress, workspace, ownership and settlement stay with the calling route.
    """
    from ..capabilities.progress_review.context import external_progress_review_context
    from .quota import _export

    report = _export("periodic_report_pending_intent_interaction_hook")(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id, agent_id=agent_id,
    )
    return {
        "registry_path": registry_path,
        "runtime_root": runtime_root,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "bounded_research_frontier_projector": _export("project_live_explore_composition_frontier"),
        "progress_review_context_reader": external_progress_review_context,
        "interaction_projection_hooks": (*prefix_hooks, report),
    }


def scheduler_execution_context_from_args(
    args: argparse.Namespace,
) -> Mapping[str, object] | SchedulerExecutionContextResolution | None:
    QuotaCommandValidationError = _resolve("QuotaCommandValidationError")
    SchedulerExecutionContextResolution = _resolve(
        "SchedulerExecutionContextResolution"
    )
    SchedulerRuntimeProfile = _resolve("SchedulerRuntimeProfile")
    host_surface = getattr(args, "host_surface", None)
    scheduler_owner = getattr(args, "scheduler_owner", None)
    execution_mode = getattr(args, "execution_mode", None)
    runtime_profile = getattr(args, "runtime_profile", None)
    explicit_scheduler_fields = (
        host_surface,
        scheduler_owner,
        execution_mode,
    )
    codex_app = bool(getattr(args, "codex_app", False))
    trae_app = bool(getattr(args, "trae_app", False))
    antigravity_app = bool(getattr(args, "antigravity_app", False))
    app_alias_count = int(codex_app) + int(trae_app) + int(antigravity_app)
    if app_alias_count > 1:
        raise QuotaCommandValidationError(
            "--codex-app, --trae_app, and --antigravity_app are mutually exclusive"
        )
    if app_alias_count and (runtime_profile or any(explicit_scheduler_fields)):
        raise QuotaCommandValidationError(
            "app runtime aliases cannot be combined with --runtime-profile, "
            "--host-surface, --scheduler-owner, or --execution-mode"
        )
    if runtime_profile and any(explicit_scheduler_fields):
        raise QuotaCommandValidationError(
            "--runtime-profile cannot be combined with --host-surface, "
            "--scheduler-owner, or --execution-mode"
        )
    effective_runtime_profile = (
        SchedulerRuntimeProfile.CODEX_APP_HEARTBEAT.value
        if codex_app
        else SchedulerRuntimeProfile.TRAE_APP.value
        if trae_app
        else SchedulerRuntimeProfile.ANTIGRAVITY_APP.value
        if antigravity_app
        else runtime_profile
    )
    # Only an in-process Turn driver owns an app-server context. A CLI field
    # or a deserialized scheduler projection must not acquire that authority.
    turn_context = getattr(args, "_turn_scheduler_context", None)
    if turn_context is not None:
        if (not isinstance(turn_context, SchedulerExecutionContextResolution)
                or not turn_context.turn_driver_owned or not turn_context.ok
                or effective_runtime_profile or any(explicit_scheduler_fields)
                or args.quota_command != "should-run" or not args.dry_run):
            raise QuotaCommandValidationError("invalid managed Turn scheduler context")
        return turn_context
    if effective_runtime_profile:
        return _resolve("scheduler_execution_context_for_runtime_profile")(
            effective_runtime_profile
        )
    if any(explicit_scheduler_fields):
        return {
            "host_surface": host_surface,
            "scheduler_owner": scheduler_owner,
            "execution_mode": execution_mode,
            "source": "quota_cli_invocation",
        }
    return None


def _format_runtime_profile_choices(
    profiles: Iterable[SchedulerRuntimeProfile],
) -> str:
    names = sorted(profile.value for profile in profiles)
    if len(names) <= 1:
        return "".join(names)
    if len(names) == 2:
        return f"{names[0]} or {names[1]}"
    return f"{', '.join(names[:-1])}, or {names[-1]}"


def validate_quota_command_context_request(
    args: argparse.Namespace,
) -> tuple[
    str | None,
    Mapping[str, object] | SchedulerExecutionContextResolution | None,
    bool,
]:
    """Validate the request before any provider read or local projection write."""

    command = args.quota_command
    QuotaCommandValidationError = _resolve("QuotaCommandValidationError")
    QUOTA_COMMAND_DETAIL_SECTIONS = _resolve("QUOTA_COMMAND_DETAIL_SECTIONS")
    if getattr(args, "heartbeat_guidance", None) is not None:
        from ..control_plane.heartbeat.agent import parse_heartbeat_guidance

        if command != "should-run":
            raise QuotaCommandValidationError("--heartbeat-guidance requires quota should-run")
        try:
            guidance = parse_heartbeat_guidance(args.heartbeat_guidance)
        except ValueError as exc:
            raise QuotaCommandValidationError(str(exc)) from exc
        if guidance.get("agent_scopes") and not args.agent_id:
            raise QuotaCommandValidationError("Heartbeat agent scopes require --agent-id")
        args.caller_guidance = guidance
    requested_details = set(getattr(args, "include_details", None) or ())
    if requested_details and command not in QUOTA_COMMAND_DETAIL_SECTIONS:
        raise QuotaCommandValidationError(
            "--include-detail is only valid with `quota status`, `quota plan`, "
            "`quota should-run` or `quota monitor-poll`"
        )
    if requested_details:
        allowed_details = {*QUOTA_COMMAND_DETAIL_SECTIONS[command], "all"}
        unsupported_details = sorted(requested_details - allowed_details)
        if unsupported_details:
            raise QuotaCommandValidationError(
                f"`quota {command}` does not accept --include-detail "
                f"{', '.join(unsupported_details)}"
            )
    if (
        bool(getattr(args, "include_scheduler_detail", False))
        and command != "should-run"
    ):
        raise QuotaCommandValidationError(
            "--include-scheduler-detail is only valid with `quota should-run`"
        )
    if bool(getattr(args, "record_host_poll", False)) and command != "should-run":
        raise QuotaCommandValidationError(
            "--record-host-poll is only valid with `quota should-run`"
        )

    begin_turn = bool(getattr(args, "begin_turn", False))
    try:
        heartbeat_turn_id = _resolve("normalize_turn_instance_id")(
            getattr(args, "turn_instance_id", None)
        )
    except ValueError as exc:
        raise QuotaCommandValidationError(str(exc)) from exc
    if heartbeat_turn_id and command not in {
        "should-run",
        "monitor-poll",
        "scheduler-ack",
        "scheduler-ack-current",
        "scheduler-fail-current",
        "spend-slot",
    }:
        raise QuotaCommandValidationError(
            "--turn-instance-id is only valid with `quota should-run`, "
            "`quota monitor-poll`, scheduler ACK/failure follow-ups, or "
            "`quota spend-slot`"
        )
    if getattr(args, "replan_obligation_id", None) and command != "spend-slot":
        raise QuotaCommandValidationError(
            "--replan-obligation-id is only valid with `quota spend-slot`"
        )
    if getattr(args, "replan_obligation_id", None) and getattr(args, "todo_id", None):
        raise QuotaCommandValidationError(
            "--replan-obligation-id cannot be combined with --todo-id"
        )
    if heartbeat_turn_id and not getattr(args, "agent_id", None):
        raise QuotaCommandValidationError(
            "turn-scoped quota settlement requires --agent-id"
        )
    scheduler_context = (
        scheduler_execution_context_from_args(args)
        if command in QUOTA_SCHEDULER_COMMANDS
        else None
    )
    HostSurface = _resolve("HostSurface")
    APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY = _resolve(
        "APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY"
    )
    resolved_scheduler_context = _resolve("resolve_scheduler_execution_context")(
        scheduler_context
    )
    neutral_rrule = str(
        getattr(args, "app_automation_current_rrule", None) or ""
    ).strip()
    legacy_codex_rrule = str(
        getattr(args, "codex_app_current_rrule", None) or ""
    ).strip()
    if neutral_rrule and legacy_codex_rrule and neutral_rrule != legacy_codex_rrule:
        raise QuotaCommandValidationError(
            "--app-automation-current-rrule and --codex-app-current-rrule disagree"
        )
    if (
        legacy_codex_rrule
        and resolved_scheduler_context.ok
        and resolved_scheduler_context.context is not None
        and resolved_scheduler_context.context.host_surface
        in {HostSurface.TRAE_APP, HostSurface.ANTIGRAVITY_APP}
    ):
        app_label = (
            "Trae App"
            if resolved_scheduler_context.context.host_surface is HostSurface.TRAE_APP
            else "Antigravity App"
        )
        raise QuotaCommandValidationError(
            f"{app_label} uses --app-automation-current-rrule, not the Codex compatibility alias"
        )
    args.app_automation_current_rrule = neutral_rrule or legacy_codex_rrule or None
    if command in QUOTA_SCHEDULER_FOLLOWUP_COMMANDS:
        selected_surface = (
            resolved_scheduler_context.context.host_surface.value
            if resolved_scheduler_context.ok
            and resolved_scheduler_context.context is not None
            and resolved_scheduler_context.context.app_automation_applicable
            else "codex_app"
        )
        supplied_surface = str(getattr(args, "surface", None) or "").strip()
        if supplied_surface and supplied_surface != selected_surface:
            raise QuotaCommandValidationError(
                f"--surface {supplied_surface} does not match selected App runtime {selected_surface}"
            )
        args.surface = selected_surface
        supplied_state_key = str(
            getattr(args, "state_key", None) or ""
        ).strip()
        default_state_key = (
            APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
            if selected_surface
            in {HostSurface.TRAE_APP.value, HostSurface.ANTIGRAVITY_APP.value}
            else None
        )
        if (
            selected_surface
            in {HostSurface.TRAE_APP.value, HostSurface.ANTIGRAVITY_APP.value}
            and supplied_state_key
            and supplied_state_key != APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
        ):
            app_label = (
                "Trae App"
                if selected_surface == HostSurface.TRAE_APP.value
                else "Antigravity App"
            )
            raise QuotaCommandValidationError(
                f"{app_label} scheduler follow-up requires the app_automation state key"
            )
        args.state_key = supplied_state_key or default_state_key
    _resolve("validate_quota_command_request")(args)
    if begin_turn:
        guided_profiles = _resolve("GUIDED_START_TURN_RUNTIME_PROFILES")
        profile = _resolve("scheduler_runtime_profile_for_execution_context")(
            scheduler_context
        )
        if profile not in guided_profiles:
            allowed_profiles = _format_runtime_profile_choices(
                guided_profiles
            )
            raise QuotaCommandValidationError(
                f"--begin-turn requires runtime-profile {allowed_profiles}; "
                "every other host starts its turn by passing its own "
                "--turn-instance-id"
            )
    if (
        (heartbeat_turn_id or begin_turn)
        and command == "should-run"
        and bool(getattr(args, "dry_run", False))
    ):
        raise QuotaCommandValidationError(
            "turn-scoped `quota should-run` cannot use --dry-run"
        )
    return heartbeat_turn_id, scheduler_context, begin_turn


def prepare_quota_command_context(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    status_collector: Callable[..., dict[str, object]] | None = None,
    operator_inbox_urgency_projector_factory: Callable[
        ..., Callable[..., dict[str, object]]
    ],
    force_projection_refresh: bool = False,
    before_status_collection: Callable[[str | None], bool] | None = None,
) -> QuotaCommandContext:
    command = args.quota_command
    heartbeat_turn_id, scheduler_context, begin_turn = (
        validate_quota_command_context_request(args)
    )
    if begin_turn:
        heartbeat_turn_id = _resolve("mint_turn_instance_id")(prefix="guided-start")
    if before_status_collection is not None:
        force_projection_refresh = before_status_collection(heartbeat_turn_id) or force_projection_refresh

    try:
        requested_limit = int(getattr(args, "limit", 0))
    except (TypeError, ValueError):
        requested_limit = 0
    status_limit = max(0, requested_limit)
    if command in QUOTA_SCHEDULER_COMMANDS:
        status_limit = max(
            status_limit, _resolve("AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK")
        )
    runtime_root = _resolve("resolve_status_projection_cache_runtime_root")(
        registry_path=registry_path,
        runtime_root_override=runtime_root_arg,
    )
    if command == "monitor-poll" and args.execute and (args.todo_id or args.target_key):
        # A selected provider outage precedes unrelated status preparation.
        # An unmigrated source may still recover its original quota transaction;
        # fresh-work admission remains inside that transaction's source lock.
        _resolve("read_canonical_todos_if_promoted")(
            runtime_root=runtime_root, goal_id=args.goal_id,
        )
    # Observation commands use the same scoped collector/cache as execution
    # commands. Only an omitted selector requests the whole registry.
    status_goal_id = args.goal_id
    projection_cache_ttl_seconds = int(
        getattr(args, "projection_cache_ttl_seconds", 120)
    )
    status_payload = None
    cache_metadata = None
    if (
        bool(getattr(args, "use_projection_cache", False))
        and not force_projection_refresh
    ):
        status_payload, cache_metadata = _resolve("load_status_projection_cache")(
            registry_path=registry_path,
            runtime_root=runtime_root,
            limit=status_limit,
            include_task_graph=False,
            goal_id=status_goal_id,
            max_age_seconds=projection_cache_ttl_seconds,
            available_capabilities=args.available_capabilities,
            agent_lane_id=args.agent_id,
            include_presentation_projections=False,
        )
        if (
            status_payload is not None
            and command in QUOTA_SCHEDULER_COMMANDS
            and status_goal_id
        ):
            if not _resolve("cached_goal_run_index_is_current")(
                status_payload, runtime_root=runtime_root, goal_id=status_goal_id,
            ):
                status_payload = None
                cache_metadata["hit"] = False
                cache_metadata["miss_reason"] = "run_index_changed"
            elif cache_miss_reason := _resolve("cached_goal_projection_miss_reason")(
                status_payload,
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=status_goal_id,
            ):
                status_payload = None
                cache_metadata["hit"] = False
                cache_metadata["miss_reason"] = cache_miss_reason
    # Bind the same lane and history policy for the initial read and any
    # fresh read, including a rejected cache hit. Only ACKs tolerate damaged history.
    reload_status = partial(
        status_collector or _resolve("collect_status"),
        registry_path=registry_path,
        runtime_root_override=runtime_root_arg,
        limit=status_limit,
        goal_id=status_goal_id,
        available_capabilities=args.available_capabilities,
        agent_lane_id=args.agent_id,
        include_presentation_projections=False,
        tolerate_malformed_settlement_history=command in QUOTA_SCHEDULER_FOLLOWUP_COMMANDS,
    )
    if status_payload is None:
        status_payload = reload_status()
        preview = command == "should-run" and getattr(args, "dry_run", False)
        if not preview and bool(getattr(args, "write_projection_cache", False)):
            if command in QUOTA_SCHEDULER_FOLLOWUP_COMMANDS:
                # The follow-up collector tolerates malformed history so a
                # valid scheduler return can still be recorded. That partial
                # view must never become the cache consumed by strict status
                # readers under the same key.
                cache_metadata = _resolve("status_projection_cache_metadata")(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    limit=status_limit,
                    include_task_graph=False,
                    goal_id=status_goal_id,
                    max_age_seconds=projection_cache_ttl_seconds,
                    available_capabilities=args.available_capabilities,
                    agent_lane_id=args.agent_id,
                    include_presentation_projections=False,
                )
                cache_metadata.update({
                    "hit": False,
                    "written": False,
                    "skipped_reason": "tolerant_scheduler_followup_view",
                })
            else:
                cache_metadata = _resolve("write_status_projection_cache")(
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    limit=status_limit,
                    include_task_graph=False,
                    goal_id=status_goal_id,
                    payload=status_payload,
                    max_age_seconds=projection_cache_ttl_seconds,
                    available_capabilities=args.available_capabilities,
                    agent_lane_id=args.agent_id,
                    include_presentation_projections=False,
                )
    elif isinstance(status_payload.get("projection_cache"), dict):
        cache_metadata = dict(status_payload["projection_cache"])

    return QuotaCommandContext(
        reload_status=reload_status,
        runtime_root=runtime_root,
        status_limit=status_limit,
        status_goal_id=status_goal_id,
        status_payload=status_payload,
        cache_metadata=cache_metadata,
        scheduler_context=scheduler_context,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector_factory(
            runtime_root_arg=runtime_root
        ),
        detail_sections=_resolve("quota_detail_sections_from_args")(args),
        heartbeat_turn_id=heartbeat_turn_id,
    )
