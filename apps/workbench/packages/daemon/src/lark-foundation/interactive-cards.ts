import { createHash } from 'node:crypto';
import {
  type FeishuCardLevel,
  type RenderedFeishuCard,
  buttonRow,
  callbackButton,
  clipCardTitle,
  clipMarkdownSafe,
  clipRunes,
  finalizeCard,
  fitsFeishuCardBudget,
  makeCard,
  maskFeishuEmails,
  maskFeishuSecrets,
  mdElement,
  noteElement,
  oneLine,
  openUrlButton,
  safeHttpUrl,
} from './card-kit.js';

/**
 * Standalone pure-TypeScript interactive Feishu Card 2.0 protocol for fine-grained tool permission
 * approvals (`ApprovalCard`) and multi-question / plan form prompts (`InputCard`).
 *
 * Includes:
 * 1. Card 2.0 schema builders (`buildApprovalCard`, `buildResolvedApprovalCard`, `buildInputCard`, `buildResolvedInputCard`)
 * 2. `card.action.trigger` callback parser + typed intent decoder (`cardActionOf`, `decodeInteractiveCardIntent`)
 * 3. Quoted / active text-reply parsers (`matchApprovalTextReply`, `parseInputTextReply`, `extractInputFormPicks`)
 * 4. Store-independent stateful card tracker (`LarkInteractiveCardTracker`) over a narrow host interface
 *
 * Zero dependencies on Workbench `ThreadManager`, `Store`, or HTTP routes; directly portable to
 * `packages/loopx-lark` for Core managed sessions and Workbench alike.
 */

export interface LarkPermissionOption {
  optionId: string;
  name: string;
  kind: string;
}

export type LarkApprovalDecision = { optionId: string } | { cancelled: true };

export interface LarkQuestionOption {
  value: string;
  label: string;
  description?: string;
}

export interface LarkUserQuestion {
  id: string;
  question: string;
  header?: string;
  options: LarkQuestionOption[];
  multiple?: boolean;
  freeText?: boolean;
  schemaType?: 'string' | 'array' | 'boolean';
  customFieldId?: string;
  required?: boolean;
}

export type LarkInputSubmission =
  | { answers: Record<string, string[]> }
  | { cancelled: true };

export interface CardActionEvent {
  eventId: string;
  operatorId: string;
  messageId: string;
  chatId: string;
  token: string;
  actionTag: string;
  actionName: string;
  actionValue: Record<string, unknown>;
  formValue: Record<string, unknown>;
  inputValue: string;
  option: string;
  options: string[];
  actionId: string;
}

const MESSAGE_ID_RE = /^om_[\w-]+$/;
const SENSITIVE_KEY_RE = /(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key|access[_-]?key)/i;
const REDACTED = '[redacted]';
const MAX_BOUNDED_CACHE = 500;
const RECENT_CLOSED_TTL_MS = 10 * 60_000;

const asRecord = (v: unknown): Record<string, any> =>
  v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, any>) : {};

function parseJsonObject(raw: unknown): Record<string, unknown> {
  if (raw && typeof raw === 'object' && !Array.isArray(raw)) return raw as Record<string, unknown>;
  if (typeof raw !== 'string' || !raw.trim()) return {};
  try {
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : {};
  } catch {
    return {};
  }
}

function trimBoundedMap<T>(map: Map<string, T>, limit = MAX_BOUNDED_CACHE): void {
  while (map.size > limit) {
    const first = map.keys().next().value;
    if (first === undefined) break;
    map.delete(first);
  }
}

