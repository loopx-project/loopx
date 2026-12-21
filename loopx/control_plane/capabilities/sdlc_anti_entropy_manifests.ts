/** Typed declaration loaders for the SDLC anti-entropy shadow pilot.
 *
 * Architecture-boundary and retirement-registry manifests are project
 * declarations, never authority grants. Missing manifests degrade to explicit
 * `not_measured` markers instead of inferred zero findings; malformed schema or
 * malformed JSON input fails closed. No manifest is generated or mutated here.
 */
import { readFile } from "node:fs/promises";

import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireBoolean,
  requireJsonObject,
  requireNonEmptyString,
  requireStringArray,
  requireStringLiteral,
} from "../runtime_decode.ts";

export const ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION =
  "loopx_architecture_boundaries_v0" as const;
export const RETIREMENT_REGISTRY_SCHEMA_VERSION =
  "loopx_retirement_registry_v0" as const;

export const ARCHITECTURE_BOUNDARIES_MANIFEST_RELATIVE_PATH =
  "docs/governance/architecture-boundaries.json";
export const RETIREMENT_REGISTRY_MANIFEST_RELATIVE_PATH =
  "docs/governance/retirement-registry.json";

export const ARCHITECTURE_BOUNDARIES_MANIFEST_KEY =
  "architecture_boundaries_manifest";
export const RETIREMENT_REGISTRY_MANIFEST_KEY =
  "retirement_registry_manifest";

export interface ArchitectureBoundaryDomain {
  id: string;
  canonical_owner_paths: string[];
  parallel_overlap_patterns: string[];
}

export interface ArchitectureBoundaryDeclaration {
  schema_version: typeof ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION;
  project: string | null;
  domains: ArchitectureBoundaryDomain[];
  never_cut_paths: string[];
}

export const RETIREMENT_ENTRY_STATUSES = [
  "active_debt",
  "retiring",
  "retired",
] as const;
export type RetirementEntryStatus = (typeof RETIREMENT_ENTRY_STATUSES)[number];

export interface RetirementRegistryEntry {
  id: string;
  status: RetirementEntryStatus;
  owner: string | null;
  remove_by: string | null;
  allow_compat_seam: boolean;
  replacement_owner: string | null;
  rationale: string | null;
  target_paths: string[];
  target_symbols: string[];
}

export interface RetirementRegistryDeclaration {
  schema_version: typeof RETIREMENT_REGISTRY_SCHEMA_VERSION;
  entries: RetirementRegistryEntry[];
}

export interface ManifestLoadResult<T> {
  status: "loaded" | "absent";
  declaration: T | null;
  source_path: string;
  not_measured: string[];
}

export interface RetiredTargetPath {
  path: string;
  entry_id: string;
  replacement_owner: string | null;
}

export interface RetiredTargetSymbol {
  symbol: string;
  entry_id: string;
  path: string | null;
  replacement_owner: string | null;
}

export interface RetiredTargets {
  paths: RetiredTargetPath[];
  symbols: RetiredTargetSymbol[];
}

/** Minimal structural view of a changed file needed by the resurrection
 * detector; normalized diff entries satisfy this shape. */
export interface RetiredTargetDiffFile {
  path: string;
  status?: string;
  previous_path?: string | null;
  added_lines?: readonly string[];
  deleted_lines?: readonly string[];
  patch_lines?: readonly string[] | null;
}

export interface RetiredPathResurrection {
  path: string;
  entry_id: string;
  file_status: string;
  previous_path: string | null;
}

export interface RetiredSymbolResurrection {
  symbol: string;
  entry_id: string;
  path: string;
  line_index: number;
  line: string;
}

export interface RetiredTargetResurrectionResult {
  path_resurrections: RetiredPathResurrection[];
  symbol_resurrections: RetiredSymbolResurrection[];
}

function fail(message: string): never {
  throw new EffectRuntimeRequestError(message);
}

function rejectUnsupportedFields(
  value: JsonObject,
  allowed: readonly string[],
  label: string,
): void {
  for (const key of Object.keys(value)) {
    if (!allowed.includes(key)) fail(`${label}.${key} is unsupported`);
  }
}

/** Canonicalize repository-relative paths and patterns: trim, normalize
 * backslashes, collapse duplicate slashes and strip any leading `./`
 * sequences. Absolute paths, drive paths and parent traversal remain subject
 * to caller validation after normalization. */
export function normalizeRepoPath(value: string): string {
  let normalized = value.trim().replaceAll("\\", "/");
  let previous = "";
  while (normalized !== previous) {
    previous = normalized;
    normalized = normalized.replace(/\/{2,}/gu, "/");
    while (normalized.startsWith("./")) {
      normalized = normalized.slice(2);
    }
  }
  return normalized;
}

function normalizeRepoPattern(value: unknown, label: string): string {
  const raw = requireNonEmptyString(value, label).trim();
  if (raw.length > 512) fail(`${label} exceeds 512 characters`);
  if (/[\u0000-\u001f\u007f]/u.test(raw)) {
    fail(`${label} contains control characters`);
  }
  const normalized = normalizeRepoPath(raw);
  if (!normalized) fail(`${label} must be a non-empty repository pattern`);
  if (
    normalized.startsWith("/")
    || normalized.startsWith("~")
    || /^[A-Za-z]:\//u.test(normalized)
  ) {
    fail(`${label} must be repository-relative`);
  }
  if (normalized.split("/").includes("..")) {
    fail(`${label} must not traverse parent directories`);
  }
  return normalized;
}

function patternArray(
  value: unknown,
  label: string,
  requireNonEmpty: boolean,
): string[] {
  if (!Array.isArray(value)) fail(`${label} must be an array`);
  if (value.length > 500) fail(`${label} exceeds 500 entries`);
  if (requireNonEmpty && value.length === 0) fail(`${label} must not be empty`);
  return value.map((item, index) =>
    normalizeRepoPattern(item, `${label}[${index}]`),
  );
}

function boundedOptionalString(
  value: unknown,
  label: string,
  limit: number,
): string | null {
  if (value === undefined || value === null) return null;
  const result = requireNonEmptyString(value, label).trim();
  if (result.length > limit) fail(`${label} exceeds ${limit} characters`);
  return result;
}

