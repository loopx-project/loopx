"""Python adapter delegating ``loopx diagnose`` Markdown rendering to TypeScript."""

from __future__ import annotations

from collections.abc import Mapping

from ...control_plane.runtime.effect_client_errors import EffectRuntimeStartupError
from ...control_plane.status.diagnose_projection import _as_items, _as_mapping, _call_policy
from ..markdown import markdown_scalar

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


def _as_opt_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def render_unavailable_diagnosis_markdown(payload: Mapping[str, object]) -> str:
    """Render a minimal runtime-independent failure report when TS runtime cannot start."""
    selected = _as_mapping(payload.get("selected"))
    checklist = [f"- {markdown_scalar(item)}" for item in _as_items(selected.get("agent_reasoning_checklist"))]
    prompt = payload.get("user_prompt")
    user_prompt = str(prompt) if prompt else USER_DIAGNOSE_PROMPT
    lines = [
        "# LoopX Diagnosis Packet",
        "",
        "This packet is evidence for the user's agent. LoopX is not making the final diagnosis.",
        "",
        f"- ok: `{payload.get('ok')}`",
        *([f"- error: {markdown_scalar(payload.get('error'))}"] if payload.get("error") else []),
        f"- registry: `{payload.get('registry')}`",
        f"- runtime_root: `{payload.get('runtime_root')}`",
        "",
        "## Machine Signals",
        "",
        f"- machine_signal: `{selected.get('machine_signal')}`",
        f"- recommended_action: {markdown_scalar(selected.get('recommended_action'))}",
        *(["", "## Agent Reasoning Checklist", "", *checklist] if checklist else []),
        "",
        "## User Prompt",
        "",
        user_prompt,
    ]
    return "\n".join(lines)


def render_diagnosis_markdown(payload: Mapping[str, object]) -> str:
    """Render an evidence-backed Markdown report for ``loopx diagnose``."""
    try:
        return str(
            _call_policy(
                "render_diagnosis_markdown",
                payload=payload,
                default_user_prompt=USER_DIAGNOSE_PROMPT,
            )
        )
    except EffectRuntimeStartupError:
        return render_unavailable_diagnosis_markdown(payload)
