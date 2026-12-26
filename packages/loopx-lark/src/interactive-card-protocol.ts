import { createHash } from "node:crypto";
import {
  type FeishuCardLevel, type RenderedFeishuCard, buttonRow, callbackButton, clipCardTitle, clipMarkdownSafe,
  clipRunes, finalizeCard, fitsFeishuCardBudget, makeCard, maskFeishuEmails, maskFeishuSecrets,
  mdElement, noteElement, oneLine, openUrlButton, safeHttpUrl,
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

export interface ApprovalCardInput {
  approvalId: string; threadId: string; threadTitle: string; title: string;
  toolCall?: Record<string, unknown>; options: readonly LarkPermissionOption[]; threadUrl?: string;
}

export function approvalOptionLabel(option: LarkPermissionOption): string {
  const kind = (option.kind || "").toLowerCase();
  const raw = oneLine(option.name || "");
  if (!raw || /^(?:allow(?:\s+(?:once|always))?|reject(?:\s+(?:once|always))?|deny)$/i.test(raw) || raw === option.optionId) {
    if (kind === "allow_once") return "批准本次";
    if (kind === "allow_always") return "允许同类";
    if (kind === "reject_once") return "拒绝";
    if (kind === "reject_always") return "始终拒绝";
  }
  return clipRunes(maskFeishuEmails(raw), 24);
}

function approvalButtonStyle(kind: string, index: number): "primary_filled" | "default" | "danger" {
  const low = kind.toLowerCase();
  return low.startsWith("reject") ? "danger" : low === "allow_once" || (index === 0 && low.startsWith("allow")) ? "primary_filled" : "default";
}

/** Keep callback validation aligned with the choices actually offered on the card. */
export function approvalCardOptions(options: readonly LarkPermissionOption[]): LarkPermissionOption[] {
  return options.slice(0, 6);
}

export function buildApprovalCard(input: ApprovalCardInput): RenderedFeishuCard {
  const title = `等你批准 · ${clipCardTitle(input.threadTitle, "会话")}`;
  const actionTitle = maskToolText(oneLine(input.title || "待确认操作"), 140);
  const summary = redactToolParams(input.toolCall);
  const elements: Array<Record<string, unknown>> = [mdElement(`**请求操作**：${actionTitle}`)];
  if (summary) elements.push(mdElement(`\`\`\`\n${summary.replace(/```/g, "'''")}\n\`\`\``));

  const options = approvalCardOptions(input.options);
  const buttons = options.map((opt, idx) =>
    callbackButton(approvalOptionLabel(opt), { a: "approval", id: input.approvalId, opt: opt.optionId }, approvalButtonStyle(opt.kind, idx)),
  );
  if (!buttons.length) buttons.push(callbackButton("取消", { a: "approval", id: input.approvalId, opt: "__cancel__" }, "danger"));
  const row = buttonRow(buttons);
  if (row) elements.push(row);

  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton("在 LoopX 中查看", url));

  const optionGuide = options.length > 0 ? options.map((opt, idx) => `${idx + 1}. ${approvalOptionLabel(opt)}`).join(" / ") : "";
  elements.push(noteElement(`也可直接引用此卡片回复：/approve（同意）、/deny（拒绝）${optionGuide ? `，或序号（${optionGuide}）` : ""}。`));

  const card = makeCard(title, "action", elements, { tag: "待审批", summary: `等你批准：${actionTitle}` });
  const fallbackLines = [
    `[LoopX] 等你批准 · ${clipCardTitle(input.threadTitle, "会话")}`,
    `请求操作：${actionTitle}`,
    ...(summary ? ["```", summary, "```"] : []),
    ...(optionGuide ? [`可选操作：${optionGuide}`] : []),
    "可直接引用此消息回复 /approve（同意）或 /deny（拒绝）。",
    ...(url ? [`打开：${url}`] : []),
  ];
  return finalizeCard(card, fallbackLines.join("\n"), 0);
}

export interface ResolvedApprovalCardInput {
  threadTitle: string;
  title: string;
  outcome: "approved" | "denied" | "cancelled" | "web" | "ended";
  chosenLabel?: string;
  threadUrl?: string;
}