export function parseArchitectureBoundaryDeclaration(
  value: unknown,
  label = "architecture boundaries",
): ArchitectureBoundaryDeclaration {
  const raw = requireJsonObject(value, label);
  rejectUnsupportedFields(
    raw,
    ["schema_version", "project", "domains", "never_cut_paths"],
    label,
  );
  const schemaVersion = requireStringLiteral(
    raw.schema_version,
    [ARCHITECTURE_BOUNDARIES_SCHEMA_VERSION],
    `${label}.schema_version`,
  );
  const project = boundedOptionalString(raw.project, `${label}.project`, 120);
  if (!Array.isArray(raw.domains) || raw.domains.length === 0) {
    fail(`${label}.domains must be a non-empty array`);
  }
  if (raw.domains.length > 100) fail(`${label}.domains exceeds 100 entries`);
  const seen = new Set<string>();
  const domains = raw.domains.map((entry, index): ArchitectureBoundaryDomain => {
    const rowLabel = `${label}.domains[${index}]`;
    const row = requireJsonObject(entry, rowLabel);
    rejectUnsupportedFields(
      row,
      [
        "id",
        "canonical_owner_paths",
        "parallel_overlap_patterns",
        "forbidden_parallel_patterns",
      ],
      rowLabel,
    );
    const id = requireNonEmptyString(row.id, `${rowLabel}.id`).trim();
    if (id.length > 120) fail(`${rowLabel}.id exceeds 120 characters`);
    if (seen.has(id)) fail(`${label}.domains ids must be unique`);
    seen.add(id);
    const canonical = patternArray(
      row.canonical_owner_paths,
      `${rowLabel}.canonical_owner_paths`,
      true,
    );
    const hasParallel = Object.hasOwn(row, "parallel_overlap_patterns");
    const hasForbidden = Object.hasOwn(row, "forbidden_parallel_patterns");
    if (hasParallel && hasForbidden) {
      fail(
        `${rowLabel} must declare only one of parallel_overlap_patterns or forbidden_parallel_patterns`,
      );
    }
    if (!hasParallel && !hasForbidden) {
      fail(
        `${rowLabel} requires parallel_overlap_patterns or forbidden_parallel_patterns`,
      );
    }
    const parallel = patternArray(
      hasParallel ? row.parallel_overlap_patterns : row.forbidden_parallel_patterns,
      `${rowLabel}.parallel_overlap_patterns`,
      false,
    );
    return {
      id,
      canonical_owner_paths: canonical,
      parallel_overlap_patterns: parallel,
    };
  });
  const neverCutPaths = patternArray(
    raw.never_cut_paths,
    `${label}.never_cut_paths`,
    false,
  );
  return {
    schema_version: schemaVersion,
    project,
    domains,
    never_cut_paths: neverCutPaths,
  };
}

export function parseRetirementRegistryDeclaration(
  value: unknown,
  label = "retirement registry",
): RetirementRegistryDeclaration {
  const raw = requireJsonObject(value, label);
  rejectUnsupportedFields(raw, ["schema_version", "entries"], label);
  const schemaVersion = requireStringLiteral(
    raw.schema_version,
    [RETIREMENT_REGISTRY_SCHEMA_VERSION],
    `${label}.schema_version`,
  );
  if (!Array.isArray(raw.entries)) fail(`${label}.entries must be an array`);
  if (raw.entries.length > 2000) fail(`${label}.entries exceeds 2000 entries`);
  const seen = new Set<string>();
  const entries = raw.entries.map((entry, index): RetirementRegistryEntry => {
    const rowLabel = `${label}.entries[${index}]`;
    const row = requireJsonObject(entry, rowLabel);
    rejectUnsupportedFields(
      row,
      [
        "id",
        "owner",
        "status",
        "remove_by",
        "allow_compat_seam",
        "replacement_owner",
        "rationale",
        "target_paths",
        "target_symbols",
      ],
      rowLabel,
    );
    const id = requireNonEmptyString(row.id, `${rowLabel}.id`).trim();
    if (id.length > 160) fail(`${rowLabel}.id exceeds 160 characters`);
    if (seen.has(id)) fail(`${label}.entries ids must be unique`);
    seen.add(id);
    const status = requireStringLiteral(
      row.status,
      RETIREMENT_ENTRY_STATUSES,
      `${rowLabel}.status`,
    );
    const owner = boundedOptionalString(row.owner, `${rowLabel}.owner`, 120);
    const removeBy = boundedOptionalString(
      row.remove_by,
      `${rowLabel}.remove_by`,
      80,
    );
    const allowCompatSeam = row.allow_compat_seam === undefined
      ? false
      : requireBoolean(row.allow_compat_seam, `${rowLabel}.allow_compat_seam`);
    const replacementOwner = boundedOptionalString(
      row.replacement_owner,
      `${rowLabel}.replacement_owner`,
      160,
    );
    const rationale = boundedOptionalString(
      row.rationale,
      `${rowLabel}.rationale`,
      500,
    );
    const targetPaths = patternArray(
      row.target_paths,
      `${rowLabel}.target_paths`,
      false,
    );
    const targetSymbols = symbolArray(
      row.target_symbols,
      `${rowLabel}.target_symbols`,
    );
    if (status === "retired" && targetPaths.length === 0 && targetSymbols.length === 0) {
      fail(`${rowLabel} retired entry requires a target path or symbol`);
    }
    return {
      id,
      status,
      owner,
      remove_by: removeBy,
      allow_compat_seam: allowCompatSeam,
      replacement_owner: replacementOwner,
      rationale,
      target_paths: targetPaths,
      target_symbols: targetSymbols,
    };
  });
  return { schema_version: schemaVersion, entries };
}

function symbolArray(value: unknown, label: string): string[] {
  const symbols = requireStringArray(value, label).map((symbol, index) => {
    const normalized = symbol.trim();
    if (!normalized) fail(`${label}[${index}] must be a non-empty string`);
    if (normalized.length > 200) {
      fail(`${label}[${index}] exceeds 200 characters`);
    }
    if (/[\u0000-\u001f\u007f]/u.test(normalized)) {
      fail(`${label}[${index}] contains control characters`);
    }
    return normalized;
  });
  return symbols;
}

/** Derive the anti-regression target set from `retired` entries only.
 * `active_debt` and `retiring` targets are migration work, never a completed
 * retirement blacklist. */
export function collectRetiredTargets(
  registry: RetirementRegistryDeclaration,
): RetiredTargets {
  const paths: RetiredTargetPath[] = [];
  const symbols: RetiredTargetSymbol[] = [];
  for (const entry of registry.entries) {
    if (entry.status !== "retired") continue;
    for (const path of entry.target_paths) {
      paths.push({
        path,
        entry_id: entry.id,
        replacement_owner: entry.replacement_owner,
      });
    }
    for (const symbol of entry.target_symbols) {
      symbols.push({
        symbol,
        entry_id: entry.id,
        path: entry.target_paths.length === 1 ? entry.target_paths[0] : null,
        replacement_owner: entry.replacement_owner,
      });
    }
  }
  return { paths, symbols };
}

type GlobToken =
  | { kind: "star" | "globstar" | "globstar_dir" | "any" }
  | { kind: "literal"; char: string };

function globToTokens(pattern: string): GlobToken[] {
  const tokens: GlobToken[] = [];
  for (let index = 0; index < pattern.length; index += 1) {
    const char = pattern[index]!;
    if (char === "*") {
      if (pattern[index + 1] === "*") {
        index += 1;
        if (pattern[index + 1] === "/") {
          index += 1;
          tokens.push({ kind: "globstar_dir" });
        } else {
          tokens.push({ kind: "globstar" });
        }
      } else {
        tokens.push({ kind: "star" });
      }
    } else if (char === "?") {
      tokens.push({ kind: "any" });
    } else {
      tokens.push({ kind: "literal", char });
    }
  }
  return tokens;
}

function matchGlobTokens(tokens: readonly GlobToken[], target: string): boolean {
  const memo = new Map<string, boolean>();
  const matches = (tokenIndex: number, targetIndex: number): boolean => {
    const key = `${tokenIndex}:${targetIndex}`;
    const cached = memo.get(key);
    if (cached !== undefined) return cached;
    let result = false;
    if (tokenIndex === tokens.length) {
      result = targetIndex === target.length;
    } else {
      const token = tokens[tokenIndex]!;
      if (token.kind === "literal") {
        result =
          target[targetIndex] === token.char
          && matches(tokenIndex + 1, targetIndex + 1);
      } else if (token.kind === "any") {
        result =
          targetIndex < target.length
          && target[targetIndex] !== "/"
          && matches(tokenIndex + 1, targetIndex + 1);
      } else if (token.kind === "star") {
        let cursor = targetIndex;
        while (true) {
          if (matches(tokenIndex + 1, cursor)) {
            result = true;
            break;
          }
          if (cursor >= target.length || target[cursor] === "/") break;
          cursor += 1;
        }
      } else if (token.kind === "globstar") {
        for (let cursor = targetIndex; cursor <= target.length; cursor += 1) {
          if (matches(tokenIndex + 1, cursor)) {
            result = true;
            break;
          }
        }
      } else {
        // `**/` matches zero segments or any prefix ending in a slash.
        for (
          let cursor = targetIndex;
          cursor <= target.length;
          cursor += 1
        ) {
          if (
            (cursor === targetIndex || target[cursor - 1] === "/")
            && matches(tokenIndex + 1, cursor)
          ) {
            result = true;
            break;
          }
        }
      }
    }
    memo.set(key, result);
    return result;
  };
  return matches(0, 0);
}

