"""Zero-dependency CLI option constants shared by refresh-state registration and runtime."""

from __future__ import annotations

from ..progress_scope import AGENT_LANE_PROGRESS_SCOPE

GOAL_PROGRESS_SCOPE = "goal"
PROGRESS_SCOPE_CHOICES = (GOAL_PROGRESS_SCOPE, AGENT_LANE_PROGRESS_SCOPE)

DEFAULT_REFRESH_ACTION = (
    "inspect refreshed active goal state and continue the next bounded progress segment"
)
DEFAULT_REFRESH_CLASSIFICATION = "state_refreshed"
REPAIR_DELTA_KIND_CHOICES = (
    "effective_action",
    "interaction_contract",
    "runnable_todo_set",
    "user_gate",
    "blocker",
    "successor_or_supersede",
    "capability_gate",
    "monitor_target",
    "active_state_next_action",
    "goal_vision_patch",
    "goal_boundary_projection",
    "no_followup",
    "watch_lane_continuation",
    "exploration_exhausted",
)
