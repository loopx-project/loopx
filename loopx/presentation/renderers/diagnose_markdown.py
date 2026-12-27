"""Pure Markdown renderer for ``loopx diagnose`` evidence packets."""

from __future__ import annotations

from collections.abc import Mapping

from ..markdown import markdown_scalar
from ...control_plane.status.diagnose_projection import _invoke_policy, _wire_json

USER_DIAGNOSE_PROMPT = (
    "请诊断这个项目的 LoopX 运转情况。不要让我手动跑 shell 命令；如果 "
    "`loopx` 不在 PATH，请先安装/修复。然后运行 `loopx diagnose` "
    "读取诊断证据包，结合项目上下文自己判断：它是否可以自主推进、当前卡在哪、"
    "需要我回答什么、以及你下一步会做什么。"
)


def render_diagnosis_markdown(payload: Mapping[str, object]) -> str:
    markdown = _invoke_policy("render_markdown", {
        "packet": _wire_json(payload), "default_user_prompt": USER_DIAGNOSE_PROMPT,
    }).get("markdown")
    if not isinstance(markdown, str):
        raise RuntimeError("Invalid diagnosis Markdown")
    return markdown


def render_runtime_error(payload: Mapping[str, object]) -> str:
    return (
        "# LoopX Diagnosis Packet\n\n- ok: `False`\n"
        f"- error: {markdown_scalar(payload.get('error'))}\n"
        "- machine_signal: `diagnosis_collection_failed`\n"
        "- Run or repair `loopx doctor` before making a delivery decision."
    )