/** Repository-relative glob matcher shared by boundary declarations and
 * retirement targets. A literal path matches itself and its directory prefix;
 * `*` stays within one path segment while `**` crosses segments. */
export function matchesRepoPathPattern(
  repoPath: string,
  pattern: string,
): boolean {
  const target = normalizeRepoPath(repoPath);
  const normalizedPattern = normalizeRepoPath(pattern);
  if (!target || !normalizedPattern) return false;
  const hasGlob =
    normalizedPattern.includes("*")
    || normalizedPattern.includes("?")
    || normalizedPattern.includes("[");
  if (!hasGlob) {
    if (target === normalizedPattern) return true;
    const prefix = normalizedPattern.endsWith("/")
      ? normalizedPattern
      : `${normalizedPattern}/`;
    return target.startsWith(prefix);
  }
  return matchGlobTokens(globToTokens(normalizedPattern), target);
}

function isSymbolIdentifierChar(char: string | undefined): boolean {
  if (char === undefined) return false;
  const code = char.charCodeAt(0);
  return (
    char === "$"
    || char === "_"
    || (code >= 48 && code <= 57)
    || (code >= 65 && code <= 90)
    || (code >= 97 && code <= 122)
  );
}

function containsBoundedSymbol(text: string, symbol: string): boolean {
  let fromIndex = 0;
  while (fromIndex <= text.length) {
    const found = text.indexOf(symbol, fromIndex);
    if (found < 0) return false;
    const before = found > 0 ? text[found - 1] : undefined;
    const after = text[found + symbol.length];
    if (!isSymbolIdentifierChar(before) && !isSymbolIdentifierChar(after)) {
      return true;
    }
    fromIndex = found + 1;
  }
  return false;
}

export interface UnifiedDiffHunkLine {
  line_index: number;
  text: string;
}

export interface UnifiedDiffHeadLine extends UnifiedDiffHunkLine {
  origin: "context" | "added";
  file_index: number;
  hunk_index: number;
}

export interface UnifiedDiffHunkContent {
  added: UnifiedDiffHunkLine[];
  deleted: UnifiedDiffHunkLine[];
  head_lines: UnifiedDiffHeadLine[];
}

const UNIFIED_DIFF_HUNK_HEADER =
  /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/u;

function parseUnifiedDiffHunkCounts(
  line: string,
): { oldCount: number; newCount: number } | null {
  const match = UNIFIED_DIFF_HUNK_HEADER.exec(line);
  if (match === null) return null;
  const oldCount = match[2] === undefined
    ? 1
    : Number.parseInt(match[2], 10);
  const newCount = match[4] === undefined
    ? 1
    : Number.parseInt(match[4], 10);
  if (!Number.isFinite(oldCount) || !Number.isFinite(newCount)) return null;
  return { oldCount, newCount };
}

/** Parse unified-diff lines statefully. File headers (`--- ` / `+++ `) and
 * metadata are recognized outside hunks or before the first hunk. Inside a
 * counted hunk, every `+`/`-` line is content (including `++...` / `--...`
 * payloads), and hunk counts decide when the hunk ends so a following plain
 * `--- ` / `+++ ` header pair starts a new file boundary. Bare hunkless patch
 * bodies skip only an optional leading `--- ` / `+++ ` header pair. Head-side
 * lines preserve context and added lines in source order for lexical scanning. */
export function parseUnifiedDiffHunkLines(
  patchLines: readonly string[],
): UnifiedDiffHunkContent {
  const added: UnifiedDiffHunkLine[] = [];
  const deleted: UnifiedDiffHunkLine[] = [];
  const headLines: UnifiedDiffHeadLine[] = [];
  const pushHead = (
    lineIndex: number,
    text: string,
    origin: "context" | "added",
    fileIndex: number,
    hunkIndex: number,
  ): void => {
    headLines.push({
      line_index: lineIndex,
      text,
      origin,
      file_index: fileIndex,
      hunk_index: hunkIndex,
    });
  };
  let hasHunkHeader = false;
  for (const rawLine of patchLines) {
    if (
      typeof rawLine === "string"
      && UNIFIED_DIFF_HUNK_HEADER.test(rawLine)
    ) {
      hasHunkHeader = true;
      break;
    }
  }
  if (!hasHunkHeader) {
    let startIndex = 0;
    while (startIndex < patchLines.length) {
      const candidate = patchLines[startIndex];
      if (typeof candidate !== "string") {
        startIndex += 1;
        continue;
      }
      if (
        candidate.startsWith("diff --git ")
        || candidate.startsWith("index ")
        || candidate.startsWith("new file mode ")
        || candidate.startsWith("deleted file mode ")
        || candidate.startsWith("similarity index ")
        || candidate.startsWith("rename from ")
        || candidate.startsWith("rename to ")
      ) {
        startIndex += 1;
        continue;
      }
      break;
    }
    const firstLine = patchLines[startIndex];
    const secondLine = patchLines[startIndex + 1];
    if (
      typeof firstLine === "string"
      && typeof secondLine === "string"
      && firstLine.startsWith("--- ")
      && secondLine.startsWith("+++ ")
    ) {
      startIndex += 2;
    }
    for (let index = startIndex; index < patchLines.length; index += 1) {
      const rawLine = patchLines[index];
      if (typeof rawLine !== "string") continue;
      if (rawLine.startsWith("\\ No newline at end of file")) continue;
      if (rawLine.startsWith("+")) {
        const text = rawLine.slice(1);
        added.push({ line_index: index + 1, text });
        pushHead(index + 1, text, "added", 0, 0);
      } else if (rawLine.startsWith("-")) {
        deleted.push({ line_index: index + 1, text: rawLine.slice(1) });
      } else if (rawLine.startsWith(" ")) {
        pushHead(index + 1, rawLine.slice(1), "context", 0, 0);
      } else if (rawLine === "") {
        pushHead(index + 1, "", "context", 0, 0);
      }
    }
    return { added, deleted, head_lines: headLines };
  }

  let inHunk = false;
  let remainingOld = 0;
  let remainingNew = 0;
  let fileIndex = 0;
  let hunkIndex = -1;
  let fileOpen = false;
  let fileHasContent = false;
  let pendingOldHeader = false;
  const startNewFile = (): void => {
    if (fileOpen) fileIndex += 1;
    fileOpen = true;
    fileHasContent = false;
    inHunk = false;
    remainingOld = 0;
    remainingNew = 0;
    pendingOldHeader = false;
  };
  for (let index = 0; index < patchLines.length; index += 1) {
    const rawLine = patchLines[index];
    if (typeof rawLine !== "string") continue;
    if (rawLine.startsWith("diff --git ")) {
      startNewFile();
      continue;
    }
    if (rawLine.startsWith("@@ ")) {
      const counts = parseUnifiedDiffHunkCounts(rawLine);
      if (counts === null) continue;
      if (!fileOpen) {
        fileOpen = true;
        fileIndex = 0;
        fileHasContent = false;
      }
      fileHasContent = true;
      pendingOldHeader = false;
      hunkIndex += 1;
      remainingOld = counts.oldCount;
      remainingNew = counts.newCount;
      inHunk = remainingOld > 0 || remainingNew > 0;
      continue;
    }
    if (inHunk) {
      if (rawLine.startsWith("\\ No newline at end of file")) continue;
      if (rawLine.startsWith("+")) {
        if (remainingNew > 0) {
          const text = rawLine.slice(1);
          added.push({ line_index: index + 1, text });
          pushHead(index + 1, text, "added", fileIndex, hunkIndex);
          remainingNew -= 1;
        }
      } else if (rawLine.startsWith("-")) {
        if (remainingOld > 0) {
          deleted.push({ line_index: index + 1, text: rawLine.slice(1) });
          remainingOld -= 1;
        }
      } else if (rawLine.startsWith(" ") || rawLine === "") {
        if (remainingOld > 0 || remainingNew > 0) {
          const text = rawLine === "" ? "" : rawLine.slice(1);
          pushHead(index + 1, text, "context", fileIndex, hunkIndex);
          if (remainingOld > 0) remainingOld -= 1;
          if (remainingNew > 0) remainingNew -= 1;
        }
      }
      if (remainingOld <= 0 && remainingNew <= 0) inHunk = false;
      continue;
    }
    if (rawLine.startsWith("--- ")) {
      pendingOldHeader = true;
      continue;
    }
    if (rawLine.startsWith("+++ ")) {
      if (pendingOldHeader) {
        if (!fileOpen) {
          fileOpen = true;
          fileIndex = 0;
          fileHasContent = false;
        } else if (fileHasContent) {
          fileIndex += 1;
          fileHasContent = false;
        }
      }
      pendingOldHeader = false;
      continue;
    }
    pendingOldHeader = false;
  }
  return { added, deleted, head_lines: headLines };
}

