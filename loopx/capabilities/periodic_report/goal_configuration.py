from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .cadence import normalize_report_cadence


GoalPeriodicReportChange = tuple[bool, dict[str, Any] | None]

_BLOCKER_DIGEST_OPTION_KEYS = frozenset(
    {
        "locale",
        "suppress_empty",
        "collapse_after_runs",
        "max_items_per_section",
        "group_by_owner",
        "default_fallback_owner",
        "owner_routing",
    }
)


def managed_session_report_destination(configuration: Mapping[str, Any]) -> str | None:
    """Decode the reserved Core conversation route; this proves no authority.

    The native Chat owner still validates the exact Session, registered Agent,
    Goal lifetime, subscription, Task and original worker on every dispatch.
    """
    route = configuration.get("route_ref")
    if (
        configuration.get("profile_preset") in {"weekly-progress", "session-task", "blocker-digest"}
        and isinstance(route, str)
    ):
        match = re.fullmatch(r"managed-session:([a-f0-9]{32})", route)
        if match:
            return match[1]
    return None


def uses_default_review_destination(configuration: Mapping[str, Any]) -> bool:
    """An explicit review subscription can omit the report conversation."""
    route = configuration.get("route_ref")
    return (
        configuration.get("review_required") is True
        and configuration.get("profile_preset") == "weekly-progress"
        and (route is None or isinstance(route, str) and not route.strip())
    )


def normalize_session_task(value: object) -> dict[str, Any]:
    """Codec for an existing native Task reference.

    The existing Todo validator and managed Session admission still own
    execution. A description cannot grant a workspace, recipient or command.
    """
    from ...control_plane.todos.contract import normalize_todo_id

    if not isinstance(value, Mapping) or set(value) != {"source_todo_id"}:
        raise ValueError("session task requires one existing source_todo_id; configuration cannot install commands")
    todo_id = normalize_todo_id(value["source_todo_id"])
    if not todo_id:
        raise ValueError("session task requires an exact completed native source Todo")
    return {"source_todo_id": todo_id}


