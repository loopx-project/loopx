/**
 * Pure TypeScript activity step folding, secret masking, local-path redaction,
 * visible response stream filtering, and agent response parsing for LoopX Chat.
 *
 * Matches:
 * - ``loopx/presentation/codex_activity.py`` (``public_activity_event``,
 *   ``OarActivitySteps``, ``_mask_secrets``, ``strip_thinking_boilerplate``)
 * - ``loopx/chat.py`` (``VisibleResponseStreamFilter``, ``parse_agent_response``,
 *   ``redact_response_markdown``, ``_turn_prompt``)
 */
import { createHash } from "node:crypto";

import type { JsonObject } from "../effect_program.ts";
import { isRecord } from "./chat_store_io.ts";

export const CHAT_AGENT_RESPONSE_SCHEMA_VERSION = "loopx_chat_agent_response_v0";
export const CHAT_REVIEW_OPEN_TAG = "<loopx-review-json>";
export const CHAT_REVIEW_CLOSE_TAG = "</loopx-review-json>";

export const CHAT_RESPONSE_EXAMPLE_SUFFIX =
  "\n\nAfter the visible answer, append the envelope below. " +
  "Use both tags verbatim, including when returning an existing report. " +
  "Write nothing after the closing tag.\n" +
  CHAT_REVIEW_OPEN_TAG +
  JSON.stringify({
    schema_version: CHAT_AGENT_RESPONSE_SCHEMA_VERSION,
    message: "",
    proposals: [],
    protected_action: null,
    goal_draft: null,
    context_handoff: null,
    gate: null,
    unfinished_work: null,
  }) +
  CHAT_REVIEW_CLOSE_TAG;

const TITLE_LIMIT = 160;
const DETAIL_LIMIT = 4000;
const REASONING_UPDATE_INTERVAL_MS = 1500;
const ACTIVITY_UPDATE_INTERVAL_MS = 5000;
const STEP_ID_RE = /^[A-Za-z0-9._:-]{1,120}$/;
const SHELL_WRAPPER_RE = /^(?:\/\S*\/)?(?:ba|z|)sh\s+-l?c\s+([\s\S]+)$/;

const SHELL_VALUE = String.raw`(?:'[^']*(?:'|$)|"(?:\\.|[^"\\])*(?:"|$)|\\.|[^\s'"\\;&|])+`;
const HEADER_VALUE = String.raw`(?:'[^']*(?:'|$)|"(?:\\.|[^"\\])*(?:"|$)|[^\s'";&|]+)`;
export const PROVIDER_TOKEN_SHAPE_SOURCE = [
  String.raw`\bgh[pousr]_[a-z0-9]{16,}\b`,
  String.raw`\bgithub_pat_[a-z0-9_]{20,}`,
  String.raw`\b(?:akia|asia)[a-z0-9]{16}\b`,
  String.raw`\bxox[baprs]-[a-z0-9-]{10,}`,
  String.raw`\baiza[a-z0-9_-]{20,}`,
  String.raw`\b(?:sk|rk)_(?:live|test)_[a-z0-9]{12,}`,
  String.raw`\bsk-(?:proj|svcacct|admin)-[a-z0-9_-]{20,}`,
  String.raw`\bsk-ant-[a-z0-9_-]{20,}`,
  String.raw`\bnpm_[a-z0-9]{20,}`,
  String.raw`\bpypi-[a-z0-9_-]{20,}`,
  String.raw`\beyj[a-z0-9_-]{10,}\.[a-z0-9_-]{10,}\.[a-z0-9_-]{10,}\b`,
].join("|");

const SECRET_PATTERNS: readonly RegExp[] = [
  new RegExp(String.raw`(\bauthorization\s*:\s*)(?:bearer\s+|basic\s+)?` + HEADER_VALUE, "gi"),
  new RegExp(String.raw`(\bbearer\s+)` + HEADER_VALUE, "gi"),
  new RegExp(
    String.raw`(--?[a-z0-9-]*(?:token|secret|password|passwd|api-?key)[a-z0-9-]*(?:\s*=\s*|\s+))` +
      SHELL_VALUE,
    "gi",
  ),
  new RegExp(
    String.raw`(\b[a-z0-9_]*(?:token|secret|password|passwd|api_?key)[a-z0-9_]*\s*=\s*)` +
      SHELL_VALUE,
    "gi",
  ),
  /()\b(?:sk|ghp|gho|ghs|github_pat|xox[abp])[-_][A-Za-z0-9_-]{12,}/g,
  new RegExp(`()(?:${PROVIDER_TOKEN_SHAPE_SOURCE})`, "gi"),
];