type SourceLanguage = "js" | "python" | "generic";

interface LexerContext {
  source: string;
  chars: string[];
}

function detectSourceLanguage(filePath: string): SourceLanguage {
  const lower = filePath.toLowerCase();
  if (/\.(?:[cm]?[jt]sx?)$/u.test(lower)) return "js";
  if (
    lower.endsWith(".py")
    || lower.endsWith(".pyw")
    || lower.endsWith(".pyi")
  ) {
    return "python";
  }
  return "generic";
}

function blankLexRange(
  context: LexerContext,
  start: number,
  end: number,
): void {
  const limit = Math.min(end, context.chars.length);
  for (let index = Math.max(0, start); index < limit; index += 1) {
    const char = context.source[index]!;
    if (char !== "\n" && char !== "\r") context.chars[index] = " ";
  }
}

function isIdentifierStartChar(char: string | undefined): boolean {
  if (char === undefined) return false;
  const code = char.charCodeAt(0);
  return char === "$"
    || char === "_"
    || (code >= 65 && code <= 90)
    || (code >= 97 && code <= 122);
}

function isIdentifierPartChar(char: string | undefined): boolean {
  if (char === undefined) return false;
  const code = char.charCodeAt(0);
  return char === "$"
    || char === "_"
    || (code >= 48 && code <= 57)
    || (code >= 65 && code <= 90)
    || (code >= 97 && code <= 122);
}

function isPyPrefixLetter(char: string | undefined): boolean {
  if (char === undefined) return false;
  const lower = char.toLowerCase();
  return lower === "r" || lower === "u" || lower === "b" || lower === "f";
}

const PYTHON_STRING_PREFIXES: ReadonlySet<string> = new Set([
  "r",
  "u",
  "b",
  "f",
  "fr",
  "rf",
  "br",
  "rb",
  "ur",
  "ru",
]);

const JS_REGEX_PREFIX_KEYWORDS: ReadonlySet<string> = new Set([
  "return",
  "throw",
  "case",
  "delete",
  "void",
  "typeof",
  "instanceof",
  "in",
  "of",
  "new",
  "yield",
  "await",
  "else",
  "do",
  "try",
  "finally",
  "if",
  "while",
  "for",
  "with",
  "switch",
  "catch",
  "default",
  "export",
]);