def normalize_blocker_digest_options(value: object) -> dict[str, Any]:
    """Validate optional deterministic blocker-digest delivery and folding options."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("periodic_report.blocker_digest must be an object")
    unknown = sorted(set(value) - _BLOCKER_DIGEST_OPTION_KEYS)
    if unknown:
        raise ValueError(
            "unknown blocker_digest option(s): " + ", ".join(unknown)
        )
    normalized: dict[str, Any] = {}
    if "locale" in value:
        locale = str(value["locale"] or "").strip().lower()
        if locale not in {"en", "zh"}:
            raise ValueError("blocker_digest.locale must be 'en' or 'zh'")
        normalized["locale"] = locale
    if "suppress_empty" in value:
        if type(value["suppress_empty"]) is not bool:
            raise TypeError("blocker_digest.suppress_empty must be a boolean")
        normalized["suppress_empty"] = value["suppress_empty"]
    if "collapse_after_runs" in value:
        threshold = value["collapse_after_runs"]
        if threshold is not None and (type(threshold) is not int or threshold < 1):
            raise ValueError("blocker_digest.collapse_after_runs must be a positive integer or null")
        normalized["collapse_after_runs"] = threshold
    if "max_items_per_section" in value:
        limit = value["max_items_per_section"]
        if type(limit) is not int or limit < 1 or limit > 50:
            raise ValueError("blocker_digest.max_items_per_section must be an integer between 1 and 50")
        normalized["max_items_per_section"] = limit
    if "group_by_owner" in value:
        if type(value["group_by_owner"]) is not bool:
            raise TypeError("blocker_digest.group_by_owner must be a boolean")
        normalized["group_by_owner"] = value["group_by_owner"]
    if "default_fallback_owner" in value:
        raw_owner = value["default_fallback_owner"]
        if raw_owner is not None:
            if not isinstance(raw_owner, str) or not raw_owner.strip() or len(raw_owner.strip()) > 64:
                raise ValueError("blocker_digest.default_fallback_owner must be a non-empty string up to 64 chars")
            normalized["default_fallback_owner"] = raw_owner.strip()
        else:
            normalized["default_fallback_owner"] = None
    if "owner_routing" in value:
        raw_routing = value["owner_routing"]
        if not isinstance(raw_routing, Mapping):
            raise TypeError("blocker_digest.owner_routing must be an object")
        routing: dict[str, str] = {}
        for key, owner in raw_routing.items():
            if not isinstance(key, str) or not isinstance(owner, str):
                raise ValueError("blocker_digest.owner_routing entries must be non-empty strings")
            clean_key = key.strip()
            clean_owner = owner.strip()
            if not clean_key or not clean_owner or len(clean_owner) > 64:
                raise ValueError("blocker_digest.owner_routing entries must be non-empty strings")
            routing[clean_key] = clean_owner
        normalized["owner_routing"] = routing
    return normalized


def configuration_summary(goal: Mapping[str, Any]) -> dict[str, Any] | None:
    control_plane = goal.get("control_plane")
    periodic = (
        control_plane.get("periodic_report")
        if isinstance(control_plane, Mapping)
        else None
    )
    return deepcopy(dict(periodic)) if isinstance(periodic, Mapping) else None


def normalize_configuration(value: Mapping[str, Any]) -> dict[str, Any]:
    allowed = {
        "enabled",
        "profile_preset",
        "route_ref",
        "timezone",
        "schedule",
        "task",
        "review_required",
        "blocker_digest",
    }
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise ValueError(
            "unknown periodic report configuration field(s): " + ", ".join(unknown)
        )
    enabled = value.get("enabled")
    if not isinstance(enabled, bool):
        raise TypeError("periodic_report.enabled must be a boolean")
    timezone = str(value.get("timezone") or "UTC").strip()
    if timezone != "UTC":
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("periodic_report.timezone is unknown") from exc
    profile_preset = str(value.get("profile_preset") or "").strip()
    route_ref = str(value.get("route_ref") or "").strip()
    default_review = uses_default_review_destination({**value, "profile_preset": profile_preset})
    if enabled and (not profile_preset or not route_ref and not default_review):
        raise ValueError(
            "enabled periodic_report requires profile_preset and route_ref"
        )
    if route_ref.startswith("managed-session:") and managed_session_report_destination(value) is None:
        raise ValueError(
            "a managed Session calendar requires weekly-progress, session-task, or blocker-digest and its exact original Session route"
        )
    normalized = {
        "enabled": enabled,
        "profile_preset": profile_preset or None,
        "route_ref": route_ref or None,
        "timezone": timezone,
    }
    if "review_required" in value:
        if type(value["review_required"]) is not bool:
            raise TypeError("periodic_report.review_required must be a boolean")
        if value["review_required"] and not default_review and (
            profile_preset != "weekly-progress" or managed_session_report_destination(value) is None
        ):
            raise ValueError("automatic report review requires weekly-progress and its original or default review conversation")
        normalized["review_required"] = value["review_required"]
    if profile_preset == "session-task":
        if managed_session_report_destination(value) is None:
            raise ValueError("a scheduled task requires its exact original managed Session")
        normalized["task"] = normalize_session_task(value.get("task"))
    elif "task" in value:
        raise ValueError("task instructions require the explicit session-task profile")
    if profile_preset == "blocker-digest":
        if "blocker_digest" in value:
            normalized["blocker_digest"] = normalize_blocker_digest_options(
                value.get("blocker_digest")
            )
    elif "blocker_digest" in value:
        raise ValueError("blocker_digest options require the explicit blocker-digest profile")
    schedule = normalize_report_cadence(value.get("schedule"))
    if default_review and enabled and schedule is None:
        raise ValueError("automatic review through the default Steward requires an explicit calendar schedule")
    if profile_preset == "session-task" and schedule is None:
        raise ValueError("session-task requires its explicit calendar schedule")
    if profile_preset == "blocker-digest" and enabled and schedule is None:
        raise ValueError("blocker-digest requires its explicit calendar schedule")
    if schedule is not None:
        if schedule["timezone"] != timezone:
            raise ValueError("schedule.timezone must match periodic_report.timezone")
        normalized["schedule"] = schedule
    return normalized


def normalize_change(
    configuration: Mapping[str, Any] | None,
    *,
    clear: bool,
) -> GoalPeriodicReportChange:
    if clear and configuration is not None:
        raise ValueError(
            "clear_periodic_report_configuration cannot be combined with "
            "periodic_report_configuration"
        )
    return clear, normalize_configuration(configuration) if configuration is not None else None


def apply_change(
    goal: dict[str, Any],
    change: GoalPeriodicReportChange,
) -> None:
    clear, configuration = change
    if not clear and configuration is None:
        return
    control_plane = (
        goal.get("control_plane")
        if isinstance(goal.get("control_plane"), dict)
        else {}
    )
    if clear:
        control_plane.pop("periodic_report", None)
    else:
        control_plane["periodic_report"] = configuration
    goal["control_plane"] = control_plane


__all__ = [
    "GoalPeriodicReportChange",
    "apply_change",
    "configuration_summary",
    "normalize_blocker_digest_options",
    "normalize_change",
    "normalize_configuration",
    "normalize_session_task",
]
