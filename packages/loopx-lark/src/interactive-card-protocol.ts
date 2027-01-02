import { createHash } from "node:crypto";
import {
  type AdaptiveActionOption, type FeishuCardLevel, type FeishuCardPayload, type RenderedFeishuCard,
  adaptiveActionButtons, buttonRow, callbackButton, clipCardTitle, clipMarkdownSafe, clipRunes,
  collapsiblePanel, finalizeCard, fitsFeishuCardBudget, hrElement, makeCard, maskFeishuEmails,
  maskFeishuSecrets, mdElement, metricColumnSet, noteElement, oneLine, openUrlButton,
  renderMarkdownElements, safeHttpUrl,
} from "./card-kit.ts";

export interface LarkPermissionOption { optionId: string; name: string; kind: string; }
export type LarkApprovalDecision = { optionId: string } | { cancelled: true };
export interface LarkQuestionOption { value: string; label: string; description?: string; }
export interface LarkUserQuestion {
  id: string; question: string; header?: string; options: LarkQuestionOption[];
  multiple?: boolean; freeText?: boolean; schemaType?: "string" | "array" | "boolean";
  customFieldId?: string; required?: boolean;
}
export type LarkInputSubmission = { answers: Record<string, string[]> } | { cancelled: true };

export interface CardActionEvent {
  eventId: string; operatorId: string; messageId: string; chatId: string; token: string;
  actionTag: string; actionName: string; actionValue: Record<string, unknown>;
  formValue: Record<string, unknown>; inputValue: string; option: string; options: string[]; actionId: string;
}

const MESSAGE_ID_RE = /^om_[\w-]+$/;
const SENSITIVE_KEY_RE = /(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key|access[_-]?key)/i;
const REDACTED = "[redacted]";
// Feishu select_static / multi_select_static render at most 20 options.
const MAX_SELECT_OPTIONS = 20;

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, any>) : {};

function parseJsonObject(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw !== "string" || !raw.trim()) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export function mergeLarkQuestionCompanions(questions: readonly LarkUserQuestion[], pending = false): LarkUserQuestion[] {
  const result: LarkUserQuestion[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i]!;
    const companion = questions[i + 1];
    if (
      (!pending || q.required === false)
      && !q.schemaType
      && !q.customFieldId
      && q.options.length > 0
      && companion?.id === `${q.id}_custom`
      && companion.options.length === 0
      && companion.freeText
      && companion.required === false
    ) {
      result.push({ ...q, freeText: true, customFieldId: companion.id });
      i++;
    } else {
      result.push(q);
    }
  }
  return result;
}

export function larkQuestionAnswerValues(
  question: LarkUserQuestion,
  selected: readonly string[],
  text: string,
): Record<string, string[]> {
  if (question.customFieldId) {
    return {
      ...(selected.length && (question.multiple || !text) ? { [question.id]: [...selected] } : {}),
      ...(text ? { [question.customFieldId]: [text] } : {}),
    };
  }
  return { [question.id]: text ? (question.multiple ? [...selected, text] : [text]) : [...selected] };
}

const maskToolText = (value: string, max: number): string => clipRunes(maskFeishuSecrets(maskFeishuEmails(value)), max);

export function redactToolParams(toolCall: Record<string, unknown> | undefined): string {
  if (!toolCall || typeof toolCall !== "object") return "";
  const sanitize = (value: unknown, depth: number): unknown => {
    if (depth > 4) return "…";
    if (typeof value === "string") return maskToolText(value, 600);
    if (Array.isArray(value)) return value.slice(0, 10).map((item) => sanitize(item, depth + 1));
    if (value && typeof value === "object") {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 16)) {
        out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : sanitize(v, depth + 1);
      }
      return out;
    }
    return value;
  };
  const rawInput = toolCall.rawInput && typeof toolCall.rawInput === "object" ? (toolCall.rawInput as Record<string, unknown>) : toolCall;
  for (const [field, cap] of [["command", 1_200], ["cmd", 1_200], ["path", 600], ["file_path", 600]] as const) {
    const val = rawInput[field];
    if (typeof val === "string" && val.trim()) return maskToolText(val.trim(), cap);
  }
  const cleaned = sanitize(rawInput, 0);
  if (!cleaned || typeof cleaned !== "object" || Object.keys(cleaned as Record<string, unknown>).length === 0) return "";
  try { return clipRunes(JSON.stringify(cleaned, null, 2), 1_200); } catch { return ""; }
}

/** Body-text caps tried, largest first, when an interactive card must shrink its body only. */
const INTERACTIVE_BODY_CAPS: number[] = [3_000, 2_000, 1_200, 800, 500, 300, 200, 120, 80, 48];

/**
 * Strips the code-fence wrapper (and the "查看命令与参数详情：" label line) from a
 * fenced summary body so a tight budget can fall back to a compact plain-text
 * snippet of the actual command/summary text instead of an empty or
 * wrapper-only code block. Non-fenced text passes through unchanged.
 */
