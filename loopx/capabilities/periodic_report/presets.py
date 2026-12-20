from __future__ import annotations

from copy import deepcopy
from typing import Any

WEEKLY_PROGRESS_PRESET_ID = "weekly-progress"
PORTFOLIO_PROGRESS_PRESET_ID = "portfolio-progress"
BLOCKER_DIGEST_PRESET_ID = "blocker-digest"
PERIODIC_REPORT_PROFILE_PRESET_IDS = (
    WEEKLY_PROGRESS_PRESET_ID,
    PORTFOLIO_PROGRESS_PRESET_ID,
    BLOCKER_DIGEST_PRESET_ID,
)
PERIODIC_REPORT_PROFILE_PRESET_ALIASES = {
    "weekly": WEEKLY_PROGRESS_PRESET_ID,
    "weekly-progress": WEEKLY_PROGRESS_PRESET_ID,
    "weekly-report": WEEKLY_PROGRESS_PRESET_ID,
    "portfolio-progress": PORTFOLIO_PROGRESS_PRESET_ID,
    "blocker-digest": BLOCKER_DIGEST_PRESET_ID,
    "daily-blocker-digest": BLOCKER_DIGEST_PRESET_ID,
    "daily-blockers": BLOCKER_DIGEST_PRESET_ID,
}

def _weekly_progress_profile_template() -> dict[str, Any]:
    from .project_progress import (
        PROJECT_PROGRESS_ADAPTER_ID,
        PROJECT_PROGRESS_SOURCE_ID,
        PROJECT_PROGRESS_SOURCE_KIND,
    )

    return {
        "schema_version": "periodic_report_profile_v0",
        "enabled": True,
        "profile_id": "weekly_progress",
        "profile_version": "v1",
        "trigger_policy": {
            "enabled_kinds": [
                "manual",
                "bounded_segment_milestone",
                "cadence_due",
                "primary_goal_outcome",
                "vision_closed",
                "material_decision",
                "material_blocker",
                "material_recovery",
            ],
            "minimum_interval_seconds": 0,
        },
        "source_bindings": [
            {
                "source_id": PROJECT_PROGRESS_SOURCE_ID,
                "source_kind": PROJECT_PROGRESS_SOURCE_KIND,
                "adapter_id": PROJECT_PROGRESS_ADAPTER_ID,
                "provider": {"kind": "builtin"},
            }
        ],
        "renderer_bindings": [
            {
                "renderer_id": "html",
                "renderer_kind": "html",
                "adapter_id": "html_artifact_v0",
                "provider": {"kind": "builtin"},
            },
            {
                "renderer_id": "markdown",
                "renderer_kind": "markdown",
                "adapter_id": "markdown_v0",
                "provider": {"kind": "builtin"},
            },
        ],
        "sink_bindings": [],
    }


def resolve_periodic_report_profile_preset(preset_id: str) -> dict[str, Any]:
    """Resolve a short user-facing alias into one normalized built-in profile."""
    from .profile import normalize_periodic_report_profile

    requested = str(preset_id or "").strip().lower().replace("_", "-")
    canonical = PERIODIC_REPORT_PROFILE_PRESET_ALIASES.get(requested)
    if canonical not in PERIODIC_REPORT_PROFILE_PRESET_IDS:
        supported = ", ".join(PERIODIC_REPORT_PROFILE_PRESET_IDS)
        raise ValueError(
            f"unknown periodic report profile preset {preset_id!r}; "
            f"supported presets: {supported}"
        )
    profile = deepcopy(_weekly_progress_profile_template())
    if canonical == PORTFOLIO_PROGRESS_PRESET_ID:
        profile["profile_id"] = "portfolio_progress"
        profile["trigger_policy"]["enabled_kinds"] = ["cadence_due"]
        profile["source_bindings"] = [{"source_id": "manager_portfolio",
            "source_kind": "authorized_portfolio_evidence", "adapter_id": "manager_portfolio_v0",
            "provider": {"kind": "builtin"}}]
    elif canonical == BLOCKER_DIGEST_PRESET_ID:
        from .blocker_digest import (
            BLOCKER_DIGEST_ADAPTER_ID,
            BLOCKER_DIGEST_SOURCE_ID,
            BLOCKER_DIGEST_SOURCE_KIND,
        )

        profile["profile_id"] = "blocker_digest"
        profile["trigger_policy"]["enabled_kinds"] = ["cadence_due", "manual"]
        profile["source_bindings"] = [
            {
                "source_id": BLOCKER_DIGEST_SOURCE_ID,
                "source_kind": BLOCKER_DIGEST_SOURCE_KIND,
                "adapter_id": BLOCKER_DIGEST_ADAPTER_ID,
                "provider": {"kind": "builtin"},
            }
        ]
        profile["renderer_bindings"] = [
            {
                "renderer_id": "markdown",
                "renderer_kind": "markdown",
                "adapter_id": "markdown_v0",
                "provider": {"kind": "builtin"},
            }
        ]
    return normalize_periodic_report_profile(profile)


def build_periodic_report_preset_activation(preset_id: str) -> dict[str, Any]:
    """Return an agent-readable activation packet for one built-in preset."""
    from .profile import build_periodic_report_activation

    requested = str(preset_id or "").strip().lower().replace("_", "-")
    profile = resolve_periodic_report_profile_preset(requested)
    activation = build_periodic_report_activation(profile)
    activation["profile_preset"] = {
        "requested_id": requested,
        "resolved_id": PERIODIC_REPORT_PROFILE_PRESET_ALIASES[requested],
        "aliases": sorted(PERIODIC_REPORT_PROFILE_PRESET_ALIASES),
    }
    activation["interaction_contract"] = {
        "mode": "in_session_local_preview",
        "explicit_user_request_sufficient": True,
        "project_profile_file_required": False,
        "automation_required": False,
        "schedule_created": False,
        "source_scope": "current_project_public_safe_loopx_state",
        "renderer_adapter_ids": ["markdown_v0", "html_artifact_v0"],
        "external_write_allowed": False,
    }
    if profile["profile_id"] == "portfolio_progress":
        activation["interaction_contract"].update(mode="original_steward_private_chat",
            source_scope="original_authorized_local_portfolio",
            original_conversation_required=True,
            source_and_destination_from_original_binding=True)
    elif profile["profile_id"] == "blocker_digest":
        activation["interaction_contract"].update(
            execution_mode="deterministic",
            llm_turn_required=False,
            suppress_when_empty_default=True,
            renderer_adapter_ids=["markdown_v0"],
            auto_mention_allowed=False,
        )
    return activation
