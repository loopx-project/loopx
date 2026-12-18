import { canonicalSha256Prefixed } from "./identities.ts";

export const LARK_CARD_V2_MAX_BYTES = 28_000;
export const LARK_CARD_V2_MAX_ELEMENTS = 200;

export type LarkCardHeaderTemplate =
  | "blue"
  | "wathet"
  | "turquoise"
  | "green"
  | "yellow"
  | "orange"
  | "red"
  | "carmine"
  | "violet"
  | "purple"
  | "indigo"
  | "grey"
  | "default";

export interface LarkCardV2ButtonAction {
  readonly text: string;
  readonly type?: "default" | "primary" | "danger";
  readonly value: Record<string, unknown>;
}

export interface BuildLarkCardV2Options {
  readonly title: string;
  readonly subtitle?: string;
  readonly template?: LarkCardHeaderTemplate;
  readonly markdownSections: readonly string[];
  readonly actions?: readonly LarkCardV2ButtonAction[];
  readonly enableForward?: boolean;
  readonly updateMulti?: boolean;
  readonly wideScreenMode?: boolean;
  readonly redactEmails?: boolean;
  readonly maxSectionChars?: number;
}

export interface LarkCardV2Document {
  readonly schema: "2.0";
  readonly config: {
    readonly update_multi: boolean;
    readonly wide_screen_mode: boolean;
    readonly enable_forward?: boolean;
  };
  readonly header: {
    readonly title: {
      readonly tag: "plain_text";
      readonly content: string;
    };
    readonly subtitle?: {
      readonly tag: "plain_text";
      readonly content: string;
    };
    readonly template: LarkCardHeaderTemplate;
  };
  readonly body: {
    readonly elements: readonly Record<string, unknown>[];
  };
}

export interface LarkCardV2BudgetReport {
  readonly ok: boolean;
  readonly byteLength: number;
  readonly elementCount: number;
  readonly contentSha256: string;
  readonly violations: readonly string[];
}

function isEmailLocalChar(ch: string): boolean {
  const code = ch.charCodeAt(0);
  return (
    (code >= 48 && code <= 57) ||
    (code >= 65 && code <= 90) ||
    (code >= 97 && code <= 122) ||
    ch === "." ||
    ch === "_" ||
    ch === "%" ||
    ch === "+" ||
    ch === "-"
  );
}

function isEmailDomainChar(ch: string): boolean {
  const code = ch.charCodeAt(0);
  return (
    (code >= 48 && code <= 57) ||
    (code >= 65 && code <= 90) ||
    (code >= 97 && code <= 122) ||
    ch === "." ||
    ch === "-"
  );
}

function isValidEmailDomain(domain: string): boolean {
  if (domain.length < 3 || domain.startsWith(".") || domain.endsWith(".") || domain.includes("..")) {
    return false;
  }
  const labels = domain.split(".");
  if (labels.length < 2) {
    return false;
  }
  const tld = labels[labels.length - 1] ?? "";
  if (tld.length < 2 || !/^[A-Za-z]{2,24}$/.test(tld)) {
    return false;
  }
  return labels.every(
    (label) => label.length > 0 && !label.startsWith("-") && !label.endsWith("-"),
  );
}

/**
 * Linear-time O(n) email redactor with zero catastrophic regex backtracking.
 */
export function redactEmailsLinear(input: string, replacement = "[redacted-email]"): string {
  if (!input.includes("@")) {
    return input;
  }
  const length = input.length;
  const out: string[] = [];
  let cursor = 0;

  while (cursor < length) {
    const atIndex = input.indexOf("@", cursor);
    if (atIndex === -1) {
      out.push(input.slice(cursor));
      break;
    }

    let localStart = atIndex;
    while (localStart > cursor && isEmailLocalChar(input[localStart - 1] ?? "")) {
      localStart -= 1;
    }
    const localPart = input.slice(localStart, atIndex);

    let domainEnd = atIndex + 1;
    while (domainEnd < length && isEmailDomainChar(input[domainEnd] ?? "")) {
      domainEnd += 1;
    }
    // Trim trailing dot punctuation from sentence-ending email addresses.
    while (domainEnd > atIndex + 1 && input[domainEnd - 1] === ".") {
      domainEnd -= 1;
    }
    const domainPart = input.slice(atIndex + 1, domainEnd);

    if (
      localPart.length > 0 &&
      !localPart.startsWith(".") &&
      !localPart.endsWith(".") &&
      !localPart.includes("..") &&
      isValidEmailDomain(domainPart)
    ) {
      out.push(input.slice(cursor, localStart));
      out.push(replacement);
      cursor = domainEnd;
    } else {
      out.push(input.slice(cursor, atIndex + 1));
      cursor = atIndex + 1;
    }
  }

  return out.join("");
}