function stripFenceWrapper(text: string): string {
  const withoutFences = text.replace(/```/g, '');
  const firstLineEnd = withoutFences.indexOf('\n');
  const firstLine = firstLineEnd < 0 ? withoutFences : withoutFences.slice(0, firstLineEnd);
  const rest = firstLineEnd < 0 ? '' : withoutFences.slice(firstLineEnd + 1);
  // A leading "label：" line only is wrapper — drop it when the real content follows.
  const labelOnly = /^[^:\n]{1,40}：\s*$/;
  const body = labelOnly.test(firstLine) ? rest : withoutFences;
  return body.trim();
}

/**
 * Whether an action element carries an open-in-LoopX link or cancel callback. These
 * stay ahead of bulk choice buttons when a minimal fallback must choose what fits.
 */
function isLinkOrCancelAction(element: Record<string, unknown>): boolean {
  const pending: unknown[] = [element];
  while (pending.length > 0) {
    const current = pending.pop();
    if (Array.isArray(current)) {
      for (const item of current) pending.push(item);
      continue;
    }
    if (!current || typeof current !== "object") continue;
    const record = current as Record<string, unknown>;
    if (record.type === "open_url") return true;
    if (Array.isArray(record.behaviors)) pending.push(record.behaviors);
    if (Array.isArray(record.elements)) pending.push(record.elements);
    if (Array.isArray(record.columns)) pending.push(record.columns);
    const value = record.value;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      const callback = value as Record<string, unknown>;
      if (callback.a === "input_cancel") return true;
      if (callback.a === "approval" && callback.opt === "__cancel__") return true;
    }
  }
  return false;
}

/**
 * Last-resort body degradation for INTERACTIVE cards (input / approval / choice).
 *
 * The body text shrinks through progressively shorter single Markdown blocks while
 * `leadElements` and `actionElements` — every choice / approval / cancel button, form and
 * their exact callback values — are copied into every candidate. A budget fallback can
 * therefore never drop the user's ability to answer, and the result is guaranteed to stay
 * within Feishu Card 2.0's byte and component budget even on extreme inputs: only the body
 * text is ever truncated, never a button.
 */
function degradeBodyKeepingActions(
  title: string,
  level: FeishuCardLevel,
  tag: string,
  summary: string,
  leadElements: Array<Record<string, unknown>>,
  bodyText: string,
  actionElements: Array<Record<string, unknown>>,
  opts: { subtitle?: string } = {},
): { card: FeishuCardPayload; tier: 2 | 3 } {
  const header = { tag, summary, ...(opts.subtitle ? { subtitle: opts.subtitle } : {}) };
  // When the body is a fenced summary, clipping the wrapper text alone drops the
  // command (the label line fits every cap while the fenced content is lost), so
  // degrade the INNER text and render it as a compact plain snippet at tight tiers.
  // Non-fenced bodies pass through unchanged — their first line is content, not a label.
  const fenced = /```/.test(bodyText);
  const innerBody = fenced ? stripFenceWrapper(bodyText) : bodyText;
  const build = (body: string, maxChars: number): FeishuCardPayload => {
    const clipped = clipMarkdownSafe(body, maxChars, '\n…');
    return makeCard(title, level, [
      ...leadElements,
      ...(clipped ? [mdElement(clipped)] : []),
      ...actionElements,
    ], header);
  };
  for (let i = 0; i < INTERACTIVE_BODY_CAPS.length; i += 1) {
    const cap = INTERACTIVE_BODY_CAPS[i];
    if (!fenced) {
      const candidate = build(bodyText, cap);
      if (fitsFeishuCardBudget(candidate)) {
        return { card: candidate, tier: cap >= 800 ? 2 : 3 };
      }
    } else {
      // A fenced body clipped below its own fence length keeps only the label line
      // (the code block moves to the split tail) — that candidate "fits" precisely
      // because it dropped the command, so it must never win. Accept the fenced
      // rendering only while clipping keeps the fence (or the body was never
      // clipped); tighter tiers fall through to the plain inner-text snippet.
      const fencedClip = clipMarkdownSafe(bodyText, cap, '\n…');
      // The fenced rendering is acceptable only while clipping keeps BOTH fences AND
      // the text between them — a clip that keeps the fence pair but drops the content
      // (an empty code block) must never win, no matter how small it fits.
      const fencedInner = fencedClip.replace(/^```\n?/, '').replace(/\n?```\s*…?$/, '');
      const fencedKeepsContent = [...bodyText].length <= cap || (fencedClip.includes('```') && fencedInner.trim().length > 0);
      if (fencedKeepsContent) {
        const fencedCandidate = build(bodyText, cap);
        if (fitsFeishuCardBudget(fencedCandidate)) {
          return { card: fencedCandidate, tier: cap >= 800 ? 2 : 3 };
        }
      }
      // Tight budget: strip the fence wrapper + label and show a compact plain-text
      // snippet of the actual command/summary text — never an empty or wrapper-only
      // code block. clipMarkdownSafe can still leave a lone ``` pair when the inner
      // text itself starts with a fence, so strip again after clipping.
      const plainClip = stripFenceWrapper(clipMarkdownSafe(innerBody, cap, '\n…'));
      const plainCandidate = build(plainClip || innerBody, cap);
      if (fitsFeishuCardBudget(plainCandidate)) {
        return { card: plainCandidate, tier: cap >= 800 ? 2 : 3 };
      }
    }
  }
  // Extreme inputs: halve the single body block until the budget holds, then emit the
  // smallest body that fits — never a known-too-big card. Buttons never move.
  let maxChars = INTERACTIVE_BODY_CAPS[INTERACTIVE_BODY_CAPS.length - 1];
  for (; maxChars > 0; maxChars = Math.max(0, Math.floor(maxChars / 2))) {
    const plainAt = build(innerBody, maxChars);
    if (fitsFeishuCardBudget(plainAt)) return { card: plainAt, tier: 3 };
  }
  // Plain snippet down to 16 runes; if still over budget, omit the optional body
  // altogether (lead + actions only) before giving up — never silently drop a
  // short summary that still fits as plain text.
  for (const cap of [48, 24, 16]) {
    const snippet = build(innerBody, cap);
    if (fitsFeishuCardBudget(snippet)) return { card: snippet, tier: 3 };
  }
  const noBody = makeCard(title, level, [...leadElements, ...actionElements], header);
  if (fitsFeishuCardBudget(noBody)) return { card: noBody, tier: 3 };
  // Lead + actions alone can exceed the Card 2.0 budget (for example a form or an
  // approval with hundreds of options). Never return a known-oversize payload: fall
  // back to a bounded minimal card, greedily keeping compact action elements that fit
  // alongside it and prioritizing an open-in-LoopX link or cancel action so it is
  // never dropped by a crowd of choice buttons.
  const minimalNotice = mdElement('内容过长，请前往 LoopX 查看完整内容。');
  const compactActions = actionElements.filter(el => {
    if (el.tag === 'hr') return false;
    try {
      return JSON.stringify(el).length <= 2_048;
    } catch {
      return false;
    }
  });
  const priorityActions: Array<Record<string, unknown>> = [];
  const otherCompactActions: Array<Record<string, unknown>> = [];
  for (const element of compactActions) {
    if (isLinkOrCancelAction(element)) priorityActions.push(element);
    else otherCompactActions.push(element);
  }
  const keptActions: Array<Record<string, unknown>> = [];
  for (const action of [...priorityActions, ...otherCompactActions]) {
    const candidate = makeCard(title, level, [minimalNotice, ...keptActions, action], header);
    if (fitsFeishuCardBudget(candidate)) keptActions.push(action);
  }
  const fallbackCard = makeCard(title, level, [minimalNotice, ...keptActions], header);
  if (fitsFeishuCardBudget(fallbackCard)) return { card: fallbackCard, tier: 3 };
  return { card: makeCard(title, level, [minimalNotice], header), tier: 3 };
}

export interface ApprovalCardInput {
  approvalId: string;
  threadId: string;
  threadTitle: string;
  title: string;
  toolCall?: Record<string, unknown>;
  options: readonly LarkPermissionOption[];
  threadUrl?: string;
}

export function approvalOptionLabel(option: LarkPermissionOption): string {
  const kind = (option.kind || '').toLowerCase();
  const raw = oneLine(option.name || '');
  if (!raw || /^(?:allow(?:\s+(?:once|always))?|reject(?:\s+(?:once|always))?|deny)$/i.test(raw) || raw === option.optionId) {
    if (kind === 'allow_once') return '批准本次';
    if (kind === 'allow_always') return '允许同类';
    if (kind === 'reject_once') return '拒绝';
    if (kind === 'reject_always') return '始终拒绝';
  }
  return clipRunes(maskFeishuEmails(raw), 24);
}

function approvalButtonStyle(kind: string, index: number): 'primary_filled' | 'default' | 'danger' {
  const low = kind.toLowerCase();
  if (low.startsWith('reject')) return 'danger';
  if (low === 'allow_once' || (index === 0 && low.startsWith('allow'))) return 'primary_filled';
  return 'default';
}

/** Keep callback validation aligned with the choices actually offered on the card. */
export function approvalCardOptions(options: readonly LarkPermissionOption[]): LarkPermissionOption[] {
  return options.slice(0, 6);
}

/** Builds the orange interactive approval card with adaptive 1-click buttons and text-reply fallback hints. */
export function buildApprovalCard(input: ApprovalCardInput): RenderedFeishuCard {
  const title = `等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`;
  // A tool title can be the command itself, so it gets the same masking as the command summary.
  const actionTitle = maskToolText(oneLine(input.title || '待确认操作'), 140);
  const summary = redactToolParams(input.toolCall);
  // P2-3: leadElements stays strictly for the tool/meta header. The summary renders
  // ONLY in the body slot (collapsible panel for long summaries in the full card,
  // plain shrinkable markdown in degraded tiers) so degradation never duplicates it.
  const summaryBody = summary && oneLine(summary) !== actionTitle
    ? (summary.length > 400
        ? '查看命令与参数详情：\n```\n' + summary.replace(/```/g, "'''") + '\n```'
        : '```\n' + summary.replace(/```/g, "'''") + '\n```')
    : '';
  const leadElements: Array<Record<string, unknown>> = [
    mdElement(`**请求操作**：${actionTitle}`),
  ];

  const options = approvalCardOptions(input.options);
  const actionOptions: AdaptiveActionOption[] = options.length > 0
    ? options.map((opt, idx) => ({
        label: approvalOptionLabel(opt),
        value: { a: 'approval', id: input.approvalId, opt: opt.optionId },
        type: approvalButtonStyle(opt.kind, idx),
      }))
    : [{
        label: '取消',
        value: { a: 'approval', id: input.approvalId, opt: '__cancel__' },
        type: 'danger',
      }];
  const actionElements = [...adaptiveActionButtons(actionOptions)];

  const url = safeHttpUrl(input.threadUrl);
  if (url) {
    actionElements.push(hrElement());
    actionElements.push(openUrlButton('在 LoopX 中查看', url));
  }

  const optionGuide = options.length > 0
    ? options.map((opt, idx) => `${idx + 1}. ${approvalOptionLabel(opt)}`).join(' / ')
    : '';
  const note = noteElement(
    `也可直接引用此卡片回复：/approve（同意）、/deny（拒绝）${optionGuide ? `，或序号（${optionGuide}）` : ''}。`,
  );

  const card = makeCard(title, 'action', [
    ...leadElements,
    ...(summaryBody
      ? (summary.length > 400
          ? [collapsiblePanel('查看命令与参数详情', [mdElement(summaryBody)], false)]
          : [mdElement(summaryBody)])
      : []),
    ...actionElements,
    note,
  ], { tag: '待审批', summary: `等你批准：${actionTitle}` });
  if (fitsFeishuCardBudget(card)) {
    return finalizeCard(card, approvalFallbackLines(input, actionTitle, summary, optionGuide, url), 0);
  }

  // Degraded card when a huge command summary overflows 28 KB: the summary body shrinks
  // through single-Markdown blocks while every approval button (and its exact optionId) survives.
  const { card: degraded, tier } = degradeBodyKeepingActions(
    title,
    'action',
    '待审批',
    `等你批准：${actionTitle}`,
    leadElements,
    summaryBody,
    actionElements,
  );
  return finalizeCard(degraded, approvalFallbackLines(input, actionTitle, summary, optionGuide, url), tier);
}

function approvalFallbackLines(
  input: ApprovalCardInput,
  actionTitle: string,
  summary: string | undefined,
  optionGuide: string,
  url: string | null,
): string {
  const lines = [
    `[LoopX] 等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`,
    `请求操作：${actionTitle}`,
    ...(summary ? ['```', summary, '```'] : []),
    ...(optionGuide ? [`可选操作：${optionGuide}`] : []),
    '可直接引用此消息回复 /approve（同意）或 /deny（拒绝）。',
    ...(url ? [`打开：${url}`] : []),
  ];
  return lines.join('\n');
}

export interface ResolvedApprovalCardInput {
  threadTitle: string;
  title: string;
  outcome: 'approved' | 'denied' | 'cancelled' | 'web' | 'ended';
  chosenLabel?: string;
  threadUrl?: string;
}

/** Replaces a pending approval card with a settled non-interactive state (eliminating stale buttons). */
export function buildResolvedApprovalCard(input: ResolvedApprovalCardInput): RenderedFeishuCard {
  const title = `审批已处理 · ${clipCardTitle(input.threadTitle, '会话')}`;
  const actionTitle = maskToolText(oneLine(input.title || '待确认操作'), 140);
  const meta: Record<ResolvedApprovalCardInput['outcome'], { level: FeishuCardLevel; tag: string; text: string }> = {
    approved: { level: 'done', tag: '已批准', text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已批准继续执行' },
    denied: { level: 'neutral', tag: '已拒绝', text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已拒绝该操作' },
    cancelled: { level: 'neutral', tag: '已取消', text: '审批已取消' },
    web: { level: 'neutral', tag: '已在网页端处理', text: input.chosenLabel ? `已在网页端处理（${input.chosenLabel}）` : '已在网页端处理' },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，审批自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [
    metricColumnSet([
      { label: '请求操作', value: actionTitle },
      { label: '处理结果', value: state.text },
    ]),
  ];
  const url = safeHttpUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${actionTitle}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${actionTitle}`, 0);
}

/** Clip from the tail so labels that share a long prefix stay distinguishable. */
function tailClipRunes(text: string, max: number): string {
  if (max <= 0) return '';
  const runes = [...text];
  if (runes.length <= max) return text;
  if (max === 1) return '…';
  return '…' + runes.slice(-(max - 1)).join('');
}

/**
 * Visible option labels for one select at a given compression level. A level is
 * usable only when every option keeps a distinct visible label: conflicting
 * prefixes fall back to tail-preserving labels, and unresolvable conflicts mean
 * the caller must fall back to web completion instead of shipping an ambiguous
 * choice.
 */
function distinctOptionLabels(labels: readonly string[], maxRunes: number): string[] | null {
  const normalized = labels.map(label => oneLine(maskFeishuEmails(label)));
  const prefix = normalized.map(label => clipRunes(label, maxRunes));
  if (new Set(prefix).size === prefix.length) return prefix;
  const tail = normalized.map(label => tailClipRunes(label, maxRunes));
  const counts = new Map<string, number>();
  for (const label of prefix) counts.set(label, (counts.get(label) ?? 0) + 1);
  const hybrid = prefix.map((label, idx) => ((counts.get(label) ?? 0) === 1 ? label : tail[idx]));
  if (new Set(hybrid).size === hybrid.length) return hybrid;
  return null;
}

export interface InputCardInput {
  inputId: string;
  threadId: string;
  threadTitle: string;
  title: string;
  kind?: 'question' | 'plan';
  plan?: string;
  questions: readonly LarkUserQuestion[];
  threadUrl?: string;
  /** Why the last submission was rejected. The card stays answerable and says so where the answer was given. */
  error?: string;
}

/**
 * Builds the orange interactive question / plan card reusing LoopX's single-card companion
 * custom-field model (never duplicating a companion `*_custom` field into a second card).
 */
export function buildInputCard(input: InputCardInput): RenderedFeishuCard {
  const isPlan = input.kind === 'plan';
  const normalized = mergeLarkQuestionCompanions([...input.questions], true);
  const heading = isPlan ? '计划待确认' : '等你回答';
  const title = `${heading} · ${clipCardTitle(input.threadTitle, '会话')}`;
  const url = safeHttpUrl(input.threadUrl);
  const summary = `${heading}：${clipRunes(oneLine(normalized[0]?.question || input.title || '待回答'), 60)}`;

  // Lead elements: the rejection notice and question text. These stay in every candidate.
  const leadElements: Array<Record<string, unknown>> = [];
  if (input.error) {
    leadElements.push(mdElement(`<font color='red'>**提交未成功**：${clipRunes(oneLine(maskFeishuEmails(input.error)), 200)}</font>\n请补全后重新提交。`));
  }
  if (input.title && oneLine(input.title) !== oneLine(normalized[0]?.question ?? '')) {
    leadElements.push(mdElement(`**${clipRunes(oneLine(maskFeishuEmails(input.title)), 140)}**`));
  }
  if (normalized.some(q => q.options.length > MAX_SELECT_OPTIONS)) {
    leadElements.push(noteElement(`部分题目的选项超过 ${MAX_SELECT_OPTIONS} 项，卡片仅展示前 ${MAX_SELECT_OPTIONS} 项；完整选项请前往 LoopX 网页端选择。`));
  }

  const single = normalized.length === 1 ? normalized[0] : null;

  // Action elements: every choice / form / cancel button with its exact callback values.
  // These are NEVER dropped by a budget fallback — only body text may shrink.
  const actionElements: Array<Record<string, unknown>> = [];

  // Degradable body: the plan table / long question text.
  let bodyElements: Array<Record<string, unknown>> = [];
  let bodyFallbackText = '';
  let isForm = false;
  let formLabelsUnresolvable = false;
  const singleQuestionMd = single && !single.multiple && single.options.length > 0 && single.options.length <= 4
    ? `**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`
    : null;

  // Parameterized form renderer: question prompts, option descriptions (full card only),
  // select/input controls and the submit button. labelMaxRunes / promptMaxRunes shrink
  // display text under budget pressure while opt.value and callbacks stay exact.
  const buildFormElements = (opts: { includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }): Array<Record<string, unknown>> | null => {
    const elements: Array<Record<string, unknown>> = [];
    for (let qIdx = 0; qIdx < normalized.length; qIdx += 1) {
      const q = normalized[qIdx];
      // Clip the raw prompt before wrapping it in bold markers, leaving room for the
      // prefix and the two "**" pairs so a tight prompt cap never cuts off the closing "**".
      const promptPrefix = normalized.length > 1 ? `${qIdx + 1}. ` : '';
      const promptText = clipRunes(
        oneLine(maskFeishuEmails(q.question)),
        Math.max(0, opts.promptMaxRunes - promptPrefix.length - 4),
      );
      elements.push(mdElement(`**${promptPrefix}${promptText}**`));
      const offeredOptions = q.options.slice(0, MAX_SELECT_OPTIONS);
      const optionLabels = offeredOptions.length > 0
        ? distinctOptionLabels(offeredOptions.map(opt => opt.label), opts.labelMaxRunes)
        : [];
      if (optionLabels === null) return null;
      if (opts.includeDescriptions) {
        const descLines = offeredOptions
          .filter(opt => opt.description)
          .map(opt => `- ${clipRunes(oneLine(maskFeishuEmails(opt.label)), opts.labelMaxRunes)}：${clipRunes(oneLine(maskFeishuEmails(opt.description ?? '')), 80)}`)
          .join('\n');
        if (descLines) elements.push(mdElement(descLines));
      }
      if (offeredOptions.length > 0) {
        elements.push({
          tag: q.multiple ? 'multi_select_static' : 'select_static',
          name: `q_${qIdx}`,
          placeholder: { tag: 'plain_text', content: q.multiple ? '选择一项或多项' : '请选择一项' },
          width: 'fill',
          options: offeredOptions.map((opt, idx) => ({
            text: { tag: 'plain_text', content: optionLabels[idx] },
            value: opt.value,
          })),
        });
      }
      if (q.freeText || q.customFieldId || q.options.length === 0) {
        elements.push({
          tag: 'input',
          name: `c_${qIdx}`,
          placeholder: { tag: 'plain_text', content: q.options.length > 0 ? '或填写自定义回答（可选）' : '请输入回答…' },
          width: 'fill',
        });
      }
    }
    return elements;
  };

  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    if (singleQuestionMd) {
      bodyElements.push(mdElement(singleQuestionMd));
      bodyFallbackText += singleQuestionMd + '\n';
    }
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : '';
      bodyFallbackText += `${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}\n`;
    });

    const optActions: AdaptiveActionOption[] = single.options.map((opt, idx) => ({
      label: opt.label,
      description: opt.description,
      value: { a: 'input_opt', id: input.inputId, q: single.id, v: opt.value },
      type: idx === 0 ? 'primary_filled' : 'default',
    }));
    actionElements.push(...adaptiveActionButtons(optActions));

    if (single.freeText || single.customFieldId) {
      actionElements.push(hrElement());
      actionElements.push({
        tag: 'form',
        name: `input_custom_${input.inputId.slice(0, 8)}`,
        vertical_spacing: '8px',
        elements: [
          {
            tag: 'input',
            name: 'custom_text',
            placeholder: { tag: 'plain_text', content: '或输入自定义回答…' },
            width: 'fill',
          },
          {
            tag: 'button',
            name: 'submit_custom',
            text: { tag: 'plain_text', content: '提交自定义回答' },
            type: 'default',
            size: 'small',
            form_action_type: 'submit',
            value: { a: 'input_custom', id: input.inputId, q: single.id, cf: single.customFieldId ?? '' },
          },
        ],
      });
    }
  } else if (normalized.length > 0 && normalized.length <= 6) {
    // Form branch: every card here (multi-question, single multi-select, single >4
    // options, or free-text-only) renders one form with select/input + submit.
    // Question prompts live inside the form; select/input controls, submit and
    // cancel buttons and exact callback values are never dropped by any budget
    // fallback. Option descriptions render in the full card and drop first under
    // compaction, then option display labels / prompts shrink.
    isForm = true;

    const initialFormElements = buildFormElements({ includeDescriptions: true, labelMaxRunes: 60, promptMaxRunes: 240 });
    if (initialFormElements === null) {
      formLabelsUnresolvable = true;
    } else {
      actionElements.push({
        tag: 'form',
        name: `input_form_${input.inputId.slice(0, 8)}`,
        vertical_spacing: '8px',
        elements: [
          ...initialFormElements,
          {
            tag: 'button',
            name: 'submit_form',
            text: { tag: 'plain_text', content: '提交回答' },
            type: 'primary_filled',
            size: 'small',
            form_action_type: 'submit',
            value: { a: 'input_form', id: input.inputId },
          },
        ],
      });
    }
  } else {
    // More than 6 questions: the card cannot host a form for them all, so it lists the
    // questions and points at LoopX. The list is shrinkable body text, not an action surface.
    const notice = `共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。`;
    const questionList = normalized.map((q, qIdx) => {
      const prefix = `${qIdx + 1}. `;
      return `**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`;
    }).join('\n');
    bodyElements.push(mdElement(`${notice}\n\n${questionList}`));
    bodyFallbackText = `${notice}\n${questionList}\n`;
  }

  // Fallback hint text is a convenience note, not a decision surface: it may drop under degradation.
  const hint = single && !single.multiple && single.options.length > 0 && single.options.length <= 4
    ? '也可直接引用此卡片回复序号（如 1）或输入自定义文字。'
    : normalized.length > 0 && normalized.length <= 6
      ? (normalized.length === 1
        ? '也可直接引用此卡片回复序号（多选用逗号分隔，如 1,2）或自定义文字。'
        : `也可引用此卡片按行依次回复 ${normalized.length} 题答案（每行一题，可填序号或文字）。`)
      : '';

  const footerActions: Array<Record<string, unknown>> = [
    callbackButton('取消', { a: 'input_cancel', id: input.inputId }, 'default', 'default'),
  ];
  if (url) footerActions.push(openUrlButton('在 LoopX 中查看', url));
  const footer = buttonRow(footerActions);
  if (footer) {
    actionElements.push(hrElement());
    actionElements.push(footer);
  }

  // Full card attempt: plan (or question) body with native table adaptation + all actions.
  // P1-1: the plan table AND the question prompt / >6-question web notice both render.
  const planText = isPlan && input.plan?.trim() ? maskFeishuEmails(input.plan.trim()) : '';
  let fullBodyText = '';
  if (isPlan && planText) {
    fullBodyText = clipMarkdownSafe(planText, 3_000, '\n…（计划已截断）') + '\n';
  }
  fullBodyText += bodyFallbackText;

  if (formLabelsUnresolvable) {
    // Every compression level leaves confusable option labels, so never ship a
    // form whose visible choices collapse into one; point at web completion and
    // keep the cancel / open actions.
    const planSnippet = planText ? clipMarkdownSafe(planText, 800, '\n…') : '';
    const webFallback = makeCard(title, 'action', [
      ...leadElements,
      ...(planSnippet ? [mdElement(planSnippet)] : []),
      mdElement('选项标签无法区分，请前往 LoopX 网页端完成提交。'),
      ...actionElements,
    ], { tag: '待回答', summary });
    return finalizeCard(webFallback, inputFallbackLines(input, title, planText, single, normalized, url, hint), 3);
  }

  const buildCard = (bodyEls: Array<Record<string, unknown>>): FeishuCardPayload =>
    makeCard(title, 'action', [
      ...leadElements,
      ...bodyEls,
      ...(bodyEls.length > 0 ? [hrElement()] : []),
      ...actionElements,
      ...(hint ? [noteElement(hint)] : []),
    ], { tag: '待回答', summary });

  const fullCardBody: Array<Record<string, unknown>> = [];
  if (isPlan && planText) fullCardBody.push(...renderMarkdownElements(clipMarkdownSafe(planText, 3_000, '\n…（计划已截断）')));
  fullCardBody.push(...bodyElements);
  const fullCard = buildCard(fullCardBody);
  if (fitsFeishuCardBudget(fullCard)) {
    return finalizeCard(fullCard, inputFallbackLines(input, title, planText, single, normalized, url, hint), 0);
  }

  // Fallback 1: body as ONE plain Markdown element (tables collapse, elements shrink),
  // actions still intact. Re-check byte + element budget with the buttons present.
  const singleMdBody = [fullBodyText, hint].filter(Boolean).join('\n');
  const plainBodyCard = makeCard(title, 'action', [
    ...leadElements,
    mdElement(singleMdBody),
    ...actionElements,
  ], { tag: '待回答', summary });
  if (fitsFeishuCardBudget(plainBodyCard)) {
    return finalizeCard(plainBodyCard, inputFallbackLines(input, title, planText, single, normalized, url, hint), 1);
  }

  // Fallback 2 (form branch): the form's select/input controls and submit button are
  // unshrinkable, so compact the form ITSELF through a parameterized ladder:
  // (a) drop option descriptions, (b) shrink option display labels 60 -> 36 -> 20
  // -> 12 -> 8 -> 4 and question prompts, never mutating opt.value and never
  // dropping submit_form / input_cancel. P1-2: the plan never vanishes either —
  // a visible plan snippet shrinks alongside the form.
  if (isForm) {
    // Wrap the compacted form controls + submit button in the same form container the
    // full card uses, so degraded tiers stay answerable (submit_form never dropped).
    const formCard = (planMd: string, formOpts: { includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }): FeishuCardPayload | null => {
      const formElements = buildFormElements(formOpts);
      if (formElements === null) return null;
      return makeCard(title, 'action', [
        ...leadElements,
        ...(planMd ? [mdElement(planMd)] : []),
        {
          tag: 'form',
          name: `input_form_${input.inputId.slice(0, 8)}`,
          vertical_spacing: '8px',
          elements: [
            ...formElements,
            {
              tag: 'button',
              name: 'submit_form',
              text: { tag: 'plain_text', content: '提交回答' },
              type: 'primary_filled',
              size: 'small',
              form_action_type: 'submit',
              value: { a: 'input_form', id: input.inputId },
            },
          ],
        },
        // The footer actions (cancel / open-in-LoopX) are part of every other tier;
        // degraded form tiers must keep them answerable too.
        ...actionElements.filter(el => el.tag !== 'form'),
      ], { tag: '待回答', summary });
    };
    const planSnippet = (maxRunes: number): string =>
      clipMarkdownSafe(planText || '', maxRunes, '\n…');
    const ladder: Array<{ includeDescriptions: boolean; labelMaxRunes: number; promptMaxRunes: number }> = [
      { includeDescriptions: false, labelMaxRunes: 60, promptMaxRunes: 240 },
      { includeDescriptions: false, labelMaxRunes: 36, promptMaxRunes: 160 },
      { includeDescriptions: false, labelMaxRunes: 20, promptMaxRunes: 120 },
      { includeDescriptions: false, labelMaxRunes: 12, promptMaxRunes: 80 },
      { includeDescriptions: false, labelMaxRunes: 8, promptMaxRunes: 60 },
      { includeDescriptions: false, labelMaxRunes: 4, promptMaxRunes: 40 },
    ];
    const planCaps = [1_500, 800, 400, 200, 80];
    for (let i = 0; i < ladder.length; i += 1) {
      const planMax = i < planCaps.length ? planCaps[i] : 80;
      const candidate = formCard(planSnippet(planMax), ladder[i]);
      if (candidate !== null && fitsFeishuCardBudget(candidate)) {
        return finalizeCard(candidate, inputFallbackLines(input, title, planText, single, normalized, url, hint), 2);
      }
    }
    // Last resort: bare form with the smallest plan snippet.
    const bare = formCard(planSnippet(80), { includeDescriptions: false, labelMaxRunes: 4, promptMaxRunes: 40 });
    if (bare !== null && fitsFeishuCardBudget(bare)) {
      return finalizeCard(bare, inputFallbackLines(input, title, planText, single, normalized, url, hint), 3);
    }
    // No distinguishable form fits: fall back to web completion with the
    // cancel / open actions intact instead of shipping ambiguous choices.
    const planTail = planSnippet(80);
    const webFallback = makeCard(title, 'action', [
      ...leadElements,
      ...(planTail ? [mdElement(planTail)] : []),
      mdElement('卡片内容超出飞书展示限制，请前往 LoopX 网页端完成提交。'),
      ...actionElements.filter(el => el.tag !== 'form'),
    ], { tag: '待回答', summary });
    return finalizeCard(webFallback, inputFallbackLines(input, title, planText, single, normalized, url, hint), 3);
  }

  // Fallback 3: shrink the single body block through caps while actions stay pinned.
  const { card: degraded, tier } = degradeBodyKeepingActions(
    title,
    'action',
    '待回答',
    summary,
    leadElements,
    singleMdBody,
    actionElements,
  );
  return finalizeCard(degraded, inputFallbackLines(input, title, planText, single, normalized, url, hint), tier);
}

function inputFallbackLines(
  input: InputCardInput,
  title: string,
  planText: string,
  single: LarkUserQuestion | null,
  normalized: LarkUserQuestion[],
  url: string | null,
  hint: string,
): string {
  const lines: string[] = [`[LoopX] ${title}`];
  if (planText.trim()) {
    lines.push(clipMarkdownSafe(planText, 2_000, '\n…'));
  }
  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    lines.push(`**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`);
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : '';
      lines.push(`${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}`);
    });
  } else {
    for (const q of normalized) {
      const prefix = normalized.length > 1 ? `${normalized.indexOf(q) + 1}. ` : '';
      lines.push(`**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`);
      q.options.forEach((opt, optIdx) => {
        const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 80)}` : '';
        lines.push(`  ${optIdx + 1}) ${clipRunes(oneLine(maskFeishuEmails(opt.label)), 60)}${desc}`);
      });
    }
  }
  if (hint) lines.push(hint);
  if (url) lines.push(`打开：${url}`);
  return lines.join('\n');
}

export interface ResolvedInputCardInput {
  threadTitle: string;
  title: string;
  outcome: 'answered' | 'cancelled' | 'web' | 'ended';
  answerSummary?: string;
  threadUrl?: string;
}

/** Replaces a pending input card with a settled non-interactive state. */
export function buildResolvedInputCard(input: ResolvedInputCardInput): RenderedFeishuCard {
  const title = `提问已处理 · ${clipCardTitle(input.threadTitle, '会话')}`;
  const topic = clipRunes(oneLine(maskFeishuEmails(input.title || '待回答问题')), 140);
  const meta: Record<ResolvedInputCardInput['outcome'], { level: FeishuCardLevel; tag: string; text: string }> = {
    answered: { level: 'done', tag: '已回答', text: input.answerSummary ? `已提交：${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 240)}` : '已提交回答' },
    cancelled: { level: 'neutral', tag: '已取消', text: '已取消回答' },
    web: { level: 'neutral', tag: '已在网页端处理', text: input.answerSummary ? `已在网页端处理（${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 160)}）` : '已在网页端处理' },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，提问自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [
    metricColumnSet([
      { label: '问题', value: topic },
      { label: '结果', value: state.text },
    ]),
  ];
  const url = safeHttpUrl(input.threadUrl);
  if (url) {
    elements.push(hrElement());
    elements.push(openUrlButton('在 LoopX 中查看', url));
  }
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${topic}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${topic}`, 0);
}

export function cardActionOf(line: unknown): CardActionEvent | null {
  const row = asRecord(line);
  const header = asRecord(row.header);
  if ((row.type ?? header.event_type) !== "card.action.trigger") return null;

  const ev = asRecord(row.event);
  const hasRaw = Object.keys(ev).length > 0;
  const operatorId = hasRaw ? String(asRecord(ev.operator).open_id ?? "") : String(row.operator_id ?? "");
  const messageId = hasRaw ? String(asRecord(ev.context).open_message_id ?? "") : String(row.message_id ?? "");
  const chatId = hasRaw ? String(asRecord(ev.context).open_chat_id ?? "") : String(row.chat_id ?? "");
  if (!MESSAGE_ID_RE.test(messageId) || !operatorId) return null;

  const rawAction = hasRaw ? asRecord(ev.action) : row;
  const actionTag = String(hasRaw ? (rawAction.tag ?? "") : (row.action_tag ?? ""));
  const actionName = String(hasRaw ? (rawAction.name ?? "") : (row.action_name ?? ""));
  const actionValue = parseJsonObject(hasRaw ? rawAction.value : row.action_value);
  const formValue = parseJsonObject(hasRaw ? rawAction.form_value : row.form_value);
  const rawInputVal = hasRaw ? rawAction.input_value : row.input_value;
  const inputValue = typeof rawInputVal === "string" ? rawInputVal : "";
  const option = typeof rawAction.option === "string" ? rawAction.option : "";
  const optionsRaw = rawAction.options;
  const options = Array.isArray(optionsRaw)
    ? optionsRaw.map(String).filter(Boolean)
    : typeof optionsRaw === "string" && optionsRaw.trim()
      ? optionsRaw.split(",").map((s) => s.trim()).filter(Boolean)
      : [];
  const token = String(hasRaw ? (ev.token ?? "") : (row.token ?? ""));
  const eventId = String(header.event_id ?? row.event_id ?? "");
  const actionId = createHash("sha1")
    .update(JSON.stringify({ actionTag, actionName, actionValue, formValue, inputValue, option, options }))
    .digest("hex")
    .slice(0, 16);
  return { eventId, operatorId, messageId, chatId, token, actionTag, actionName, actionValue, formValue, inputValue, option, options, actionId };
}

export function matchApprovalTextReply(
  text: string,
  options: readonly LarkPermissionOption[],
  explicitQuoted: boolean,
): { decision: LarkApprovalDecision; label: string; outcome: "approved" | "denied" | "cancelled" } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith("／") ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  const findKind = (...kinds: string[]) => options.find((opt) => kinds.includes((opt.kind || "").toLowerCase()));

  if (/^\/?(?:deny|reject|拒绝)$/.test(normalized) || (explicitQuoted && /^(?:不同意|取消|no|n|0)$/.test(normalized)) || normalized === "0") {
    const reject = findKind("reject_once", "reject_always");
    return reject ? { decision: { optionId: reject.optionId }, label: approvalOptionLabel(reject), outcome: "denied" } : { decision: { cancelled: true }, label: "拒绝", outcome: "denied" };
  }
  if (/^\/?(?:approve|allow)\s+always$/.test(normalized) || /^(?:允许同类|始终允许|总是允许|always)$/.test(normalized)) {
    const always = findKind("allow_always") ?? findKind("allow_once");
    if (always) return { decision: { optionId: always.optionId }, label: approvalOptionLabel(always), outcome: "approved" };
  }
  if (/^\/?(?:approve|allow|同意|批准)$/.test(normalized) || /^(?:同意|批准|允许|批准本次)$/.test(normalized) || (explicitQuoted && /^(?:ok|yes|y)$/.test(normalized))) {
    const allow = findKind("allow_once") ?? findKind("allow_always") ?? options[0];
    if (allow) return { decision: { optionId: allow.optionId }, label: approvalOptionLabel(allow), outcome: "approved" };
  }
  const circledDigits = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳";
  const numericText = (() => {
    let candidate = normalized.replace(/^选\s*/, "").replace(/[.、:：)）．]+$/, "").trim();
    if (candidate.length === 1) {
      const circled = circledDigits.indexOf(candidate);
      if (circled >= 0) candidate = String(circled + 1);
    }
    return candidate;
  })();
  if (/^\d+$/.test(numericText)) {
    const idx = Number(numericText) - 1;
    if (idx >= 0 && idx < options.length) {
      const opt = options[idx]!;
      return { decision: { optionId: opt.optionId }, label: approvalOptionLabel(opt), outcome: (opt.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved" };
    }
  }
  const ordinalLabel = /^选?\s*(\d+)\s*[.、:：)）．-]?\s+(.+)$/.exec(normalized);
  if (ordinalLabel) {
    const idx = Number(ordinalLabel[1]) - 1;
    const rest = ordinalLabel[2].trim();
    if (idx >= 0 && idx < options.length) {
      const opt = options[idx]!;
      const visible = approvalOptionLabel(opt).trim().toLowerCase();
      if (visible === rest || (opt.name || "").trim().toLowerCase() === rest || opt.optionId.toLowerCase() === rest) {
        return { decision: { optionId: opt.optionId }, label: approvalOptionLabel(opt), outcome: (opt.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved" };
      }
    }
  }
  if (explicitQuoted) {
    const exact = options.find(
      (opt) => approvalOptionLabel(opt).toLowerCase() === normalized || (opt.name || "").trim().toLowerCase() === normalized || opt.optionId.toLowerCase() === normalized,
    );
    if (exact) {
      return { decision: { optionId: exact.optionId }, label: approvalOptionLabel(exact), outcome: (exact.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved" };
    }
  }
  return null;
}

export function matchSingleQuestionTextReply(
  q: LarkUserQuestion,
  rawText: string,
  allowFreeText: boolean,
): { selected: string[]; custom?: string; summary: string } | { error: string } | null {
  const text = rawText.trim();
  if (!text) return null;
  const circledDigits = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳";
  const normalizeToken = (rawToken: string): string => {
    let candidate = rawToken.trim().replace(/^选\s*/, "").trim();
    if (candidate.length === 1) {
      const circled = circledDigits.indexOf(candidate);
      if (circled >= 0) candidate = String(circled + 1);
    }
    return candidate;
  };
  const resolveOrdinalOption = (rawToken: string) => {
    const normalized = normalizeToken(rawToken);
    const numeric = normalized.replace(/[.、:：)）．]+$/, "").trim();
    if (!/^\d+$/.test(numeric)) return null;
    const idx = Number(numeric) - 1;
    return idx >= 0 && idx < q.options.length ? q.options[idx]! : null;
  };
  const findOption = (token: string) => {
    const raw = token.trim();
    if (!raw) return null;
    const t = normalizeToken(raw);
    // Explicit ordinals win over internal values that happen to look numeric.
    const ordinalOption = resolveOrdinalOption(raw);
    if (ordinalOption) return ordinalOption;
    const rawLow = raw.toLowerCase();
    const labelExact = q.options.find((opt) =>
      opt.label.trim().toLowerCase() === rawLow || opt.label.trim().toLowerCase() === t.toLowerCase()
    );
    if (labelExact) return labelExact;
    // Row-split cards show "1 label" / "选 1"; accept a leading ordinal when
    // the remaining text matches that option's label or value.
    const ordinal = /^(\d+)\s*[.、:：)）．-]?\s+(.+)$/.exec(t);
    if (ordinal) {
      const rest = ordinal[2].trim().toLowerCase();
      const idx = Number(ordinal[1]) - 1;
      if (idx >= 0 && idx < q.options.length) {
        const opt = q.options[idx]!;
        if (rest === opt.label.trim().toLowerCase() || rest === opt.value.trim().toLowerCase()) return opt;
      }
      // A copied "1. Label" whose ordinal and label disagree still names a
      // unique visible label; resolve that option instead of splitting it.
      const byLabel = q.options.find((opt) =>
        opt.label.trim().toLowerCase() === rest || opt.value.trim().toLowerCase() === rest
      );
      if (byLabel) return byLabel;
    }
    const low = t.toLowerCase();
    return q.options.find((opt) => opt.label.trim().toLowerCase() === low || opt.value.trim().toLowerCase() === low) ?? null;
  };
  if (q.options.length > 0) {
    if (q.multiple) {
      const tokens = text.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean);
      if (tokens.length >= 2) {
        const ordinalOpts = tokens.map(resolveOrdinalOption);
        if (ordinalOpts.every(Boolean)) {
          const opts = ordinalOpts as Array<{ value: string; label: string }>;
          return { selected: [...new Set(opts.map((o) => o.value))], summary: opts.map((o) => o.label).join("、") };
        }
      }
      const whole = findOption(text);
      if (whole) return { selected: [whole.value], summary: whole.label };
      const matched = tokens.map(findOption);
      if (tokens.length > 0 && matched.every(Boolean)) {
        const opts = matched as Array<{ value: string; label: string }>;
        return { selected: [...new Set(opts.map((o) => o.value))], summary: opts.map((o) => o.label).join("、") };
      }
    } else {
      const matched = findOption(text);
      if (matched) return { selected: [matched.value], summary: matched.label };
    }
  }
  if (allowFreeText && (q.freeText || q.customFieldId || q.options.length === 0)) return { selected: [], custom: text, summary: text };
  if (allowFreeText && q.options.length > 0) return { error: `未匹配到选项，请回复 1-${q.options.length} 之间的序号或选项名称。` };
  return null;
}

export function parseInputTextReply(
  text: string,
  questions: readonly LarkUserQuestion[],
  explicitQuoted: boolean,
): { answers: Record<string, string[]>; summary: string } | { cancelled: true } | { error: string } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith("／") ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  if (explicitQuoted && (normalized === "/cancel" || normalized === "取消")) return { cancelled: true };
  if (questions.length === 0) return null;

  if (questions.length === 1) {
    const q = questions[0]!;
    const res = matchSingleQuestionTextReply(q, trimmed, explicitQuoted || q.options.length === 0);
    if (!res || "error" in res) return res;
    const answers: Record<string, string[]> = {};
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) answers[q.customFieldId || q.id] = [res.custom];
    return { answers, summary: res.summary };
  }

  if (!explicitQuoted) return null;
  const lines = trimmed.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
  if (lines.length !== questions.length) {
    return { error: `共有 ${questions.length} 个问题，请按行回复 ${questions.length} 行答案（每行填序号或文字），或直接点击卡片提交。` };
  }
  const answers: Record<string, string[]> = {};
  const summaries: string[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i]!;
    const res = matchSingleQuestionTextReply(q, lines[i]!, true);
    if (!res || "error" in res) return { error: `第 ${i + 1} 题回答无效：${res && "error" in res ? res.error : "请检查格式"}` };
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) answers[q.customFieldId || q.id] = [res.custom];
    summaries.push(`${i + 1}. ${res.summary}`);
  }
  return { answers, summary: summaries.join("；") };
}

export function extractInputFormPicks(
  questions: readonly LarkUserQuestion[],
  form: Record<string, unknown>,
): Array<{ values: Record<string, string[]>; summary: string }> {
  return questions.map((question, idx) => {
    const rawSel = form[`q_${idx}`];
    const selected = Array.isArray(rawSel)
      ? rawSel.map(String).map((s) => s.trim()).filter(Boolean)
      : typeof rawSel === "string" && rawSel.trim()
        ? question.multiple
          ? rawSel.split(",").map((s) => s.trim()).filter(Boolean)
          : [rawSel.trim()]
        : [];
    const text = typeof form[`c_${idx}`] === "string" ? String(form[`c_${idx}`]).trim() : "";
    const values = larkQuestionAnswerValues(question, selected, text);
    const labels = Object.values(values).flat().map((value) => question.options.find((o) => o.value === value)?.label ?? value);
    return {
      values,
      summary: labels.length > 0 ? (questions.length > 1 ? `${idx + 1}. ${labels.join("、")}` : labels.join("、")) : "",
    };
  });
}

export type DecodedInteractiveCardIntent =
  | { kind: "approval"; approvalId: string; optionId: string }
  | { kind: "input_opt"; inputId: string; questionId: string; value: string }
  | { kind: "input_custom"; inputId: string; questionId: string; customFieldId: string; customText: string }
  | { kind: "input_form"; inputId: string; formValue: Record<string, unknown> }
  | { kind: "input_cancel"; inputId: string }
  | { kind: "other"; actionKind: string; actionValue: Record<string, unknown> };

export function decodeInteractiveCardIntent(
  action: CardActionEvent,
  lookupByMessageId?: (messageId: string) => { kind: "approval" | "input"; id: string } | undefined,
): DecodedInteractiveCardIntent {
  const value = action.actionValue;
  let kind = typeof value.a === "string" ? value.a : "";
  let targetId = typeof value.id === "string" ? value.id : "";

  if (!kind && action.messageId && lookupByMessageId) {
    const ref = lookupByMessageId(action.messageId);
    if (ref?.kind === "input" && (value.id === undefined || value.id === ref.id)) {
      targetId = ref.id;
      kind = action.actionName === "submit_custom" || "custom_text" in action.formValue ? "input_custom" : "input_form";
    }
  }
  if (kind === "approval" && targetId) return { kind: "approval", approvalId: targetId, optionId: typeof value.opt === "string" ? value.opt : "" };
  if (kind === "input_opt" && targetId) {
    return { kind: "input_opt", inputId: targetId, questionId: typeof value.q === "string" ? value.q : "", value: typeof value.v === "string" ? value.v : "" };
  }
  if (kind === "input_custom" && targetId) {
    return {
      kind: "input_custom",
      inputId: targetId,
      questionId: typeof value.q === "string" ? value.q : "",
      customFieldId: typeof value.cf === "string" ? value.cf : "",
      customText: String(action.formValue.custom_text ?? action.inputValue ?? "").trim(),
    };
  }
  if (kind === "input_form" && targetId) return { kind: "input_form", inputId: targetId, formValue: action.formValue };
  if (kind === "input_cancel" && targetId) return { kind: "input_cancel", inputId: targetId };
  return { kind: "other", actionKind: kind, actionValue: value };
}
