"""Compose Periodic Report hooks after resolving the Goal's subscription."""

from __future__ import annotations

import warnings
from collections.abc import Callable, Mapping
from datetime import datetime
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...control_plane.capability_hooks import (
        InteractionProjectionHookRegistration,
        PostWritebackHookRegistration,
        TurnStartHookRegistration,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "INTERACTION_PROJECTION_HOOK_RESULT_SCHEMA_VERSION": (
        "loopx.control_plane.capability_hooks",
        "INTERACTION_PROJECTION_HOOK_RESULT_SCHEMA_VERSION",
    ),
    "InteractionProjectionHookRegistration": (
        "loopx.control_plane.capability_hooks",
        "InteractionProjectionHookRegistration",
    ),
    "PostWritebackHookRegistration": (
        "loopx.control_plane.capability_hooks",
        "PostWritebackHookRegistration",
    ),
    "TurnStartHookRegistration": (
        "loopx.control_plane.capability_hooks",
        "TurnStartHookRegistration",
    ),
    "dispatch_turn_start_hooks": ("loopx.control_plane.capability_hooks", "dispatch_turn_start_hooks"),
    "load_scoped_registry": ("loopx.control_plane.capability_hooks", "load_scoped_registry"),
    "merge_turn_start_dispatch": ("loopx.control_plane.capability_hooks", "merge_turn_start_dispatch"),
    "load_registry": ("loopx.history", "load_registry"),
    "resolve_runtime_root": ("loopx.paths", "resolve_runtime_root"),
    "find_registry_goal": ("loopx.registry", "find_registry_goal"),
    "registry_goals": ("loopx.registry", "registry_goals"),
    "configuration_summary": ("loopx.capabilities.periodic_report.goal_configuration", "configuration_summary"),
    "managed_session_report_destination": (
        "loopx.capabilities.periodic_report.goal_configuration",
        "managed_session_report_destination",
    ),
    "uses_default_review_destination": (
        "loopx.capabilities.periodic_report.goal_configuration",
        "uses_default_review_destination",
    ),
    "resolve_active_goal_periodic_report_subscription": (
        "loopx.capabilities.periodic_report.machine_defaults",
        "resolve_active_goal_periodic_report_subscription",
    ),
    "resolve_goal_periodic_report_subscription": (
        "loopx.capabilities.periodic_report.machine_defaults",
        "resolve_goal_periodic_report_subscription",
    ),
    "read_periodic_report_machine_defaults": (
        "loopx.capabilities.periodic_report.machine_store",
        "read_periodic_report_machine_defaults",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


PENDING_INTENT_SCHEMA = "pending_capability_intent_projection_v0"
HOOK_ID = "periodic_report.pending_intent"
CAPABILITY_ID = "periodic-report"


def read_active_delivery_subscription(
    *, registry_path: Path, runtime_root: Path, goal_id: str
) -> dict[str, Any] | None:
    """Resolve the current standing delivery authority for one pending report."""

    registry = _resolve("load_registry")(registry_path)
    goal = _resolve("find_registry_goal")(registry, goal_id)
    subscription = _resolve("resolve_active_goal_periodic_report_subscription")(
        goal,
        _resolve("read_periodic_report_machine_defaults")(runtime_root),
    )
    return dict(subscription) if subscription is not None else None


def periodic_report_cadence_hooks(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str | None,
    now: datetime | None = None,
) -> tuple[TurnStartHookRegistration, ...]:
    if not agent_id:
        return ()
    goal = _resolve("find_registry_goal")(
        _resolve("load_scoped_registry")(registry_path, loader=_resolve("load_registry")),
        goal_id,
    )
    subscription = _resolve("resolve_active_goal_periodic_report_subscription")(
        goal, _resolve("read_periodic_report_machine_defaults")(runtime_root))
    if subscription is None or subscription.get("schedule") is None:
        return ()
    if _resolve("managed_session_report_destination")(subscription) is not None:
        # The original Session producer elects its immutable registered Agent
        # and admits this calendar. A different lane's CLI hook must not reserve
        # that same Goal window for the first registration or a Goal Channel.
        return ()

    from .cadence_runtime import build_periodic_report_cadence_hooks

    return build_periodic_report_cadence_hooks(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
        agent_id=agent_id, goal=goal, subscription=subscription, now=now,
    )


def extend_cadence_turn_start_dispatch(dispatch: dict, **kwargs) -> dict:
    """Same optional composition for quota and the managed turn driver."""
    extra: dict[str, object]
    try:
        extra = _resolve("dispatch_turn_start_hooks")(periodic_report_cadence_hooks(**kwargs))
    except (OSError, TypeError, ValueError):
        extra = {"failures": [{"hook_id": "periodic_report.cadence",
            "capability_id": "periodic-report", "error_code": "cadence_configuration_unavailable"}]}
    return _resolve("merge_turn_start_dispatch")(dispatch, extra, include_contexts=False)


def periodic_report_pending_intent_interaction_hook(
    *, registry_path: Path, runtime_root: Path, goal_id: str, agent_id: str | None
) -> InteractionProjectionHookRegistration:
    normalized_agent_id = str(agent_id or "").strip()

    def produce() -> Mapping[str, Any]:
        try:
            subscription = read_active_delivery_subscription(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=goal_id,
            )
        except (OSError, TypeError, ValueError):
            subscription = None
        intents = []
        if normalized_agent_id and subscription is not None:
            from .pending_intent import pending_periodic_report_intents

            intents = pending_periodic_report_intents(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id=goal_id,
                agent_id=normalized_agent_id,
            )
        if (
            not intents
            or subscription.get("profile_preset") == "portfolio-progress"
            or _resolve("managed_session_report_destination")(subscription) is not None
        ):
            # This explicit source profile is consumed by the original Chat
            # host's admitted native report Todo. Projecting the Goal Channel
            # CLI action as well would preempt that controlled model Turn and
            # substitute another source/destination. Calendar required reads
            # remain visible; no other profile's precedence changes.
            return {
                "schema_version": _resolve("INTERACTION_PROJECTION_HOOK_RESULT_SCHEMA_VERSION"),
                "hook_id": HOOK_ID,
                "capability_id": CAPABILITY_ID,
                "phase": "interaction_projection",
                "status": "not_applicable",
                "projection_slot": None,
                "payload": None,
            }
        from .pending_intent import _canonical_digest
        from .post_writeback_hook import PERIODIC_REPORT_TRIGGER_EVALUATION_INTENT

        intent = intents[0]
        steward_review = _resolve("uses_default_review_destination")(subscription)
        delivery_summary = (
            "publish it for review in the authorized private LoopX Steward."
            if steward_review else "queue its configured Goal Channel delivery."
        )
        return {
            "schema_version": _resolve("INTERACTION_PROJECTION_HOOK_RESULT_SCHEMA_VERSION"),
            "hook_id": HOOK_ID,
            "capability_id": CAPABILITY_ID,
            "phase": "interaction_projection",
            "status": "candidate",
            "projection_slot": "pending_capability_intent",
            "payload": {
                "schema_version": PENDING_INTENT_SCHEMA,
                "capability_id": CAPABILITY_ID,
                "intent_kind": PERIODIC_REPORT_TRIGGER_EVALUATION_INTENT,
                "idempotency_key": str(intent["idempotency_key"]),
                "intent_digest": _canonical_digest(intent),
                "goal_id": goal_id,
                "agent_id": normalized_agent_id,
                "state": "pending",
                "action_kind": "consume_periodic_report_intent",
                "action_summary": (
                    "Prepare the typed report facts, author the required Chinese "
                    f"analysis narrative, freeze one validated draft, then {delivery_summary}"
                ),
                "command": (
                    "loopx periodic-report consume-pending "
                    f"--goal-id {goal_id} --agent-id {normalized_agent_id} --execute"
                ),
                "generation_authorized": True,
                "external_delivery_authorized": not steward_review,
                "agent_read_required": True,
            },
        }

    return _resolve("InteractionProjectionHookRegistration")(
        hook_id=HOOK_ID,
        capability_id=CAPABILITY_ID,
        projection_slots=("pending_capability_intent",),
        requested_read_scope=(
            "periodic_report_request_journal",
            "periodic_report_cadence_journal",
            "post_writeback_intent_journal",
        ),
        producer=produce,
    )


def periodic_report_post_writeback_hooks_for_goal(
    *, registry_path: Path, goal_id: str, runtime_root: Path | None = None
) -> tuple[PostWritebackHookRegistration, ...]:
    """Resolve a Goal override or live machine-default profile at composition.

    Both branches resolve through the canonical subscription resolver, so an
    invalid Goal override is reported here the same way the delivery paths
    report it. Store read and subscription validation failures degrade to no
    hooks with one warning: composition happens outside the dispatch
    isolation boundary, so optional hooks never alter the primary truth of
    the CLI command that composes them.
    """

    registry = _resolve("load_registry")(registry_path)
    effective_runtime_root = runtime_root or _resolve("resolve_runtime_root")(
        registry,
        registry_path=registry_path,
    )
    goal = next(
        (
            item
            for item in _resolve("registry_goals")(registry)
            if str(item.get("id") or "").strip() == str(goal_id or "").strip()
        ),
        None,
    )
    if not isinstance(goal, Mapping):
        return ()
    goal_override = _resolve("configuration_summary")(goal)
    try:
        subscription = _resolve("resolve_goal_periodic_report_subscription")(
            goal,
            (
                None
                if goal_override
                else _resolve("read_periodic_report_machine_defaults")(effective_runtime_root)
            ),
        )
    except (TypeError, ValueError) as exc:
        warnings.warn(
            f"periodic-report subscription for goal {goal_id} failed to resolve; "
            f"post-writeback hooks are disabled: {exc}",
            UserWarning,
            stacklevel=2,
        )
        return ()
    if subscription.get("enabled") is not True or _resolve("uses_default_review_destination")(subscription):
        return ()
    preset = str(subscription.get("profile_preset") or "").strip()
    if not preset:
        return ()

    from .post_writeback_hook import build_periodic_report_post_writeback_hooks

    return build_periodic_report_post_writeback_hooks(preset)


def periodic_report_post_writeback_for_goal(
    *, registry_path: Path, goal_id: str, runtime_root: Path | None = None
) -> tuple[
    tuple[PostWritebackHookRegistration, ...],
    Callable[..., Mapping[str, object]] | None,
]:
    """Compose the callback only for commands with a registered report hook."""
    hooks = periodic_report_post_writeback_hooks_for_goal(
        registry_path=registry_path, goal_id=goal_id, runtime_root=runtime_root,
    )
    if not hooks:
        return (), None

    from .post_writeback_hook import build_periodic_report_post_writeback_projection

    return hooks, build_periodic_report_post_writeback_projection
