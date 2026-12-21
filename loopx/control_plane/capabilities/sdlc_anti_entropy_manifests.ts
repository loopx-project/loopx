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

export interface UnifiedDiffHunkContent {
  added: UnifiedDiffHunkLine[];
  deleted: UnifiedDiffHunkLine[];
}

const UNIFIED_DIFF_HUNK_HEADER =
  /^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@/u;

/** Parse unified-diff lines statefully. File headers (`--- ` / `+++ `) and
 * metadata before the first hunk are ignored; inside a hunk, every `+`/`-`
 * line is content, including added lines starting with `++` and deleted lines
 * starting with `--`. Only the no-newline marker is skipped. */
export function parseUnifiedDiffHunkLines(
  patchLines: readonly string[],
): UnifiedDiffHunkContent {
  const added: UnifiedDiffHunkLine[] = [];
  const deleted: UnifiedDiffHunkLine[] = [];
  let inHunk = false;
  for (let index = 0; index < patchLines.length; index += 1) {
    const rawLine = patchLines[index];
    if (typeof rawLine !== "string") continue;
    if (rawLine.startsWith("diff --git ")) {
      inHunk = false;
      continue;
    }
    if (UNIFIED_DIFF_HUNK_HEADER.test(rawLine)) {
      inHunk = true;
      continue;
    }
    if (!inHunk) continue;
    if (rawLine.startsWith("\\ No newline at end of file")) continue;
    if (rawLine.startsWith("+")) {
      added.push({ line_index: index + 1, text: rawLine.slice(1) });
    } else if (rawLine.startsWith("-")) {
      deleted.push({ line_index: index + 1, text: rawLine.slice(1) });
    }
  }
  return { added, deleted };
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

function sanitizedCodeLines(lines: readonly string[]): string[] {
  const state: LexicalScanState = {
    inBlockComment: false,
    tripleQuote: null,
    inTemplateLiteral: false,
  };
  return lines.map((line) => sanitizeCodeLine(line, state));
}

function addedContentLines(
  file: RetiredTargetDiffFile,
): Array<{ lineIndex: number; text: string }> {
  if (Array.isArray(file.patch_lines) && file.patch_lines.length > 0) {
    return parseUnifiedDiffHunkLines(file.patch_lines).added.map((entry) => ({
      lineIndex: entry.line_index,
      text: entry.text,
    }));
  }
  return (file.added_lines ?? []).map((text, index) => ({
    lineIndex: index + 1,
    text,
  }));
}

/** Detect retired file-path and retired-symbol resurrection in a diff.
 * Path resurrections inspect files present on the head side; symbol
 * resurrections inspect `+` lines only, ignoring removed/context lines and
 * comments or string literals. */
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
    const addedLines = addedContentLines(file);
    if (addedLines.length === 0) continue;
    const sanitizedLines = sanitizedCodeLines(
      addedLines.map((entry) => entry.text),
    );
    for (const target of targets.symbols) {
      if (
        target.path !== null
        && !matchesRepoPathPattern(filePath, target.path)
      ) {
        continue;
      }
      for (let lineIndex = 0; lineIndex < addedLines.length; lineIndex += 1) {
        const line = addedLines[lineIndex]!;
        const sanitized = sanitizedLines[lineIndex]!;
        if (!containsBoundedSymbol(sanitized, target.symbol)) continue;
        const key = `${target.entry_id}\0${filePath}\0${target.symbol}`;
        if (seenSymbols.has(key)) continue;
        seenSymbols.add(key);
        symbolResurrections.push({
          symbol: target.symbol,
          entry_id: target.entry_id,
          path: filePath,
          line_index: line.lineIndex,
          line: line.text.trim().slice(0, 240),
        });
      }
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