/**
 * Split markdown into bounded sections while closing and reopening active fenced
 * code blocks so syntax highlighting never breaks across Card 2.0 elements.
 */
export function splitMarkdownCodeFenceSafe(
  markdown: string,
  maxChunkChars = 3600,
): string[] {
  if (!Number.isInteger(maxChunkChars) || maxChunkChars < 64) {
    throw new Error("maxChunkChars must be an integer >= 64");
  }
  const normalized = markdown.replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  if (normalized.length <= maxChunkChars) {
    return [normalized];
  }

  const lines = normalized.split("\n");
  const chunks: string[] = [];
  let currentLines: string[] = [];
  let currentLen = 0;
  let activeFenceOpen: string | null = null;
  let activeFenceMarker: string | null = null;

  const flushCurrent = (): void => {
    if (currentLines.length === 0) {
      return;
    }
    if (activeFenceMarker !== null) {
      currentLines.push(activeFenceMarker);
    }
    chunks.push(currentLines.join("\n"));
    currentLines = activeFenceOpen !== null ? [activeFenceOpen] : [];
    currentLen = activeFenceOpen !== null ? activeFenceOpen.length + 1 : 0;
  };

  for (const rawLine of lines) {
    const reserveClose = activeFenceMarker !== null ? activeFenceMarker.length + 2 : 0;
    const lineBudget = Math.max(16, maxChunkChars - reserveClose);

    if (rawLine.length > lineBudget && currentLines.length > (activeFenceOpen ? 1 : 0)) {
      flushCurrent();
    }

    if (rawLine.length > lineBudget) {
      let remaining = rawLine;
      while (remaining.length > 0) {
        const available = Math.max(
          16,
          maxChunkChars - currentLen - (activeFenceMarker !== null ? activeFenceMarker.length + 2 : 0),
        );
        const slice = remaining.slice(0, available);
        remaining = remaining.slice(available);
        currentLines.push(slice);
        currentLen += slice.length + 1;
        if (remaining.length > 0) {
          flushCurrent();
        }
      }
    } else {
      if (
        currentLines.length > (activeFenceOpen ? 1 : 0) &&
        currentLen + rawLine.length + 1 + reserveClose > maxChunkChars
      ) {
        flushCurrent();
      }
      currentLines.push(rawLine);
      currentLen += rawLine.length + 1;
    }

    const trimmed = rawLine.trimStart();
    const fenceMatch = /^(`{3,}|~{3,})([^\s`~]*)/.exec(trimmed);
    if (fenceMatch) {
      const marker = fenceMatch[1] ?? "```";
      if (activeFenceMarker === null) {
        activeFenceMarker = marker;
        activeFenceOpen = trimmed;
      } else if (
        trimmed.startsWith(activeFenceMarker) &&
        trimmed.slice(activeFenceMarker.length).trim() === ""
      ) {
        activeFenceMarker = null;
        activeFenceOpen = null;
      }
    }
  }

  if (currentLines.length > 0) {
    if (
      !(
        activeFenceOpen !== null &&
        currentLines.length === 1 &&
        currentLines[0] === activeFenceOpen
      )
    ) {
      if (activeFenceMarker !== null) {
        currentLines.push(activeFenceMarker);
      }
      chunks.push(currentLines.join("\n"));
    }
  }

  return chunks.length > 0 ? chunks : [""];
}

function countCardElementsRecursive(elements: readonly unknown[]): number {
  let count = 0;
  for (const item of elements) {
    if (item === null || typeof item !== "object" || Array.isArray(item)) {
      continue;
    }
    count += 1;
    const record = item as Record<string, unknown>;
    if (Array.isArray(record.elements)) {
      count += countCardElementsRecursive(record.elements);
    }
    if (Array.isArray(record.columns)) {
      for (const col of record.columns) {
        if (col !== null && typeof col === "object" && !Array.isArray(col)) {
          count += 1;
          const colRec = col as Record<string, unknown>;
          if (Array.isArray(colRec.elements)) {
            count += countCardElementsRecursive(colRec.elements);
          }
        }
      }
    }
    if (Array.isArray(record.actions)) {
      count += countCardElementsRecursive(record.actions);
    }
  }
  return count;
}

