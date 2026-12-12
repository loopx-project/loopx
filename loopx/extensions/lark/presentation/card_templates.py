"""Built-in preset Lark interactive card templates for LoopX workflows.

These default presets standardize common human-in-the-loop collaboration cards
(closed-loop human review gates, incident/feedback post-mortems, milestone
progress digests, and approval escalations) while keeping rendering pure,
deterministic, and safe against Feishu ``lark_md`` parsing pitfalls.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import math
import re
from typing import Any

from .message_card import (
    DEFAULT_FOOTER_MAX_CHARS,
    DEFAULT_MAX_MARKDOWN_CHARS,
    DEFAULT_TITLE_MAX_CHARS,
    compact_markdown,
    compact_plain_text,
)

PRESET_CARD_TEMPLATE_SCHEMA_VERSION = "loopx_lark_card_template_v0"

_ALLOWED_HEADER_TEMPLATES = frozenset(
    {
        "blue",
        "wathet",
        "turquoise",
        "green",
        "yellow",
        "orange",
        "red",
        "carmine",
        "violet",
        "purple",
        "indigo",
        "grey",
        "default",
    }
)
_MENTION_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_URL_RE = re.compile(r"^https?://[^\s<>\"']+$", re.IGNORECASE)
_AT_TAG_RE = re.compile(r"<at\s+id=[A-Za-z0-9_.:-]+></at>")
_RAW_XML_TAG_RE = re.compile(r"<(/?[A-Za-z][A-Za-z0-9_.:-]*(?:\s+[^<>]*)?/?)>")


@dataclass(frozen=True)
class PresetCardFieldSpec:
    name: str
    required: bool
    summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "required": self.required,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class PresetCardTemplateSpec:
    template_id: str
    title: str
    header_template: str
    summary: str
    use_cases: tuple[str, ...]
    fields: tuple[PresetCardFieldSpec, ...]
    example_payload: Mapping[str, Any]

    def to_dict(self, *, include_example: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {
            "template_id": self.template_id,
            "title": self.title,
            "header_template": self.header_template,
            "summary": self.summary,
            "use_cases": list(self.use_cases),
            "fields": [field.to_dict() for field in self.fields],
        }
        if include_example:
            data["example_payload"] = dict(self.example_payload)
        return data


def sanitize_lark_md_text(text: object) -> str:
    """Make untrusted or technical text safe for Feishu ``lark_md``.

    Feishu's ``lark_md`` parser can silently strip raw XML/HTML-like tags such as
    ``<invoke>`` or ``<tool_call>`` even inside prose. Preserve explicit
    ``<at id=...></at>`` tags while rewriting other raw tags to full-width
    angle brackets so technical content stays visible.
    """
    raw = str(text or "").replace("\r", "").strip()
    if not raw:
        return ""

    placeholders: list[str] = []

    def _stash_at(match: re.Match[str]) -> str:
        token = f"\x00LARK_AT_{len(placeholders)}\x00"
        placeholders.append(match.group(0))
        return token

    stashed = _AT_TAG_RE.sub(_stash_at, raw)
    escaped = _RAW_XML_TAG_RE.sub(lambda m: f"＜{m.group(1)}＞", stashed)
    for idx, original in enumerate(placeholders):
        escaped = escaped.replace(f"\x00LARK_AT_{idx}\x00", original)
    return escaped


def _sanitize_badge(text: object) -> str:
    return compact_plain_text(str(text or "").replace("`", ""), max_chars=48)


def _format_mentions(mentions: object) -> str:
    if mentions is None:
        return ""
    if not isinstance(mentions, Sequence) or isinstance(mentions, (str, bytes)):
        raise ValueError("mentions must be a sequence of mention objects or strings")
    rendered: list[str] = []
    seen: set[str] = set()
    for entry in mentions:
        if isinstance(entry, str):
            value = entry.strip()
            if not value:
                continue
            if value.startswith("ou_") and _MENTION_ID_RE.match(value):
                tag = f"<at id={value}></at>"
            else:
                tag = value if value.startswith("@") else f"@{value}"
        elif isinstance(entry, Mapping):
            open_id = str(entry.get("open_id") or entry.get("id") or "").strip()
            name = str(entry.get("name") or entry.get("display_name") or "").strip()
            if open_id:
                if not _MENTION_ID_RE.match(open_id):
                    raise ValueError(f"invalid mention open_id: {open_id!r}")
                tag = f"<at id={open_id}></at>"
            elif name:
                tag = name if name.startswith("@") else f"@{name}"
            else:
                continue
        else:
            raise ValueError("mention entry must be a string or mapping")
        if tag not in seen:
            seen.add(tag)
            rendered.append(tag)
    return " ".join(rendered)


def _require_non_empty_str(payload: Mapping[str, Any], key: str, *, context: str = "payload") -> str:
    value = str(payload.get(key) or "").strip()
    if not value:
        raise ValueError(f"{context}.{key} is required and must be a non-empty string")
    return value


def _require_non_empty_scalar(payload: Mapping[str, Any], key: str, *, context: str = "payload") -> str:
    raw = payload.get(key)
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if not math.isfinite(raw):
            raise ValueError(f"{context}.{key} must be a finite number")
        return str(raw)
    if isinstance(raw, str):
        value = raw.strip()
        if value:
            return value
    raise ValueError(f"{context}.{key} is required and must be a non-empty string or finite number")


def _resolve_header_template(payload: Mapping[str, Any], default: str) -> str:
    raw = str(payload.get("header_template") or default).strip().lower()
    if raw not in _ALLOWED_HEADER_TEMPLATES:
        raise ValueError(f"unsupported header_template: {raw!r}")
    return raw


def _md_div(content: str, *, max_chars: int = DEFAULT_MAX_MARKDOWN_CHARS) -> dict[str, Any]:
    return {
        "tag": "div",
        "text": {
            "tag": "lark_md",
            "content": compact_markdown(sanitize_lark_md_text(content), max_chars=max_chars),
        },
    }


def _finalize_card(
    *,
    title: str,
    header_template: str,
    elements: list[dict[str, Any]],
    footer: str | None = None,
    enable_forward: bool = True,
) -> dict[str, Any]:
    body = list(elements)
    footer_text = compact_plain_text(footer, max_chars=DEFAULT_FOOTER_MAX_CHARS) if footer else ""
    if footer_text:
        body.extend(
            [
                {"tag": "hr"},
                {
                    "tag": "note",
                    "elements": [{"tag": "plain_text", "content": footer_text}],
                },
            ]
        )
    return {
        "config": {"wide_screen_mode": True, "enable_forward": enable_forward},
        "header": {
            "template": header_template,
            "title": {
                "tag": "plain_text",
                "content": compact_plain_text(title, max_chars=DEFAULT_TITLE_MAX_CHARS),
            },
        },
        "elements": body,
    }


def _format_title_link(label: str, url: str | None) -> str:
    clean_label = sanitize_lark_md_text(label)
    clean_url = str(url or "").strip()
    if clean_url and _URL_RE.match(clean_url):
        return f"[{clean_label}]({clean_url})"
    return clean_label


def _format_closed_loop_item(item: Mapping[str, Any], *, index: int) -> str:
    ctx = f"items[{index}]"
    label = (
        _require_non_empty_str(item, "id", context=ctx)
        if item.get("id")
        else _require_non_empty_str(item, "title", context=ctx)
    )
    title_text = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip() or None
    cause = _require_non_empty_str(item, "cause", context=ctx)
    change = _require_non_empty_str(item, "change", context=ctx)
    outcome = _require_non_empty_str(item, "outcome", context=ctx)
    boundary = _require_non_empty_str(item, "boundary", context=ctx)

    badges: list[str] = []
    for key in ("status", "ci", "badge"):
        val = _sanitize_badge(item.get(key))
        if val:
            badges.append(f"`{val}`")
    extra_badges = item.get("badges")
    if isinstance(extra_badges, Sequence) and not isinstance(extra_badges, (str, bytes)):
        for raw_b in extra_badges:
            val = _sanitize_badge(raw_b)
            if val:
                badges.append(f"`{val}`")

    heading_link = _format_title_link(label, url)
    heading = (
        f"**{heading_link} · {sanitize_lark_md_text(title_text)}**"
        if (item.get("id") and title_text)
        else f"**{heading_link}**"
    )
    if badges:
        heading += f"（{' · '.join(badges)}）"

    section_budget = max(200, (DEFAULT_MAX_MARKDOWN_CHARS - 400) // 4)
    bounded_heading = compact_markdown(heading, max_chars=240)
    bounded_cause = compact_markdown(sanitize_lark_md_text(cause), max_chars=section_budget)
    bounded_change = compact_markdown(sanitize_lark_md_text(change), max_chars=section_budget)
    bounded_outcome = compact_markdown(sanitize_lark_md_text(outcome), max_chars=section_budget)
    bounded_boundary = compact_markdown(sanitize_lark_md_text(boundary), max_chars=section_budget)

    return "\n".join(
        [
            bounded_heading,
            f"- **前因（问题与事件）**：{bounded_cause}",
            f"- **改动（根因修复）**：{bounded_change}",
            f"- **后果（已验证）**：{bounded_outcome}",
            f"- **边界与审阅重点**：{bounded_boundary}",
        ]
    )


def _render_human_review_closed_loop(payload: Mapping[str, Any]) -> dict[str, Any]:
    title = _require_non_empty_str(payload, "title")
    header_template = _resolve_header_template(payload, "orange")
    mentions_str = _format_mentions(payload.get("mentions"))
    intro = str(payload.get("intro") or "").strip() or (
        "以下待审阅变更已按 **「前因（问题与事件）→ 改动（根因修复）→ 后果（已验证）→ 边界与审阅重点」** 整理闭环，便于快速决策："
    )
    lead = f"{mentions_str} {intro}".strip() if mentions_str else intro
    elements: list[dict[str, Any]] = [_md_div(lead)]

    sections_raw = payload.get("sections")
    items_raw = payload.get("items")
    sections: list[Mapping[str, Any]] = []
    if isinstance(sections_raw, Sequence) and not isinstance(sections_raw, (str, bytes)) and sections_raw:
        sections = [s for s in sections_raw if isinstance(s, Mapping)]
    elif isinstance(items_raw, Sequence) and not isinstance(items_raw, (str, bytes)) and items_raw:
        sections = [{"heading": str(payload.get("section_heading") or "待审阅项"), "items": items_raw}]
    else:
        raise ValueError("human_review_closed_loop requires non-empty 'sections' or 'items'")

    rendered_items = 0
    for sec_idx, sec in enumerate(sections):
        sec_items = sec.get("items")
        if not isinstance(sec_items, Sequence) or isinstance(sec_items, (str, bytes)) or not sec_items:
            continue
        heading = _require_non_empty_str(sec, "heading", context=f"sections[{sec_idx}]")
        sec_mentions = _format_mentions(sec.get("mentions"))
        header_line = f"**{sanitize_lark_md_text(heading)}**"
        if sec_mentions and sec_mentions != mentions_str:
            header_line = f"{header_line} · {sec_mentions}"
        elements.append({"tag": "hr"})
        elements.append(_md_div(header_line))
        for item_idx, raw_item in enumerate(sec_items):
            if not isinstance(raw_item, Mapping):
                raise ValueError(f"sections[{sec_idx}].items[{item_idx}] must be a mapping")
            elements.append(_md_div(_format_closed_loop_item(raw_item, index=item_idx)))
            rendered_items += 1

    if rendered_items == 0:
        raise ValueError("human_review_closed_loop requires at least one review item")

    extra_blockers = payload.get("extra_blockers")
    if isinstance(extra_blockers, Sequence) and not isinstance(extra_blockers, (str, bytes)) and extra_blockers:
        blocker_lines = ["**其他外部依赖 / 阻塞项**"]
        for idx, blk in enumerate(extra_blockers):
            if not isinstance(blk, Mapping):
                raise ValueError(f"extra_blockers[{idx}] must be a mapping")
            b_title = _require_non_empty_str(blk, "title", context=f"extra_blockers[{idx}]")
            b_detail = _require_non_empty_str(blk, "detail", context=f"extra_blockers[{idx}]")
            blocker_lines.append(f"- **{sanitize_lark_md_text(b_title)}**：{sanitize_lark_md_text(b_detail)}")
        elements.append({"tag": "hr"})
        elements.append(_md_div("\n".join(blocker_lines)))

    footer = str(payload.get("footer") or "LoopX preset: human_review_closed_loop | 前因→改动→后果闭环视图").strip()
    return _finalize_card(title=title, header_template=header_template, elements=elements, footer=footer)


def _render_incident_feedback_summary(payload: Mapping[str, Any]) -> dict[str, Any]:
    title = _require_non_empty_str(payload, "title")
    summary = _require_non_empty_str(payload, "summary")
    header_template = _resolve_header_template(payload, "blue")
    mentions_str = _format_mentions(payload.get("mentions"))

    lead_lines = [
        f"{mentions_str} {sanitize_lark_md_text(summary)}".strip()
        if mentions_str
        else sanitize_lark_md_text(summary)
    ]
    current_status = str(payload.get("current_status") or "").strip()
    if current_status:
        lead_lines.append(f"- **当前状态**：{sanitize_lark_md_text(current_status)}")
    elements: list[dict[str, Any]] = [_md_div("\n".join(lead_lines))]

    findings = payload.get("findings")
    if not isinstance(findings, Sequence) or isinstance(findings, (str, bytes)) or not findings:
        raise ValueError("incident_feedback_summary requires non-empty 'findings'")
    finding_lines = ["**1️⃣ 复盘根因与事实**"]
    for idx, entry in enumerate(findings):
        if isinstance(entry, str) and entry.strip():
            finding_lines.append(f"- {sanitize_lark_md_text(entry)}")
        elif isinstance(entry, Mapping):
            f_title = _require_non_empty_str(entry, "title", context=f"findings[{idx}]")
            f_detail = _require_non_empty_str(entry, "detail", context=f"findings[{idx}]")
            finding_lines.append(f"- **{sanitize_lark_md_text(f_title)}**：{sanitize_lark_md_text(f_detail)}")
        else:
            raise ValueError(f"findings[{idx}] must be a non-empty string or mapping")
    elements.append({"tag": "hr"})
    elements.append(_md_div("\n".join(finding_lines)))

    recommendations = payload.get("recommendations")
    if not isinstance(recommendations, Sequence) or isinstance(recommendations, (str, bytes)) or not recommendations:
        raise ValueError("incident_feedback_summary requires non-empty 'recommendations'")
    rec_lines = ["**2️⃣ 分级改进建议**"]
    for idx, entry in enumerate(recommendations):
        if isinstance(entry, str) and entry.strip():
            rec_lines.append(f"- {sanitize_lark_md_text(entry)}")
        elif isinstance(entry, Mapping):
            priority = _sanitize_badge(entry.get("priority") or f"P{min(idx, 2)}")
            r_title = _require_non_empty_str(entry, "title", context=f"recommendations[{idx}]")
            r_detail = _require_non_empty_str(entry, "detail", context=f"recommendations[{idx}]")
            rec_lines.append(f"- **【{priority}】{sanitize_lark_md_text(r_title)}**：{sanitize_lark_md_text(r_detail)}")
        else:
            raise ValueError(f"recommendations[{idx}] must be a non-empty string or mapping")
    elements.append({"tag": "hr"})
    elements.append(_md_div("\n".join(rec_lines)))

    next_steps = payload.get("next_steps")
    if isinstance(next_steps, Sequence) and not isinstance(next_steps, (str, bytes)) and next_steps:
        step_lines = ["**3️⃣ 后续跟进**"]
        for item in next_steps:
            text = str(item or "").strip()
            if text:
                step_lines.append(f"- {sanitize_lark_md_text(text)}")
        if len(step_lines) > 1:
            elements.append({"tag": "hr"})
            elements.append(_md_div("\n".join(step_lines)))

    footer = str(payload.get("footer") or "LoopX preset: incident_feedback_summary").strip()
    return _finalize_card(title=title, header_template=header_template, elements=elements, footer=footer)


def _render_milestone_progress_digest(payload: Mapping[str, Any]) -> dict[str, Any]:
    title = _require_non_empty_str(payload, "title")
    summary = _require_non_empty_str(payload, "summary")
    header_template = _resolve_header_template(payload, "green")
    mentions_str = _format_mentions(payload.get("mentions"))

    lead = f"{mentions_str} {sanitize_lark_md_text(summary)}".strip() if mentions_str else sanitize_lark_md_text(summary)
    window = str(payload.get("window") or "").strip()
    if window:
        lead += f"\n- **统计窗口**：`{_sanitize_badge(window)}`"
    elements: list[dict[str, Any]] = [_md_div(lead)]

    metrics = payload.get("metrics")
    if metrics is not None and (not isinstance(metrics, Sequence) or isinstance(metrics, (str, bytes))):
        raise ValueError("payload.metrics must be a list of metric mappings")
    has_rendered_metrics = False
    if metrics:
        metric_lines = ["**核心指标快照**"]
        for idx, metric in enumerate(metrics):
            if not isinstance(metric, Mapping):
                raise ValueError(f"metrics[{idx}] must be a mapping")
            m_label = _require_non_empty_str(metric, "label", context=f"metrics[{idx}]")
            m_value = _require_non_empty_scalar(metric, "value", context=f"metrics[{idx}]")
            extras = [
                _sanitize_badge(metric.get(k))
                for k in ("delta", "status")
                if _sanitize_badge(metric.get(k))
            ]
            suffix = f"（{' · '.join(extras)}）" if extras else ""
            metric_lines.append(f"- **{sanitize_lark_md_text(m_label)}**：`{_sanitize_badge(m_value)}`{suffix}")
        if len(metric_lines) > 1:
            has_rendered_metrics = True
            elements.append({"tag": "hr"})
            elements.append(_md_div("\n".join(metric_lines)))

    sections = (
        ("completed", "已完成交付"),
        ("in_progress", "进行中 / 下一步"),
        ("blockers", "当前阻塞与风险"),
    )
    has_any_section = False
    for key, heading in sections:
        entries = payload.get(key)
        if entries is None:
            continue
        if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
            raise ValueError(f"payload.{key} must be a list")
        if not entries:
            continue
        lines = [f"**{heading}**"]
        for entry in entries:
            if isinstance(entry, str) and entry.strip():
                lines.append(f"- {sanitize_lark_md_text(entry)}")
            elif isinstance(entry, Mapping):
                item_title = str(entry.get("title") or "").strip()
                item_detail = str(entry.get("detail") or "").strip()
                url = str(entry.get("url") or "").strip() or None
                if item_title and item_detail:
                    lines.append(f"- **{_format_title_link(item_title, url)}**：{sanitize_lark_md_text(item_detail)}")
                elif item_title:
                    lines.append(f"- **{_format_title_link(item_title, url)}**")
                elif item_detail:
                    lines.append(f"- {sanitize_lark_md_text(item_detail)}")
        if len(lines) > 1:
            has_any_section = True
            elements.append({"tag": "hr"})
            elements.append(_md_div("\n".join(lines)))

    if not has_any_section and not has_rendered_metrics:
        raise ValueError(
            "milestone_progress_digest requires at least one of 'metrics', 'completed', 'in_progress', or 'blockers'"
        )

    footer = str(payload.get("footer") or "LoopX preset: milestone_progress_digest").strip()
    return _finalize_card(title=title, header_template=header_template, elements=elements, footer=footer)


def _render_approval_escalation_alert(payload: Mapping[str, Any]) -> dict[str, Any]:
    title = _require_non_empty_str(payload, "title")
    blocker = _require_non_empty_str(payload, "blocker")
    requested_action = _require_non_empty_str(payload, "requested_action")
    header_template = _resolve_header_template(payload, "red")
    mentions_str = _format_mentions(payload.get("mentions"))

    meta_parts: list[str] = []
    for key, label in (("priority", "优先级"), ("deadline", "截止时间"), ("owner", "责任人")):
        val = _sanitize_badge(payload.get(key))
        if val:
            meta_parts.append(f"{label}：`{val}`")

    lead_lines = [
        f"{mentions_str} **阻塞事项**：{sanitize_lark_md_text(blocker)}".strip()
        if mentions_str
        else f"**阻塞事项**：{sanitize_lark_md_text(blocker)}"
    ]
    if meta_parts:
        lead_lines.append(" · ".join(meta_parts))
    elements: list[dict[str, Any]] = [_md_div("\n".join(lead_lines))]

    attempted = payload.get("attempted")
    if isinstance(attempted, Sequence) and not isinstance(attempted, (str, bytes)) and attempted:
        att_lines = ["**已完成自查 / 尝试路径**"]
        for item in attempted:
            text = str(item or "").strip()
            if text:
                att_lines.append(f"- {sanitize_lark_md_text(text)}")
        if len(att_lines) > 1:
            elements.append({"tag": "hr"})
            elements.append(_md_div("\n".join(att_lines)))

    action_lines = [f"**需人工决策 / 配合动作**\n- {sanitize_lark_md_text(requested_action)}"]
    impact = str(payload.get("impact") or "").strip()
    if impact:
        action_lines.append(f"- **若延迟的影响 / 回退方案**：{sanitize_lark_md_text(impact)}")
    elements.append({"tag": "hr"})
    elements.append(_md_div("\n".join(action_lines)))

    footer = str(payload.get("footer") or "LoopX preset: approval_escalation_alert").strip()
    return _finalize_card(title=title, header_template=header_template, elements=elements, footer=footer)


PRESET_CARD_TEMPLATES: dict[str, PresetCardTemplateSpec] = {
    "human_review_closed_loop": PresetCardTemplateSpec(
        template_id="human_review_closed_loop",
        title="Human Review Closed-Loop Gate",
        header_template="orange",
        summary=(
            "Structured CR / human-gate review card showing cause (problem & event) -> "
            "root-cause fix -> verified outcome -> validation boundary & review focus."
        ),
        use_cases=("code_review_gate", "release_approval", "staging_promotion"),
        fields=(
            PresetCardFieldSpec("title", True, "Card header title."),
            PresetCardFieldSpec(
                "sections",
                False,
                "Grouped review sections (each with heading, optional mentions, and closed-loop items). Required if 'items' is omitted.",
            ),
            PresetCardFieldSpec(
                "items",
                False,
                "Flat list of closed-loop items (each requires id/title, cause, change, outcome, boundary; optional url, status, ci).",
            ),
            PresetCardFieldSpec("mentions", False, "Top-level reviewers to @-mention (open_id or {open_id, name})."),
            PresetCardFieldSpec("intro", False, "Optional custom lead line."),
            PresetCardFieldSpec("extra_blockers", False, "Optional list of {title, detail} external blockers."),
            PresetCardFieldSpec("footer", False, "Optional note footer."),
        ),
        example_payload={
            "title": "Human Review Gate · 1 PR Ready for CR",
            "mentions": [{"open_id": "ou_example_reviewer", "name": "Example Reviewer"}],
            "sections": [
                {
                    "heading": "1. Ready for Human CR (CI green)",
                    "items": [
                        {
                            "id": "#42",
                            "title": "Guard empty compiled instruction before dispatch",
                            "url": "https://example.com/org/repo/pull/42",
                            "status": "Ready · checkReviewPassed",
                            "ci": "4/4 CI passed",
                            "cause": "Online feedback showed blank compiled prompts slipping past pre-dispatch checks.",
                            "change": "Reject empty compiled prompts at the dispatch gate while preserving pure-asset operations.",
                            "outcome": "4/4 paired counterexample tests pass; 4/4 CI checks green.",
                            "boundary": "Verified offline + CI; not yet observed on production traffic. Focus CR on asset-only bypass.",
                        }
                    ],
                }
            ],
        },
    ),
    "incident_feedback_summary": PresetCardTemplateSpec(
        template_id="incident_feedback_summary",
        title="Incident Post-Mortem & Constructive Feedback",
        header_template="blue",
        summary=(
            "Structured post-mortem and cross-team engineering feedback card with current status, "
            "root-cause findings, and prioritized recommendations."
        ),
        use_cases=("incident_postmortem", "upstream_tool_feedback", "architecture_retrospective"),
        fields=(
            PresetCardFieldSpec("title", True, "Card header title."),
            PresetCardFieldSpec("summary", True, "Short context summary."),
            PresetCardFieldSpec("findings", True, "List of verified root-cause findings (string or {title, detail})."),
            PresetCardFieldSpec(
                "recommendations",
                True,
                "List of prioritized suggestions (string or {priority, title, detail}).",
            ),
            PresetCardFieldSpec("current_status", False, "Optional unblocked/mitigated status note."),
            PresetCardFieldSpec("mentions", False, "Optional owners/maintainers to @-mention."),
            PresetCardFieldSpec("next_steps", False, "Optional follow-up bullets."),
            PresetCardFieldSpec("footer", False, "Optional note footer."),
        ),
        example_payload={
            "title": "API Capability Discovery Post-Mortem & Suggestions",
            "mentions": [{"open_id": "ou_example_owner", "name": "Service Maintainer"}],
            "summary": "Summary of why automated callers were misled by a deprecated 503 endpoint and concrete improvements.",
            "current_status": "Unblocked — callers switched to the v2 diagnostics endpoints.",
            "findings": [
                {
                    "title": "Deprecated CLI default",
                    "detail": "The primary CLI subcommand still targeted the disabled v1 endpoint without a [legacy] tag.",
                },
                {
                    "title": "Missing error hint",
                    "detail": "The 503 payload omitted replacement endpoint pointers.",
                },
            ],
            "recommendations": [
                {
                    "priority": "P0",
                    "title": "Add replacement hint in 503 payload",
                    "detail": "Include replacement endpoint paths in the error JSON.",
                },
                {
                    "priority": "P1",
                    "title": "Expose capability flags",
                    "detail": "Return enabled v2 capabilities from the /whoami endpoint.",
                },
            ],
        },
    ),
    "milestone_progress_digest": PresetCardTemplateSpec(
        template_id="milestone_progress_digest",
        title="Goal / Milestone Progress & Metrics Digest",
        header_template="green",
        summary=(
            "Concise progress digest combining verified metric snapshots, completed deliverables, "
            "active next steps, and open blockers."
        ),
        use_cases=("daily_sync", "milestone_checkpoint", "goal_acceptance_update"),
        fields=(
            PresetCardFieldSpec("title", True, "Card header title."),
            PresetCardFieldSpec("summary", True, "Headline progress summary."),
            PresetCardFieldSpec("window", False, "Optional time window label."),
            PresetCardFieldSpec("metrics", False, "Optional list of {label, value, delta?, status?} snapshots."),
            PresetCardFieldSpec("completed", False, "Optional list of completed items (string or {title, detail, url?})."),
            PresetCardFieldSpec("in_progress", False, "Optional list of active/next items."),
            PresetCardFieldSpec("blockers", False, "Optional list of active blockers."),
            PresetCardFieldSpec("mentions", False, "Optional stakeholders to @-mention."),
            PresetCardFieldSpec("footer", False, "Optional note footer."),
        ),
        example_payload={
            "title": "Goal Progress Digest · Weekly Checkpoint",
            "summary": "Core routing guardrails merged and verified on staging.",
            "window": "2026-12-10 .. 2026-12-11",
            "metrics": [
                {"label": "Verified Counterexample Pass Rate", "value": "100%", "delta": "+12%", "status": "green"},
            ],
            "completed": [
                {"title": "PR #42", "detail": "Empty-prompt guard merged after staging replay."},
            ],
            "in_progress": ["Run paired offline evaluation suite before Monday release."],
        },
    ),
    "approval_escalation_alert": PresetCardTemplateSpec(
        template_id="approval_escalation_alert",
        title="Action-Required Blocker / Approval Escalation",
        header_template="red",
        summary=(
            "Transparent human escalation card listing urgency, self-exploration already attempted, "
            "exact decision requested, and delay impact."
        ),
        use_cases=("approval_gate", "release_blocker", "permission_request"),
        fields=(
            PresetCardFieldSpec("title", True, "Card header title."),
            PresetCardFieldSpec("blocker", True, "Concise description of the hard blocker."),
            PresetCardFieldSpec("requested_action", True, "Exact human approval or action needed."),
            PresetCardFieldSpec("attempted", False, "Optional list of self-exploration/remediation steps already attempted."),
            PresetCardFieldSpec("priority", False, "Optional priority label (e.g. P0)."),
            PresetCardFieldSpec("deadline", False, "Optional target deadline."),
            PresetCardFieldSpec("owner", False, "Optional owner display name."),
            PresetCardFieldSpec("impact", False, "Optional delay impact or fallback plan."),
            PresetCardFieldSpec("mentions", False, "Optional decision makers to @-mention."),
            PresetCardFieldSpec("footer", False, "Optional note footer."),
        ),
        example_payload={
            "title": "Approval Needed · Staging Release Window Gate",
            "mentions": [{"open_id": "ou_example_approver", "name": "Release Approver"}],
            "priority": "P0",
            "deadline": "2026-12-12 10:00 CST",
            "blocker": "Upstream staging release ticket is waiting for manual confirmation before integration can proceed.",
            "attempted": [
                "Pre-merged target branch locally and verified unit tests pass.",
                "Configured bounded 15-minute monitor to wake automatically once release completes.",
            ],
            "requested_action": "Confirm the staging release step or approve switching to the fallback integration window.",
            "impact": "Delays dual-channel verification ahead of Monday launch.",
        },
    ),
}

_RENDERERS: dict[str, Callable[[Mapping[str, Any]], dict[str, Any]]] = {
    "human_review_closed_loop": _render_human_review_closed_loop,
    "incident_feedback_summary": _render_incident_feedback_summary,
    "milestone_progress_digest": _render_milestone_progress_digest,
    "approval_escalation_alert": _render_approval_escalation_alert,
}


def list_preset_card_templates(*, include_examples: bool = False) -> list[dict[str, Any]]:
    """Return metadata for all built-in preset Lark interactive card templates."""
    return [
        spec.to_dict(include_example=include_examples)
        for spec in PRESET_CARD_TEMPLATES.values()
    ]


def get_preset_card_template(template_id: str) -> PresetCardTemplateSpec:
    """Look up one built-in preset card template specification by id."""
    key = str(template_id or "").strip()
    spec = PRESET_CARD_TEMPLATES.get(key)
    if spec is None:
        supported = ", ".join(sorted(PRESET_CARD_TEMPLATES))
        raise ValueError(f"unknown preset card template {key!r}; supported: {supported}")
    return spec


def render_preset_card_template(
    template_id: str,
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Render a validated Feishu interactive card payload from a built-in preset."""
    spec = get_preset_card_template(template_id)
    if not isinstance(payload, Mapping):
        raise ValueError("card template payload must be a JSON object")
    return _RENDERERS[spec.template_id](payload)
