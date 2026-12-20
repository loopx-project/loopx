/**
 * Canonical Lark card callback verification, Card 1.0/2.0 normalized userDSL text projection,
 * message-get fallback matching, and tenant/sender readback verification.
 * Migrated from Python `loopx/extensions/lark/card_callback.py` and
 * `goal_channel_message_delivery.py` as the single cross-stack source of truth.
 */

import { formatLarkUtc } from "./identities.ts";

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function deepEqual(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (typeof a !== typeof b || a === null || b === null) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false;
    return a.every((item, idx) => deepEqual(item, b[idx]));
  }
  if (isPlainRecord(a) && isPlainRecord(b)) {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    if (ka.length !== kb.length) return false;
    return ka.every((k) => Object.prototype.hasOwnProperty.call(b, k) && deepEqual(a[k], b[k]));
  }
  return false;
}

function htmlUnescape(text: string): string {
  return text
    .replace(/&#x([0-9a-fA-F]+);/g, (_m, hex: string) => String.fromCodePoint(parseInt(hex, 16)))
    .replace(/&#(\d+);/g, (_m, dec: string) => String.fromCodePoint(parseInt(dec, 10)))
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");
}

function textContent(value: unknown): string | null {
  if (!isPlainRecord(value)) return null;
  const content = value.content;
  return typeof content === "string" && content.length > 0 ? content : null;
}

function cardV2ElementLines(value: unknown): string[] | null {
  if (!isPlainRecord(value)) return null;
  const tag = value.tag;
  if (tag === "markdown") {
    const content = value.content;
    return typeof content === "string" && content.length > 0 ? [htmlUnescape(content)] : null;
  }
  if (tag === "plain_text" || tag === "text") {
    const content = value.content || value.text;
    return typeof content === "string" && content.length > 0 ? [content] : null;
  }
  if (tag === "button") {
    const label = textContent(value.text);
    if (!label) return null;
    let text = `[${label}]`;
    if ("confirm" in value) {
      const confirm = value.confirm;
      if (!isPlainRecord(confirm)) return null;
      const title = textContent(confirm.title);
      const body = textContent(confirm.text);
      if (!title || !body) return null;
      text += `(confirm:${JSON.stringify(`${title}: ${body}`)})`;
    }
    return [text];
  }
  const children = tag === "column_set" ? value.columns : tag === "column" ? value.elements : null;
  if (!Array.isArray(children)) return null;
  const lines: string[] = [];
  const buttonLabels: string[] = [];
  for (const child of children) {
    const childLines = cardV2ElementLines(child);
    if (childLines === null) return null;
    if (
      isPlainRecord(child) &&
      child.tag === "column" &&
      Array.isArray(child.elements) &&
      child.elements.every((item) => isPlainRecord(item) && item.tag === "button")
    ) {
      buttonLabels.push(...childLines);
    } else {
      lines.push(...childLines);
    }
  }
  if (buttonLabels.length > 0) lines.push(buttonLabels.join(" "));
  return lines;
}

function normalizedCardV2Text(card: Record<string, unknown>): string | null {
  const header = card.header;
  const body = card.body;
  if (!isPlainRecord(header) || !isPlainRecord(body)) return null;
  const title = textContent(header.title);
  const subtitle = textContent(header.subtitle);
  const elements = body.elements;
  const tags = header.text_tag_list;
  if (!title || !Array.isArray(elements) || elements.length === 0) return null;
  let attributes = `title="${title}"`;
  if (subtitle) attributes += ` subtitle="${subtitle}"`;
  const lines = [`<card ${attributes}>`];
  if (tags !== undefined && tags !== null) {
    if (!Array.isArray(tags)) return null;
    for (const item of tags) {
      if (!isPlainRecord(item)) return null;
      const text = textContent(item.text);
      if (!text) return null;
      lines.push(`「${text}」`);
    }
  }
  for (const element of elements) {
    const elLines = cardV2ElementLines(element);
    if (elLines === null) return null;
    lines.push(...elLines);
  }
  lines.push("</card>");
  return lines.join("\n");
}

/** Normalize a Card 1.0 or Card 2.0 JSON payload into Lark's canonical userDSL text projection. */
export function normalizedCardText(card: Record<string, unknown>): string | null {
  if (card.schema === "2.0") return normalizedCardV2Text(card);
  const header = card.header;
  const elements = card.elements;
  if (!isPlainRecord(header) || !Array.isArray(elements) || elements.length === 0) return null;
  const titleObj = header.title;
  const title = isPlainRecord(titleObj) ? titleObj.content : null;
  if (typeof title !== "string") return null;

  let paragraphs: unknown[] = elements;
  let footer: string | null = null;
  if (
    elements.length >= 3 &&
    isPlainRecord(elements[elements.length - 2]) &&
    Object.keys(elements[elements.length - 2] as Record<string, unknown>).length === 1 &&
    (elements[elements.length - 2] as Record<string, unknown>).tag === "hr"
  ) {
    const note = elements[elements.length - 1];
    if (
      isPlainRecord(note) &&
      note.tag === "note" &&
      Array.isArray(note.elements) &&
      note.elements.length === 1 &&
      isPlainRecord(note.elements[0]) &&
      note.elements[0].tag === "plain_text" &&
      typeof note.elements[0].content === "string"
    ) {
      footer = note.elements[0].content;
      paragraphs = elements.slice(0, -2);
    } else {
      return null;
    }
  }

  const lines = [`<card title="${title}">`];
  for (const paragraph of paragraphs) {
    if (
      isPlainRecord(paragraph) &&
      Object.keys(paragraph).length === 2 &&
      paragraph.tag === "div" &&
      isPlainRecord(paragraph.text) &&
      (paragraph.text.tag === "lark_md" || paragraph.text.tag === "plain_text") &&
      typeof paragraph.text.content === "string"
    ) {
      lines.push(paragraph.text.content);
    } else {
      return null;
    }
  }
  if (footer) lines.push("---", `📝 ${footer}`);
  lines.push("</card>");
  return lines.join("\n");
}

export function cardProjectionMatches(
  observed: Record<string, unknown>,
  expected: Record<string, unknown>,
): boolean {
  if (deepEqual(observed, expected)) return true;
  const obsText = normalizedCardText(observed);
  const expText = normalizedCardText(expected);
  return obsText !== null && expText !== null && obsText === expText;
}

function parseCardContent(content: unknown): Record<string, unknown> | null {
  if (isPlainRecord(content)) return content;
  if (typeof content !== "string") return null;
  try {
    const parsed = JSON.parse(content);
    return isPlainRecord(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

export function messageCardMatches(
  value: Record<string, unknown>,
  expected: Record<string, unknown> | null,
  allowNormalized = true,
): boolean {
  if (!expected) return false;
  const observed = parseCardContent(isPlainRecord(value.body) ? value.body.content : null);
  if (observed && deepEqual(observed, expected)) return true;
  if (!allowNormalized) return false;
  if (observed && cardProjectionMatches(observed, expected)) return true;
  const content = value.content;
  return typeof content === "string" && content === normalizedCardText(expected);
}

/** Parse 13-digit ms or 16-digit us Lark callback timestamp into UTC ISO-8601 Z string. */
export function parseCallbackTimestamp(value: unknown, subject: string): string {
  const token = String(value ?? "").trim();
  if (!/^\d+$/.test(token) || (token.length !== 13 && token.length !== 16)) {
    const err = new Error(`${subject} callback timestamp is invalid`);
    err.name = "ValueError";
    throw err;
  }
  return formatLarkUtc(new Date(Number(token.slice(0, 13))), Number(token.slice(13)));
}

function larkCardV2FallbackMatchesTitle(
  observed: Record<string, unknown>,
  expectedTitle: string,
): boolean {
  const keys = Object.keys(observed).sort();
  if (keys.length !== 2 || keys[0] !== "elements" || keys[1] !== "title") return false;
  const elements = observed.elements;
  if (observed.title !== expectedTitle || !Array.isArray(elements)) return false;
  const leaves: Record<string, unknown>[] = [];
  const collect = (val: unknown): boolean => {
    if (Array.isArray(val)) return val.length > 0 && val.every((item) => collect(item));
    if (!isPlainRecord(val) || (val.tag !== "img" && val.tag !== "text")) return false;
    leaves.push(val);
    return true;
  };
  return collect(elements) && leaves.some((item) => item.tag === "img");
}

export function larkCardV2FallbackMatches(
  observed: Record<string, unknown>,
  expected: Record<string, unknown>,
): boolean {
  if (expected.schema !== "2.0") return false;
  const header = expected.header;
  if (!isPlainRecord(header)) return false;
  const titleObj = header.title;
  const subtitleObj = header.subtitle;
  const title = isPlainRecord(titleObj) ? titleObj.content : null;
  const subtitle = isPlainRecord(subtitleObj) ? subtitleObj.content : null;
  const expectedTitle = [title, subtitle]
    .filter((item): item is string => typeof item === "string" && item.length > 0)
    .join("\n");
  return larkCardV2FallbackMatchesTitle(observed, expectedTitle);
}

export function callbackCardContentMatches(
  value: unknown,
  expected: Record<string, unknown>,
): boolean {
  let observed: unknown = value;
  if (typeof value === "string") {
    if (!value) return false;
    try {
      observed = JSON.parse(value);
    } catch {
      return value === normalizedCardText(expected);
    }
  }
  return (
    isPlainRecord(observed) &&
    (cardProjectionMatches(observed, expected) || larkCardV2FallbackMatches(observed, expected))
  );
}

export function findMessageById(
  value: unknown,
  messageId: string,
): Record<string, unknown> | null {
  if (isPlainRecord(value)) {
    if (String(value.message_id ?? "") === messageId) return value;
    for (const child of Object.values(value)) {
      const found = findMessageById(child, messageId);
      if (found) return found;
    }
  } else if (Array.isArray(value)) {
    for (const child of value) {
      const found = findMessageById(child, messageId);
      if (found) return found;
    }
  }
  return null;
}

export function findFirstTenantKey(value: unknown): string | null {
  if (isPlainRecord(value)) {
    const candidate = value.tenant_key;
    if (typeof candidate === "string" && candidate.length > 0) return candidate;
    for (const child of Object.values(value)) {
      const found = findFirstTenantKey(child);
      if (found) return found;
    }
  } else if (Array.isArray(value)) {
    for (const child of value) {
      const found = findFirstTenantKey(child);
      if (found) return found;
    }
  }
  return null;
}

export function findMemberTenantKey(value: unknown, operatorId: string): string | null {
  if (isPlainRecord(value)) {
    const identities = new Set(
      ["member_id", "open_id", "operator_id", "id"].map((k) => String(value[k] ?? "")),
    );
    const tenantKey = value.tenant_key;
    if (identities.has(operatorId) && typeof tenantKey === "string" && tenantKey.length > 0) {
      return tenantKey;
    }
    for (const child of Object.values(value)) {
      const found = findMemberTenantKey(child, operatorId);
      if (found) return found;
    }
  } else if (Array.isArray(value)) {
    for (const child of value) {
      const found = findMemberTenantKey(child, operatorId);
      if (found) return found;
    }
  }
  return null;
}

// The provider may hide callback values. Compare all visible controls, in order.
// The click itself must still match a value in the original outbound journal.
function stewardElementMatches(actual: unknown, original: unknown): boolean {
  if (deepEqual(actual, original)) return true;
  if (!isPlainRecord(original) || !isPlainRecord(actual)) return false;
  if (original.tag === "div" && isPlainRecord(original.text) && original.text.tag === "plain_text") {
    return deepEqual(actual, { ...original, text: { ...original.text, tag: "lark_md" } });
  }
  const buttons = original.actions;
  if (original.tag !== "action" || actual.tag !== "action" || Object.keys(actual).length !== 2 ||
      !Array.isArray(actual.actions) || !Array.isArray(buttons) || actual.actions.length !== buttons.length) {
    return false;
  }
  const ids = new Set<string>();
  return actual.actions.every((button, i) => {
    const source = buttons[i];
    if (!isPlainRecord(button) || !isPlainRecord(source) || source.tag !== "button" ||
        Object.keys(source).length !== 4 || !("value" in source) || !("type" in source) ||
        !isPlainRecord(source.text)) return false;
    const id = button.custom_action_id;
    if (typeof id !== "string" || !id || Array.from(id).length > 200 || ids.has(id)) return false;
    ids.add(id);
    return deepEqual(button, {
      tag: "button", type: source.type, custom_action_id: id, behaviors: [{ type: "callback" }],
      text: deepEqual(button.text, source.text) ? source.text : { ...source.text, i18n: {} },
    });
  });
}

function stewardCardMatches(content: unknown, expected: Record<string, unknown>): boolean {
  const card = parseCardContent(content);
  if (!card || Object.keys(card).some(k => !["config", "header", "elements"].includes(k))) return false;
  const config = card.config === undefined ? {} : card.config;
  if (!isPlainRecord(config) || ("enable_forward" in config && config.enable_forward !== false)) return false;
  const { header, elements } = expected;
  if (!isPlainRecord(header) || !isPlainRecord(header.title) || !Array.isArray(elements)) return false;
  return (deepEqual(card.header, header) ||
      deepEqual(card.header, { ...header, title: { ...header.title, i18n: {} } })) &&
    Array.isArray(card.elements) && card.elements.length === elements.length &&
    card.elements.every((item, i) => stewardElementMatches(item, elements[i]));
}

type CallbackSource = {
  payload: unknown;
  messageId: string;
  chatId: string;
  appId: string;
};

function verifiedCallbackMessage(params: CallbackSource): Record<string, unknown> | null {
  const message = findMessageById(params.payload, params.messageId);
  const sender = message && isPlainRecord(message.sender) ? message.sender : null;
  return message && message.deleted !== true && String(message.chat_id ?? "") === params.chatId &&
    sender?.sender_type === "app" && sender.id === params.appId ? message : null;
}

export function verifyCallbackMessageContent(params: CallbackSource): unknown {
  const message = verifiedCallbackMessage(params);
  return message && isPlainRecord(message.body) ? (message.body.content ?? null) : null;
}

export function verifyResultCardReadback(params: CallbackSource & {
  payload: Record<string, unknown>;
  card: Record<string, unknown>;
}): boolean {
  const message = verifiedCallbackMessage(params);
  return params.payload.ok === true && message !== null && messageCardMatches(message, params.card);
}

export function cardCallbackRpcDispatch(payload: Record<string, unknown>): unknown {
  const op = String(payload.op ?? "");
  switch (op) {
    case "callback_timestamp":
      return parseCallbackTimestamp(payload.value, String(payload.subject ?? ""));
    case "normalized_card_text":
      return normalizedCardText(isPlainRecord(payload.card) ? payload.card : {});
    case "card_projection_matches":
      return cardProjectionMatches(
        isPlainRecord(payload.observed) ? payload.observed : {},
        isPlainRecord(payload.expected) ? payload.expected : {},
      );
    case "message_card_matches":
      return messageCardMatches(
        isPlainRecord(payload.value) ? payload.value : {},
        isPlainRecord(payload.expected) ? payload.expected : null,
        payload.allowNormalized !== false,
      );
    case "callback_card_content_matches":
      return callbackCardContentMatches(
        payload.value,
        isPlainRecord(payload.expected) ? payload.expected : {},
      );
    case "verify_callback_card": {
      if (!isPlainRecord(payload.expected) || typeof payload.steward !== "boolean") return null;
      const content = verifyCallbackMessageContent({
        payload: payload.payload,
        messageId: String(payload.messageId ?? ""),
        chatId: String(payload.chatId ?? ""),
        appId: String(payload.appId ?? ""),
      });
      if (content == null || content === "") return null;
      return payload.steward
        ? stewardCardMatches(content, payload.expected)
        : callbackCardContentMatches(content, payload.expected);
    }
    case "verify_operator_membership": {
      const chatTenant = findFirstTenantKey(payload.chatPayload);
      const memberTenant = findMemberTenantKey(
        payload.memberPayload,
        String(payload.operatorId ?? ""),
      );
      return Boolean(chatTenant && memberTenant && chatTenant === memberTenant);
    }
    case "verify_result_card_readback":
      return verifyResultCardReadback({
        payload: isPlainRecord(payload.payload) ? payload.payload : {},
        messageId: String(payload.messageId ?? ""),
        chatId: String(payload.chatId ?? ""),
        appId: String(payload.appId ?? ""),
        card: isPlainRecord(payload.card) ? payload.card : {},
      });
    default: {
      const err = new Error(`unsupported card_callback operation: ${op}`);
      err.name = "ValueError";
      throw err;
    }
  }
}
