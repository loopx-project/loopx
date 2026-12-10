"""Python adapter delegating ``loopx diagnose`` Markdown rendering to TypeScript."""

from __future__ import annotations

from collections.abc import Mapping

from ...control_plane.status.diagnose_projection import _as_opt_str, _call_policy

USER_DIAGNOSE_PROMPT = (
    "请诊断这个项目的 LoopX 运转情况。不要让我手动跑 shell 命令；如果 "
    "`loopx` 不在 PATH，请先安装/修复。然后运行 `loopx diagnose` "
    "读取诊断证据包，结合项目上下文自己判断：它是否可以自主推进、当前卡在哪、"
    "需要我回答什么、以及你下一步会做什么。"
)


def _goal_frontier_projection_line(goal_frontier: Mapping[str, object]) -> str | None:
    """Format compact goal-frontier summary line when projection data is present."""
    return _as_opt_str(_call_policy("goal_frontier_projection_line", goal_frontier=goal_frontier))


def _scheduler_hint_line(scheduler_hint: Mapping[str, object]) -> str | None:
    """Format compact scheduler-cadence hint line for diagnose Markdown."""
    return _as_opt_str(_call_policy("scheduler_hint_line", scheduler_hint=scheduler_hint))


def render_diagnosis_markdown(payload: Mapping[str, object]) -> str:
    """Render an evidence-backed Markdown report for ``loopx diagnose``."""
    return str(
        _call_policy(
            "render_diagnosis_markdown",
            payload=payload,
            default_user_prompt=USER_DIAGNOSE_PROMPT,
        )
    )