export function computeLarkCardDigest(card: unknown): string {
  return canonicalSha256Prefixed(card);
}

export function validateLarkCardV2Budget(card: unknown): LarkCardV2BudgetReport {
  const violations: string[] = [];
  if (card === null || typeof card !== "object" || Array.isArray(card)) {
    return {
      ok: false,
      byteLength: 0,
      elementCount: 0,
      contentSha256: computeLarkCardDigest(null),
      violations: ["card must be a JSON object"],
    };
  }
  const record = card as Record<string, unknown>;
  if (record.schema !== "2.0") {
    violations.push("card schema must be '2.0'");
  }
  const body =
    record.body !== null && typeof record.body === "object" && !Array.isArray(record.body)
      ? (record.body as Record<string, unknown>)
      : null;
  const rawElements = body && Array.isArray(body.elements) ? body.elements : null;
  if (rawElements === null || rawElements.length === 0) {
    violations.push("card body.elements must be a non-empty array");
  }
  const elementCount = rawElements ? countCardElementsRecursive(rawElements) : 0;
  if (elementCount > LARK_CARD_V2_MAX_ELEMENTS) {
    violations.push(
      `card element count ${elementCount} exceeds ${LARK_CARD_V2_MAX_ELEMENTS}-element budget`,
    );
  }
  const byteLength = Buffer.byteLength(JSON.stringify(card), "utf-8");
  if (byteLength > LARK_CARD_V2_MAX_BYTES) {
    violations.push(
      `card UTF-8 JSON size ${byteLength} bytes exceeds ${LARK_CARD_V2_MAX_BYTES}-byte ceiling`,
    );
  }
  return {
    ok: violations.length === 0,
    byteLength,
    elementCount,
    contentSha256: computeLarkCardDigest(card),
    violations,
  };
}

export function buildLarkCardV2(options: BuildLarkCardV2Options): {
  readonly card: LarkCardV2Document;
  readonly budget: LarkCardV2BudgetReport;
} {
  const titleText = options.title.trim();
  if (!titleText) {
    throw new Error("Card 2.0 title must be non-empty");
  }
  const shouldRedact = options.redactEmails ?? false;
  const sanitize = (text: string): string => (shouldRedact ? redactEmailsLinear(text) : text);
  const maxSectionChars = options.maxSectionChars ?? 3600;

  const elements: Record<string, unknown>[] = [];
  options.markdownSections.forEach((section, index) => {
    const clean = sanitize(section);
    const splitChunks = splitMarkdownCodeFenceSafe(clean, maxSectionChars);
    for (const chunk of splitChunks) {
      elements.push({
        tag: "markdown",
        content: chunk,
      });
    }
    if (index < options.markdownSections.length - 1) {
      elements.push({ tag: "hr" });
    }
  });

  if (options.actions && options.actions.length > 0) {
    if (elements.length > 0) {
      elements.push({ tag: "hr" });
    }
    for (const action of options.actions) {
      elements.push({
        tag: "button",
        text: {
          tag: "plain_text",
          content: sanitize(action.text.trim()),
        },
        type: action.type ?? "default",
        value: action.value,
      });
    }
  }

  const config: {
    update_multi: boolean;
    wide_screen_mode: boolean;
    enable_forward?: boolean;
  } = {
    update_multi: options.updateMulti ?? true,
    wide_screen_mode: options.wideScreenMode ?? true,
  };
  if (options.enableForward !== undefined) {
    config.enable_forward = options.enableForward;
  }

  const header: {
    title: { tag: "plain_text"; content: string };
    subtitle?: { tag: "plain_text"; content: string };
    template: LarkCardHeaderTemplate;
  } = {
    title: {
      tag: "plain_text",
      content: sanitize(titleText),
    },
    template: options.template ?? "blue",
  };
  if (options.subtitle && options.subtitle.trim()) {
    header.subtitle = {
      tag: "plain_text",
      content: sanitize(options.subtitle.trim()),
    };
  }

  const card: LarkCardV2Document = {
    schema: "2.0",
    config,
    header,
    body: {
      elements,
    },
  };
  const budget = validateLarkCardV2Budget(card);
  if (!budget.ok) {
    const err = new Error(`Lark Card 2.0 budget exceeded: ${budget.violations.join("; ")}`);
    err.name = "ValueError";
    throw err;
  }
  return { card, budget };
}