export function buildResolvedApprovalCard(input: ResolvedApprovalCardInput): RenderedFeishuCard {
  const title = `审批已处理 · ${clipCardTitle(input.threadTitle, "会话")}`;
  const actionTitle = maskToolText(oneLine(input.title || "待确认操作"), 140);
  const meta: Record<ResolvedApprovalCardInput["outcome"], { level: FeishuCardLevel; tag: string; text: string }> = {
    approved: { level: "done", tag: "已批准", text: input.chosenLabel ? `已选择：${input.chosenLabel}` : "已批准继续执行" },
    denied: { level: "neutral", tag: "已拒绝", text: input.chosenLabel ? `已选择：${input.chosenLabel}` : "已拒绝该操作" },
    cancelled: { level: "neutral", tag: "已取消", text: "审批已取消" },
    web: { level: "neutral", tag: "已在网页端处理", text: input.chosenLabel ? `已在网页端处理（${input.chosenLabel}）` : "已在网页端处理" },
    ended: { level: "neutral", tag: "已结束", text: "所属轮次已结束，审批自动关闭" },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [mdElement(`**请求操作**：${actionTitle}\n**处理结果**：${state.text}`)];
  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton("在 LoopX 中查看", url));
  return finalizeCard(makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${actionTitle}` }), `[LoopX] ${state.tag} · ${actionTitle}`, 0);
}

export interface InputCardInput {
  inputId: string; threadId: string; threadTitle: string; title: string;
  kind?: "question" | "plan"; plan?: string; questions: readonly LarkUserQuestion[];
  threadUrl?: string; error?: string;
}

export function buildInputCard(input: InputCardInput): RenderedFeishuCard {
  const isPlan = input.kind === "plan";
  const normalized = mergeLarkQuestionCompanions(input.questions, true);
  const heading = isPlan ? "计划待确认" : "等你回答";
  const title = `${heading} · ${clipCardTitle(input.threadTitle, "会话")}`;
  const url = safeHttpUrl(input.threadUrl);
  const elements: Array<Record<string, unknown>> = [];
  if (input.error) {
    elements.push(mdElement(`<font color='red'>**提交未成功**：${clipRunes(oneLine(maskFeishuEmails(input.error)), 200)}</font>\n请补全后重新提交。`));
  }
  if (input.title && oneLine(input.title) !== oneLine(normalized[0]?.question ?? "")) {
    elements.push(mdElement(`**${clipRunes(oneLine(maskFeishuEmails(input.title)), 140)}**`));
  }
  if (isPlan && input.plan?.trim()) {
    elements.push(mdElement(clipMarkdownSafe(maskFeishuEmails(input.plan.trim()), 3_000, "\n…（计划已截断）")));
  }
  const fallbackLines: string[] = [`[LoopX] ${title}`];
  if (isPlan && input.plan?.trim()) fallbackLines.push(clipMarkdownSafe(maskFeishuEmails(input.plan.trim()), 2_000, "\n…"));

  const single = normalized.length === 1 ? normalized[0]! : null;
  if (single && !single.multiple && single.options.length > 0 && single.options.length <= 4) {
    const qLines = [`**${clipRunes(oneLine(maskFeishuEmails(single.question)), 300)}**`];
    single.options.forEach((opt, idx) => {
      const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 100)}` : "";
      qLines.push(`${idx + 1}. **${clipRunes(oneLine(maskFeishuEmails(opt.label)), 80)}**${desc}`);
    });
    elements.push(mdElement(qLines.join("\n")));
    fallbackLines.push(...qLines);

    const row = buttonRow(
      single.options.map((opt, idx) =>
        callbackButton(`${idx + 1}. ${opt.label}`, { a: "input_opt", id: input.inputId, q: single.id, v: opt.value }, idx === 0 ? "primary_filled" : "default"),
      ),
    );
    if (row) elements.push(row);

    if (single.freeText || single.customFieldId) {
      elements.push({
        tag: "form",
        name: `input_custom_${input.inputId.slice(0, 8)}`,
        vertical_spacing: "8px",
        elements: [
          { tag: "input", name: "custom_text", placeholder: { tag: "plain_text", content: "或输入自定义回答…" }, width: "fill" },
          {
            tag: "button",
            name: "submit_custom",
            text: { tag: "plain_text", content: "提交自定义回答" },
            type: "default",
            size: "small",
            form_action_type: "submit",
            value: { a: "input_custom", id: input.inputId, q: single.id, cf: single.customFieldId ?? "" },
          },
        ],
      });
    }
    elements.push(noteElement("也可直接引用此卡片回复序号（如 1）或输入自定义文字。"));
    fallbackLines.push("可直接引用此消息回复选项序号（如 1）或自定义文字。");
  } else if (normalized.length > 0 && normalized.length <= 6) {
    const formElements: Array<Record<string, unknown>> = [];
    normalized.forEach((q, qIdx) => {
      const prefix = normalized.length > 1 ? `${qIdx + 1}. ` : "";
      const qLines = [`**${prefix}${clipRunes(oneLine(maskFeishuEmails(q.question)), 240)}**`];
      q.options.forEach((opt, optIdx) => {
        const desc = opt.description ? ` — ${clipRunes(oneLine(maskFeishuEmails(opt.description)), 80)}` : "";
        qLines.push(`  ${optIdx + 1}) ${clipRunes(oneLine(maskFeishuEmails(opt.label)), 60)}${desc}`);
      });
      formElements.push(mdElement(qLines.join("\n")));
      fallbackLines.push(...qLines);

      if (q.options.length > 0) {
        formElements.push({
          tag: q.multiple ? "multi_select_static" : "select_static",
          name: `q_${qIdx}`,
          placeholder: { tag: "plain_text", content: q.multiple ? "选择一项或多项" : "请选择一项" },
          width: "fill",
          options: q.options.slice(0, 20).map((opt) => ({
            text: { tag: "plain_text", content: clipRunes(oneLine(maskFeishuEmails(opt.label)), 60) },
            value: opt.value,
          })),
        });
      }
      if (q.freeText || q.customFieldId || q.options.length === 0) {
        formElements.push({
          tag: "input",
          name: `c_${qIdx}`,
          placeholder: { tag: "plain_text", content: q.options.length > 0 ? "或填写自定义回答（可选）" : "请输入回答…" },
          width: "fill",
        });
      }
    });
    formElements.push({
      tag: "button",
      name: "submit_form",
      text: { tag: "plain_text", content: "提交回答" },
      type: "primary_filled",
      size: "small",
      form_action_type: "submit",
      value: { a: "input_form", id: input.inputId },
    });
    elements.push({ tag: "form", name: `input_form_${input.inputId.slice(0, 8)}`, vertical_spacing: "8px", elements: formElements });
    const hint =
      normalized.length === 1
        ? "也可直接引用此卡片回复序号（多选用逗号分隔，如 1,2）或自定义文字。"
        : `也可引用此卡片按行依次回复 ${normalized.length} 题答案（每行一题，可填序号或文字）。`;
    elements.push(noteElement(hint));
    fallbackLines.push(hint);
  } else {
    const msg = `共有 ${normalized.length} 个待回答问题，请前往 LoopX 网页端完成提交。`;
    elements.push(mdElement(msg));
    fallbackLines.push(msg);
  }

  const footerActions: Array<Record<string, unknown>> = [callbackButton("取消", { a: "input_cancel", id: input.inputId }, "default")];
  if (url) footerActions.push(openUrlButton("在 LoopX 中查看", url));
  const footer = buttonRow(footerActions);
  if (footer) elements.push(footer);
  if (url) fallbackLines.push(`打开：${url}`);

  const summary = `${heading}：${clipRunes(oneLine(normalized[0]?.question || input.title || "待回答"), 60)}`;
  const card = makeCard(title, "action", elements, { tag: "待回答", summary });
  if (fitsFeishuCardBudget(card)) return finalizeCard(card, fallbackLines.join("\n"), 0);

  const compactElements: Array<Record<string, unknown>> = [mdElement(clipMarkdownSafe(fallbackLines.slice(1).join("\n"), 2_400, "\n…"))];
  if (url) compactElements.push(openUrlButton("在 LoopX 中处理", url, "primary_filled"));
  return finalizeCard(makeCard(title, "action", compactElements, { tag: "待回答", summary }), fallbackLines.join("\n"), 2);
}