const STEP_PATH_RE =
  /(?<url>\b[A-Za-z][A-Za-z0-9+.-]*:\/\/[^\s`'"<>]+)|(?<quote>['"])(?<quotedPath>(?:\/|[A-Za-z]:[\\/]).*?)\k<quote>|(?<path>(?<![A-Za-z0-9_./\\])(?:\/|[A-Za-z]:[\\/])[^\s`'"<>;&|]*)/g;

const CHAT_LOCAL_PATH_SURFACE_RE =
  /(?<![:/A-Za-z0-9])(?:\/(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data|workspace|workspaces)\/[^\s`'"<>]+|[A-Za-z]:[\\/][^\s`'"<>]+|\\\\[A-Za-z0-9_.-]+\\[^\s`'"<>]+)/gi;

const ABSOLUTE_LOCAL_PATH_RE =
  /(?<![A-Za-z0-9])(?:\/(?:Users|home|private|tmp|var)\/[^\s`'"<>]+|[A-Za-z]:[\\/][^\s`'"<>]+)/;

const VALID_GOAL_ID_RE = /^[A-Za-z0-9._-]{1,160}$/;
const VALID_PRIORITIES = new Set(["P0", "P1", "P2"]);

const BOILERPLATE_THINKING_PREFIXES = new Set([
  "i'm thinking through how to approach this.",
  "thinking through how to approach this.",
]);

const ITEM_KIND_MAP: Readonly<Record<string, string>> = {
  reasoning: "reasoning",
  commandExecution: "command",
  mcpToolCall: "tool",
  dynamicToolCall: "tool",
  webSearch: "search",
  fileChange: "file_change",
};

const FAILED_STATUSES = new Set(["failed", "declined"]);

const OAR_COMMAND_TOOLS = new Set([
  "bash",
  "command",
  "commandexecution",
  "exec",
  "exec_command",
  "execute_command",
  "run_command",
  "run_terminal_cmd",
  "shell",
  "terminal",
]);
const OAR_READ_TOOLS = new Set([
  "cat",
  "read",
  "read_file",
  "view",
  "view_code_item",
  "view_file",
  "view_file_outline",
]);
const OAR_LIST_TOOLS = new Set([
  "find",
  "find_by_name",
  "glob",
  "list_dir",
  "list_directory",
  "ls",
]);
const OAR_GREP_TOOLS = new Set([
  "grep",
  "grep_search",
  "rg",
  "ripgrep",
  "search_code",
]);
const OAR_WEB_SEARCH_TOOLS = new Set([
  "read_url_content",
  "search_web",
  "web_search",
  "websearch",
]);
const OAR_EDIT_TOOLS = new Set([
  "apply_patch",
  "create_file",
  "delete_file",
  "edit",
  "edit_file",
  "filechange",
  "multi_edit",
  "multi_replace_file_content",
  "notebook_edit",
  "replace",
  "replace_file_content",
  "str_replace_editor",
  "write",
  "write_file",
]);
const OAR_OMITTED_INPUT_KEYS = new Set([
  "body",
  "content",
  "contents",
  "data",
  "data_url",
  "diff",
  "edits",
  "input",
  "message",
  "new_str",
  "new_string",
  "old_str",
  "old_string",
  "patch",
  "prompt",
  "replacement",
  "script",
  "system_prompt",
  "systemprompt",
  "target",
  "text",
]);
const OAR_SENSITIVE_KEY_PARTS = [
  "token",
  "secret",
  "password",
  "passwd",
  "apikey",
  "api_key",
  "auth",
  "credential",
  "cookie",
  "private_key",
  "privatekey",
];

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function limitText(text: string, maxLen: number): string {
  return text.length <= maxLen ? text : `${text.slice(0, maxLen - 1).trimEnd()}…`;
}

function stepId(value: unknown): string {
  const raw = value === null || value === undefined ? "" : String(value);
  if (STEP_ID_RE.test(raw)) return raw;
  const digest = createHash("sha256").update(raw, "utf8").digest("hex").slice(0, 16);
  return `step_${digest}`;
}

export function maskSecrets(text: string): string {
  let result = text;
  for (const pattern of SECRET_PATTERNS) {
    result = result.replace(pattern, (_match, prefix: string) => `${prefix}***`);
  }
  return result;
}

export function stripThinkingBoilerplate(value: unknown): string {
  if (typeof value !== "string" || !value.trim()) return "";
  const lines = value.split(/\r?\n/);
  let idx = 0;
  while (idx < lines.length) {
    const stripped = lines[idx]!.trim();
    if (!stripped || BOILERPLATE_THINKING_PREFIXES.has(stripped.toLowerCase())) {
      idx += 1;
      continue;
    }
    break;
  }
  return lines.slice(idx).join("\n").trim();
}

function unwrapShell(command: string): string {
  const trimmed = command.trim();
  const match = SHELL_WRAPPER_RE.exec(trimmed);
  if (!match) return trimmed;
  const body = match[1]!.trim();
  const singleQuoted = /^'([^']*)'$/.exec(body);
  if (singleQuoted) return singleQuoted[1]!;
  const doubleQuoted = /^"((?:\\.|[^"\\])*)"$/.exec(body);
  if (doubleQuoted) return doubleQuoted[1]!.replace(/\\(.)/g, "$1");
  return body;
}

/**
 * Preserve legacy event identity without replaying unqualified reasoning.
 */
export function publicActivityEvent(event: JsonObject): JsonObject {
  const payload = event.payload;
  if (!isRecord(payload)) return event;
  const step = payload.step;
  if (!isRecord(step) || step.kind !== "reasoning" || step.reasoning_summary === true) {
    return event;
  }
  const safe: JsonObject = {};
  for (const key of ["id", "kind", "state", "duration_ms"]) {
    if (Object.hasOwn(step, key)) {
      safe[key] = step[key];
    }
  }
  safe.title = "";
  return { ...event, payload: { ...payload, step: safe } };
}

function protectedPathReplacements(protectedPaths: readonly string[]): [string, string][] {
  const pairs: [string, string][] = [];
  for (let i = 0; i < protectedPaths.length; i += 1) {
    const raw = String(protectedPaths[i] ?? "").replace(/[/\\]+$/, "");
    if (!raw) continue;
    const label = i === 0 ? "[project]" : "[local-path]";
    const jsonEscaped = JSON.stringify(raw).slice(1, -1);
    pairs.push([raw, label]);
    if (jsonEscaped !== raw) {
      pairs.push([jsonEscaped, label]);
    }
  }
  pairs.sort((a, b) => b[0].length - a[0].length);
  return pairs;
}

function safeDecodeURIComponent(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

function hasParentSegment(value: string): boolean {
  const decoded = safeDecodeURIComponent(value).replace(/\\/g, "/");
  return decoded.split("/").includes("..");
}

function normalizePathParts(value: string, foldCase: boolean): string[] {
  const decoded = safeDecodeURIComponent(value).replace(/\\/g, "/");
  const cased = foldCase && /^[A-Za-z]:\//.test(decoded) ? decoded.toLowerCase() : decoded;
  const absolute = cased.startsWith("/") || /^[A-Za-z]:\//.test(cased);
  const driveRe = foldCase ? /^[a-z]:$/ : /^[A-Za-z]:$/;
  const parts: string[] = [];
  for (const part of cased.split("/")) {
    if (!part || part === ".") continue;
    if (part === "..") {
      if (
        parts.length > 0 &&
        parts[parts.length - 1] !== ".." &&
        !(parts.length === 1 && driveRe.test(parts[0]!))
      ) {
        parts.pop();
      } else if (!absolute) {
        parts.push(part);
      }
      continue;
    }
    parts.push(part);
  }
  return parts;
}

type RootCharOption = readonly [string, boolean];
type RootCharAtoms = readonly RootCharOption[];

function rootCharacterAtoms(ch: string, isWindows: boolean): RootCharAtoms {
  if (ch === "/" || ch === "\\") {
    return [
      ["/", false],
      ["\\", false],
      ["%2F", true],
      ["%5C", true],
    ];
  }
  if (isWindows && ch.toLowerCase() !== ch.toUpperCase()) {
    const variants = new Set([ch, ch.toLowerCase(), ch.toUpperCase()]);
    const options: RootCharOption[] = [];
    for (const v of variants) {
      options.push([v, true]);
      const encoded = [...Buffer.from(v, "utf8")]
        .map((b) => `%${b.toString(16).toUpperCase().padStart(2, "0")}`)
        .join("");
      options.push([encoded, true]);
    }
    return options;
  }
  const encoded = [...Buffer.from(ch, "utf8")]
    .map((b) => `%${b.toString(16).toUpperCase().padStart(2, "0")}`)
    .join("");
  return [
    [ch, false],
    [encoded, true],
  ];
}

function protectedRootAtoms(root: string): RootCharAtoms[] {
  const isWindows = /^[A-Za-z]:[/\\]/.test(root);
  const atoms: RootCharAtoms[] = [];
  for (const ch of root) {
    atoms.push(rootCharacterAtoms(ch, isWindows));
  }
  atoms.push([
    ["/", false],
    ["\\", false],
    ["%2F", true],
    ["%5C", true],
  ]);
  return atoms;
}

function compileLocalPathPattern(replacements: readonly [string, string][]): RegExp {
  if (replacements.length === 0) {
    return new RegExp(CHAT_LOCAL_PATH_SURFACE_RE.source, "gi");
  }
  const sep = String.raw`(?:[/\\]|%2[fF]|%5[cC])`;
  const roots = replacements
    .map(([raw]) =>
      raw
        .split(/[/\\]/)
        .map((part) => escapeRegExp(part))
        .join(sep),
    )
    .join("|");
  return new RegExp(
    String.raw`(?<![:/A-Za-z0-9_.\\])(?:${roots})(?=$|${sep}|[\s\`'"<>.,;:!?)}\]])(?:${sep}[^\s\`'"<>()\[\]{}，。！？]*)?|(?<![:/A-Za-z0-9_.\\])\/[^\s\`'"<>()\[\]{}，。！？]+|${CHAT_LOCAL_PATH_SURFACE_RE.source}`,
    "gi",
  );
}

/**
 * Redact absolute local paths from operator-facing text.
 */
export function redactLocalPaths(
  text: string,
  protectedPaths: readonly string[] = [],
  projectRelative = false,
): string {
  let input = String(text ?? "");
  const replacements = protectedPathReplacements(protectedPaths);
  const privateRoots = replacements
    .filter(([, label]) => label === "[local-path]")
    .map(([raw]) => normalizePathParts(raw, true));
  const pattern = compileLocalPathPattern(replacements);

  // Hide file:// URLs first.
  input = input.replace(/\bfile:\/\/[^\s`'"<>)]+/gi, "[local-path]");

  return input.replace(pattern, (matched) => {
    let candidate = matched;
    let suffix = "";
    const trimmed = matched.replace(/[.,;:!?)\]}]+$/, "");
    if (trimmed !== matched) {
      suffix = matched.slice(trimmed.length);
      candidate = trimmed;
    }
    const candidateForms = [
      candidate.replace(/%(?:2f|5c)/gi, "/").replace(/\\/g, "/"),
      safeDecodeURIComponent(candidate).replace(/\\/g, "/"),
    ];
    const parentTraversal = hasParentSegment(candidate);
    if (parentTraversal) {
      for (const [raw, label] of replacements) {
        const normalizedRoot = safeDecodeURIComponent(raw).replace(/\\/g, "/");
        if (
          candidateForms.some(
            (val) => val === normalizedRoot || val.startsWith(`${normalizedRoot}/`),
          )
        ) {
          return `${label}${suffix}`;
        }
      }
    }
    const candidatePartsList = candidateForms.map((val) => normalizePathParts(val, true));
    const displayParts = normalizePathParts(candidate, false);
    const hasPrefix = (parts: string[], root: string[]): boolean => {
      if (root.length === 0 || parts.length < root.length) return false;
      return root.every((seg, i) => parts[i] === seg);
    };
    for (const [root, label] of replacements) {
      const rootParts = normalizePathParts(root, true);
      if (!candidatePartsList.some((parts) => hasPrefix(parts, rootParts))) continue;
      if (
        candidatePartsList.some((parts) =>
          privateRoots.some((priv) => hasPrefix(parts, priv)),
        )
      ) {
        return `[local-path]${suffix}`;
      }
      if (label === "[project]" && projectRelative) {
        if (parentTraversal) return `[project]${suffix}`;
        const rel = displayParts.slice(rootParts.length);
        if (rel.length > 0 && !rel.includes("..")) {
          return `./${rel.join("/")}${suffix}`;
        }
      }
      return `${label}${suffix}`;
    }
    // Generic absolute path matching surface pattern (avoid rewriting short prose slashes like /api/v1).
    if (
      /^\/(?:Users|home|Volumes|private|tmp|var|etc|opt|srv|mnt|root|data|workspace|workspaces)\//i.test(
        candidate,
      ) ||
      /^[A-Za-z]:[\\/]/.test(candidate) ||
      /^\\\\[A-Za-z0-9_.-]+\\/.test(candidate)
    ) {
      return `[local-path]${suffix}`;
    }
    return matched;
  });
}

function splitLinesKeepEnds(text: string): string[] {
  const lines: string[] = [];
  let start = 0;
  for (let i = 0; i < text.length; i += 1) {
    if (text[i] === "\n") {
      lines.push(text.slice(start, i + 1));
      start = i + 1;
    }
  }
  if (start < text.length) lines.push(text.slice(start));
  return lines;
}

export function redactResponseMarkdown(
  text: string,
  protectedPaths: readonly string[] = [],
): string {
  const lines: string[] = [];
  let fence: [string, number] | null = null;
  for (const line of splitLinesKeepEnds(String(text ?? ""))) {
    const marker = /^ {0,3}(`{3,}|~{3,})/.exec(line);
    if (fence !== null) {
      lines.push(line);
      if (
        marker &&
        marker[1]![0] === fence[0] &&
        marker[1]!.length >= fence[1] &&
        !line.slice(marker[0].length).trim()
      ) {
        fence = null;
      }
      continue;
    }
    if (marker) {
      fence = [marker[1]![0]!, marker[1]!.length];
      lines.push(line);
      continue;
    }
    const edits: [number, number, string][] = [];
    let cursor = 0;
    let ticks = 0;
    while (cursor < line.length) {
      if (line[cursor] === "\\" && ticks === 0) {
        cursor += 2;
        continue;
      }
      if (line[cursor] === "`") {
        let end = cursor + 1;
        while (end < line.length && line[end] === "`") end += 1;
        const size = end - cursor;
        ticks = ticks === 0 ? size : size === ticks ? 0 : ticks;
        cursor = end;
        continue;
      }
      if (ticks > 0 || line[cursor] !== "[") {
        cursor += 1;
        continue;
      }
      const start = cursor;
      let end = cursor + 1;
      let depth = 1;
      while (end < line.length && depth > 0) {
        if (line[end] === "\\") {
          end += 2;
          continue;
        }
        depth += (line[end] === "[" ? 1 : 0) - (line[end] === "]" ? 1 : 0);
        end += 1;
      }
      if (depth > 0 || line[end] !== "(") {
        cursor = end;
        continue;
      }
      const destStart = end + 1;
      let close = end + 1;
      depth = 1;
      while (close < line.length && depth > 0) {
        if (line[close] === "\\") {
          close += 2;
          continue;
        }
        depth += (line[close] === "(" ? 1 : 0) - (line[close] === ")" ? 1 : 0);
        close += 1;
      }
      if (depth > 0) {
        cursor = close;
        continue;
      }
      const destination = line.slice(destStart, close - 1);
      let decoded = destination;
      try {
        decoded = decodeURIComponent(destination);
      } catch {
        decoded = destination;
      }
      const isLocal =
        decoded.replace(/^[< ]+/, "").toLowerCase().startsWith("file:") ||
        redactLocalPaths(destination, protectedPaths) !== destination ||
        redactLocalPaths(decoded, protectedPaths) !== decoded;
      if (isLocal) {
        const imgStart = start > 0 && line[start - 1] === "!" ? start - 1 : start;
        edits.push([imgStart, close, line.slice(start + 1, end - 1)]);
      }
      cursor = close;
    }
    let out = "";
    let pos = 0;
    for (const [s, e, label] of edits) {
      out += line.slice(pos, s) + label;
      pos = e;
    }
    out += line.slice(pos);
    lines.push(out);
  }
  return redactLocalPaths(lines.join(""), protectedPaths, true);
}

/**
 * Find the end index of a single JSON value starting at ``startIndex``, or
 * ``-1`` when incomplete or invalid.
 */
function jsonRawDecodeEnd(text: string, startIndex: number): number {
  let i = startIndex;
  while (i < text.length && /\s/.test(text[i]!)) i += 1;
  if (i >= text.length) return -1;
  const ch = text[i]!;
  if (ch === "{") {
    let depth = 0;
    let inString = false;
    for (let p = i; p < text.length; p += 1) {
      const c = text[p]!;
      if (inString) {
        if (c === "\\") {
          p += 1;
        } else if (c === '"') {
          inString = false;
        }
        continue;
      }
      if (c === '"') {
        inString = true;
      } else if (c === "{") {
        depth += 1;
      } else if (c === "}") {
        depth -= 1;
        if (depth === 0) {
          try {
            JSON.parse(text.slice(i, p + 1));
            return p + 1;
          } catch {
            return -1;
          }
        }
      }
    }
    return -1;
  }
  if (ch === '"') {
    for (let p = i + 1; p < text.length; p += 1) {
      const c = text[p]!;
      if (c === "\\") {
        p += 1;
      } else if (c === '"') {
        try {
          JSON.parse(text.slice(i, p + 1));
          return p + 1;
        } catch {
          return -1;
        }
      }
    }
    return -1;
  }
  return -1;
}

function reviewOpenings(
  text: string,
  initialCodeTicks = 0,
): { openings: number[]; codeTicks: number; uncertain: number | null } {
  const openings: number[] = [];
  let codeTicks = initialCodeTicks;
  const tokens = new RegExp(`\`+|${escapeRegExp(CHAT_REVIEW_OPEN_TAG)}`, "g");
  let cursor = 0;
  while (cursor <= text.length) {
    tokens.lastIndex = cursor;
    const token = tokens.exec(text);
    if (!token) break;
    cursor = token.index + token[0].length;
    const value = token[0];
    if (codeTicks === 0) {
      let preceding = token.index - 1;
      while (preceding >= 0 && text[preceding] === "\\") preceding -= 1;
      if ((token.index - 1 - preceding) % 2 === 1) {
        continue;
      }
    }
    if (value.startsWith("`")) {
      if (codeTicks === 0) {
        codeTicks = value.length;
      } else if (value.length === codeTicks) {
        codeTicks = 0;
      }
      continue;
    }
    let bodyStart = cursor;
    while (bodyStart < text.length && /\s/.test(text[bodyStart]!)) bodyStart += 1;
    const bodyEnd = jsonRawDecodeEnd(text, bodyStart);
    if (codeTicks > 0) {
      if (text[bodyStart] === "{") {
        if (bodyEnd < 0) {
          return { openings, codeTicks, uncertain: token.index };
        }
        let close = bodyEnd;
        while (close < text.length && /\s/.test(text[close]!)) close += 1;
        if (!text.startsWith(CHAT_REVIEW_CLOSE_TAG, close)) {
          return { openings, codeTicks, uncertain: token.index };
        }
        cursor = close + CHAT_REVIEW_CLOSE_TAG.length;
      }
      let foundClosing = false;
      const tickScan = /`+/g;
      tickScan.lastIndex = cursor;
      while (true) {
        const m = tickScan.exec(text);
        if (!m) break;
        if (m[0].length === codeTicks) {
          foundClosing = true;
          break;
        }
      }
      if (!foundClosing) {
        return { openings, codeTicks, uncertain: token.index };
      }
    } else {
      openings.push(token.index);
      if (bodyEnd >= 0) {
        cursor = bodyEnd;
      }
    }
  }
  return { openings, codeTicks, uncertain: null };
}

/**
 * Stream safe operator text while withholding the structured review envelope.
 */
export class VisibleResponseStreamFilter {
  private static readonly FLUSH_BOUNDARIES = new Set(["\n", "。", "！", "？"]);
  private static readonly SPACED_SENTENCE_ENDINGS = new Set([".", "!", "?"]);
  private static readonly MAX_PENDING_CHARS = 160;

  private readonly protectedPaths: readonly string[];
  private readonly localPathPattern: RegExp;
  private readonly partialProtectedRootAtoms: readonly (readonly RootCharAtoms[])[];
  private markerPending = "";
  private visiblePending = "";
  private envelopeStarted = false;
  private codeTicks = 0;

  constructor(options: { protectedPaths?: readonly string[] } = {}) {
    this.protectedPaths = [...(options.protectedPaths ?? [])];
    const replacements = protectedPathReplacements(this.protectedPaths);
    this.localPathPattern = compileLocalPathPattern(replacements);
    this.partialProtectedRootAtoms = replacements.map(([root]) =>
      protectedRootAtoms(`${root.replace(/[/\\]+$/, "")}/`),
    );
  }

  private isPartialProtectedRoot(pending: string): boolean {
    for (const atoms of this.partialProtectedRootAtoms) {
      let positions = new Set<number>([0]);
      for (const options of atoms) {
        const nextPositions = new Set<number>();
        for (const pos of positions) {
          const remaining = pending.slice(pos);
          if (!remaining) return true;
          for (const [token, caseInsensitive] of options) {
            const comparable = caseInsensitive ? remaining.toLowerCase() : remaining;
            const candidate = caseInsensitive ? token.toLowerCase() : token;
            if (candidate.startsWith(comparable)) return true;
            if (comparable.startsWith(candidate)) {
              nextPositions.add(pos + token.length);
            }
          }
        }
        positions = nextPositions;
        if (positions.size === 0) break;
      }
      if (positions.has(pending.length)) return true;
    }
    return false;
  }

  private nextBoundary(pending: string): number {
    let boundary = -1;
    const searchLimit = Math.min(pending.length, VisibleResponseStreamFilter.MAX_PENDING_CHARS);
    for (let i = 0; i < searchLimit; i += 1) {
      const ch = pending[i]!;
      if (VisibleResponseStreamFilter.FLUSH_BOUNDARIES.has(ch)) {
        boundary = i + 1;
      } else if (
        VisibleResponseStreamFilter.SPACED_SENTENCE_ENDINGS.has(ch) &&
        (pending[i + 1] === " " || pending[i + 1] === "\t")
      ) {
        boundary = i + 2;
      }
    }
    if (boundary < 0 && pending.length >= VisibleResponseStreamFilter.MAX_PENDING_CHARS) {
      const prefix = pending.slice(0, VisibleResponseStreamFilter.MAX_PENDING_CHARS + 1);
      const matches: [number, number][] = [];
      this.localPathPattern.lastIndex = 0;
      while (true) {
        const m = this.localPathPattern.exec(pending);
        if (!m || m[0].length === 0) break;
        matches.push([m.index, m.index + m[0].length]);
      }
      let whitespace = -1;
      for (let i = 0; i < prefix.length; i += 1) {
        const ch = prefix[i]!;
        if (
          (ch === " " || ch === "\t") &&
          !matches.some(([s, e]) => s <= i && i < e)
        ) {
          whitespace = i;
        }
      }
      const partialRoot = this.isPartialProtectedRoot(pending);
      if (whitespace >= 0) {
        boundary = whitespace + 1;
      } else if (partialRoot) {
        return -1;
      } else if (!matches.some(([s]) => s < VisibleResponseStreamFilter.MAX_PENDING_CHARS)) {
        boundary = VisibleResponseStreamFilter.MAX_PENDING_CHARS;
      } else {
        for (let i = VisibleResponseStreamFilter.MAX_PENDING_CHARS; i < pending.length; i += 1) {
          if (" \t\r\n`'\"<>".includes(pending[i]!)) {
            boundary = i + 1;
            break;
          }
        }
      }
    }
    return boundary;
  }

  private acceptVisible(text: string, final: boolean): string {
    this.visiblePending += text;
    if (final) {
      const ready = this.visiblePending;
      this.visiblePending = "";
      return redactLocalPaths(ready, this.protectedPaths, true);
    }
    let readyLength = 0;
    while (true) {
      const step = this.nextBoundary(this.visiblePending.slice(readyLength));
      if (step <= 0) break;
      readyLength += step;
    }
    if (readyLength === 0) return "";
    const ready = this.visiblePending.slice(0, readyLength);
    this.visiblePending = this.visiblePending.slice(readyLength);
    return redactLocalPaths(ready, this.protectedPaths, true);
  }

  feed(chunk: string): string {
    if (this.envelopeStarted) return "";
    this.markerPending += String(chunk ?? "");
    let suffixLength = 0;
    const limit = Math.min(this.markerPending.length, CHAT_REVIEW_OPEN_TAG.length - 1);
    for (let len = 1; len <= limit; len += 1) {
      if (this.markerPending.endsWith(CHAT_REVIEW_OPEN_TAG.slice(0, len))) {
        suffixLength = len;
      }
    }
    let cut = this.markerPending.length - suffixLength;
    while (cut > 0 && this.markerPending[cut - 1] === "\\") cut -= 1;
    const tickTail = /\\*`+$/.exec(this.markerPending.slice(0, cut));
    if (tickTail) cut = tickTail.index;
    let visible = this.markerPending.slice(0, cut);
    const scan = reviewOpenings(visible, this.codeTicks);
    this.codeTicks = scan.codeTicks;
    if (scan.openings.length > 0) {
      this.markerPending = "";
      this.envelopeStarted = true;
      return this.acceptVisible(visible.slice(0, scan.openings[0]!), true);
    }
    if (scan.uncertain !== null) {
      cut = scan.uncertain;
      visible = visible.slice(0, cut);
    }
    this.markerPending = this.markerPending.slice(cut);
    return this.acceptVisible(visible, false);
  }

  finish(): string {
    if (!this.envelopeStarted) {
      const scan = reviewOpenings(this.markerPending, this.codeTicks);
      const cut = scan.openings.length > 0 ? scan.openings[0]! : scan.uncertain;
      this.visiblePending +=
        cut === null ? this.markerPending : this.markerPending.slice(0, cut);
    }
    this.markerPending = "";
    return this.acceptVisible("", true);
  }
}

function compactLine(value: unknown, maxLen: number): string {
  return String(value ?? "").split(/\s+/).filter(Boolean).join(" ").slice(0, maxLen).trim();
}

function normalizeGate(
  value: unknown,
  protectedPaths: readonly string[],
): JsonObject | null {
  if (!isRecord(value)) return null;
  const kind = compactLine(value.kind, 80);
  const summary = redactLocalPaths(compactLine(value.summary, 400), protectedPaths);
  if (!kind || !summary) return null;
  const gate: JsonObject = { kind, summary };
  if (typeof value.next_action === "string" && value.next_action.trim()) {
    gate.next_action = redactLocalPaths(compactLine(value.next_action, 400), protectedPaths);
  }
  return gate;
}

function normalizeProposals(
  value: unknown,
  protectedPaths: readonly string[],
): JsonObject[] {
  if (!Array.isArray(value)) return [];
  const proposals: JsonObject[] = [];
  for (const raw of value.slice(0, 5)) {
    if (!isRecord(raw)) continue;
    if (raw.kind !== "todo") continue;
    const goalId = raw.goal_id;
    if (
      goalId !== undefined &&
      goalId !== null &&
      (typeof goalId !== "string" || !VALID_GOAL_ID_RE.test(goalId))
    ) {
      // Never turn an invalid explicit target into an unscoped proposal.
      continue;
    }
    const text = compactLine(
      redactLocalPaths(String(raw.text ?? ""), protectedPaths),
      400,
    );
    if (!text) continue;
    let priority = String(raw.priority ?? "P1").toUpperCase();
    if (!VALID_PRIORITIES.has(priority)) priority = "P1";
    const rationale = compactLine(
      redactLocalPaths(String(raw.rationale ?? ""), protectedPaths),
      500,
    );
    const entry: JsonObject = {
      kind: "todo",
      ...(typeof goalId === "string" ? { goal_id: goalId } : {}),
      text,
      priority,
      rationale,
    };
    proposals.push(entry);
  }
  return proposals;
}

function normalizeProtectedAction(
  value: unknown,
  protectedPaths: readonly string[],
): JsonObject | null {
  if (!isRecord(value)) return null;
  const op = compactLine(value.operation, 40).toLowerCase();
  if (!["merge", "release", "deploy", "delete", "payment"].includes(op)) return null;
  const rawTarget = compactLine(value.target, 200);
  if (!rawTarget || ABSOLUTE_LOCAL_PATH_RE.test(rawTarget)) return null;
  const target = compactLine(redactLocalPaths(rawTarget, protectedPaths), 160);
  if (!target || target !== rawTarget.slice(0, 160).trim()) return null;
  const summary = compactLine(
    redactLocalPaths(String(value.summary ?? ""), protectedPaths),
    300,
  );
  const out: JsonObject = { operation: op, target, summary };
  if (Object.hasOwn(value, "admin_bypass")) {
    if (op !== "merge" || typeof value.admin_bypass !== "boolean") return null;
    out.admin_bypass = value.admin_bypass;
  }
  return out;
}

function salvageMessageFromBody(body: string): string | null {
  const key = /"message"\s*:\s*/.exec(body);
  if (!key) return null;
  const start = key.index + key[0].length;
  const end = jsonRawDecodeEnd(body, start);
  if (end < 0) return null;
  try {
    const parsed: unknown = JSON.parse(body.slice(start, end));
    return typeof parsed === "string" && parsed.trim() ? parsed : null;
  } catch {
    return null;
  }
}

/**
 * Parse a raw agent answer, extracting the optional ``<loopx-review-json>``
 * envelope and applying markdown/path redaction.
 */
export function parseAgentResponse(
  rawText: string,
  options: { protectedPaths?: readonly string[] } = {},
): JsonObject {
  const protectedPaths = [...(options.protectedPaths ?? [])];
  const text = String(rawText ?? "");
  const scan = reviewOpenings(text);
  const openings = [...scan.openings];
  if (scan.uncertain !== null) openings.push(scan.uncertain);
  const start = openings.length > 0 ? openings[openings.length - 1]! : -1;
  const end = text.lastIndexOf(CHAT_REVIEW_CLOSE_TAG);
  const visible = openings.length > 0 ? text.slice(0, openings[0]!).trim() : text.trim();

  if (start >= 0 && end > start) {
    const body = text.slice(start + CHAT_REVIEW_OPEN_TAG.length, end).trim();
    let payload: unknown = null;
    try {
      payload = JSON.parse(body);
    } catch {
      payload = null;
    }
    if (isRecord(payload)) {
      const effectiveMessage =
        payload.message === "" ? visible : String(payload.message ?? "");
      const message = redactResponseMarkdown(effectiveMessage, protectedPaths).trim();
      const proposals = normalizeProposals(payload.proposals, protectedPaths);
      const protectedAction = normalizeProtectedAction(payload.protected_action, protectedPaths);
      const gate = normalizeGate(payload.gate, protectedPaths);
      const result: JsonObject = {
        schema_version: CHAT_AGENT_RESPONSE_SCHEMA_VERSION,
        message,
        proposals,
        protected_action: protectedAction,
        gate,
      };
      if (isRecord(payload.unfinished_work)) {
        const u = payload.unfinished_work;
        const keys = Object.keys(u);
        if (
          keys.length === 3 &&
          u.effects_settled === true &&
          typeof u.remaining === "string" &&
          u.remaining.trim().length > 0 &&
          u.remaining.trim().length <= 1000 &&
          typeof u.dependency === "string" &&
          u.dependency.trim().length > 0 &&
          u.dependency.trim().length <= 1000 &&
          !gate &&
          !protectedAction &&
          proposals.length === 0 &&
          !payload.context_handoff &&
          !payload.goal_draft &&
          !payload.memory_preferences
        ) {
          result.unfinished_work = {
            remaining: redactResponseMarkdown(u.remaining.trim(), protectedPaths),
            dependency: redactResponseMarkdown(u.dependency.trim(), protectedPaths),
            effects_settled: true,
          };
        }
      }
      return result;
    }
    const salvaged = salvageMessageFromBody(body);
    if (salvaged !== null) {
      return {
        schema_version: CHAT_AGENT_RESPONSE_SCHEMA_VERSION,
        message: redactResponseMarkdown(salvaged, protectedPaths).trim(),
        proposals: [],
        protected_action: null,
        gate: null,
      };
    }
    return {
      schema_version: CHAT_AGENT_RESPONSE_SCHEMA_VERSION,
      message: redactResponseMarkdown(visible, protectedPaths).trim(),
      proposals: [],
      protected_action: null,
      gate: null,
    };
  }

  let fallback = text;
  if (start >= 0) {
    const body = text.slice(start + CHAT_REVIEW_OPEN_TAG.length).trim();
    let salvaged = "";
    try {
      const parsed: unknown = JSON.parse(body);
      if (isRecord(parsed)) salvaged = String(parsed.message ?? "").trim();
    } catch {
      salvaged = (salvageMessageFromBody(body) ?? "").trim();
    }
    fallback = visible || salvaged;
  }

  return {
    schema_version: CHAT_AGENT_RESPONSE_SCHEMA_VERSION,
    message: redactResponseMarkdown(fallback, protectedPaths).trim(),
    proposals: [],
    protected_action: null,
    gate: null,
  };
}

export function buildTurnPrompt(
  userMessage: string,
  options: {
    contextSummary?: string;
    runtimeProfile?: string;
    sessionPrimed?: boolean;
  } = {},
): string {
  const contextSummary = (options.contextSummary ?? "").trim();
  const runtimeProfile = options.runtimeProfile ?? "restricted";
  if (options.sessionPrimed) {
    return (
      "Continue under the active LoopX Chat contract and authority boundaries established earlier in this session. " +
      "Answer the current operator message directly in Markdown (Chinese unless another language is requested), " +
      'and append the hidden protocol envelope with message="". ' +
      (contextSummary
        ? `LoopX context (supporting context only):\n${contextSummary}\n\n`
        : "") +
      `Operator user message:\n${userMessage}` +
      CHAT_RESPONSE_EXAMPLE_SUFFIX
    );
  }
  const role =
    runtimeProfile === "trusted_owner"
      ? "You are the owner's capable assistant inside LoopX Chat. Use the current authorized host and relevant project workflows. "
      : "You are the planning agent inside LoopX Chat. Work only from the project root. ";
  return (
    role +
    "Answer the operator message directly in Markdown (Chinese unless another language is requested), " +
    'and append the hidden protocol envelope with message="". ' +
    (contextSummary
      ? `LoopX context (supporting context only):\n${contextSummary}\n\n`
      : "") +
    `Operator user message:\n${userMessage}` +
    CHAT_RESPONSE_EXAMPLE_SUFFIX
  );
}

interface OarToolCallState {
  id: string;
  server: string | null;
  name: string;
  itemType: string;
  input: unknown;
  commandSummary?: string;
  commandText?: string;
}

function parseOarInput(rawInput: unknown): unknown {
  if (Array.isArray(rawInput) || isRecord(rawInput)) return rawInput;
  if (typeof rawInput !== "string") return null;
  const stripped = rawInput.trim();
  if (!stripped) return null;
  if (stripped[0] === "{" || stripped[0] === "[") {
    try {
      const parsed: unknown = JSON.parse(stripped);
      if (Array.isArray(parsed) || isRecord(parsed)) return parsed;
    } catch {
      return stripped;
    }
  }
  return stripped;
}

function firstText(mapping: JsonObject, ...keys: string[]): string {
  for (const key of keys) {
    const val = mapping[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return "";
}

function positiveInt(mapping: JsonObject, ...keys: string[]): number | null {
  for (const key of keys) {
    const val = mapping[key];
    if (typeof val === "number" && Number.isInteger(val) && val > 0) return val;
  }
  return null;
}

function readLineSpan(inputMap: JsonObject): string {
  const start = positiveInt(inputMap, "StartLine", "start_line", "startLine", "offset");
  const end = positiveInt(inputMap, "EndLine", "end_line", "endLine");
  if (start !== null && end !== null) return `L${start}-L${end}`;
  if (start !== null) {
    const limit = positiveInt(inputMap, "limit", "Limit");
    return limit !== null ? `L${start}-L${start + limit - 1}` : `L${start}+`;
  }
  if (end !== null) return `L1-L${end}`;
  return "";
}

function extractFilePaths(rawInput: unknown, inputMap: JsonObject): string[] {
  const paths: string[] = [];
  const candidates: unknown[] = [];
  if (Array.isArray(rawInput)) {
    candidates.push(...rawInput);
  } else {
    for (const key of ["changes", "files", "paths"]) {
      const seq = inputMap[key];
      if (Array.isArray(seq)) candidates.push(...seq);
    }
  }
  for (const entry of candidates) {
    if (typeof entry === "string" && entry.trim()) {
      paths.push(entry.trim());
    } else if (isRecord(entry)) {
      const p = firstText(
        entry,
        "Path",
        "path",
        "file_path",
        "filePath",
        "TargetFile",
        "target_file",
        "filename",
      );
      if (p) paths.push(p);
    }
  }
  if (paths.length === 0) {
    const single = firstText(
      inputMap,
      "Path",
      "path",
      "file_path",
      "filePath",
      "TargetFile",
      "target_file",
      "notebook_path",
      "filename",
      "file",
    );
    if (single) paths.push(single);
  }
  return paths;
}

function classifyTool(server: string | null, name: string): string {
  if (server) return "mcpToolCall";
  const lower = name.trim().toLowerCase();
  if (OAR_EDIT_TOOLS.has(lower)) return "fileChange";
  if (OAR_WEB_SEARCH_TOOLS.has(lower)) return "webSearch";
  if (
    OAR_COMMAND_TOOLS.has(lower) ||
    OAR_READ_TOOLS.has(lower) ||
    OAR_LIST_TOOLS.has(lower) ||
    OAR_GREP_TOOLS.has(lower)
  ) {
    return "commandExecution";
  }
  return "dynamicToolCall";
}

function safeToolDetail(rawInput: unknown): string {
  const parsed = parseOarInput(rawInput);
  if (!isRecord(parsed)) return "";
  const parts: string[] = [];
  for (const [key, value] of Object.entries(parsed)) {
    const keyStr = key.trim();
    const keyLower = keyStr.toLowerCase();
    if (
      !keyStr ||
      OAR_OMITTED_INPUT_KEYS.has(keyLower) ||
      OAR_SENSITIVE_KEY_PARTS.some((part) => keyLower.includes(part))
    ) {
      continue;
    }
    if (
      typeof value === "string" ||
      typeof value === "number" ||
      typeof value === "boolean"
    ) {
      const compact = String(value).split(/\s+/).filter(Boolean).join(" ");
      if (compact) parts.push(`${keyStr}: ${limitText(compact, 240)}`);
    }
    if (parts.length >= 6) break;
  }
  return parts.join("\n");
}

export type ActivityPhasePair = readonly ["reasoning" | "tool", JsonObject];

/**
 * Fold normalized OAR stream events into compact, redacted ``agent.phase`` steps.
 *
 * Never retains raw tool arguments, command output, or credentials.
 */
export class OarActivitySteps {
  private readonly protectedRoots: readonly string[];
  private readonly clock: () => number;
  private readonly startedAt = new Map<string, number>();
  private readonly reasoning = new Map<string, string[]>();
  private readonly reasoningEmitted = new Map<string, number>();
  private readonly active = new Map<string, JsonObject>();
  private readonly activityEmitted = new Map<string, number>();
  private readonly calls = new Map<string, OarToolCallState>();
  private callSeq = 0;
  private activeReasoningId: string | null = null;
  private reasoningSeq = 0;
  private lastReasoningEmitMs = -Infinity;

  constructor(
    options: {
      protectedPaths?: readonly string[];
      clock?: () => number;
    } = {},
  ) {
    this.protectedRoots = [...(options.protectedPaths ?? [])]
      .map((p) => String(p).replace(/[/\\]+$/, ""))
      .filter(Boolean)
      .sort((a, b) => b.length - a.length);
    this.clock = options.clock ?? (() => Date.now());
  }

  private clean(value: unknown): string {
    const masked = maskSecrets(String(value ?? ""));
    return masked.replace(
      STEP_PATH_RE,
      (
        _match,
        url: string | undefined,
        quote: string | undefined,
        quotedPath: string | undefined,
        plainPath: string | undefined,
      ) => {
        if (url) {
          return url.toLowerCase().startsWith("file://") ? "[local-path]" : url;
        }
        const raw = quotedPath !== undefined ? quotedPath : (plainPath ?? "");
        const candidate =
          quotedPath !== undefined ? raw : raw.replace(/[.,;:!?)\]}]+$/, "");
        const suffix = raw.slice(candidate.length);
        let replacement = "[local-path]";
        for (const root of this.protectedRoots) {
          if (candidate === root) {
            replacement = ".";
            break;
          }
          if (candidate.startsWith(`${root}/`) || candidate.startsWith(`${root}\\`)) {
            replacement = candidate.slice(root.length + 1);
            break;
          }
        }
        const q = quote ?? "";
        return `${q}${replacement}${suffix}${q}`;
      },
    );
  }

  private title(value: unknown): string {
    return limitText(this.clean(value).split(/\s+/).filter(Boolean).join(" "), TITLE_LIMIT);
  }

  private detail(value: unknown): string {
    return limitText(this.clean(value).trim(), DETAIL_LIMIT);
  }

  private reasoningStep(id: string, state: string, summary: readonly string[]): JsonObject {
    const rawText = summary.map((part) => part.trim()).filter(Boolean).join("\n\n");
    const text = stripThinkingBoilerplate(rawText);
    const step: JsonObject = { id, kind: "reasoning", state, title: "" };
    if (text) {
      step.reasoning_summary = true;
      const first = text.split(/\r?\n/).find((line) => line.trim()) ?? "";
      step.title = this.title(first.trim().replace(/^[*#]+|[*#]+$/g, "").trim());
      step.detail = this.detail(text);
    }
    return step;
  }

  private itemToStep(item: JsonObject, id: string, state: string): JsonObject {
    const kind = ITEM_KIND_MAP[String(item.type ?? "")];
    if (kind === "reasoning") {
      const summary = Array.isArray(item.summary)
        ? item.summary.filter((s): s is string => typeof s === "string")
        : [];
      return this.reasoningStep(
        id,
        state,
        summary.length > 0 ? summary : (this.reasoning.get(id) ?? []),
      );
    }
    const step: JsonObject = { id, kind, state, title: "" };
    if (kind === "command") {
      const command = unwrapShell(String(item.command ?? ""));
      let verb = "run";
      let target = command;
      const actions = Array.isArray(item.commandActions)
        ? item.commandActions.filter((a): a is JsonObject => isRecord(a))
        : [];
      if (actions.length === 1) {
        const action = actions[0]!;
        if (action.type === "read" && action.name) {
          verb = "read";
          target = String(action.name);
        } else if (action.type === "search" && action.query) {
          verb = "search";
          target = String(action.query);
        } else if (action.type === "listFiles") {
          verb = "list";
          target = String(action.path ?? ".");
        }
      }
      step.verb = verb;
      step.title = this.title(target);
      if (command && (verb !== "run" || command.length > TITLE_LIMIT)) {
        step.detail = this.detail(command);
      }
      if (typeof item.exitCode === "number" && Number.isInteger(item.exitCode)) {
        step.exit_code = item.exitCode;
      }
    } else if (kind === "tool") {
      const ns = item.server || item.namespace;
      const name = String(item.tool ?? "");
      step.title = this.title(ns ? `${ns} · ${name}` : name);
    } else if (kind === "search") {
      step.title = this.title(item.query);
    } else if (kind === "file_change") {
      const changes = Array.isArray(item.changes) ? item.changes : [];
      const paths = changes
        .filter((c): c is JsonObject => isRecord(c) && typeof c.path === "string" && !!c.path)
        .map((c) => this.title(c.path));
      if (paths.length > 0) {
        step.title = paths[0]!;
        step.count = paths.length;
        if (paths.length > 1) {
          step.detail = limitText(paths.join("\n"), DETAIL_LIMIT);
        }
      }
    }
    return step;
  }

  private buildItem(
    state: OarToolCallState,
    status: string,
    exitCode?: number | null,
    fileChanges?: readonly JsonObject[] | null,
  ): JsonObject {
    const lower = (state.name || "tool").toLowerCase();
    const rawInput = parseOarInput(state.input);
    const inputMap = isRecord(rawInput) ? rawInput : {};
    delete state.commandSummary;
    delete state.commandText;

    if (state.itemType === "fileChange") {
      let paths: string[] = [];
      for (const row of fileChanges ?? []) {
        if (typeof row.path === "string" && row.path.trim()) {
          paths.push(row.path.trim());
        }
      }
      if (paths.length === 0) paths = extractFilePaths(rawInput, inputMap);
      return {
        id: state.id,
        type: "fileChange",
        status,
        changes: (paths.length > 0 ? paths : [state.name]).map((p) => ({ path: p })),
      };
    }
    if (state.itemType === "webSearch") {
      const query =
        typeof rawInput === "string"
          ? rawInput
          : firstText(
              inputMap,
              "query",
              "Query",
              "q",
              "search_query",
              "pattern",
              "Url",
              "url",
            );
      return {
        id: state.id,
        type: "webSearch",
        status,
        query: query || state.name,
      };
    }
    if (state.itemType === "commandExecution") {
      const item: JsonObject = { id: state.id, type: "commandExecution", status };
      if (typeof exitCode === "number" && Number.isInteger(exitCode)) {
        item.exitCode = exitCode;
      }
      if (OAR_READ_TOOLS.has(lower)) {
        const target =
          typeof rawInput === "string"
            ? rawInput
            : firstText(
                inputMap,
                "Path",
                "AbsolutePath",
                "File",
                "path",
                "file_path",
                "filePath",
                "TargetFile",
                "target_file",
                "notebook_path",
                "filename",
              );
        const span = readLineSpan(inputMap);
        item.command = [state.name, target, span].filter(Boolean).join(" ") || state.name;
        if (target) item.commandActions = [{ type: "read", name: target }];
        return item;
      }
      if (OAR_LIST_TOOLS.has(lower)) {
        let target = "";
        if (typeof rawInput === "string") {
          target = rawInput;
        } else {
          const dir = firstText(
            inputMap,
            "DirectoryPath",
            "SearchDirectory",
            "Path",
            "path",
            "dir",
            "directory",
          );
          const pat = firstText(inputMap, "Pattern", "pattern", "glob");
          target =
            dir && pat ? `${dir.replace(/[/\\]+$/, "")}/${pat}` : dir || pat;
        }
        item.command = `${state.name} ${target}`.trim();
        item.commandActions = [{ type: "listFiles", path: target || "." }];
        return item;
      }
      if (OAR_GREP_TOOLS.has(lower)) {
        const query =
          typeof rawInput === "string"
            ? rawInput
            : firstText(inputMap, "Query", "query", "pattern", "Pattern", "regex");
        const scope =
          typeof rawInput === "string"
            ? ""
            : firstText(inputMap, "SearchPath", "SearchDirectory", "Path", "path");
        item.command = [state.name, query, scope].filter(Boolean).join(" ") || state.name;
        if (query) item.commandActions = [{ type: "search", query }];
        return item;
      }
      const command =
        typeof rawInput === "string"
          ? rawInput
          : firstText(inputMap, "CommandLine", "command", "cmd");
      const summary =
        typeof rawInput === "string"
          ? ""
          : firstText(inputMap, "toolSummary", "description", "summary", "title");
      if (summary && command) {
        state.commandSummary = summary;
        state.commandText = command;
      }
      item.command = command || summary || state.name;
      return item;
    }
    return {
      id: state.id,
      type: state.itemType,
      status,
      ...(state.server ? { server: state.server } : {}),
      tool: state.name,
    };
  }

  private attachToolDetail(step: JsonObject | null, state: OarToolCallState): JsonObject | null {
    if (!step) return null;
    let out = step;
    if (out.kind === "command" && out.verb === "run" && state.commandSummary && state.commandText) {
      const cleanedTitle = this.title(state.commandSummary);
      const cleanedDetail = this.detail(unwrapShell(state.commandText));
      if (cleanedTitle) {
        const next: JsonObject = { ...out, title: cleanedTitle };
        delete next.detail;
        if (cleanedDetail && cleanedDetail !== cleanedTitle) {
          next.detail = cleanedDetail;
        }
        out = next;
      }
    } else if (out.kind === "tool" && !out.detail) {
      const summary = safeToolDetail(state.input);
      if (summary) {
        const cleaned = this.detail(summary);
        if (cleaned) out = { ...out, detail: cleaned };
      }
    }
    if (
      out.state === "running" &&
      (out.kind === "command" || out.kind === "tool") &&
      typeof out.id === "string" &&
      this.active.has(out.id)
    ) {
      this.active.set(out.id, out);
    }
    return out;
  }

  private startItem(item: JsonObject): JsonObject | null {
    const type = String(item.type ?? "");
    if (!Object.hasOwn(ITEM_KIND_MAP, type)) return null;
    const id = stepId(item.id);
    const now = this.clock();
    if (!this.startedAt.has(id)) this.startedAt.set(id, now);
    if (type === "reasoning" && !this.reasoningEmitted.has(id)) {
      this.reasoningEmitted.set(id, now);
    }
    const step = this.itemToStep(item, id, "running");
    if (step.kind === "command" || step.kind === "tool") {
      this.active.set(id, step);
      if (!this.activityEmitted.has(id)) this.activityEmitted.set(id, now);
    }
    return step;
  }

  private completeItem(item: JsonObject): JsonObject | null {
    const type = String(item.type ?? "");
    if (!Object.hasOwn(ITEM_KIND_MAP, type)) return null;
    const id = stepId(item.id);
    const status = String(item.status ?? "");
    const exitCode = item.exitCode;
    const failed =
      FAILED_STATUSES.has(status) ||
      item.success === false ||
      (typeof exitCode === "number" && Number.isInteger(exitCode) && exitCode !== 0);
    const step = this.itemToStep(item, id, failed ? "failed" : "completed");
    const started = this.startedAt.get(id);
    this.startedAt.delete(id);
    if (typeof item.durationMs === "number" && Number.isInteger(item.durationMs) && item.durationMs >= 0) {
      step.duration_ms = item.durationMs;
    } else if (started !== undefined) {
      step.duration_ms = Math.max(0, Math.trunc(this.clock() - started));
    }
    this.reasoning.delete(id);
    this.reasoningEmitted.delete(id);
    this.active.delete(id);
    this.activityEmitted.delete(id);
    return step;
  }

  private closeReasoning(): JsonObject | null {
    if (this.activeReasoningId === null) return null;
    const rid = this.activeReasoningId;
    this.activeReasoningId = null;
    return this.completeItem({ id: rid, type: "reasoning" });
  }

  consume(event: unknown): ActivityPhasePair[] {
    if (!isRecord(event)) return [];
    const kind = String(event.kind ?? "");
    const emitted: ActivityPhasePair[] = [];

    if (kind === "reasoning") {
      const now = this.clock();
      const rawMid = event.messageId;
      const explicitId =
        typeof rawMid === "string" && rawMid.trim() ? stepId(rawMid) : null;
      if (
        explicitId !== null &&
        this.activeReasoningId !== null &&
        this.activeReasoningId !== explicitId
      ) {
        const closed = this.closeReasoning();
        if (closed) emitted.push(["reasoning", closed]);
      }
      const isNew = this.activeReasoningId === null;
      if (isNew) {
        this.reasoningSeq += 1;
        const newRid = explicitId ?? `oar-reasoning-${this.reasoningSeq}`;
        this.activeReasoningId = newRid;
        this.lastReasoningEmitMs = now;
        const step = this.startItem({ id: newRid, type: "reasoning" });
        if (step) emitted.push(["reasoning", step]);
      }
      const rid = this.activeReasoningId!;
      const content = event.content;
      const delta =
        isRecord(content) && content.kind === "text" ? content.text : event.text;
      if (typeof delta === "string" && delta) {
        let bucket = this.reasoning.get(rid);
        if (!bucket) {
          bucket = [""];
          this.reasoning.set(rid, bucket);
        }
        bucket[0] = (bucket[0] ?? "") + delta;
        const prevEmit = this.reasoningEmitted.get(rid) ?? -Infinity;
        if (now - prevEmit >= REASONING_UPDATE_INTERVAL_MS) {
          this.reasoningEmitted.set(rid, now);
          this.lastReasoningEmitMs = now;
          const started = this.startedAt.get(rid) ?? now;
          const step = this.reasoningStep(rid, "running", bucket);
          step.duration_ms = Math.max(0, Math.trunc(now - started));
          emitted.push(["reasoning", step]);
        }
      } else if (!isNew && now - this.lastReasoningEmitMs >= REASONING_UPDATE_INTERVAL_MS) {
        this.lastReasoningEmitMs = now;
        const started = this.startedAt.get(rid) ?? now;
        const bucket = this.reasoning.get(rid) ?? [];
        const heartbeat = this.reasoningStep(rid, "running", bucket);
        heartbeat.duration_ms = Math.max(0, Math.trunc(now - started));
        emitted.push(["reasoning", heartbeat]);
      }
      return emitted;
    }

    if (kind === "tool_call_started") {
      const closed = this.closeReasoning();
      if (closed) emitted.push(["reasoning", closed]);
      this.callSeq += 1;
      const id = stepId(event.callId || `oar-call-${this.callSeq}`);
      const server =
        typeof event.server === "string" && event.server.trim()
          ? event.server.trim()
          : null;
      const name = firstText(event, "toolName", "tool") || "tool";
      const state: OarToolCallState = {
        id,
        server,
        name,
        itemType: classifyTool(server, name),
        input: parseOarInput(event.input),
      };
      this.calls.set(id, state);
      const step = this.attachToolDetail(
        this.startItem(this.buildItem(state, "inProgress")),
        state,
      );
      if (step) emitted.push(["tool", step]);
      return emitted;
    }

    if (kind === "tool_call_input") {
      if (event.callId === null || event.callId === undefined) return [];
      const id = stepId(event.callId);
      const existing = this.calls.get(id);
      if (!existing) return [];
      const newInput = parseOarInput(event.input);
      if (isRecord(newInput) && isRecord(existing.input)) {
        existing.input = { ...existing.input, ...newInput };
      } else if (newInput !== null) {
        existing.input = newInput;
      }
      const step = this.attachToolDetail(
        this.startItem(this.buildItem(existing, "inProgress")),
        existing,
      );
      if (step) emitted.push(["tool", step]);
      return emitted;
    }

    if (kind === "tool_call_progress") {
      if (event.callId === null || event.callId === undefined) return [];
      const id = stepId(event.callId);
      const inFlight = this.calls.get(id);
      if (!inFlight) return [];
      const stepKind = ITEM_KIND_MAP[inFlight.itemType];
      if (stepKind !== "command" && stepKind !== "tool") return [];
      const activeStep = this.active.get(id);
      if (!activeStep || activeStep.kind !== stepKind) return [];
      const now = this.clock();
      const prev = this.activityEmitted.get(id) ?? -Infinity;
      if (now - prev < ACTIVITY_UPDATE_INTERVAL_MS) return [];
      this.activityEmitted.set(id, now);
      const started = this.startedAt.get(id) ?? now;
      return [["tool", { ...activeStep, duration_ms: Math.max(0, Math.trunc(now - started)) }]];
    }

    if (kind === "tool_call_ended") {
      const closed = this.closeReasoning();
      if (closed) emitted.push(["reasoning", closed]);
      if (event.callId === null || event.callId === undefined) return emitted;
      const id = stepId(event.callId);
      let state = this.calls.get(id);
      this.calls.delete(id);
      if (!state) {
        const name = firstText(event, "toolName", "tool") || "tool";
        state = {
          id,
          server: null,
          name,
          itemType: classifyTool(null, name),
          input: null,
        };
      }
      const exitCode =
        typeof event.exitCode === "number" && Number.isInteger(event.exitCode)
          ? event.exitCode
          : null;
      const failed = event.result === "failed" || (exitCode !== null && exitCode !== 0);
      const fileChanges = Array.isArray(event.fileChanges)
        ? event.fileChanges.filter((r): r is JsonObject => isRecord(r))
        : null;
      const step = this.attachToolDetail(
        this.completeItem(
          this.buildItem(state, failed ? "failed" : "completed", exitCode, fileChanges),
        ),
        state,
      );
      if (step) emitted.push(["tool", step]);
      return emitted;
    }

    if (kind === "text_delta") {
      const closed = this.closeReasoning();
      if (closed) emitted.push(["reasoning", closed]);
      return emitted;
    }

    return [];
  }

  finishTurn(completed: boolean): ActivityPhasePair[] {
    const emitted: ActivityPhasePair[] = [];
    const closed = this.closeReasoning();
    if (closed) emitted.push(["reasoning", closed]);
    if (!completed) {
      this.calls.clear();
      return emitted;
    }
    for (const [id, state] of [...this.calls.entries()]) {
      this.calls.delete(id);
      const step = this.attachToolDetail(
        this.completeItem(this.buildItem(state, "completed")),
        state,
      );
      if (step) emitted.push(["tool", step]);
    }
    return emitted;
  }
}
