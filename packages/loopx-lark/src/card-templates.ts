/**
 * Canonical LoopX Lark interactive card templates, reply cards, Steward triage cards,
 * and Team Plan review/result Card 2.0 renderers.
 * Migrated from Python `loopx/extensions/lark/presentation/{message_card,card_templates,triage_card,team_plan}.py`
 * as the single cross-stack source of truth.
 */

export const DEFAULT_MAX_MARKDOWN_CHARS = 3600;
export const DEFAULT_TITLE_MAX_CHARS = 72;
export const DEFAULT_FOOTER_MAX_CHARS = 96;
export const DEFAULT_TRUNCATION_SUFFIX = "\n\n...truncated.";
export const PRESET_CARD_TEMPLATE_SCHEMA_VERSION = "loopx_lark_card_template_v0";
export const TEAM_PLAN_CARD_ACTION_SCHEMA_VERSION = "loopx_team_plan_card_action_v0";

const MESSAGE_ID_RE = /\bom_[A-Za-z0-9_]+\b/g;
const ALLOWED_HEADER_TEMPLATES = new Set([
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
]);
const MENTION_ID_RE = /^[A-Za-z0-9_.:-]+$/;
const URL_RE = /^https?:\/\/[^\s<>"']+$/i;
const AT_TAG_RE = /<at\s+id=[A-Za-z0-9_.:-]+><\/at>/g;
const RAW_XML_TAG_RE = /<(\/?[A-Za-z][A-Za-z0-9_.:-]*(?:\s+[^<>]*)?\/?)>/g;

export const FOCUS_TITLES: Record<string, string> = {
  gates: "待我处理",
  todos: "任务速览",
  all: "总览",
};

function valueError(message: string): Error {
  const err = new Error(message);
  err.name = "ValueError";
  return err;
}

function actionConflictError(message: string): Error {
  const err = new Error(message);
  err.name = "ActionConflictError";
  return err;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// ---------------------------------------------------------------------------
// message_card.py primitives
// ---------------------------------------------------------------------------

export function compactMarkdown(
  text: unknown,
  maxChars = DEFAULT_MAX_MARKDOWN_CHARS,
  suffix = DEFAULT_TRUNCATION_SUFFIX,
): string {
  const value = String(text ?? "")
    .replace(/\r/g, "")
    .replace(/\\r\\n/g, "\n")
    .replace(/\\n/g, "\n")
    .trim();
  if (value.length <= maxChars) return value;
  if (maxChars <= 0) return "";
  // Bound allocation even for long replies. Each code point needs at most two UTF-16 units.
  const chars = [...value.slice(0, 2 * maxChars + 1)];
  if (chars.length <= maxChars) return value;
  const tail = [...suffix];
  if (maxChars <= tail.length) return tail.slice(-maxChars).join("");
  return chars.slice(0, maxChars - tail.length).join("").trimEnd() + suffix;
}

export function compactPlainText(text: unknown, maxChars = DEFAULT_TITLE_MAX_CHARS): string {
  const value = String(text ?? "").trim().replace(/\s+/g, " ");
  return compactMarkdown(value, maxChars, "...");
}

export function buildLarkMarkdownReplyCard(params: {
  markdown: unknown;
  title?: string;
  template?: string;
  footer?: string | null;
  maxMarkdownChars?: number;
}): Record<string, unknown> {
  const {
    markdown,
    title = "LoopX result",
    template = "blue",
    footer = null,
    maxMarkdownChars = DEFAULT_MAX_MARKDOWN_CHARS,
  } = params;
  const elements: Record<string, unknown>[] = [
    {
      tag: "div",
      text: {
        tag: "lark_md",
        content: compactMarkdown(markdown, maxMarkdownChars),
      },
    },
  ];
  const footerText = compactPlainText(footer, DEFAULT_FOOTER_MAX_CHARS);
  if (footerText) {
    elements.push(
      { tag: "hr" },
      { tag: "note", elements: [{ tag: "plain_text", content: footerText }] },
    );
  }
  return {
    config: { wide_screen_mode: true, enable_forward: true },
    header: {
      template,
      title: {
        tag: "plain_text",
        content: compactPlainText(title, DEFAULT_TITLE_MAX_CHARS),
      },
    },
    elements,
  };
}

function findMessageId(value: unknown, parentMessageId: string | null): string | null {
  if (isPlainRecord(value)) {
    const direct = value.message_id;
    if (typeof direct === "string" && direct.startsWith("om_") && direct !== parentMessageId) {
      return direct;
    }
    for (const item of Object.values(value)) {
      const found = findMessageId(item, parentMessageId);
      if (found) return found;
    }
  } else if (Array.isArray(value)) {
    for (const item of value) {
      const found = findMessageId(item, parentMessageId);
      if (found) return found;
    }
  } else if (typeof value === "string") {
    MESSAGE_ID_RE.lastIndex = 0;
    let m: RegExpExecArray | null;
    while ((m = MESSAGE_ID_RE.exec(value)) !== null) {
      if (m[0] !== parentMessageId) return m[0];
    }
  }
  return null;
}

export function extractReplyMessageId(
  output: unknown,
  parentMessageId: string | null = null,
): string | null {
  const text = String(output ?? "");
  try {
    const parsed = JSON.parse(text);
    const found = findMessageId(parsed, parentMessageId);
    if (found) return found;
  } catch {
    // fall back to regex scan on raw text
  }
  return findMessageId(text, parentMessageId);
}

// ---------------------------------------------------------------------------
// card_templates.py primitives & preset renderers
// ---------------------------------------------------------------------------

/** Preserve `<at id=...></at>` while rewriting raw XML/HTML tags to full-width brackets. */
export function sanitizeLarkMdText(text: unknown): string {
  const raw = String(text ?? "").replace(/\r/g, "").trim();
  if (!raw) return "";
  const placeholders: string[] = [];
  const stashed = raw.replace(AT_TAG_RE, (match) => {
    const token = `\x00LARK_AT_${placeholders.length}\x00`;
    placeholders.push(match);
    return token;
  });
  let escaped = stashed.replace(RAW_XML_TAG_RE, (_m, inner: string) => `＜${inner}＞`);
  for (let i = 0; i < placeholders.length; i += 1) {
    escaped = escaped.replace(`\x00LARK_AT_${i}\x00`, placeholders[i]);
  }
  return escaped;
}

function sanitizeBadge(text: unknown): string {
  return compactPlainText(String(text ?? "").replace(/`/g, ""), 48);
}

function formatMentions(mentions: unknown): string {
  if (mentions === undefined || mentions === null) return "";
  if (!Array.isArray(mentions)) {
    throw valueError("mentions must be a sequence of mention objects or strings");
  }
  const rendered: string[] = [];
  const seen = new Set<string>();
  for (const entry of mentions) {
    let tag: string;
    if (typeof entry === "string") {
      const value = entry.trim();
      if (!value) continue;
      if (value.startsWith("ou_") && MENTION_ID_RE.test(value)) {
        tag = `<at id=${value}></at>`;
      } else {
        tag = value.startsWith("@") ? value : `@${value}`;
      }
    } else if (isPlainRecord(entry)) {
      const openId = String(entry.open_id ?? entry.id ?? "").trim();
      const name = String(entry.name ?? entry.display_name ?? "").trim();
      if (openId) {
        if (!MENTION_ID_RE.test(openId)) {
          throw valueError(`invalid mention open_id: '${openId}'`);
        }
        tag = `<at id=${openId}></at>`;
      } else if (name) {
        tag = name.startsWith("@") ? name : `@${name}`;
      } else {
        continue;
      }
    } else {
      throw valueError("mention entry must be a string or mapping");
    }
    if (!seen.has(tag)) {
      seen.add(tag);
      rendered.push(tag);
    }
  }
  return rendered.join(" ");
}

function requireNonEmptyStr(payload: Record<string, unknown>, key: string, context = "payload"): string {
  const value = String(payload[key] ?? "").trim();
  if (!value) {
    throw valueError(`${context}.${key} is required and must be a non-empty string`);
  }
  return value;
}

function requireNonEmptyScalar(payload: Record<string, unknown>, key: string, context = "payload"): string {
  const raw = payload[key];
  if (typeof raw === "number") {
    if (!Number.isFinite(raw)) {
      throw valueError(`${context}.${key} must be a finite number`);
    }
    return String(raw);
  }
  if (typeof raw === "string") {
    const value = raw.trim();
    if (value) return value;
  }
  throw valueError(`${context}.${key} is required and must be a non-empty string or finite number`);
}

function resolveHeaderTemplate(payload: Record<string, unknown>, defaultTpl: string): string {
  const raw = String(payload.header_template ?? defaultTpl).trim().toLowerCase();
  if (!ALLOWED_HEADER_TEMPLATES.has(raw)) {
    throw valueError(`unsupported header_template: '${raw}'`);
  }
  return raw;
}

function mdDiv(content: string, maxChars = DEFAULT_MAX_MARKDOWN_CHARS): Record<string, unknown> {
  return {
    tag: "div",
    text: {
      tag: "lark_md",
      content: compactMarkdown(sanitizeLarkMdText(content), maxChars),
    },
  };
}

function finalizePresetCard(params: {
  title: string;
  headerTemplate: string;
  elements: Record<string, unknown>[];
  footer?: string | null;
  enableForward?: boolean;
}): Record<string, unknown> {
  const body = [...params.elements];
  const footerText = params.footer ? compactPlainText(params.footer, DEFAULT_FOOTER_MAX_CHARS) : "";
  if (footerText) {
    body.push(
      { tag: "hr" },
      { tag: "note", elements: [{ tag: "plain_text", content: footerText }] },
    );
  }
  return {
    config: { wide_screen_mode: true, enable_forward: params.enableForward ?? true },
    header: {
      template: params.headerTemplate,
      title: {
        tag: "plain_text",
        content: compactPlainText(params.title, DEFAULT_TITLE_MAX_CHARS),
      },
    },
    elements: body,
  };
}

function formatTitleLink(label: string, url: string | null): string {
  const cleanLabel = sanitizeLarkMdText(label);
  const cleanUrl = String(url ?? "").trim();
  if (cleanUrl && URL_RE.test(cleanUrl)) {
    return `[${cleanLabel}](${cleanUrl})`;
  }
  return cleanLabel;
}

function formatClosedLoopItem(item: Record<string, unknown>, index: number): string {
  const ctx = `items[${index}]`;
  const label = item.id
    ? requireNonEmptyStr(item, "id", ctx)
    : requireNonEmptyStr(item, "title", ctx);
  const titleText = String(item.title ?? "").trim();
  const url = String(item.url ?? "").trim() || null;
  const cause = requireNonEmptyStr(item, "cause", ctx);
  const change = requireNonEmptyStr(item, "change", ctx);
  const outcome = requireNonEmptyStr(item, "outcome", ctx);
  const boundary = requireNonEmptyStr(item, "boundary", ctx);

  const badges: string[] = [];
  for (const key of ["status", "ci", "badge"]) {
    const val = sanitizeBadge(item[key]);
    if (val) badges.push(`\`${val}\``);
  }
  if (Array.isArray(item.badges)) {
    for (const rawB of item.badges) {
      const val = sanitizeBadge(rawB);
      if (val) badges.push(`\`${val}\``);
    }
  }

  const headingLink = formatTitleLink(label, url);
  let heading =
    item.id && titleText
      ? `**${headingLink} · ${sanitizeLarkMdText(titleText)}**`
      : `**${headingLink}**`;
  if (badges.length > 0) {
    heading += `（${badges.join(" · ")}）`;
  }

  const sectionBudget = Math.max(200, Math.floor((DEFAULT_MAX_MARKDOWN_CHARS - 400) / 4));
  return [
    compactMarkdown(heading, 240),
    `- **前因（问题与事件）**：${compactMarkdown(sanitizeLarkMdText(cause), sectionBudget)}`,
    `- **改动（根因修复）**：${compactMarkdown(sanitizeLarkMdText(change), sectionBudget)}`,
    `- **后果（已验证）**：${compactMarkdown(sanitizeLarkMdText(outcome), sectionBudget)}`,
    `- **边界与审阅重点**：${compactMarkdown(sanitizeLarkMdText(boundary), sectionBudget)}`,
  ].join("\n");
}

function renderHumanReviewClosedLoop(payload: Record<string, unknown>): Record<string, unknown> {
  const title = requireNonEmptyStr(payload, "title");
  const headerTemplate = resolveHeaderTemplate(payload, "orange");
  const mentionsStr = formatMentions(payload.mentions);
  const intro =
    String(payload.intro ?? "").trim() ||
    "以下待审阅变更已按 **「前因（问题与事件）→ 改动（根因修复）→ 后果（已验证）→ 边界与审阅重点」** 整理闭环，便于快速决策：";
  const lead = mentionsStr ? `${mentionsStr} ${intro}`.trim() : intro;
  const elements: Record<string, unknown>[] = [mdDiv(lead)];

  let sections: Record<string, unknown>[] = [];
  if (Array.isArray(payload.sections) && payload.sections.length > 0) {
    sections = payload.sections.filter((s): s is Record<string, unknown> => isPlainRecord(s));
  } else if (Array.isArray(payload.items) && payload.items.length > 0) {
    sections = [{ heading: String(payload.section_heading ?? "待审阅项"), items: payload.items }];
  } else {
    throw valueError("human_review_closed_loop requires non-empty 'sections' or 'items'");
  }

  let renderedItems = 0;
  for (let secIdx = 0; secIdx < sections.length; secIdx += 1) {
    const sec = sections[secIdx];
    const secItems = sec.items;
    if (!Array.isArray(secItems) || secItems.length === 0) continue;
    const heading = requireNonEmptyStr(sec, "heading", `sections[${secIdx}]`);
    const secMentions = formatMentions(sec.mentions);
    let headerLine = `**${sanitizeLarkMdText(heading)}**`;
    if (secMentions && secMentions !== mentionsStr) {
      headerLine = `${headerLine} · ${secMentions}`;
    }
    elements.push({ tag: "hr" }, mdDiv(headerLine));
    for (let itemIdx = 0; itemIdx < secItems.length; itemIdx += 1) {
      const rawItem = secItems[itemIdx];
      if (!isPlainRecord(rawItem)) {
        throw valueError(`sections[${secIdx}].items[${itemIdx}] must be a mapping`);
      }
      elements.push(mdDiv(formatClosedLoopItem(rawItem, itemIdx)));
      renderedItems += 1;
    }
  }
  if (renderedItems === 0) {
    throw valueError("human_review_closed_loop requires at least one review item");
  }

  if (Array.isArray(payload.extra_blockers) && payload.extra_blockers.length > 0) {
    const blockerLines = ["**其他外部依赖 / 阻塞项**"];
    for (let idx = 0; idx < payload.extra_blockers.length; idx += 1) {
      const blk = payload.extra_blockers[idx];
      if (!isPlainRecord(blk)) throw valueError(`extra_blockers[${idx}] must be a mapping`);
      const bTitle = requireNonEmptyStr(blk, "title", `extra_blockers[${idx}]`);
      const bDetail = requireNonEmptyStr(blk, "detail", `extra_blockers[${idx}]`);
      blockerLines.push(`- **${sanitizeLarkMdText(bTitle)}**：${sanitizeLarkMdText(bDetail)}`);
    }
    elements.push({ tag: "hr" }, mdDiv(blockerLines.join("\n")));
  }

  const footer = String(
    payload.footer ?? "LoopX preset: human_review_closed_loop | 前因→改动→后果闭环视图",
  ).trim();
  return finalizePresetCard({ title, headerTemplate, elements, footer });
}

function renderIncidentFeedbackSummary(payload: Record<string, unknown>): Record<string, unknown> {
  const title = requireNonEmptyStr(payload, "title");
  const summary = requireNonEmptyStr(payload, "summary");
  const headerTemplate = resolveHeaderTemplate(payload, "blue");
  const mentionsStr = formatMentions(payload.mentions);

  const leadLines = [
    mentionsStr
      ? `${mentionsStr} ${sanitizeLarkMdText(summary)}`.trim()
      : sanitizeLarkMdText(summary),
  ];
  const currentStatus = String(payload.current_status ?? "").trim();
  if (currentStatus) {
    leadLines.push(`- **当前状态**：${sanitizeLarkMdText(currentStatus)}`);
  }
  const elements: Record<string, unknown>[] = [mdDiv(leadLines.join("\n"))];

  const findings = payload.findings;
  if (!Array.isArray(findings) || findings.length === 0) {
    throw valueError("incident_feedback_summary requires non-empty 'findings'");
  }
  const findingLines = ["**1️⃣ 复盘根因与事实**"];
  for (let idx = 0; idx < findings.length; idx += 1) {
    const entry = findings[idx];
    if (typeof entry === "string" && entry.trim()) {
      findingLines.push(`- ${sanitizeLarkMdText(entry)}`);
    } else if (isPlainRecord(entry)) {
      const fTitle = requireNonEmptyStr(entry, "title", `findings[${idx}]`);
      const fDetail = requireNonEmptyStr(entry, "detail", `findings[${idx}]`);
      findingLines.push(`- **${sanitizeLarkMdText(fTitle)}**：${sanitizeLarkMdText(fDetail)}`);
    } else {
      throw valueError(`findings[${idx}] must be a non-empty string or mapping`);
    }
  }
  elements.push({ tag: "hr" }, mdDiv(findingLines.join("\n")));

  const recommendations = payload.recommendations;
  if (!Array.isArray(recommendations) || recommendations.length === 0) {
    throw valueError("incident_feedback_summary requires non-empty 'recommendations'");
  }
  const recLines = ["**2️⃣ 分级改进建议**"];
  for (let idx = 0; idx < recommendations.length; idx += 1) {
    const entry = recommendations[idx];
    if (typeof entry === "string" && entry.trim()) {
      recLines.push(`- ${sanitizeLarkMdText(entry)}`);
    } else if (isPlainRecord(entry)) {
      const priority = sanitizeBadge(entry.priority ?? `P${Math.min(idx, 2)}`);
      const rTitle = requireNonEmptyStr(entry, "title", `recommendations[${idx}]`);
      const rDetail = requireNonEmptyStr(entry, "detail", `recommendations[${idx}]`);
      recLines.push(`- **【${priority}】${sanitizeLarkMdText(rTitle)}**：${sanitizeLarkMdText(rDetail)}`);
    } else {
      throw valueError(`recommendations[${idx}] must be a non-empty string or mapping`);
    }
  }
  elements.push({ tag: "hr" }, mdDiv(recLines.join("\n")));

  if (Array.isArray(payload.next_steps) && payload.next_steps.length > 0) {
    const stepLines = ["**3️⃣ 后续跟进**"];
    for (const item of payload.next_steps) {
      const text = String(item ?? "").trim();
      if (text) stepLines.push(`- ${sanitizeLarkMdText(text)}`);
    }
    if (stepLines.length > 1) {
      elements.push({ tag: "hr" }, mdDiv(stepLines.join("\n")));
    }
  }

  const footer = String(payload.footer ?? "LoopX preset: incident_feedback_summary").trim();
  return finalizePresetCard({ title, headerTemplate, elements, footer });
}

function renderMilestoneProgressDigest(payload: Record<string, unknown>): Record<string, unknown> {
  const title = requireNonEmptyStr(payload, "title");
  const summary = requireNonEmptyStr(payload, "summary");
  const headerTemplate = resolveHeaderTemplate(payload, "green");
  const mentionsStr = formatMentions(payload.mentions);

  let lead = mentionsStr
    ? `${mentionsStr} ${sanitizeLarkMdText(summary)}`.trim()
    : sanitizeLarkMdText(summary);
  const windowLabel = String(payload.window ?? "").trim();
  if (windowLabel) {
    lead += `\n- **统计窗口**：\`${sanitizeBadge(windowLabel)}\``;
  }
  const elements: Record<string, unknown>[] = [mdDiv(lead)];

  const metrics = payload.metrics;
  if (metrics !== undefined && metrics !== null && !Array.isArray(metrics)) {
    throw valueError("payload.metrics must be a list of metric mappings");
  }
  let hasRenderedMetrics = false;
  if (Array.isArray(metrics) && metrics.length > 0) {
    const metricLines = ["**核心指标快照**"];
    for (let idx = 0; idx < metrics.length; idx += 1) {
      const metric = metrics[idx];
      if (!isPlainRecord(metric)) throw valueError(`metrics[${idx}] must be a mapping`);
      const mLabel = requireNonEmptyStr(metric, "label", `metrics[${idx}]`);
      const mValue = requireNonEmptyScalar(metric, "value", `metrics[${idx}]`);
      const extras = ["delta", "status"]
        .map((k) => sanitizeBadge(metric[k]))
        .filter((v) => v.length > 0);
      const suffix = extras.length > 0 ? `（${extras.join(" · ")}）` : "";
      metricLines.push(`- **${sanitizeLarkMdText(mLabel)}**：\`${sanitizeBadge(mValue)}\`${suffix}`);
    }
    if (metricLines.length > 1) {
      hasRenderedMetrics = true;
      elements.push({ tag: "hr" }, mdDiv(metricLines.join("\n")));
    }
  }

  const sectionDefs: Array<[string, string]> = [
    ["completed", "已完成交付"],
    ["in_progress", "进行中 / 下一步"],
    ["blockers", "当前阻塞与风险"],
  ];
  let hasAnySection = false;
  for (const [key, heading] of sectionDefs) {
    const entries = payload[key];
    if (entries === undefined || entries === null) continue;
    if (!Array.isArray(entries)) throw valueError(`payload.${key} must be a list`);
    if (entries.length === 0) continue;
    const lines = [`**${heading}**`];
    for (const entry of entries) {
      if (typeof entry === "string" && entry.trim()) {
        lines.push(`- ${sanitizeLarkMdText(entry)}`);
      } else if (isPlainRecord(entry)) {
        const itemTitle = String(entry.title ?? "").trim();
        const itemDetail = String(entry.detail ?? "").trim();
        const url = String(entry.url ?? "").trim() || null;
        if (itemTitle && itemDetail) {
          lines.push(`- **${formatTitleLink(itemTitle, url)}**：${sanitizeLarkMdText(itemDetail)}`);
        } else if (itemTitle) {
          lines.push(`- **${formatTitleLink(itemTitle, url)}**`);
        } else if (itemDetail) {
          lines.push(`- ${sanitizeLarkMdText(itemDetail)}`);
        }
      }
    }
    if (lines.length > 1) {
      hasAnySection = true;
      elements.push({ tag: "hr" }, mdDiv(lines.join("\n")));
    }
  }

  if (!hasAnySection && !hasRenderedMetrics) {
    throw valueError(
      "milestone_progress_digest requires at least one of 'metrics', 'completed', 'in_progress', or 'blockers'",
    );
  }
  const footer = String(payload.footer ?? "LoopX preset: milestone_progress_digest").trim();
  return finalizePresetCard({ title, headerTemplate, elements, footer });
}

function renderApprovalEscalationAlert(payload: Record<string, unknown>): Record<string, unknown> {
  const title = requireNonEmptyStr(payload, "title");
  const blocker = requireNonEmptyStr(payload, "blocker");
  const requestedAction = requireNonEmptyStr(payload, "requested_action");
  const headerTemplate = resolveHeaderTemplate(payload, "red");
  const mentionsStr = formatMentions(payload.mentions);

  const metaParts: string[] = [];
  for (const [key, label] of [
    ["priority", "优先级"],
    ["deadline", "截止时间"],
    ["owner", "责任人"],
  ] as const) {
    const val = sanitizeBadge(payload[key]);
    if (val) metaParts.push(`${label}：\`${val}\``);
  }
  const leadLines = [
    mentionsStr
      ? `${mentionsStr} **阻塞事项**：${sanitizeLarkMdText(blocker)}`.trim()
      : `**阻塞事项**：${sanitizeLarkMdText(blocker)}`,
  ];
  if (metaParts.length > 0) leadLines.push(metaParts.join(" · "));
  const elements: Record<string, unknown>[] = [mdDiv(leadLines.join("\n"))];

  if (Array.isArray(payload.attempted) && payload.attempted.length > 0) {
    const attLines = ["**已完成自查 / 尝试路径**"];
    for (const item of payload.attempted) {
      const text = String(item ?? "").trim();
      if (text) attLines.push(`- ${sanitizeLarkMdText(text)}`);
    }
    if (attLines.length > 1) {
      elements.push({ tag: "hr" }, mdDiv(attLines.join("\n")));
    }
  }

  const actionLines = [`**需人工决策 / 配合动作**\n- ${sanitizeLarkMdText(requestedAction)}`];
  const impact = String(payload.impact ?? "").trim();
  if (impact) {
    actionLines.push(`- **若延迟的影响 / 回退方案**：${sanitizeLarkMdText(impact)}`);
  }
  elements.push({ tag: "hr" }, mdDiv(actionLines.join("\n")));

  const footer = String(payload.footer ?? "LoopX preset: approval_escalation_alert").trim();
  return finalizePresetCard({ title, headerTemplate, elements, footer });
}

export interface PresetCardFieldSpec {
  name: string;
  required: boolean;
  summary: string;
}

export interface PresetCardTemplateSpec {
  template_id: string;
  title: string;
  header_template: string;
  summary: string;
  use_cases: string[];
  fields: PresetCardFieldSpec[];
  example_payload: Record<string, unknown>;
}

export const PRESET_CARD_TEMPLATE_SPECS: Record<string, PresetCardTemplateSpec> = {
  human_review_closed_loop: {
    template_id: "human_review_closed_loop",
    title: "Human Review Closed-Loop Gate",
    header_template: "orange",
    summary:
      "Structured CR / human-gate review card showing cause (problem & event) -> root-cause fix -> verified outcome -> validation boundary & review focus.",
    use_cases: ["code_review_gate", "release_approval", "staging_promotion"],
    fields: [
      { name: "title", required: true, summary: "Card header title." },
      { name: "sections", required: false, summary: "Grouped review sections (each with heading, optional mentions, and closed-loop items). Required if 'items' is omitted." },
      { name: "items", required: false, summary: "Flat list of closed-loop items (each requires id/title, cause, change, outcome, boundary; optional url, status, ci)." },
      { name: "mentions", required: false, summary: "Top-level reviewers to @-mention (open_id or {open_id, name})." },
      { name: "intro", required: false, summary: "Optional custom lead line." },
      { name: "extra_blockers", required: false, summary: "Optional list of {title, detail} external blockers." },
      { name: "footer", required: false, summary: "Optional note footer." },
    ],
    example_payload: {
      title: "Human Review Gate · 1 PR Ready for CR",
      mentions: [{ open_id: "ou_example_reviewer", name: "Example Reviewer" }],
      sections: [
        {
          heading: "1. Ready for Human CR (CI green)",
          items: [
            {
              id: "#42",
              title: "Guard empty compiled instruction before dispatch",
              url: "https://example.com/org/repo/pull/42",
              status: "Ready · checkReviewPassed",
              ci: "4/4 CI passed",
              cause: "Online feedback showed blank compiled prompts slipping past pre-dispatch checks.",
              change: "Reject empty compiled prompts at the dispatch gate while preserving pure-asset operations.",
              outcome: "4/4 paired counterexample tests pass; 4/4 CI checks green.",
              boundary: "Verified offline + CI; not yet observed on production traffic. Focus CR on asset-only bypass.",
            },
          ],
        },
      ],
    },
  },
  incident_feedback_summary: {
    template_id: "incident_feedback_summary",
    title: "Incident Post-Mortem & Constructive Feedback",
    header_template: "blue",
    summary:
      "Structured post-mortem and cross-team engineering feedback card with current status, root-cause findings, and prioritized recommendations.",
    use_cases: ["incident_postmortem", "upstream_tool_feedback", "architecture_retrospective"],
    fields: [
      { name: "title", required: true, summary: "Card header title." },
      { name: "summary", required: true, summary: "Short context summary." },
      { name: "findings", required: true, summary: "List of verified root-cause findings (string or {title, detail})." },
      { name: "recommendations", required: true, summary: "List of prioritized suggestions (string or {priority, title, detail})." },
      { name: "current_status", required: false, summary: "Optional unblocked/mitigated status note." },
      { name: "mentions", required: false, summary: "Optional owners/maintainers to @-mention." },
      { name: "next_steps", required: false, summary: "Optional follow-up bullets." },
      { name: "footer", required: false, summary: "Optional note footer." },
    ],
    example_payload: {
      title: "API Capability Discovery Post-Mortem & Suggestions",
      mentions: [{ open_id: "ou_example_owner", name: "Service Maintainer" }],
      summary: "Summary of why automated callers were misled by a deprecated 503 endpoint and concrete improvements.",
      current_status: "Unblocked — callers switched to the v2 diagnostics endpoints.",
      findings: [
        { title: "Deprecated CLI default", detail: "The primary CLI subcommand still targeted the disabled v1 endpoint without a [legacy] tag." },
        { title: "Missing error hint", detail: "The 503 payload omitted replacement endpoint pointers." },
      ],
      recommendations: [
        { priority: "P0", title: "Add replacement hint in 503 payload", detail: "Include replacement endpoint paths in the error JSON." },
        { priority: "P1", title: "Expose capability flags", detail: "Return enabled v2 capabilities from the /whoami endpoint." },
      ],
    },
  },
  milestone_progress_digest: {
    template_id: "milestone_progress_digest",
    title: "Goal / Milestone Progress & Metrics Digest",
    header_template: "green",
    summary:
      "Concise progress digest combining verified metric snapshots, completed deliverables, active next steps, and open blockers.",
    use_cases: ["daily_sync", "milestone_checkpoint", "goal_acceptance_update"],
    fields: [
      { name: "title", required: true, summary: "Card header title." },
      { name: "summary", required: true, summary: "Headline progress summary." },
      { name: "window", required: false, summary: "Optional time window label." },
      { name: "metrics", required: false, summary: "Optional list of {label, value, delta?, status?} snapshots." },
      { name: "completed", required: false, summary: "Optional list of completed items (string or {title, detail, url?})." },
      { name: "in_progress", required: false, summary: "Optional list of active/next items." },
      { name: "blockers", required: false, summary: "Optional list of active blockers." },
      { name: "mentions", required: false, summary: "Optional stakeholders to @-mention." },
      { name: "footer", required: false, summary: "Optional note footer." },
    ],
    example_payload: {
      title: "Goal Progress Digest · Weekly Checkpoint",
      summary: "Core routing guardrails merged and verified on staging.",
      window: "2026-12-10 .. 2026-12-11",
      metrics: [{ label: "Verified Counterexample Pass Rate", value: "100%", delta: "+12%", status: "green" }],
      completed: [{ title: "PR #42", detail: "Empty-prompt guard merged after staging replay." }],
      in_progress: ["Run paired offline evaluation suite before Monday release."],
    },
  },
  approval_escalation_alert: {
    template_id: "approval_escalation_alert",
    title: "Action-Required Blocker / Approval Escalation",
    header_template: "red",
    summary:
      "Transparent human escalation card listing urgency, self-exploration already attempted, exact decision requested, and delay impact.",
    use_cases: ["approval_gate", "release_blocker", "permission_request"],
    fields: [
      { name: "title", required: true, summary: "Card header title." },
      { name: "blocker", required: true, summary: "Concise description of the hard blocker." },
      { name: "requested_action", required: true, summary: "Exact human approval or action needed." },
      { name: "attempted", required: false, summary: "Optional list of self-exploration/remediation steps already attempted." },
      { name: "priority", required: false, summary: "Optional priority label (e.g. P0)." },
      { name: "deadline", required: false, summary: "Optional target deadline." },
      { name: "owner", required: false, summary: "Optional owner display name." },
      { name: "impact", required: false, summary: "Optional delay impact or fallback plan." },
      { name: "mentions", required: false, summary: "Optional decision makers to @-mention." },
      { name: "footer", required: false, summary: "Optional note footer." },
    ],
    example_payload: {
      title: "Approval Needed · Staging Release Window Gate",
      mentions: [{ open_id: "ou_example_approver", name: "Release Approver" }],
      priority: "P0",
      deadline: "2026-12-12 10:00 CST",
      blocker: "Upstream staging release ticket is waiting for manual confirmation before integration can proceed.",
      attempted: [
        "Pre-merged target branch locally and verified unit tests pass.",
        "Configured bounded 15-minute monitor to wake automatically once release completes.",
      ],
      requested_action: "Confirm the staging release step or approve switching to the fallback integration window.",
      impact: "Delays dual-channel verification ahead of Monday launch.",
    },
  },
};

const PRESET_RENDERERS: Record<string, (p: Record<string, unknown>) => Record<string, unknown>> = {
  human_review_closed_loop: renderHumanReviewClosedLoop,
  incident_feedback_summary: renderIncidentFeedbackSummary,
  milestone_progress_digest: renderMilestoneProgressDigest,
  approval_escalation_alert: renderApprovalEscalationAlert,
};

export function listPresetCardTemplates(includeExamples = false): Record<string, unknown>[] {
  return Object.values(PRESET_CARD_TEMPLATE_SPECS).map((spec) => {
    const out: Record<string, unknown> = {
      template_id: spec.template_id,
      title: spec.title,
      header_template: spec.header_template,
      summary: spec.summary,
      use_cases: [...spec.use_cases],
      fields: spec.fields.map((f) => ({ ...f })),
    };
    if (includeExamples) out.example_payload = { ...spec.example_payload };
    return out;
  });
}

export function getPresetCardTemplate(templateId: string): PresetCardTemplateSpec {
  const key = String(templateId ?? "").trim();
  const spec = PRESET_CARD_TEMPLATE_SPECS[key];
  if (!spec) {
    const supported = Object.keys(PRESET_CARD_TEMPLATE_SPECS).sort().join(", ");
    throw valueError(`unknown preset card template '${key}'; supported: ${supported}`);
  }
  return spec;
}

export function renderPresetCardTemplate(
  templateId: string,
  payload: unknown,
): Record<string, unknown> {
  const spec = getPresetCardTemplate(templateId);
  if (!isPlainRecord(payload)) {
    throw valueError("card template payload must be a JSON object");
  }
  return PRESET_RENDERERS[spec.template_id](payload);
}

// ---------------------------------------------------------------------------
// triage_card.py (Steward read-only portfolio triage cards)
// ---------------------------------------------------------------------------

function triageText(text: string): Record<string, unknown> {
  return { tag: "div", text: { tag: "plain_text", content: text } };
}

function triageCard(
  title: string,
  elements: Record<string, unknown>[],
  tone = "blue",
): Record<string, unknown> {
  return {
    config: { wide_screen_mode: true, enable_forward: false },
    header: { template: tone, title: { tag: "plain_text", content: title } },
    elements,
  };
}

type TriageChoice = [string, Record<string, string>];

function triageButtons(choices: TriageChoice[]): Record<string, unknown> {
  return {
    tag: "action",
    actions: choices.map(([label, action]) => ({
      tag: "button",
      text: { tag: "plain_text", content: label },
      type: "default",
      value: action,
    })),
  };
}

export function stewardTriageWithoutButtons(
  card: Record<string, unknown>,
  queryResult = false,
): Record<string, unknown> {
  const recovery = "回调恢复后，发送 /triage 获取新卡片。";
  const guidance = queryResult
    ? [triageText("发卡时按钮暂不可用。可重发原查询命令。" + recovery)]
    : [
        triageText("发卡时按钮暂不可用。可使用下方的文字命令。" + recovery),
        triageText(`/gates · ${FOCUS_TITLES.gates}`),
        triageText(`/todos · ${FOCUS_TITLES.todos}`),
        triageText(`/triage all · ${FOCUS_TITLES.all}`),
        triageText("查看单个项目时，在命令后加 --goal 项目ID。"),
      ];
  const existing = Array.isArray(card.elements) ? card.elements : [];
  return {
    ...card,
    elements: [
      ...existing.filter((row) => !(isPlainRecord(row) && row.tag === "action")),
      ...guidance,
    ],
  };
}

function triageFocus(focus: unknown): string {
  if (typeof focus !== "string" || !Object.hasOwn(FOCUS_TITLES, focus)) {
    throw valueError("unsupported query focus");
  }
  return focus;
}

function renderTriageCard(payload: Record<string, unknown>): Record<string, unknown> {
  const projection = isPlainRecord(payload.projection) ? payload.projection : {};
  const { callback, operation } = payload;
  if (callback == null && operation === "query") return buildStewardTriageCard({ projection });
  if (!isPlainRecord(callback)) throw valueError("missing triage callback");
  const { schema_version, request } = callback;
  if (typeof schema_version !== "string" || !schema_version || typeof request !== "string" || !request) {
    throw valueError("invalid triage callback");
  }
  const button = (op: string, params: Record<string, string> = {}) =>
    ({ schema_version, request, operation: op, ...params });
  if (operation === "menu" || operation === "invalid") {
    const menu = triageButtons(Object.entries(FOCUS_TITLES).map(([focus, label]) =>
      [label, button("query", { focus })]));
    return triageCard("LoopX 快捷操作", operation === "invalid"
      ? [triageText("无法识别项目参数。"), menu] : [menu]);
  }
  const back: TriageChoice = ["返回菜单", button("menu")];
  if (operation === "query") {
    const focus = triageFocus(projection.focus);
    const goal = payload.goal;
    const controls: TriageChoice[] = [
      ["选择项目", button("projects", { focus, goal: typeof goal === "string" ? goal : "" })], back,
    ];
    // A single-goal callback cannot faithfully replay a multi-goal query.
    if (typeof goal === "string") controls.unshift(["刷新", button("query", { focus, goal })]);
    return buildStewardTriageCard({ projection, controls });
  }
  if (operation !== "projects") throw valueError("unsupported query operation");
  const focus = triageFocus(payload.focus);
  const goals = payload.projects;
  if (!Array.isArray(goals) || !goals.every((id) => typeof id === "string")) {
    throw valueError("invalid project list");
  }
  const size = 6;
  const start = Number(payload.offset);
  if (!Number.isSafeInteger(start) || start < 0 || start % size !== 0) throw valueError("invalid page offset");
  const offset = start < goals.length ? start : 0;
  const elements = [];
  if (payload.goal) elements.push(triageText("当前：" + compactPlainText(payload.goal)));
  if (!goals.length) elements.push(triageText("当前没有可查看的项目。"));
  const page = goals.slice(offset, offset + size);
  for (let i = 0; i < page.length; i += 2) {
    elements.push(triageButtons(page.slice(i, i + 2).map((goal) =>
      [compactPlainText(goal, 36), button("query", { focus, goal })])));
  }
  const jump = (target: number) => button("projects", { focus, offset: String(target) });
  const nav: TriageChoice[] = [];
  if (offset) nav.push(["上一页", jump(offset - size)]);
  if (offset + size < goals.length) nav.push(["下一页", jump(offset + size)]);
  if (nav.length) elements.push(triageButtons(nav));
  elements.push(triageButtons([["全部授权项目", button("query", { focus })], back]));
  return triageCard("选择项目 · " + FOCUS_TITLES[focus], elements);
}

export function buildStewardTriageCard(params: {
  projection: Record<string, unknown>;
  controls?: TriageChoice[] | null;
}): Record<string, unknown> {
  const { projection, controls = null } = params;
  if (projection.schema_version !== "steward_portfolio_triage_v0") {
    throw valueError("triage card requires a Steward portfolio projection");
  }
  const focus = triageFocus(projection.focus);
  const counts = (isPlainRecord(projection.counts) ? projection.counts : {}) as Record<string, number>;
  const scope = Array.isArray(projection.scoped_goal_ids) ? projection.scoped_goal_ids.map(String) : [];
  const rowsOf = (key: string): Record<string, unknown>[] =>
    Array.isArray(projection[key])
      ? (projection[key] as unknown[]).filter((r): r is Record<string, unknown> => isPlainRecord(r))
      : [];

  const missing = rowsOf("unavailable_goals");
  const gates = rowsOf("open_user_gates");
  const todos = rowsOf("attention_todos");
  const progress = rowsOf("recent_progress");
  const progressUnavailable = Array.isArray(projection.unavailable_recent_progress)
    ? projection.unavailable_recent_progress
    : [];
  const quiet =
    projection.quiet === true &&
    scope.length > 0 &&
    missing.length === 0 &&
    progressUnavailable.length === 0;

  let elements: Record<string, unknown>[];
  if (scope.length === 0) {
    elements = [triageText("当前没有可查看的项目。")];
  } else if (missing.length === scope.length) {
    elements = [triageText("暂时读不到项目状态。请稍后刷新。")];
  } else {
    const label = scope.length === 1 ? compactPlainText(scope[0], 100) : `${scope.length} 个项目`;
    const summary: string[] = [];
    if (focus === "all" || focus === "gates") {
      summary.push(`待我处理 ${counts.open_user_gates}`);
    }
    if (focus === "all" || focus === "todos") {
      summary.push(`重点与阻塞任务 ${counts.attention_todos}`);
    }
    elements = [triageText(`${label} · ${summary.join(" · ")}`)];
    if (missing.length > 0) {
      elements.unshift(triageText(`${missing.length} 个项目暂时读不到，以下为已读取的结果。`));
    } else if (quiet) {
      elements.push(triageText("全部正常，没有需要关注的事项。"));
    } else if (focus === "gates" && gates.length === 0) {
      elements.push(triageText("这个范围暂无待你处理的事项。"));
    } else if (focus === "todos" && todos.length === 0) {
      elements.push(triageText("这个范围暂无重点或阻塞任务。"));
    }
    if (progressUnavailable.length > 0) {
      elements.unshift(triageText(`${progressUnavailable.length} 个项目的近期进展暂未读全。`));
    }
  }

  for (const [title, rows, omitted] of [
    ["待我处理", gates, counts.omitted_user_gates],
    ["重点与阻塞任务", todos, counts.omitted_attention_todos],
    ["近期进展", progress, counts.omitted_recent_progress],
  ] as Array<[string, Record<string, unknown>[], number]>) {
    if (rows.length === 0) continue;
    elements.push({ tag: "hr" }, triageText(title));
    for (const item of rows) {
      const badge = item.status === "blocked" ? "阻塞" : item.priority;
      const itemLabel = [item.goal_id, badge].filter((p) => Boolean(p)).map(String).join(" · ");
      let text = compactPlainText(item.text ?? item.summary, 200);
      if (itemLabel && scope.length !== 1) {
        text = `${itemLabel}｜${text}`;
      } else if (badge) {
        text = `${String(badge)}｜${text}`;
      }
      elements.push(triageText(text));
    }
    if (omitted) {
      elements.push(triageText(`另有 ${omitted} 条。`));
    }
  }

  if (controls && controls.length > 0) {
    elements.push(triageButtons(controls));
  }
  const tone =
    missing.length > 0 || progressUnavailable.length > 0 || gates.length > 0
      ? "orange"
      : quiet
        ? "green"
        : "blue";
  return triageCard(FOCUS_TITLES[focus], elements, tone);
}

// ---------------------------------------------------------------------------
// team_plan.py (Canonical team.plan review/result Card 2.0)
// ---------------------------------------------------------------------------

function escapeTeamPlanCardText(value: unknown): string {
  const escaped = String(value ?? "")
    .trim()
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#x27;");
  const map: Record<string, string> = {
    "*": "&#42;",
    "~": "&#126;",
    "[": "&#91;",
    "]": "&#93;",
    "(": "&#40;",
    ")": "&#41;",
    "#": "&#35;",
    "_": "&#95;",
  };
  return escaped.replace(/[*~\[\]()#_]/g, (ch) => map[ch] ?? ch);
}

function teamPlanFieldLabel(key: unknown): string {
  const token = String(key ?? "");
  const labels: Record<string, string> = {
    goal: "Goal",
    objective: "目标",
    lane_gaps: "待补齐 lane",
    quota_envelope: "配额边界",
    stop_condition: "停止条件",
  };
  if (token.startsWith("lane_") && /^\d+$/.test(token.slice(5))) {
    return `Lane ${token.slice(5)}`;
  }
  return labels[token] ?? token;
}

export function buildTeamPlanReviewCardFromFrame(
  frame: Record<string, unknown>,
  audienceId: string,
): Record<string, unknown> {
  if (frame.kind !== "confirmation") {
    throw actionConflictError("team plan is not awaiting confirmation");
  }
  const fields = frame.fields;
  if (!Array.isArray(fields) || !fields.every((f) => isPlainRecord(f))) {
    throw valueError("team plan review fields are unavailable");
  }
  const fieldMarkdown = (fields as Record<string, unknown>[])
    .map((f) => `**${escapeTeamPlanCardText(teamPlanFieldLabel(f.key))}**\n${escapeTeamPlanCardText(f.value)}`)
    .join("\n");
  const actionBase = {
    schema_version: TEAM_PLAN_CARD_ACTION_SCHEMA_VERSION,
    proposal_id: String(frame.proposalId ?? ""),
    state_fingerprint: String(frame.stateFingerprint ?? ""),
    audience_id: audienceId,
  };
  return {
    schema: "2.0",
    config: {
      update_multi: true,
      width_mode: "default",
      enable_forward: false,
      summary: { content: "LoopX 团队计划待确认" },
    },
    header: {
      title: { tag: "plain_text", content: "团队计划待确认" },
      subtitle: { tag: "plain_text", content: "仅预览；确认前不会创建 lane Todo" },
      template: "orange",
      icon: { tag: "standard_icon", token: "approval_colorful" },
      text_tag_list: [
        { tag: "text_tag", text: { tag: "plain_text", content: "待确认" }, color: "orange" },
      ],
    },
    body: {
      direction: "vertical",
      padding: "12px 12px 20px 12px",
      vertical_spacing: "12px",
      elements: [
        { tag: "markdown", content: `**计划范围**\n${escapeTeamPlanCardText(frame.focus)}` },
        {
          tag: "column_set",
          flex_mode: "none",
          columns: [
            {
              tag: "column",
              width: "weighted",
              weight: 1,
              background_style: "grey-50",
              padding: "12px",
              elements: [{ tag: "markdown", content: fieldMarkdown }],
            },
          ],
        },
        {
          tag: "markdown",
          content:
            "**确认边界**\n确认后仅为每条就绪 lane 创建首个有界 Todo；当前 proposal 之外不授予任何写权限。",
        },
        {
          tag: "column_set",
          flex_mode: "bisect",
          horizontal_spacing: "12px",
          columns: [
            {
              tag: "column",
              elements: [
                {
                  tag: "button",
                  text: { tag: "plain_text", content: "确认团队计划" },
                  type: "primary_filled",
                  width: "fill",
                  behaviors: [{ type: "callback", value: { ...actionBase, decision: "confirm" } }],
                  confirm: {
                    title: { tag: "plain_text", content: "确认这个精确计划？" },
                    text: {
                      tag: "plain_text",
                      content: "提交后只应用卡片中的当前 proposal；计划或 Goal 状态变化会要求重新确认。",
                    },
                  },
                },
              ],
            },
            {
              tag: "column",
              elements: [
                {
                  tag: "button",
                  text: { tag: "plain_text", content: "拒绝" },
                  type: "danger",
                  width: "fill",
                  behaviors: [{ type: "callback", value: { ...actionBase, decision: "reject" } }],
                },
              ],
            },
          ],
        },
      ],
    },
  };
}

export function buildTeamPlanResultCardFromFrame(
  frame: Record<string, unknown>,
): Record<string, unknown> {
  const kind = String(frame.kind ?? "");
  if (kind !== "pending" && kind !== "result") {
    throw actionConflictError("team plan result is not available");
  }
  const resultKind = String(frame.resultKind ?? "pending");
  const labels: Record<string, [string, string]> = {
    pending: ["正在应用", "blue"],
    applied: ["已应用", "green"],
    rejected: ["已拒绝", "red"],
    stale: ["需要重新确认", "orange"],
    failed: ["应用失败", "red"],
    inactive: ["已失效", "grey"],
  };
  const [label, template] = labels[resultKind] ?? labels.inactive;
  return {
    schema: "2.0",
    config: {
      update_multi: true,
      width_mode: "default",
      enable_forward: false,
      summary: { content: `LoopX 团队计划 · ${label}` },
    },
    header: {
      title: { tag: "plain_text", content: "团队计划" },
      subtitle: { tag: "plain_text", content: String(frame.focus ?? "") },
      template,
      icon: { tag: "standard_icon", token: "approval_colorful" },
      text_tag_list: [
        { tag: "text_tag", text: { tag: "plain_text", content: label }, color: template },
      ],
    },
    body: {
      direction: "vertical",
      padding: "12px",
      elements: [
        {
          tag: "markdown",
          content: `**${escapeTeamPlanCardText(label)}**\n${escapeTeamPlanCardText(frame.resultSummary ?? resultKind)}`,
        },
      ],
    },
  };
}

export function cardTemplatesRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "compact_markdown":
      return compactMarkdown(
        payload.text,
        typeof payload.maxChars === "number" ? payload.maxChars : DEFAULT_MAX_MARKDOWN_CHARS,
        typeof payload.suffix === "string" ? payload.suffix : DEFAULT_TRUNCATION_SUFFIX,
      );
    case "compact_plain_text":
      return compactPlainText(
        payload.text,
        typeof payload.maxChars === "number" ? payload.maxChars : DEFAULT_TITLE_MAX_CHARS,
      );
    case "build_markdown_reply_card":
      return buildLarkMarkdownReplyCard({
        markdown: payload.markdown,
        title: typeof payload.title === "string" ? payload.title : "LoopX result",
        template: typeof payload.template === "string" ? payload.template : "blue",
        footer: typeof payload.footer === "string" ? payload.footer : null,
        maxMarkdownChars:
          typeof payload.maxMarkdownChars === "number"
            ? payload.maxMarkdownChars
            : DEFAULT_MAX_MARKDOWN_CHARS,
      });
    case "extract_reply_message_id":
      return extractReplyMessageId(
        payload.output,
        typeof payload.parentMessageId === "string" ? payload.parentMessageId : null,
      );
    case "sanitize_lark_md":
      return sanitizeLarkMdText(payload.text);
    case "list_presets":
      return listPresetCardTemplates(payload.includeExamples === true);
    case "get_preset":
      return getPresetCardTemplate(String(payload.templateId ?? ""));
    case "render_preset":
      return renderPresetCardTemplate(String(payload.templateId ?? ""), payload.payload);
    case "triage_without_buttons":
      return stewardTriageWithoutButtons(
        isPlainRecord(payload.card) ? payload.card : {},
        payload.queryResult === true,
      );
    case "triage_card":
      return renderTriageCard(payload);
    case "team_plan_review_card":
      return buildTeamPlanReviewCardFromFrame(
        isPlainRecord(payload.frame) ? payload.frame : {},
        String(payload.audienceId ?? ""),
      );
    case "team_plan_result_card":
      return buildTeamPlanResultCardFromFrame(isPlainRecord(payload.frame) ? payload.frame : {});
    default:
      throw valueError(`unsupported card_templates operation: ${op}`);
  }
}