function scanJsString(
  context: LexerContext,
  startIndex: number,
  quote: string,
): number {
  blankLexRange(context, startIndex, startIndex + 1);
  let index = startIndex + 1;
  while (index < context.source.length) {
    const char = context.source[index]!;
    if (char === "\\") {
      const end = Math.min(context.source.length, index + 2);
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    if (char === quote) {
      blankLexRange(context, index, index + 1);
      return index + 1;
    }
    if (char === "\n" || char === "\r") return index;
    blankLexRange(context, index, index + 1);
    index += 1;
  }
  return index;
}

function findJsRegexEnd(source: string, startIndex: number): number | null {
  let index = startIndex + 1;
  let inClass = false;
  while (index < source.length) {
    const char = source[index]!;
    if (char === "\n" || char === "\r") return null;
    if (char === "\\") {
      const escaped = source[index + 1];
      if (escaped === undefined || escaped === "\n" || escaped === "\r") {
        return null;
      }
      index += 2;
      continue;
    }
    if (char === "[") {
      inClass = true;
      index += 1;
      continue;
    }
    if (char === "]" && inClass) {
      inClass = false;
      index += 1;
      continue;
    }
    if (char === "/" && !inClass) {
      let end = index + 1;
      while (isIdentifierPartChar(source[end])) end += 1;
      return end;
    }
    index += 1;
  }
  return null;
}

type JsBraceKind =
  | "expression"
  | "block"
  | "class-expression"
  | "class-block"
  | "type";

interface JsBraceFrame {
  kind: JsBraceKind;
  parenDepth: number;
  bracketDepth: number;
  atMemberPosition: boolean;
}

function isJsBlockBraceKind(kind: JsBraceKind): boolean {
  return kind === "block" || kind === "class-block";
}

function isJsClassBraceKind(kind: JsBraceKind): boolean {
  return kind === "class-expression" || kind === "class-block";
}

const JS_BLOCK_BRACE_PREFIXES: ReadonlySet<string> = new Set([
  "",
  ";",
  "}",
  "{",
  "control-close",
  "else",
  "do",
  "try",
  "finally",
  "catch",
  "label-colon",
]);

const JS_RETURN_TYPE_BRACE_PREFIXES: ReadonlySet<string> = new Set([
  ":",
  "|",
  "&",
  "=>",
  "<",
  ",",
  "(",
  "[",
  "?",
  "extends",
  "keyof",
  "readonly",
  "infer",
  "asserts",
]);

const JS_MEMBER_MODIFIER_TOKENS: ReadonlySet<string> = new Set([
  "static",
  "async",
  "get",
  "set",
  "accessor",
  "public",
  "private",
  "protected",
  "readonly",
  "abstract",
  "override",
  "declare",
]);

function isJsMemberNameFollowedByParenOrGeneric(
  source: string,
  startIndex: number,
): boolean {
  let index = startIndex;
  while (index < source.length) {
    const char = source[index]!;
    if (
      char === "\n"
      || char === "\r"
      || char === " "
      || char === "\t"
      || char === "\f"
      || char === "\v"
    ) {
      index += 1;
      continue;
    }
    if (char === "/" && source[index + 1] === "/") {
      index += 2;
      while (index < source.length && source[index] !== "\n" && source[index] !== "\r") {
        index += 1;
      }
      continue;
    }
    if (char === "/" && source[index + 1] === "*") {
      index += 2;
      while (
        index < source.length
        && !(source[index] === "*" && source[index + 1] === "/")
      ) {
        index += 1;
      }
      index = Math.min(source.length, index + 2);
      continue;
    }
    return char === "(" || char === "<";
  }
  return false;
}

function jsMemberPositionFrame(
  braceStack: readonly JsBraceFrame[],
): JsBraceFrame | null {
  if (braceStack.length === 0) return null;
  const frame = braceStack[braceStack.length - 1]!;
  return isJsClassBraceKind(frame.kind) || frame.kind === "expression"
    ? frame
    : null;
}

function clearJsMemberPosition(braceStack: readonly JsBraceFrame[]): void {
  const frame = jsMemberPositionFrame(braceStack);
  if (frame !== null) frame.atMemberPosition = false;
}

function setJsMemberPosition(braceStack: readonly JsBraceFrame[]): void {
  const frame = jsMemberPositionFrame(braceStack);
  if (frame !== null) frame.atMemberPosition = true;
}

function scanJsTemplate(context: LexerContext, startIndex: number): number {
  blankLexRange(context, startIndex, startIndex + 1);
  let index = startIndex + 1;
  while (index < context.source.length) {
    const char = context.source[index]!;
    if (char === "\\") {
      const end = Math.min(context.source.length, index + 2);
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    if (char === "`") {
      blankLexRange(context, index, index + 1);
      return index + 1;
    }
    if (char === "$" && context.source[index + 1] === "{") {
      blankLexRange(context, index, index + 2);
      index = scanJsCode(context, index + 2, true);
      continue;
    }
    blankLexRange(context, index, index + 1);
    index += 1;
  }
  return index;
}

function scanJsCode(
  context: LexerContext,
  startIndex: number,
  stopAtBrace: boolean,
): number {
  const { source } = context;
  let index = startIndex;
  let regexAllowed = true;
  let lastToken = stopAtBrace ? "=" : "";
  let statementStart = !stopAtBrace;
  let labelIdentifier = false;
  let constEnumPending = false;
  const braceStack: JsBraceFrame[] = [];
  let parenDepth = 0;
  let bracketDepth = 0;
  let controlParenDepth: number | null = null;
  let pendingControlHeader = false;
  let functionPendingKind: "block" | "expression" | null = null;
  let functionParamsParenDepth: number | null = null;
  let nextFunctionBodyKind: JsBraceKind | null = null;
  let pendingDeclarationBodyKind: JsBraceKind | null = null;
  let functionReturnTypeColonPending = false;
  let functionReturnTypeActive = false;
  let functionReturnTypeAngleDepth = 0;
  let functionReturnTypeBraceDepth = 0;
  while (index < source.length) {
    const char = source[index]!;
    const next = source[index + 1];
    if (
      char === "\n"
      || char === "\r"
      || char === " "
      || char === "\t"
      || char === "\f"
      || char === "\v"
    ) {
      index += 1;
      continue;
    }
    if (index === 0 && char === "#" && next === "!") {
      let end = index;
      while (end < source.length && source[end] !== "\n" && source[end] !== "\r") {
        end += 1;
      }
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    if (char === "/" && next === "/") {
      let end = index;
      while (end < source.length && source[end] !== "\n" && source[end] !== "\r") {
        end += 1;
      }
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    if (char === "/" && next === "*") {
      let end = index + 2;
      while (
        end < source.length
        && !(source[end] === "*" && source[end + 1] === "/")
      ) {
        end += 1;
      }
      const limit = Math.min(source.length, end + 2);
      blankLexRange(context, index, limit);
      index = limit;
      continue;
    }
    const previousLabelAllowed = labelIdentifier;
    labelIdentifier = false;
    const constEnumPendingBefore = constEnumPending;
    constEnumPending = false;
    const functionReturnTypeColonPendingBefore = functionReturnTypeColonPending;
    functionReturnTypeColonPending = false;
    const memberPositionBefore = jsMemberPositionFrame(braceStack)?.atMemberPosition ?? false;
    if (char === "'" || char === '"') {
      clearJsMemberPosition(braceStack);
      index = scanJsString(context, index, char);
      regexAllowed = false;
      lastToken = "value";
      statementStart = false;
      continue;
    }
    if (char === "`") {
      clearJsMemberPosition(braceStack);
      index = scanJsTemplate(context, index);
      regexAllowed = false;
      lastToken = "value";
      statementStart = false;
      continue;
    }
    if (char === "/") {
      clearJsMemberPosition(braceStack);
      if (regexAllowed) {
        const regexEnd = findJsRegexEnd(source, index);
        if (regexEnd !== null) {
          blankLexRange(context, index, regexEnd);
          index = regexEnd;
          regexAllowed = false;
          lastToken = "value";
          statementStart = false;
          continue;
        }
      }
      blankLexRange(context, index, index + 1);
      index += 1;
      if (source[index] === "=") {
        blankLexRange(context, index, index + 1);
        index += 1;
      }
      regexAllowed = true;
      lastToken = "/";
      statementStart = false;
      continue;
    }
    if ((char === "+" || char === "-") && next === char) {
      clearJsMemberPosition(braceStack);
      blankLexRange(context, index, index + 2);
      index += 2;
      statementStart = false;
      continue;
    }
    if (isIdentifierStartChar(char)) {
      let end = index + 1;
      while (isIdentifierPartChar(source[end])) end += 1;
      const token = source.slice(index, end);
      if (lastToken === "." || lastToken === "?." || lastToken === "#") {
        clearJsMemberPosition(braceStack);
        regexAllowed = false;
        statementStart = false;
        lastToken = "value";
        index = end;
        continue;
      }
      const preservesMemberPosition = memberPositionBefore
        && JS_MEMBER_MODIFIER_TOKENS.has(token);
      if (!preservesMemberPosition) clearJsMemberPosition(braceStack);
      const wasStatementStart = statementStart;
      const enclosingFrame = braceStack.length > 0
        ? braceStack[braceStack.length - 1]!
        : null;
      if (
        functionReturnTypeBraceDepth > 0
        && (
          token === "function"
          || token === "class"
          || token === "interface"
          || token === "enum"
          || token === "namespace"
        )
      ) {
        regexAllowed = false;
        statementStart = false;
        lastToken = token;
        index = end;
        continue;
      }
      if (
        (token === "function" || token === "class")
        && !wasStatementStart
        && enclosingFrame !== null
        && (
          isJsClassBraceKind(enclosingFrame.kind)
          || enclosingFrame.kind === "expression"
        )
        && parenDepth === enclosingFrame.parenDepth
        && bracketDepth === enclosingFrame.bracketDepth
        && memberPositionBefore
      ) {
        enclosingFrame.atMemberPosition = false;
        if (isJsMemberNameFollowedByParenOrGeneric(source, end)) {
          functionPendingKind = "block";
          functionParamsParenDepth = null;
          pendingDeclarationBodyKind = null;
          functionReturnTypeColonPending = false;
          functionReturnTypeActive = false;
          functionReturnTypeAngleDepth = 0;
          functionReturnTypeBraceDepth = 0;
        }
        regexAllowed = false;
        statementStart = false;
        lastToken = token;
        index = end;
        continue;
      }
      if (token === "function") {
        functionPendingKind = wasStatementStart ? "block" : "expression";
        functionParamsParenDepth = null;
        functionReturnTypeColonPending = false;
        functionReturnTypeActive = false;
        functionReturnTypeAngleDepth = 0;
        functionReturnTypeBraceDepth = 0;
        regexAllowed = false;
        statementStart = false;
        lastToken = token;
        index = end;
        continue;
      }
      if (token === "class") {
        pendingDeclarationBodyKind = wasStatementStart
          ? "class-block"
          : "class-expression";
        regexAllowed = false;
        statementStart = false;
        lastToken = token;
        index = end;
        continue;
      }
      if (
        token === "interface"
        || token === "enum"
        || token === "namespace"
      ) {
        if (
          wasStatementStart
          || (token === "enum" && constEnumPendingBefore)
        ) {
          pendingDeclarationBodyKind = "block";
          regexAllowed = false;
          statementStart = false;
          lastToken = token;
          index = end;
          continue;
        }
      }
      if (
        token === "export"
        || token === "default"
        || token === "declare"
        || token === "abstract"
        || token === "async"
      ) {
        if (wasStatementStart) {
          statementStart = true;
          regexAllowed = JS_REGEX_PREFIX_KEYWORDS.has(token);
          lastToken = token;
          index = end;
          continue;
        }
      }
      if (token === "const" && wasStatementStart) {
        constEnumPending = true;
        regexAllowed = false;
        statementStart = false;
        lastToken = token;
        index = end;
        continue;
      }
      if (
        token === "if"
        || token === "while"
        || token === "for"
        || token === "with"
        || token === "switch"
        || token === "catch"
      ) {
        pendingControlHeader = true;
      } else if (token !== "await") {
        pendingControlHeader = false;
      }
      regexAllowed = JS_REGEX_PREFIX_KEYWORDS.has(token);
      statementStart = false;
      labelIdentifier = wasStatementStart;
      lastToken = token;
      index = end;
      continue;
    }
    if (char >= "0" && char <= "9") {
      let end = index + 1;
      while (
        end < source.length
        && (isIdentifierPartChar(source[end]) || source[end] === ".")
      ) {
        end += 1;
      }
      clearJsMemberPosition(braceStack);
      regexAllowed = false;
      lastToken = "value";
      statementStart = false;
      index = end;
      continue;
    }
    if (char === "}") {
      pendingControlHeader = false;
      if (stopAtBrace && braceStack.length === 0) {
        blankLexRange(context, index, index + 1);
        return index + 1;
      }
      const poppedFrame = braceStack.pop();
      const kind = poppedFrame?.kind ?? "block";
      if (kind === "type" && functionReturnTypeBraceDepth > 0) {
        functionReturnTypeBraceDepth -= 1;
      }
      if (isJsBlockBraceKind(kind)) {
        setJsMemberPosition(braceStack);
      }
      const blockLike = isJsBlockBraceKind(kind);
      regexAllowed = blockLike;
      lastToken = blockLike ? "}" : "value";
      const insideClass = braceStack.length > 0
        && isJsClassBraceKind(braceStack[braceStack.length - 1]!.kind);
      statementStart = blockLike && !insideClass;
      index += 1;
      continue;
    }
    if (char === "{") {
      pendingControlHeader = false;
      let kind: JsBraceKind;
      if (nextFunctionBodyKind !== null) {
        if (
          functionReturnTypeActive
          && (
            functionReturnTypeAngleDepth > 0
            || functionReturnTypeBraceDepth > 0
            || JS_RETURN_TYPE_BRACE_PREFIXES.has(lastToken)
          )
        ) {
          kind = "type";
          functionReturnTypeBraceDepth += 1;
        } else {
          kind = nextFunctionBodyKind;
          nextFunctionBodyKind = null;
          functionReturnTypeActive = false;
          functionReturnTypeAngleDepth = 0;
          functionReturnTypeBraceDepth = 0;
        }
      } else if (pendingDeclarationBodyKind !== null) {
        kind = pendingDeclarationBodyKind;
        pendingDeclarationBodyKind = null;
      } else {
        const insideClass = braceStack.length > 0
          && isJsClassBraceKind(braceStack[braceStack.length - 1]!.kind);
        if (
          insideClass
          && (lastToken === "params-close" || lastToken === "static")
        ) {
          kind = "block";
        } else if (JS_BLOCK_BRACE_PREFIXES.has(lastToken)) {
          kind = "block";
        } else {
          kind = "expression";
        }
      }
      clearJsMemberPosition(braceStack);
      braceStack.push({
        kind,
        parenDepth,
        bracketDepth,
        atMemberPosition: isJsClassBraceKind(kind) || kind === "expression",
      });
      regexAllowed = true;
      lastToken = "{";
      statementStart = isJsBlockBraceKind(kind)
        && !isJsClassBraceKind(kind);
      index += 1;
      continue;
    }
    if (char === "(") {
      clearJsMemberPosition(braceStack);
      parenDepth += 1;
      if (functionPendingKind !== null && functionParamsParenDepth === null) {
        functionParamsParenDepth = parenDepth;
      }
      if (pendingControlHeader) {
        controlParenDepth = parenDepth;
        pendingControlHeader = false;
      }
      regexAllowed = true;
      lastToken = "(";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === "[") {
      clearJsMemberPosition(braceStack);
      bracketDepth += 1;
      regexAllowed = true;
      lastToken = "[";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === ")") {
      clearJsMemberPosition(braceStack);
      let controlClosed = false;
      if (parenDepth > 0) {
        const closingDepth = parenDepth;
        parenDepth -= 1;
        if (functionParamsParenDepth === closingDepth) {
          nextFunctionBodyKind = functionPendingKind;
          functionPendingKind = null;
          functionParamsParenDepth = null;
          functionReturnTypeColonPending = true;
          functionReturnTypeActive = false;
          functionReturnTypeAngleDepth = 0;
          functionReturnTypeBraceDepth = 0;
        }
        if (controlParenDepth === closingDepth) {
          controlParenDepth = null;
          controlClosed = true;
        }
      }
      regexAllowed = controlClosed;
      lastToken = controlClosed ? "control-close" : "params-close";
      statementStart = controlClosed;
      index += 1;
      continue;
    }
    if (char === "]") {
      clearJsMemberPosition(braceStack);
      if (bracketDepth > 0) bracketDepth -= 1;
      regexAllowed = false;
      lastToken = "value";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === ",") {
      setJsMemberPosition(braceStack);
      regexAllowed = true;
      lastToken = ",";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === "<") {
      clearJsMemberPosition(braceStack);
      if (functionReturnTypeActive) functionReturnTypeAngleDepth += 1;
      regexAllowed = true;
      lastToken = "<";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === "=" && next === ">") {
      clearJsMemberPosition(braceStack);
      regexAllowed = true;
      lastToken = "=>";
      statementStart = false;
      index += 2;
      continue;
    }
    if (char === ">") {
      clearJsMemberPosition(braceStack);
      if (functionReturnTypeActive && functionReturnTypeAngleDepth > 0) {
        functionReturnTypeAngleDepth -= 1;
      }
      regexAllowed = true;
      lastToken = ">";
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === "." || char === "#") {
      clearJsMemberPosition(braceStack);
      regexAllowed = false;
      lastToken = char;
      statementStart = false;
      index += 1;
      continue;
    }
    if (char === "?" && next === ".") {
      clearJsMemberPosition(braceStack);
      regexAllowed = false;
      lastToken = "?.";
      statementStart = false;
      index += 2;
      continue;
    }
    if (char === ";") {
      if (
        parenDepth === 0
        && functionReturnTypeBraceDepth === 0
        && functionReturnTypeAngleDepth === 0
      ) {
        functionPendingKind = null;
        functionParamsParenDepth = null;
        nextFunctionBodyKind = null;
        pendingDeclarationBodyKind = null;
        pendingControlHeader = false;
        controlParenDepth = null;
        functionReturnTypeColonPending = false;
        functionReturnTypeActive = false;
        functionReturnTypeAngleDepth = 0;
        functionReturnTypeBraceDepth = 0;
      }
      setJsMemberPosition(braceStack);
      regexAllowed = true;
      lastToken = ";";
      const insideClass = braceStack.length > 0
        && isJsClassBraceKind(braceStack[braceStack.length - 1]!.kind);
      statementStart = !insideClass;
      index += 1;
      continue;
    }
    if (char === ":") {
      clearJsMemberPosition(braceStack);
      if (functionReturnTypeColonPendingBefore && nextFunctionBodyKind !== null) {
        functionReturnTypeActive = true;
        functionReturnTypeAngleDepth = 0;
        functionReturnTypeBraceDepth = 0;
      }
      if (previousLabelAllowed && !functionReturnTypeActive) {
        regexAllowed = true;
        lastToken = "label-colon";
        statementStart = true;
        index += 1;
        continue;
      }
      regexAllowed = true;
      lastToken = ":";
      statementStart = false;
      index += 1;
      continue;
    }
    if (!(char === "*" && memberPositionBefore)) {
      clearJsMemberPosition(braceStack);
    }
    regexAllowed = true;
    lastToken = char;
    statementStart = false;
    index += 1;
  }
  return index;
}

function matchPythonStringPrefix(
  source: string,
  index: number,
): { prefixLength: number; format: boolean } | null {
  if (!isPyPrefixLetter(source[index])) return null;
  if (index > 0 && isIdentifierPartChar(source[index - 1])) return null;
  let end = index;
  const letters: string[] = [];
  while (
    end < source.length
    && letters.length < 2
    && isPyPrefixLetter(source[end])
  ) {
    letters.push(source[end]!.toLowerCase());
    end += 1;
  }
  const quote = source[end];
  if (quote !== "'" && quote !== '"') return null;
  const key = letters.join("");
  if (!PYTHON_STRING_PREFIXES.has(key)) return null;
  return { prefixLength: letters.length, format: letters.includes("f") };
}

function scanPythonFormatSpec(
  context: LexerContext,
  startIndex: number,
): number {
  const { source } = context;
  let index = startIndex;
  while (index < source.length) {
    const char = source[index]!;
    if (char === "{") {
      blankLexRange(context, index, index + 1);
      index = scanPythonCode(context, index + 1, true);
      continue;
    }
    if (char === "}") {
      blankLexRange(context, index, index + 1);
      return index + 1;
    }
    if (char === "\n" || char === "\r") {
      index += 1;
      continue;
    }
    blankLexRange(context, index, index + 1);
    index += 1;
  }
  return index;
}

function scanPythonString(
  context: LexerContext,
  startIndex: number,
  prefixLength: number,
  formatString: boolean,
): number {
  const { source } = context;
  const quoteIndex = startIndex + prefixLength;
  const quote = source[quoteIndex]!;
  const quoteTriple = quote + quote + quote;
  const triple = source.startsWith(quoteTriple, quoteIndex);
  const delimiter = triple ? quoteTriple : quote;
  blankLexRange(context, startIndex, quoteIndex + delimiter.length);
  let index = quoteIndex + delimiter.length;
  while (index < source.length) {
    const char = source[index]!;
    if (char === "\\") {
      const end = Math.min(source.length, index + 2);
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    if (triple) {
      if (source.startsWith(delimiter, index)) {
        blankLexRange(context, index, index + 3);
        return index + 3;
      }
    } else if (char === quote) {
      blankLexRange(context, index, index + 1);
      return index + 1;
    } else if (char === "\n" || char === "\r") {
      return index;
    }
    if (formatString && char === "{") {
      if (source[index + 1] === "{") {
        blankLexRange(context, index, index + 2);
        index += 2;
        continue;
      }
      blankLexRange(context, index, index + 1);
      index = scanPythonCode(context, index + 1, true);
      continue;
    }
    if (formatString && char === "}") {
      if (source[index + 1] === "}") {
        blankLexRange(context, index, index + 2);
        index += 2;
        continue;
      }
      blankLexRange(context, index, index + 1);
      index += 1;
      continue;
    }
    blankLexRange(context, index, index + 1);
    index += 1;
  }
  return index;
}

function scanPythonCode(
  context: LexerContext,
  startIndex: number,
  stopAtBrace: boolean,
): number {
  const { source } = context;
  let index = startIndex;
  let braceDepth = 0;
  let parenDepth = 0;
  let bracketDepth = 0;
  while (index < source.length) {
    const char = source[index]!;
    if (
      char === "\n"
      || char === "\r"
      || char === " "
      || char === "\t"
      || char === "\f"
      || char === "\v"
    ) {
      index += 1;
      continue;
    }
    if (char === "#") {
      let end = index;
      while (end < source.length && source[end] !== "\n" && source[end] !== "\r") {
        end += 1;
      }
      blankLexRange(context, index, end);
      index = end;
      continue;
    }
    const prefix = matchPythonStringPrefix(source, index);
    if (prefix !== null) {
      index = scanPythonString(
        context,
        index,
        prefix.prefixLength,
        prefix.format,
      );
      continue;
    }
    if (char === "'" || char === '"') {
      index = scanPythonString(context, index, 0, false);
      continue;
    }
    if (
      stopAtBrace
      && char === ":"
      && braceDepth === 0
      && parenDepth === 0
      && bracketDepth === 0
    ) {
      blankLexRange(context, index, index + 1);
      return scanPythonFormatSpec(context, index + 1);
    }
    if (char === "(") {
      parenDepth += 1;
      index += 1;
      continue;
    }
    if (char === ")") {
      if (parenDepth > 0) parenDepth -= 1;
      index += 1;
      continue;
    }
    if (char === "[") {
      bracketDepth += 1;
      index += 1;
      continue;
    }
    if (char === "]") {
      if (bracketDepth > 0) bracketDepth -= 1;
      index += 1;
      continue;
    }
    if (char === "{") {
      braceDepth += 1;
      index += 1;
      continue;
    }
    if (char === "}") {
      if (stopAtBrace && braceDepth === 0) {
        blankLexRange(context, index, index + 1);
        return index + 1;
      }
      if (braceDepth > 0) braceDepth -= 1;
      index += 1;
      continue;
    }
    index += 1;
  }
  return index;
}

interface LexicalScanState {
  inBlockComment: boolean;
  tripleQuote: "'" | '"' | null;
  inTemplateLiteral: boolean;
}

function sanitizeCodeLine(rawLine: string, state: LexicalScanState): string {
  let output = "";
  let index = 0;
  while (index < rawLine.length) {
    if (state.inBlockComment) {
      const end = rawLine.indexOf("*/", index);
      if (end < 0) return output;
      state.inBlockComment = false;
      output += " ";
      index = end + 2;
      continue;
    }
    if (state.inTemplateLiteral) {
      let closed = false;
      while (index < rawLine.length) {
        const char = rawLine[index]!;
        if (char === "\\") {
          index += 2;
          continue;
        }
        if (char === "`") {
          index += 1;
          state.inTemplateLiteral = false;
          closed = true;
          break;
        }
        index += 1;
      }
      if (!closed) return output;
      output += " ";
      continue;
    }
    if (state.tripleQuote !== null) {
      const delimiter = state.tripleQuote.repeat(3);
      const end = rawLine.indexOf(delimiter, index);
      if (end < 0) return output;
      state.tripleQuote = null;
      output += " ";
      index = end + 3;
      continue;
    }
    const char = rawLine[index]!;
    const next = rawLine[index + 1];
    if (char === "#") return output;
    if (char === "/" && next === "/") return output;
    if (char === "/" && next === "*") {
      state.inBlockComment = true;
      output += " ";
      index += 2;
      continue;
    }
    if (
      (char === '"' || char === "'")
      && next === char
      && rawLine[index + 2] === char
    ) {
      state.tripleQuote = char;
      output += " ";
      index += 3;
      continue;
    }
    if (char === "`") {
      state.inTemplateLiteral = true;
      output += " ";
      index += 1;
      continue;
    }
    if (char === '"' || char === "'") {
      output += " ";
      index += 1;
      let closed = false;
      while (index < rawLine.length) {
        const inner = rawLine[index]!;
        if (inner === "\\") {
          index += 2;
          continue;
        }
        if (inner === char) {
          closed = true;
          index += 1;
          break;
        }
        index += 1;
      }
      if (!closed) return output;
      continue;
    }
    output += char;
    index += 1;
  }
  return output;
}

function sanitizedGenericLines(lines: readonly string[]): string[] {
  const state: LexicalScanState = {
    inBlockComment: false,
    tripleQuote: null,
    inTemplateLiteral: false,
  };
  return lines.map((line) => sanitizeCodeLine(line, state));
}

function sanitizeHeadLines(
  language: SourceLanguage,
  lines: readonly string[],
): string[] {
  if (lines.length === 0) return [];
  if (language === "generic") return sanitizedGenericLines(lines);
  const source = lines.join("\n");
  const context: LexerContext = {
    source,
    chars: source.split(""),
  };
  if (language === "js") {
    scanJsCode(context, 0, false);
  } else {
    scanPythonCode(context, 0, false);
  }
  const sanitized = context.chars.join("").split("\n");
  return lines.map((_, index) => sanitized[index] ?? "");
}

function headLinesForFile(
  file: RetiredTargetDiffFile,
): UnifiedDiffHeadLine[] {
  if (Array.isArray(file.patch_lines) && file.patch_lines.length > 0) {
    return parseUnifiedDiffHunkLines(file.patch_lines).head_lines;
  }
  return (file.added_lines ?? []).map((text, index) => ({
    line_index: index + 1,
    text,
    origin: "added",
    file_index: 0,
    hunk_index: 0,
  }));
}

/** Detect retired file-path and retired-symbol resurrection in a diff.
 * Path resurrections inspect files present on the head side; symbol
 * resurrections inspect only added lines while streaming head-side context and
 * added lines through a language-aware lexer scoped per file boundary. */
export function detectRetiredTargetResurrection(params: {
  registry: RetirementRegistryDeclaration;
  files: readonly RetiredTargetDiffFile[];
}): RetiredTargetResurrectionResult {
  const targets = collectRetiredTargets(params.registry);
  const pathResurrections: RetiredPathResurrection[] = [];
  const symbolResurrections: RetiredSymbolResurrection[] = [];
  const seenPaths = new Set<string>();
  const seenSymbols = new Set<string>();
  for (const file of params.files) {
    const filePath = normalizeRepoPath(file.path);
    const previousPath = file.previous_path === undefined
      || file.previous_path === null
      ? null
      : normalizeRepoPath(file.previous_path);
    const status = file.status ?? "modified";
    if (status !== "deleted") {
      for (const target of targets.paths) {
        if (!matchesRepoPathPattern(filePath, target.path)) continue;
        const key = `${target.entry_id}\0${filePath}`;
        if (seenPaths.has(key)) continue;
        seenPaths.add(key);
        pathResurrections.push({
          path: filePath,
          entry_id: target.entry_id,
          file_status: status,
          previous_path: previousPath,
        });
      }
    }
    if (targets.symbols.length === 0) continue;
    const headLines = headLinesForFile(file);
    if (headLines.length === 0) continue;
    const language = detectSourceLanguage(filePath);
    let groupStart = 0;
    while (groupStart < headLines.length) {
      const groupFileIndex = headLines[groupStart]!.file_index;
      const groupHunkIndex = headLines[groupStart]!.hunk_index;
      let groupEnd = groupStart + 1;
      while (
        groupEnd < headLines.length
        && headLines[groupEnd]!.file_index === groupFileIndex
        && headLines[groupEnd]!.hunk_index === groupHunkIndex
      ) {
        groupEnd += 1;
      }
      const group = headLines.slice(groupStart, groupEnd);
      const sanitizedLines = sanitizeHeadLines(
        language,
        group.map((entry) => entry.text),
      );
      for (const target of targets.symbols) {
        if (
          target.path !== null
          && !matchesRepoPathPattern(filePath, target.path)
        ) {
          continue;
        }
        for (let offset = 0; offset < group.length; offset += 1) {
          const line = group[offset]!;
          if (line.origin !== "added") continue;
          const sanitized = sanitizedLines[offset] ?? "";
          if (!containsBoundedSymbol(sanitized, target.symbol)) continue;
          const key = `${target.entry_id}\0${filePath}\0${target.symbol}`;
          if (seenSymbols.has(key)) continue;
          seenSymbols.add(key);
          symbolResurrections.push({
            symbol: target.symbol,
            entry_id: target.entry_id,
            path: filePath,
            line_index: line.line_index,
            line: line.text.trim().slice(0, 240),
          });
        }
      }
      groupStart = groupEnd;
    }
  }
  return {
    path_resurrections: pathResurrections,
    symbol_resurrections: symbolResurrections,
  };
}

type ManifestReadResult =
  | { found: false }
  | { found: true; value: unknown };

async function readManifestJson(
  filePath: string,
  label: string,
): Promise<ManifestReadResult> {
  let text: string;
  try {
    text = await readFile(filePath, "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException | null)?.code === "ENOENT") {
      return { found: false };
    }
    throw error;
  }
  try {
    return { found: true, value: JSON.parse(text) as unknown };
  } catch {
    return fail(`${label} manifest is not valid JSON`);
  }
}

export async function loadArchitectureBoundaryDeclaration(
  filePath: string,
): Promise<ManifestLoadResult<ArchitectureBoundaryDeclaration>> {
  const raw = await readManifestJson(filePath, "architecture boundaries");
  if (!raw.found) {
    return {
      status: "absent",
      declaration: null,
      source_path: filePath,
      not_measured: [ARCHITECTURE_BOUNDARIES_MANIFEST_KEY],
    };
  }
  return {
    status: "loaded",
    declaration: parseArchitectureBoundaryDeclaration(raw.value),
    source_path: filePath,
    not_measured: [],
  };
}

export async function loadRetirementRegistryDeclaration(
  filePath: string,
): Promise<ManifestLoadResult<RetirementRegistryDeclaration>> {
  const raw = await readManifestJson(filePath, "retirement registry");
  if (!raw.found) {
    return {
      status: "absent",
      declaration: null,
      source_path: filePath,
      not_measured: [RETIREMENT_REGISTRY_MANIFEST_KEY],
    };
  }
  return {
    status: "loaded",
    declaration: parseRetirementRegistryDeclaration(raw.value),
    source_path: filePath,
    not_measured: [],
  };
}