export interface ResolvedInputCardInput {
  threadTitle: string;
  title: string;
  outcome: "answered" | "cancelled" | "web" | "ended";
  answerSummary?: string;
  threadUrl?: string;
}

export function buildResolvedInputCard(input: ResolvedInputCardInput): RenderedFeishuCard {
  const title = `提问已处理 · ${clipCardTitle(input.threadTitle, "会话")}`;
  const topic = clipRunes(oneLine(maskFeishuEmails(input.title || "待回答问题")), 140);
  const meta: Record<ResolvedInputCardInput["outcome"], { level: FeishuCardLevel; tag: string; text: string }> = {
    answered: {
      level: "done",
      tag: "已回答",
      text: input.answerSummary ? `已提交：${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 240)}` : "已提交回答",
    },
    cancelled: { level: "neutral", tag: "已取消", text: "已取消回答" },
    web: {
      level: "neutral",
      tag: "已在网页端处理",
      text: input.answerSummary ? `已在网页端处理（${clipRunes(oneLine(maskFeishuEmails(input.answerSummary)), 160)}）` : "已在网页端处理",
    },
    ended: { level: "neutral", tag: "已结束", text: "所属轮次已结束，提问自动关闭" },
  };
  const state = meta[input.outcome];
  const elements: Array<Record<string, unknown>> = [mdElement(`**问题**：${topic}\n**结果**：${state.text}`)];
  const url = safeHttpUrl(input.threadUrl);
  if (url) elements.push(openUrlButton("在 LoopX 中查看", url));
  return finalizeCard(makeCard(title, state.level, elements, { tag: state.tag, summary: `${state.tag}：${topic}` }), `[LoopX] ${state.tag} · ${topic}`, 0);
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
  if (/^\d+$/.test(normalized)) {
    const idx = Number(normalized) - 1;
    if (idx >= 0 && idx < options.length) {
      const opt = options[idx]!;
      return { decision: { optionId: opt.optionId }, label: approvalOptionLabel(opt), outcome: (opt.kind || "").toLowerCase().startsWith("reject") ? "denied" : "approved" };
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
  const findOption = (token: string) => {
    const t = token.trim();
    if (!t) return null;
    if (/^\d+$/.test(t)) {
      const idx = Number(t) - 1;
      if (idx >= 0 && idx < q.options.length) return q.options[idx]!;
    }
    const low = t.toLowerCase();
    return q.options.find((opt) => opt.label.trim().toLowerCase() === low || opt.value.trim().toLowerCase() === low) ?? null;
  };
  if (q.options.length > 0) {
    if (q.multiple) {
      const tokens = text.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean);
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
