"""Build complete continuity inputs from focused checkpoint examples."""

from loopx.control_plane.goals.goal_frontier.replan_rules import project_outcome_continuity
from loopx.control_plane.goals.goal_vision_policy import COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD


def checkpoint_sample(vision, checkpoint, *, agent_id=None, agent_todo_summary=None,
                      completed_todo_threshold=COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD):
    data = checkpoint or {}
    agent = agent_id or data.get("agent_id") or (vision or {}).get("agent_id")
    return project_outcome_continuity(
        goal_id=data.get("goal_id") or "sample", agent_id=agent, agent_vision=vision,
        run={"agent_id": agent, "agent_vision": data.get("qualification_agent_vision"),
             "generated_at": data.get("generated_at"), "vision_checkpoint": checkpoint},
        agent_todo_summary=agent_todo_summary, completed_todo_threshold=completed_todo_threshold,
    )