/** Merges adjacent legacy `*_custom` companion free-text fields into a single multi-mode question. */
export function mergeLarkQuestionCompanions(
  questions: readonly LarkUserQuestion[],
  pending = false,
): LarkUserQuestion[] {
  const result: LarkUserQuestion[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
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

/** Formats selected options + optional custom free-text into the canonical answer map for one question. */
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

function maskToolText(value: string, max: number): string {
  return clipRunes(maskFeishuSecrets(maskFeishuEmails(value)), max);
}

/** Redacts credential-looking fields and formats a concise summary of a tool call for approval cards. */
export function redactToolParams(toolCall: Record<string, unknown> | undefined): string {
  if (!toolCall || typeof toolCall !== 'object') return '';
  const sanitize = (value: unknown, depth: number): unknown => {
    if (depth > 4) return '…';
    if (typeof value === 'string') return maskToolText(value, 600);
    if (Array.isArray(value)) return value.slice(0, 10).map((item) => sanitize(item, depth + 1));
    if (value && typeof value === 'object') {
      const out: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(value as Record<string, unknown>).slice(0, 16)) {
        out[k] = SENSITIVE_KEY_RE.test(k) ? REDACTED : sanitize(v, depth + 1);
      }
      return out;
    }
    return value;
  };

  const rawInput =
    toolCall.rawInput && typeof toolCall.rawInput === 'object'
      ? (toolCall.rawInput as Record<string, unknown>)
      : toolCall;
  if (typeof rawInput.command === 'string' && rawInput.command.trim()) {
    return maskToolText(rawInput.command.trim(), 1_200);
  }
  if (typeof rawInput.cmd === 'string' && rawInput.cmd.trim()) {
    return maskToolText(rawInput.cmd.trim(), 1_200);
  }
  if (typeof rawInput.path === 'string' && rawInput.path.trim()) {
    return maskToolText(rawInput.path.trim(), 600);
  }
  if (typeof rawInput.file_path === 'string' && rawInput.file_path.trim()) {
    return maskToolText(rawInput.file_path.trim(), 600);
  }
  const cleaned = sanitize(rawInput, 0);
  if (!cleaned || typeof cleaned !== 'object' || Object.keys(cleaned as Record<string, unknown>).length === 0) {
    return '';
  }
  try {
    return clipRunes(JSON.stringify(cleaned, null, 2), 1_200);
  } catch {
    return '';
  }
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
  if (
    !raw
    || /^(?:allow(?:\s+(?:once|always))?|reject(?:\s+(?:once|always))?|deny)$/i.test(raw)
    || raw === option.optionId
  ) {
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

/** Builds the orange interactive approval card with 1-click buttons and quoted text-reply fallback hints. */
export function buildApprovalCard(input: ApprovalCardInput): RenderedFeishuCard {
  const title = `等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`;
  const actionTitle = maskToolText(oneLine(input.title || '待确认操作'), 140);
  const summary = redactToolParams(input.toolCall);
  const elements: Array<Record<string, unknown>> = [mdElement(`**请求操作**：${actionTitle}`)];
  if (summary) {
    const safeFence = summary.replace(/```/g, "'''");
    elements.push(mdElement(`\`\`\`\n${safeFence}\n\`\`\``));
  }

  const options = input.options.slice(0, 6);
  const buttons = options.map((opt, idx) =>
    callbackButton(
      approvalOptionLabel(opt),
      { a: 'approval', id: input.approvalId, opt: opt.optionId },
      approvalButtonStyle(opt.kind, idx),
    ),
  );
  if (buttons.length === 0) {
    buttons.push(callbackButton('取消', { a: 'approval', id: input.approvalId, opt: '__cancel__' }, 'danger'));
  }
  const row = buttonRow(buttons);
  if (row) elements.push(row);

  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton('在 LoopX 中查看', url));

  const optionGuide =
    options.length > 0 ? options.map((opt, idx) => `${idx + 1}. ${approvalOptionLabel(opt)}`).join(' / ') : '';
  elements.push(
    noteElement(
      `也可直接引用此卡片回复：/approve（同意）、/deny（拒绝）${optionGuide ? `，或序号（${optionGuide}）` : ''}。`,
    ),
  );

  const card = makeCard(title, 'action', elements, { tag: '待审批', summary: `等你批准：${actionTitle}` });
  const fallbackLines = [
    `[LoopX] 等你批准 · ${clipCardTitle(input.threadTitle, '会话')}`,
    `请求操作：${actionTitle}`,
    ...(summary ? ['```', summary, '```'] : []),
    ...(optionGuide ? [`可选操作：${optionGuide}`] : []),
    '可直接引用此消息回复 /approve（同意）或 /deny（拒绝）。',
    ...(url ? [`打开：${url}`] : []),
  ];
  return finalizeCard(card, fallbackLines.join('\n'), 0);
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
    approved: {
      level: 'done',
      tag: '已批准',
      text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已批准继续执行',
    },
    denied: {
      level: 'neutral',
      tag: '已拒绝',
      text: input.chosenLabel ? `已选择：${input.chosenLabel}` : '已拒绝该操作',
    },
    cancelled: { level: 'neutral', tag: '已取消', text: '审批已取消' },
    web: {
      level: 'neutral',
      tag: '已在网页端处理',
      text: input.chosenLabel ? `已在网页端处理（${input.chosenLabel}）` : '已在网页端处理',
    },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，审批自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [
    mdElement(`**请求操作**：${actionTitle}\n**处理结果**：${state.text}`),
  ];
  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${actionTitle}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${actionTitle}`, 0);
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
  /** Why the last submission was rejected; the card stays answerable with inline recovery guidance. */
  error?: string;
}

/**
 * Builds the orange interactive question / plan card reusing LoopX's single-card companion
 * custom-field model (never duplicating a companion `*_custom` field into a second card).
 */
export function buildInputCard(input: InputCardInput): RenderedFeishuCard {
  const isPlan = input.kind === 'plan';
  const normalized = mergeLarkQuestionCompanions(input.questions, true);
  const heading = isPlan ? '计划待确认' : '等你回答';
  const title = `${heading} · ${clipCardTitle(input.threadTitle, '会话')}`;
  const url = safeHttpUrl(input.threadUrl);
  const elements: Array<Record<string, unknown>> = [];
  if (input.error) {
    elements.push(
      mdElement(
        `<font color='red'>**提交未成功**：${clipRunes(oneLine(maskFeishuEmails(input.error)), 200)}</font>\n请补全后重新提交。`,
      ),
    );
  }

  if (input.title && oneLine(input.title) !== oneLine(normalized[0]?.question ?? '')) {
    elements.push(mdElement(`**${clipRunes(oneLine(maskFeishuEmails(input.title)), 140)}**`));
  }

  if (isPlan && input.plan?.trim()) {
    elements.push(mdElement(clipMarkdownSafe(maskFeishuEmails(input.plan.trim()), 3_000, '\n…（计划已截断）')));
  }

  const fallbackLines: string[] = [`[LoopX] ${title}`];
  if (isPlan && input.plan?.trim()) {
    fallbackLines.push(clipMarkdownSafe(maskFeishuEmails(input.plan.trim()), 2_000, '\n…'));
  }

  const single = normalized.length === 1 ? normalized[0] : null;
  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    const qLines = [`**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`];
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : '';
      qLines.push(`${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}`);
    });
    elements.push(mdElement(qLines.join('\n')));
    fallbackLines.push(...qLines);

    const optButtons = single.options.map((opt, idx) =>
      callbackButton(
        `${idx + 1}. ${opt.label}`,
        { a: 'input_opt', id: input.inputId, q: single.id, v: opt.value },
        idx === 0 ? 'primary_filled' : 'default',
      ),
    );
    const row = buttonRow(optButtons);
    if (row) elements.push(row);

    if (single.freeText || single.customFieldId) {
      elements.push({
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
    elements.push(noteElement('也可直接引用此卡片回复序号（如 1）或输入自定义文字。'));
    fallbackLines.push('可直接引用此消息回复选项序号（如 1）或自定义文字。');
  } else if (normalized.length > 0 && normalized.length <= 6) {
    const formElements: Array<Record<string, unknown>> = [];
    normalized.forEach((q, qIdx) => {
      const prefix = normalized.length > 1 ? `${qIdx + 1}. ` : '';
      const qLines = [`**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`];
      q.options.forEach((opt, optIdx) => {
        const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 80)}` : '';
        qLines.push(`  ${optIdx + 1}) ${clipRunes(oneLine(maskFeishuEmails(opt.label)), 60)}${desc}`);
      });
      formElements.push(mdElement(qLines.join('\n')));
      fallbackLines.push(...qLines);

      if (q.options.length > 0) {
        formElements.push({
          tag: q.multiple ? 'multi_select_static' : 'select_static',
          name: `q_${qIdx}`,
          placeholder: { tag: 'plain_text', content: q.multiple ? '选择一项或多项' : '请选择一项' },
          width: 'fill',
          options: q.options.slice(0, 20).map((opt) => ({
            text: { tag: 'plain_text', content: clipRunes(oneLine(maskFeishuEmails(opt.label)), 60) },
            value: opt.value,
          })),
        });
      }
      if (q.freeText || q.customFieldId || q.options.length === 0) {
        formElements.push({
          tag: 'input',
          name: `c_${qIdx}`,
          placeholder: {
            tag: 'plain_text',
            content: q.options.length > 0 ? '或填写自定义回答（可选）' : '请输入回答…',
          },
          width: 'fill',
        });
      }
    });
    formElements.push({
      tag: 'button',
      name: 'submit_form',
      text: { tag: 'plain_text', content: '提交回答' },
      type: 'primary_filled',
      size: 'small',
      form_action_type: 'submit',
      value: { a: 'input_form', id: input.inputId },
    });
    elements.push({
      tag: 'form',
      name: `input_form_${input.inputId.slice(0, 8)}`,
      vertical_spacing: '8px',
      elements: formElements,
    });
    const hint =
      normalized.length === 1
        ? '也可直接引用此卡片回复序号（多选用逗号分隔，如 1,2）或自定义文字。'
        : `也可引用此卡片按行依次回复 ${normalized.length} 题答案（每行一题，可填序号或文字）。`;
    elements.push(noteElement(hint));
    fallbackLines.push(hint);
  } else {
    elements.push(mdElement(`共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。`));
    fallbackLines.push(`共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。`);
  }

  const footerActions: Array<Record<string, unknown>> = [
    callbackButton('取消', { a: 'input_cancel', id: input.inputId }, 'default'),
  ];
  if (url) footerActions.push(openUrlButton('在 LoopX 中查看', url));
  const footer = buttonRow(footerActions);
  if (footer) elements.push(footer);
  if (url) fallbackLines.push(`打开：${url}`);

  const summary = `${heading}：${clipRunes(oneLine(normalized[0]?.question || input.title || '待回答'), 60)}`;
  const card = makeCard(title, 'action', elements, { tag: '待回答', summary });
  if (fitsFeishuCardBudget(card)) {
    return finalizeCard(card, fallbackLines.join('\n'), 0);
  }

  const compactElements: Array<Record<string, unknown>> = [
    mdElement(clipMarkdownSafe(fallbackLines.slice(1).join('\n'), 2_400, '\n…')),
  ];
  if (url) compactElements.push(openUrlButton('在 LoopX 中处理', url, 'primary_filled'));
  const compact = makeCard(title, 'action', compactElements, { tag: '待回答', summary });
  return finalizeCard(compact, fallbackLines.join('\n'), 2);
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
    answered: {
      level: 'done',
      tag: '已回答',
      text: input.answerSummary
        ? `已提交：${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 240)}`
        : '已提交回答',
    },
    cancelled: { level: 'neutral', tag: '已取消', text: '已取消回答' },
    web: {
      level: 'neutral',
      tag: '已在网页端处理',
      text: input.answerSummary
        ? `已在网页端处理（${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 160)}）`
        : '已在网页端处理',
    },
    ended: { level: 'neutral', tag: '已结束', text: '所属轮次已结束，提问自动关闭' },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [mdElement(`**问题**：${topic}\n**结果**：${state.text}`)];
  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton('在 LoopX 中查看', url));
  const card = makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${topic}` });
  return finalizeCard(card, `[LoopX] ${state.tag} · ${topic}`, 0);
}

/** Parses a `card.action.trigger` event from flat CLI output or raw Feishu callback envelope. */
export function cardActionOf(line: unknown): CardActionEvent | null {
  const row = asRecord(line);
  const header = asRecord(row.header);
  const eventType = row.type ?? header.event_type;
  if (eventType !== 'card.action.trigger') return null;

  const ev = asRecord(row.event);
  const hasRaw = Object.keys(ev).length > 0;
  const operatorId = hasRaw ? String(asRecord(ev.operator).open_id ?? '') : String(row.operator_id ?? '');
  const messageId = hasRaw ? String(asRecord(ev.context).open_message_id ?? '') : String(row.message_id ?? '');
  const chatId = hasRaw ? String(asRecord(ev.context).open_chat_id ?? '') : String(row.chat_id ?? '');
  if (!MESSAGE_ID_RE.test(messageId) || !operatorId) return null;

  const rawAction = hasRaw ? asRecord(ev.action) : row;
  const actionTag = String(hasRaw ? (rawAction.tag ?? '') : (row.action_tag ?? ''));
  const actionName = String(hasRaw ? (rawAction.name ?? '') : (row.action_name ?? ''));
  const actionValue = parseJsonObject(hasRaw ? rawAction.value : row.action_value);
  const formValue = parseJsonObject(hasRaw ? rawAction.form_value : row.form_value);
  const inputValue =
    typeof (hasRaw ? rawAction.input_value : row.input_value) === 'string'
      ? String(hasRaw ? rawAction.input_value : row.input_value)
      : '';
  const option = typeof rawAction.option === 'string' ? rawAction.option : '';
  const optionsRaw = rawAction.options;
  const options = Array.isArray(optionsRaw)
    ? optionsRaw.map(String).filter(Boolean)
    : typeof optionsRaw === 'string' && optionsRaw.trim()
      ? optionsRaw
          .split(',')
          .map((s) => s.trim())
          .filter(Boolean)
      : [];
  const token = String(hasRaw ? (ev.token ?? '') : (row.token ?? ''));
  const eventId = String(header.event_id ?? row.event_id ?? '');
  const fingerprint = JSON.stringify({
    actionTag,
    actionName,
    actionValue,
    formValue,
    inputValue,
    option,
    options,
  });
  const actionId = createHash('sha1').update(fingerprint).digest('hex').slice(0, 16);
  return {
    eventId,
    operatorId,
    messageId,
    chatId,
    token,
    actionTag,
    actionName,
    actionValue,
    formValue,
    inputValue,
    option,
    options,
    actionId,
  };
}

/** Matches a quoted or slash-command text reply against pending tool permission options. */
export function matchApprovalTextReply(
  text: string,
  options: readonly LarkPermissionOption[],
  explicitQuoted: boolean,
): { decision: LarkApprovalDecision; label: string; outcome: 'approved' | 'denied' | 'cancelled' } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith('／') ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  const findKind = (...kinds: string[]) => options.find((opt) => kinds.includes((opt.kind || '').toLowerCase()));

  if (
    /^\/?(?:deny|reject|拒绝)$/.test(normalized)
    || (explicitQuoted && /^(?:不同意|取消|no|n|0)$/.test(normalized))
    || normalized === '0'
  ) {
    const reject = findKind('reject_once', 'reject_always');
    if (reject) return { decision: { optionId: reject.optionId }, label: approvalOptionLabel(reject), outcome: 'denied' };
    return { decision: { cancelled: true }, label: '拒绝', outcome: 'denied' };
  }

  if (/^\/?(?:approve|allow)\s+always$/.test(normalized) || /^(?:允许同类|始终允许|总是允许|always)$/.test(normalized)) {
    const always = findKind('allow_always') ?? findKind('allow_once');
    if (always) return { decision: { optionId: always.optionId }, label: approvalOptionLabel(always), outcome: 'approved' };
  }

  if (
    /^\/?(?:approve|allow|同意|批准)$/.test(normalized)
    || /^(?:同意|批准|允许|批准本次)$/.test(normalized)
    || (explicitQuoted && /^(?:ok|yes|y)$/.test(normalized))
  ) {
    const allow = findKind('allow_once') ?? findKind('allow_always') ?? options[0];
    if (allow) return { decision: { optionId: allow.optionId }, label: approvalOptionLabel(allow), outcome: 'approved' };
  }

  if (/^\d+$/.test(normalized)) {
    const idx = Number(normalized) - 1;
    if (idx >= 0 && idx < options.length) {
      const opt = options[idx];
      const outcome = (opt.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
      return { decision: { optionId: opt.optionId }, label: approvalOptionLabel(opt), outcome };
    }
  }

  if (explicitQuoted) {
    const exact = options.find(
      (opt) =>
        approvalOptionLabel(opt).toLowerCase() === normalized
        || (opt.name || '').trim().toLowerCase() === normalized
        || opt.optionId.toLowerCase() === normalized,
    );
    if (exact) {
      const outcome = (exact.kind || '').toLowerCase().startsWith('reject') ? 'denied' : 'approved';
      return { decision: { optionId: exact.optionId }, label: approvalOptionLabel(exact), outcome };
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

  const findOption = (token: string) => {
    const t = token.trim();
    if (!t) return null;
    if (/^\d+$/.test(t)) {
      const idx = Number(t) - 1;
      if (idx >= 0 && idx < q.options.length) return q.options[idx];
    }
    const low = t.toLowerCase();
    return q.options.find((opt) => opt.label.trim().toLowerCase() === low || opt.value.trim().toLowerCase() === low) ?? null;
  };

  if (q.options.length > 0) {
    if (q.multiple) {
      const tokens = text
        .split(/[,，、\s]+/)
        .map((s) => s.trim())
        .filter(Boolean);
      const matched = tokens.map(findOption);
      if (tokens.length > 0 && matched.every(Boolean)) {
        const opts = matched as Array<{ value: string; label: string }>;
        return {
          selected: [...new Set(opts.map((o) => o.value))],
          summary: opts.map((o) => o.label).join('、'),
        };
      }
    } else {
      const matched = findOption(text);
      if (matched) return { selected: [matched.value], summary: matched.label };
    }
  }

  if (allowFreeText && (q.freeText || q.customFieldId || q.options.length === 0)) {
    return { selected: [], custom: text, summary: text };
  }
  if (allowFreeText && q.options.length > 0) {
    return { error: `未匹配到选项，请回复 1-${q.options.length} 之间的序号或选项名称。` };
  }
  return null;
}

/** Parses a quoted or active single/multi-line text reply against pending `LarkUserQuestion` items. */
export function parseInputTextReply(
  text: string,
  questions: readonly LarkUserQuestion[],
  explicitQuoted: boolean,
): { answers: Record<string, string[]>; summary: string } | { cancelled: true } | { error: string } | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const normalized = (trimmed.startsWith('／') ? `/${trimmed.slice(1)}` : trimmed).toLowerCase();
  if (explicitQuoted && (normalized === '/cancel' || normalized === '取消')) {
    return { cancelled: true };
  }
  if (questions.length === 0) return null;

  if (questions.length === 1) {
    const q = questions[0];
    const allowFreeText = explicitQuoted || q.options.length === 0;
    const res = matchSingleQuestionTextReply(q, trimmed, allowFreeText);
    if (!res) return null;
    if ('error' in res) return res;
    const answers: Record<string, string[]> = {};
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) {
      if (q.customFieldId) answers[q.customFieldId] = [res.custom];
      else answers[q.id] = [res.custom];
    }
    return { answers, summary: res.summary };
  }

  if (!explicitQuoted) return null;
  const lines = trimmed
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (lines.length !== questions.length) {
    return { error: `共有 ${questions.length} 个问题，请按行回复 ${questions.length} 行答案（每行填序号或文字），或直接点击卡片提交。` };
  }
  const answers: Record<string, string[]> = {};
  const summaries: string[] = [];
  for (let i = 0; i < questions.length; i++) {
    const q = questions[i];
    const res = matchSingleQuestionTextReply(q, lines[i], true);
    if (!res || 'error' in res) {
      return { error: `第 ${i + 1} 题回答无效：${res && 'error' in res ? res.error : '请检查格式'}` };
    }
    if (res.selected.length > 0) answers[q.id] = res.selected;
    if (res.custom) {
      if (q.customFieldId) answers[q.customFieldId] = [res.custom];
      else answers[q.id] = [res.custom];
    }
    summaries.push(`${i + 1}. ${res.summary}`);
  }
  return { answers, summary: summaries.join('；') };
}

/** Extracts Card 2.0 multi-question form submission values into canonical `answers` + human summary. */
export function extractInputFormPicks(
  questions: readonly LarkUserQuestion[],
  form: Record<string, unknown>,
): Array<{ values: Record<string, string[]>; summary: string }> {
  return questions.map((question, idx) => {
    const rawSel = form[`q_${idx}`];
    const selected = Array.isArray(rawSel)
      ? rawSel
          .map(String)
          .map((s) => s.trim())
          .filter(Boolean)
      : typeof rawSel === 'string' && rawSel.trim()
        ? question.multiple
          ? rawSel
              .split(',')
              .map((s) => s.trim())
              .filter(Boolean)
          : [rawSel.trim()]
        : [];
    const text = typeof form[`c_${idx}`] === 'string' ? String(form[`c_${idx}`]).trim() : '';
    const values = larkQuestionAnswerValues(question, selected, text);
    const labels = Object.values(values)
      .flat()
      .map((value) => question.options.find((o) => o.value === value)?.label ?? value);
    return {
      values,
      summary: labels.length > 0 ? (questions.length > 1 ? `${idx + 1}. ${labels.join('、')}` : labels.join('、')) : '',
    };
  });
}

export type DecodedInteractiveCardIntent =
  | { kind: 'approval'; approvalId: string; optionId: string }
  | { kind: 'input_opt'; inputId: string; questionId: string; value: string }
  | { kind: 'input_custom'; inputId: string; questionId: string; customFieldId: string; customText: string }
  | { kind: 'input_form'; inputId: string; formValue: Record<string, unknown> }
  | { kind: 'input_cancel'; inputId: string }
  | { kind: 'other'; actionKind: string; actionValue: Record<string, unknown> };

/**
 * Pure protocol decoder mapping a `CardActionEvent` (including Card 2.0 form submissions whose
 * submit button `value` was omitted by the client) into a typed interactive card intent.
 */
export function decodeInteractiveCardIntent(
  action: CardActionEvent,
  lookupByMessageId?: (messageId: string) => { kind: 'approval' | 'input'; id: string } | undefined,
): DecodedInteractiveCardIntent {
  const value = action.actionValue;
  let kind = typeof value.a === 'string' ? value.a : '';
  let targetId = typeof value.id === 'string' ? value.id : '';

  if (!kind && action.messageId && lookupByMessageId) {
    const ref = lookupByMessageId(action.messageId);
    if (ref?.kind === 'input') {
      targetId = ref.id;
      kind =
        action.actionName === 'submit_custom' || 'custom_text' in action.formValue
          ? 'input_custom'
          : 'input_form';
    }
  }

  if (kind === 'approval' && targetId) {
    return { kind: 'approval', approvalId: targetId, optionId: typeof value.opt === 'string' ? value.opt : '' };
  }
  if (kind === 'input_opt' && targetId) {
    return {
      kind: 'input_opt',
      inputId: targetId,
      questionId: typeof value.q === 'string' ? value.q : '',
      value: typeof value.v === 'string' ? value.v : '',
    };
  }
  if (kind === 'input_custom' && targetId) {
    return {
      kind: 'input_custom',
      inputId: targetId,
      questionId: typeof value.q === 'string' ? value.q : '',
      customFieldId: typeof value.cf === 'string' ? value.cf : '',
      customText: String(action.formValue.custom_text ?? action.inputValue ?? '').trim(),
    };
  }
  if (kind === 'input_form' && targetId) {
    return { kind: 'input_form', inputId: targetId, formValue: action.formValue };
  }
  if (kind === 'input_cancel' && targetId) {
    return { kind: 'input_cancel', inputId: targetId };
  }
  return { kind: 'other', actionKind: kind, actionValue: value };
}

// --- Store-independent stateful tracker for pending approval & multi-question input cards ---

export interface TrackedApprovalCard {
  approvalId: string;
  threadId: string;
  turnId: string;
  threadTitle: string;
  title: string;
  options: LarkPermissionOption[];
  cardMessageId: string | null;
  sending: Promise<void>;
  resolvedLocally: boolean;
  closed: boolean;
  at: number;
}

export interface TrackedInputCard {
  inputId: string;
  threadId: string;
  turnId: string;
  threadTitle: string;
  title: string;
  kind: 'question' | 'plan';
  plan?: string;
  questions: LarkUserQuestion[];
  cardMessageId: string | null;
  sending: Promise<void>;
  resolvedLocally: boolean;
  closed: boolean;
  at: number;
}

export interface RecentlyClosedCard {
  kind: 'approval' | 'input';
  threadId: string;
  label: string;
  at: number;
}

export interface FallbackPendingApproval {
  approvalId: string;
  threadId: string;
  threadTitle: string;
  title: string;
  options: LarkPermissionOption[];
}

export interface LarkInteractiveCardHost {
  now?: () => number;
  isStopped?: () => boolean;
  threadUrl?: (threadId: string) => string | null | undefined;
  resolveApproval: (approvalId: string, decision: LarkApprovalDecision) => boolean;
  findLiveApproval?: (approvalId: string) => FallbackPendingApproval | null;
  /** Returns `true` if accepted, `false` if already settled elsewhere, or `{ rejectedReason: string }` if validation failed. */
  answerInput: (
    inputId: string,
    submission: LarkInputSubmission,
  ) => boolean | { rejectedReason: string };
  updateCard: (messageId: string, card: RenderedFeishuCard, callbackToken?: string) => Promise<void>;
  onReplyStale?: (params: {
    replyMessageId: string;
    kind: 'approval' | 'input';
    threadId: string;
    threadTitle: string;
  }) => Promise<void>;
  onReplyInputRejected?: (params: {
    replyMessageId: string;
    reason: string;
    threadId: string;
    threadTitle: string;
  }) => Promise<void>;
  onReactDone?: (replyMessageId: string) => void;
}

/**
 * Runtime-neutral coordinator managing active approval/input Card 2.0 lifecycles, `messageId`
 * reverse indexing, recently-closed card notices, click serialization, and action idempotency
 * without coupling to Workbench `ThreadManager` or `Store`.
 */
export class LarkInteractiveCardTracker {
  readonly approvals = new Map<string, TrackedApprovalCard>();
  readonly inputs = new Map<string, TrackedInputCard>();
  readonly cardIndex = new Map<string, { kind: 'approval' | 'input'; id: string }>();
  readonly recentlyClosed = new Map<string, RecentlyClosedCard>();
  private readonly handledActions = new Map<string, number>();
  private readonly serialByMessage = new Map<string, Promise<void>>();

  constructor(private readonly host: LarkInteractiveCardHost) {}

  private now(): number {
    return this.host.now?.() ?? Date.now();
  }

  bindCardMessage(messageId: string, kind: 'approval' | 'input', id: string): void {
    this.cardIndex.set(messageId, { kind, id });
    trimBoundedMap(this.cardIndex);
  }

  recordRecentlyClosed(messageId: string, kind: 'approval' | 'input', threadId: string, label: string): void {
    this.pruneRecentlyClosed();
    this.recentlyClosed.set(messageId, { kind, threadId, label, at: this.now() });
    trimBoundedMap(this.recentlyClosed);
  }

  getRecentlyClosed(messageId: string): RecentlyClosedCard | undefined {
    this.pruneRecentlyClosed();
    return this.recentlyClosed.get(messageId);
  }

  pruneRecentlyClosed(): void {
    const cutoff = this.now() - RECENT_CLOSED_TTL_MS;
    for (const [msgId, entry] of this.recentlyClosed) {
      if (entry.at < cutoff) this.recentlyClosed.delete(msgId);
    }
  }

  markActionHandled(dedupKey: string): void {
    this.handledActions.set(dedupKey, this.now());
    trimBoundedMap(this.handledActions);
  }

  hasHandledAction(dedupKey: string): boolean {
    return this.handledActions.has(dedupKey);
  }

  clear(): void {
    for (const item of this.approvals.values()) item.closed = true;
    for (const item of this.inputs.values()) item.closed = true;
    this.approvals.clear();
    this.inputs.clear();
    this.cardIndex.clear();
    this.recentlyClosed.clear();
    this.handledActions.clear();
    this.serialByMessage.clear();
  }

  /** Serializes concurrent clicks on the same card message so rapid taps never race. */
  enqueueCardMessageAction(messageId: string, work: () => Promise<void>): Promise<void> {
    const previous = this.serialByMessage.get(messageId) ?? Promise.resolve();
    const next = previous.catch(() => undefined).then(work);
    this.serialByMessage.set(messageId, next);
    return next.finally(() => {
      if (this.serialByMessage.get(messageId) === next) {
        this.serialByMessage.delete(messageId);
      }
    });
  }

  async completeApproval(
    tracked: TrackedApprovalCard,
    decision: LarkApprovalDecision,
    outcome: 'approved' | 'denied' | 'cancelled',
    label: string,
    replyMessageId?: string,
    callbackToken?: string,
  ): Promise<void> {
    tracked.resolvedLocally = true;
    const ok = this.host.resolveApproval(tracked.approvalId, decision);
    tracked.closed = true;
    this.approvals.delete(tracked.approvalId);
    const resolvedOutcome = ok ? outcome : 'web';
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(
        tracked.cardMessageId,
        'approval',
        tracked.threadId,
        ok ? `已${outcome === 'approved' ? '批准' : '拒绝'}` : '已在网页端处理',
      );
      const updated = buildResolvedApprovalCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        outcome: resolvedOutcome,
        chosenLabel: ok ? label : undefined,
        threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
      });
      await this.host.updateCard(tracked.cardMessageId, updated, callbackToken);
    }
    if (replyMessageId) {
      this.host.onReactDone?.(replyMessageId);
      if (!ok) {
        await this.host.onReplyStale?.({
          replyMessageId,
          kind: 'approval',
          threadId: tracked.threadId,
          threadTitle: tracked.threadTitle,
        });
      }
    }
  }

  async completeInput(
    tracked: TrackedInputCard,
    submission: LarkInputSubmission,
    outcome: 'answered' | 'cancelled',
    summary?: string,
    replyMessageId?: string,
    callbackToken?: string,
  ): Promise<boolean> {
    tracked.resolvedLocally = true;
    const verdict = this.host.answerInput(tracked.inputId, submission);
    if (typeof verdict === 'object' && 'rejectedReason' in verdict) {
      tracked.resolvedLocally = false;
      await this.rejectInput(tracked, verdict.rejectedReason, replyMessageId, callbackToken);
      return false;
    }
    const ok = verdict === true;
    tracked.closed = true;
    this.inputs.delete(tracked.inputId);
    const resolvedOutcome = ok ? outcome : 'web';
    await tracked.sending.catch(() => undefined);
    if (tracked.cardMessageId) {
      this.cardIndex.delete(tracked.cardMessageId);
      this.recordRecentlyClosed(
        tracked.cardMessageId,
        'input',
        tracked.threadId,
        ok ? (outcome === 'answered' ? '已回答' : '已取消') : '已在网页端处理',
      );
      const updated = buildResolvedInputCard({
        threadTitle: tracked.threadTitle,
        title: tracked.title || tracked.questions[0]?.question || '待回答问题',
        outcome: resolvedOutcome,
        answerSummary: ok ? summary : undefined,
        threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
      });
      await this.host.updateCard(tracked.cardMessageId, updated, callbackToken);
    }
    if (replyMessageId) {
      this.host.onReactDone?.(replyMessageId);
      if (!ok) {
        await this.host.onReplyStale?.({
          replyMessageId,
          kind: 'input',
          threadId: tracked.threadId,
          threadTitle: tracked.threadTitle,
        });
      }
    }
    return true;
  }

  async rejectInput(
    tracked: TrackedInputCard,
    reason: string,
    replyMessageId?: string,
    callbackToken?: string,
  ): Promise<void> {
    if (replyMessageId) {
      await this.host.onReplyInputRejected?.({
        replyMessageId,
        reason,
        threadId: tracked.threadId,
        threadTitle: tracked.threadTitle,
      });
      return;
    }
    if (!tracked.cardMessageId || tracked.closed) return;
    await this.host.updateCard(
      tracked.cardMessageId,
      buildInputCard({
        inputId: tracked.inputId,
        threadId: tracked.threadId,
        threadTitle: tracked.threadTitle,
        title: tracked.title,
        kind: tracked.kind,
        plan: tracked.plan,
        questions: tracked.questions,
        threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        error: reason,
      }),
      callbackToken,
    );
  }

  closeTrackedApproval(tracked: TrackedApprovalCard, outcome: 'web' | 'ended', chosenLabel?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.approvals.delete(tracked.approvalId);
    if (tracked.resolvedLocally) return;
    const label = outcome === 'ended' ? '已结束' : '已在网页端处理';
    void tracked.sending
      .catch(() => undefined)
      .then(async () => {
        if (this.host.isStopped?.() || !tracked.cardMessageId) return;
        this.cardIndex.delete(tracked.cardMessageId);
        this.recordRecentlyClosed(tracked.cardMessageId, 'approval', tracked.threadId, label);
        const updated = buildResolvedApprovalCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title,
          outcome,
          chosenLabel,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        });
        await this.host.updateCard(tracked.cardMessageId, updated);
      });
  }

  closeTrackedInput(tracked: TrackedInputCard, outcome: 'web' | 'ended', answerSummary?: string): void {
    if (tracked.closed) return;
    tracked.closed = true;
    this.inputs.delete(tracked.inputId);
    if (tracked.resolvedLocally) return;
    const label = outcome === 'ended' ? '已结束' : '已在网页端处理';
    void tracked.sending
      .catch(() => undefined)
      .then(async () => {
        if (this.host.isStopped?.() || !tracked.cardMessageId) return;
        this.cardIndex.delete(tracked.cardMessageId);
        this.recordRecentlyClosed(tracked.cardMessageId, 'input', tracked.threadId, label);
        const updated = buildResolvedInputCard({
          threadTitle: tracked.threadTitle,
          title: tracked.title,
          outcome,
          answerSummary,
          threadUrl: this.host.threadUrl?.(tracked.threadId) ?? undefined,
        });
        await this.host.updateCard(tracked.cardMessageId, updated);
      });
  }

  /**
   * Handles an approval or input `CardActionEvent`. Returns `true` when the event targeted an
   * interactive approval/input card, or `false` so non-interactive host actions (`stop`, `use_thread`)
   * can run cleanly in the caller.
   */
  async settleInteractiveCardAction(action: CardActionEvent): Promise<boolean> {
    const dedupKey = `${action.messageId}:${action.actionId}`;
    if (this.hasHandledAction(dedupKey)) return true;

    const intent = decodeInteractiveCardIntent(action, (msgId) => this.cardIndex.get(msgId));
    if (intent.kind === 'other') return false;

    if (intent.kind === 'approval') {
      const tracked = this.approvals.get(intent.approvalId);
      this.markActionHandled(dedupKey);
      if (!tracked || tracked.closed) {
        const live = this.host.findLiveApproval?.(intent.approvalId) ?? null;
        if (!live) {
          if (!this.getRecentlyClosed(action.messageId)) {
            await this.host.updateCard(
              action.messageId,
              buildResolvedApprovalCard({ threadTitle: '会话', title: '审批操作', outcome: 'web' }),
              action.token,
            );
          }
          return true;
        }
        const decision: LarkApprovalDecision =
          intent.optionId === '__cancel__' ? { cancelled: true } : { optionId: intent.optionId };
        const ok = this.host.resolveApproval(intent.approvalId, decision);
        const opt = live.options.find((o) => o.optionId === intent.optionId);
        const outcome = !ok
          ? 'web'
          : intent.optionId === '__cancel__'
            ? 'cancelled'
            : (opt?.kind || '').toLowerCase().startsWith('reject')
              ? 'denied'
              : 'approved';
        await this.host.updateCard(
          action.messageId,
          buildResolvedApprovalCard({
            threadTitle: live.threadTitle,
            title: live.title,
            outcome,
            chosenLabel: opt ? approvalOptionLabel(opt) : undefined,
            threadUrl: this.host.threadUrl?.(live.threadId) ?? undefined,
          }),
          action.token,
        );
        return true;
      }
      const opt = tracked.options.find((o) => o.optionId === intent.optionId);
      const decision: LarkApprovalDecision =
        intent.optionId === '__cancel__' ? { cancelled: true } : { optionId: intent.optionId };
      const outcome =
        intent.optionId === '__cancel__'
          ? 'cancelled'
          : (opt?.kind || '').toLowerCase().startsWith('reject')
            ? 'denied'
            : 'approved';
      await this.completeApproval(
        tracked,
        decision,
        outcome,
        opt ? approvalOptionLabel(opt) : intent.optionId,
        undefined,
        action.token,
      );
      return true;
    }

    const settleInput = async (
      tracked: TrackedInputCard,
      submission: LarkInputSubmission,
      outcome: 'answered' | 'cancelled',
      summary?: string,
    ) => {
      if (await this.completeInput(tracked, submission, outcome, summary, undefined, action.token)) {
        this.markActionHandled(dedupKey);
      }
    };

    const goneInput = async () => {
      this.markActionHandled(dedupKey);
      if (this.getRecentlyClosed(action.messageId)) return;
      await this.host.updateCard(
        action.messageId,
        buildResolvedInputCard({ threadTitle: '会话', title: '提问', outcome: 'web' }),
        action.token,
      );
    };

    if (intent.kind === 'input_opt') {
      const tracked = this.inputs.get(intent.inputId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return true;
      }
      const q = tracked.questions.find((item) => item.id === intent.questionId) ?? tracked.questions[0];
      if (!q) return true;
      const label = q.options.find((o) => o.value === intent.value)?.label ?? intent.value;
      await settleInput(tracked, { answers: { [q.id]: [intent.value] } }, 'answered', label);
      return true;
    }

    if (intent.kind === 'input_custom') {
      const tracked = this.inputs.get(intent.inputId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return true;
      }
      const q = tracked.questions.find((item) => item.id === intent.questionId) ?? tracked.questions[0];
      if (!q) return true;
      const cf = intent.customFieldId || q.customFieldId || '';
      await settleInput(
        tracked,
        { answers: intent.customText ? { [cf || q.id]: [intent.customText] } : {} },
        'answered',
        intent.customText || undefined,
      );
      return true;
    }

    if (intent.kind === 'input_form') {
      const tracked = this.inputs.get(intent.inputId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return true;
      }
      const picks = extractInputFormPicks(tracked.questions, intent.formValue);
      const answers = Object.assign({}, ...picks.map((pick) => pick.values)) as Record<string, string[]>;
      await settleInput(
        tracked,
        { answers },
        'answered',
        picks
          .map((pick) => pick.summary)
          .filter(Boolean)
          .join('；'),
      );
      return true;
    }

    if (intent.kind === 'input_cancel') {
      const tracked = this.inputs.get(intent.inputId);
      if (!tracked || tracked.closed) {
        await goneInput();
        return true;
      }
      await settleInput(tracked, { cancelled: true }, 'cancelled');
      return true;
    }

    return false;
  }
}
