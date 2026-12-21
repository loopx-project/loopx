/** Layer 1 deterministic diff-scope, owner-boundary and anti-gaming signals for
 * the SDLC anti-entropy shadow pilot.
 *
 * Zero model tokens. These signals route and prioritize human/semantic review;
 * they never block and never mutate risk-lane thresholds.
 */
import type { JsonObject } from "../effect_program.ts";
import { EffectRuntimeRequestError } from "../effect_runtime_errors.ts";
import {
  requireJsonObject,
  requireStringLiteral,
} from "../runtime_decode.ts";
import type {
  ArchitectureBoundaryDeclaration,
  ArchitectureBoundaryDomain,
} from "./sdlc_anti_entropy_manifests.ts";
import {
  matchesRepoPathPattern,
  normalizeRepoPath,
  parseUnifiedDiffHunkLines,
} from "./sdlc_anti_entropy_manifests.ts";

export const DIFF_FILE_STATUSES = [
  "added",
  "modified",
  "deleted",
  "renamed",
] as const;
export type DiffFileStatus = (typeof DIFF_FILE_STATUSES)[number];

export const DIFF_SCOPE_CLASSES = [
  "production",
  "test",
  "docs",
  "other",
] as const;
export type DiffFileClass = (typeof DIFF_SCOPE_CLASSES)[number];

export interface NormalizedDiffFile {
  path: string;
  status: DiffFileStatus;
  previous_path: string | null;
  additions: number;
  deletions: number;
  added_lines: string[];
  deleted_lines: string[];
  patch_lines: string[] | null;
}

export interface ScopeCounts {
  files: number;
  additions: number;
  deletions: number;
  net: number;
}

export interface ScopeBreakdown {
  whole_pr: ScopeCounts;
  production_only: ScopeCounts;
  test_only: ScopeCounts;
  docs_only: ScopeCounts;
  other_only: ScopeCounts;
}

export interface DomainOwnerSignals {
  domain_id: string;
  canonical_owner_paths: string[];
  canonical_owner_touched: boolean;
  touched_canonical_paths: string[];
  new_parallel_paths: string[];
  legacy_helpers_deleted: string[];
  duplicate_stack_candidate: boolean;
  boundary_violation_candidate: boolean;
}

export interface AntiGamingAssessment {
  anti_gaming_passed: boolean;
  test_net_delta: number;
  test_additions: number;
  test_deletions: number;
  deleted_test_files: string[];
  removed_test_definition_names: string[];
  added_test_definition_names: string[];
  removed_assert_lines: number;
  replacement_aware: true;
  never_cut_deletions: string[];
  security_surface_advisories: string[];
  advisory_reasons: string[];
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

function requireConcreteRepoPath(value: unknown, label: string): string {
  if (typeof value !== "string") fail(`${label} must be a non-empty string`);
  const raw = value.trim();
  if (!raw) fail(`${label} must be a non-empty string`);
  if (raw.length > 1024) fail(`${label} exceeds 1024 characters`);
  const normalized = normalizeRepoPath(raw);
  if (!normalized) fail(`${label} must be a non-empty string`);
  if (normalized.length > 1024) fail(`${label} exceeds 1024 characters`);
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
  if (/[*?[\]\u0000-\u001f\u007f]/u.test(normalized)) {
    fail(`${label} must be a concrete repository path`);
  }
  return normalized;
}

function requireNonNegativeInteger(value: unknown, label: string): number {
  if (
    typeof value !== "number"
    || !Number.isSafeInteger(value)
    || value < 0
  ) {
    fail(`${label} must be a non-negative integer`);
  }
  return value;
}

function stringLines(value: unknown, label: string): string[] {
  if (value === undefined || value === null) return [];
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string")) {
    fail(`${label} must be an array of strings`);
  }
  if (value.length > 200_000) fail(`${label} exceeds 200000 lines`);
  return value.map((line: string) => {
    if (line.length > 100_000) fail(`${label} contains an oversized line`);
    return line;
  });
}

export function parseDiffFileEntries(value: unknown): NormalizedDiffFile[] {
  if (!Array.isArray(value)) fail("files must be an array");
  if (value.length > 5000) fail("files exceeds 5000 entries");
  return value.map((entry, index): NormalizedDiffFile => {
    const label = `files[${index}]`;
    const raw = requireJsonObject(entry, label);
    rejectUnsupportedFields(
      raw,
      [
        "path",
        "status",
        "previous_path",
        "additions",
        "deletions",
        "added_lines",
        "deleted_lines",
        "patch_lines",
      ],
      label,
    );
    const path = requireConcreteRepoPath(raw.path, `${label}.path`);
    const status = raw.status === undefined
      ? "modified"
      : requireStringLiteral(raw.status, DIFF_FILE_STATUSES, `${label}.status`);
    const previousPath = raw.previous_path === undefined || raw.previous_path === null
      ? null
      : requireConcreteRepoPath(raw.previous_path, `${label}.previous_path`);
    if (status === "renamed" && previousPath === null) {
      fail(`${label} renamed file requires previous_path`);
    }
    const additions = requireNonNegativeInteger(
      raw.additions,
      `${label}.additions`,
    );
    const deletions = requireNonNegativeInteger(
      raw.deletions,
      `${label}.deletions`,
    );
    const addedLines = stringLines(raw.added_lines, `${label}.added_lines`);
    const deletedLines = stringLines(raw.deleted_lines, `${label}.deleted_lines`);
    const patchLines = raw.patch_lines === undefined || raw.patch_lines === null
      ? null
      : stringLines(raw.patch_lines, `${label}.patch_lines`);
    return {
      path,
      status,
      previous_path: previousPath,
      additions,
      deletions,
      added_lines: addedLines,
      deleted_lines: deletedLines,
      patch_lines: patchLines,
    };
  });
}

function basename(lowerPath: string): string {
  const parts = lowerPath.split("/");
  return parts[parts.length - 1] ?? lowerPath;
}

const DOCUMENT_BASENAMES = new Set([
  "readme",
  "readme.md",
  "readme.mdx",
  "readme.rst",
  "changelog",
  "changelog.md",
  "status.md",
  "contributing.md",
  "license",
  "license.md",
]);

function isTestFilePath(lowerPath: string, originalPath: string): boolean {
  const segments = lowerPath.split("/");
  if (
    segments.some((segment) =>
      segment === "tests"
      || segment === "test"
      || segment === "__tests__"
      || segment === "__test__"
      || segment === "fixtures"
      || segment === "spec"
      || segment === "testdata"
      || segment === "e2e"
    )
  ) {
    return true;
  }
  const base = basename(lowerPath);
  const originalBase = basename(originalPath);
  if (base === "conftest.py") return true;
  if (/^(?:test_.*|.*_test)\.py$/u.test(base)) return true;
  if (/_test\.go$/u.test(base) || /_spec\.rb$/u.test(base)) return true;
  if (/(?:^|[A-Za-z0-9_$])Tests?\.(?:java|kt|cs)$/u.test(originalBase)) {
    return true;
  }
  if (/\.(?:test|spec)\.(?:[cm]?[jt]sx?)$/u.test(base)) return true;
  return false;
}

function isDocsFilePath(lowerPath: string): boolean {
  if (lowerPath.startsWith("docs/")) return true;
  const base = basename(lowerPath);
  if (DOCUMENT_BASENAMES.has(base)) return true;
  return /\.(?:md|mdx|rst)$/u.test(base);
}

function isOtherFilePath(lowerPath: string): boolean {
  if (/(?:^|\/)(?:i18n|locales?)\//u.test(lowerPath)) return true;
  return /\.(?:po|pot|ftl)$/u.test(lowerPath);
}

export function classifyDiffFilePath(repoPath: string): DiffFileClass {
  const normalized = normalizeRepoPath(repoPath);
  const lower = normalized.toLowerCase();
  if (isTestFilePath(lower, normalized)) return "test";
  if (isDocsFilePath(lower)) return "docs";
  if (isOtherFilePath(lower)) return "other";
  return "production";
}

function emptyCounts(): ScopeCounts {
  return { files: 0, additions: 0, deletions: 0, net: 0 };
}

function addToCounts(counts: ScopeCounts, file: NormalizedDiffFile): void {
  counts.files += 1;
  counts.additions += file.additions;
  counts.deletions += file.deletions;
  counts.net = counts.additions - counts.deletions;
}

export function classifyDiffScope(
  files: readonly NormalizedDiffFile[],
): ScopeBreakdown {
  const breakdown: ScopeBreakdown = {
    whole_pr: emptyCounts(),
    production_only: emptyCounts(),
    test_only: emptyCounts(),
    docs_only: emptyCounts(),
    other_only: emptyCounts(),
  };
  for (const file of files) {
    addToCounts(breakdown.whole_pr, file);
    const fileClass = classifyDiffFilePath(file.path);
    if (fileClass === "production") addToCounts(breakdown.production_only, file);
    else if (fileClass === "test") addToCounts(breakdown.test_only, file);
    else if (fileClass === "docs") addToCounts(breakdown.docs_only, file);
    else addToCounts(breakdown.other_only, file);
  }
  return breakdown;
}

function matchesAnyPattern(
  repoPath: string,
  patterns: readonly string[],
): boolean {
  return patterns.some((pattern) => matchesRepoPathPattern(repoPath, pattern));
}

function deletedContentLines(file: NormalizedDiffFile): string[] {
  if (Array.isArray(file.patch_lines) && file.patch_lines.length > 0) {
    return parseUnifiedDiffHunkLines(file.patch_lines).deleted.map((entry) =>
      entry.text
    );
  }
  return [...file.deleted_lines];
}

function addedContentLines(file: NormalizedDiffFile): string[] {
  if (Array.isArray(file.patch_lines) && file.patch_lines.length > 0) {
    return parseUnifiedDiffHunkLines(file.patch_lines).added.map((entry) =>
      entry.text
    );
  }
  return [...file.added_lines];
}

const HELPER_DEFINITION_PATTERNS: readonly RegExp[] = [
  /^\s*(?:async\s+)?def\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(/u,
  /^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(/u,
];

function extractHelperNames(lines: readonly string[]): string[] {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const line of lines) {
    for (const pattern of HELPER_DEFINITION_PATTERNS) {
      const match = pattern.exec(line);
      if (!match) continue;
      const name = match[1]!;
      if (seen.has(name)) continue;
      seen.add(name);
      names.push(name);
    }
  }
  return names;
}

export function evaluateOwnerBoundarySignals(params: {
  files: readonly NormalizedDiffFile[];
  boundaries: ArchitectureBoundaryDeclaration | null;
}): DomainOwnerSignals[] {
  const { files, boundaries } = params;
  if (boundaries === null) return [];
  return boundaries.domains.map((domain: ArchitectureBoundaryDomain) => {
    const canonicalMatches = (repoPath: string): boolean =>
      matchesAnyPattern(repoPath, domain.canonical_owner_paths);
    const parallelMatches = (repoPath: string): boolean =>
      matchesAnyPattern(repoPath, domain.parallel_overlap_patterns);
    const touchedCanonicalPaths: string[] = [];
    const touchedSeen = new Set<string>();
    const newParallelPaths: string[] = [];
    const helperNames: string[] = [];
    const helperSeen = new Set<string>();
    for (const file of files) {
      const filePath = normalizeRepoPath(file.path);
      const previousPath = file.previous_path !== null
        && file.previous_path !== undefined
        ? normalizeRepoPath(file.previous_path)
        : null;
      const touchesCanonical = canonicalMatches(filePath)
        || (previousPath !== null && canonicalMatches(previousPath));
      if (touchesCanonical && !touchedSeen.has(filePath)) {
        touchedSeen.add(filePath);
        touchedCanonicalPaths.push(filePath);
      }
      const introducedParallel =
        (file.status === "added"
          || (file.status === "renamed"
            && previousPath !== null
            && !parallelMatches(previousPath)))
        && parallelMatches(filePath)
        && !canonicalMatches(filePath);
      if (introducedParallel) newParallelPaths.push(filePath);
      if (
        (file.status === "deleted" && canonicalMatches(filePath))
        || (file.status === "renamed"
          && previousPath !== null
          && canonicalMatches(previousPath)
          && !canonicalMatches(filePath))
      ) {
        const deletedPath = file.status === "deleted" ? filePath : previousPath!;
        if (!helperSeen.has(deletedPath)) {
          helperSeen.add(deletedPath);
          helperNames.push(deletedPath);
        }
      }
      if (canonicalMatches(filePath) && file.status !== "deleted") {
        for (const name of extractHelperNames(deletedContentLines(file))) {
          if (helperSeen.has(name)) continue;
          helperSeen.add(name);
          helperNames.push(name);
        }
      }
    }
    const canonicalOwnerTouched = touchedCanonicalPaths.length > 0;
    const duplicateStackCandidate =
      newParallelPaths.length > 0
      && !canonicalOwnerTouched
      && helperNames.length === 0;
    return {
      domain_id: domain.id,
      canonical_owner_paths: [...domain.canonical_owner_paths],
      canonical_owner_touched: canonicalOwnerTouched,
      touched_canonical_paths: touchedCanonicalPaths,
      new_parallel_paths: newParallelPaths,
      legacy_helpers_deleted: helperNames,
      duplicate_stack_candidate: duplicateStackCandidate,
      boundary_violation_candidate: duplicateStackCandidate,
    };
  });
}

const SECURITY_SURFACE_PATTERNS: readonly string[] = [
  "**/security*.py",
  "**/security*.ts",
  "**/security*.tsx",
  "**/permission*.py",
  "**/permission*.ts",
  "**/auth*.py",
  "**/auth*.ts",
  "**/public_boundary*.py",
  "**/public_boundary*.ts",
  "**/never_cut*.py",
  "**/never_cut*.ts",
  "tests/**/*permission*",
  "tests/**/*security*",
  "tests/**/*auth*",
];

const SECURITY_GUARD_PATTERN =
  /\b(?:PermissionError|Forbidden|Unauthorized|not[_\s]+authorized|permission_denied|public_boundary_violation|public_safety|never_cut|assert_permitted|require_permission|authorize_[A-Za-z_]+)\b/iu;

function countGuardLines(lines: readonly string[]): number {
  return lines.filter((line) => SECURITY_GUARD_PATTERN.test(line)).length;
}

const TEST_DEFINITION_PATTERNS: readonly RegExp[] = [
  /^\s*(?:async\s+)?def\s+(test[A-Za-z0-9_]*)\s*\(/u,
  /^\s*(?:test|it)\s*\(\s*["'`]([^"'`]+)["'`]/u,
];

function extractTestDefinitionNames(lines: readonly string[]): string[] {
  const names: string[] = [];
  const seen = new Set<string>();
  for (const line of lines) {
    for (const pattern of TEST_DEFINITION_PATTERNS) {
      const match = pattern.exec(line);
      if (!match) continue;
      const name = match[1]!;
      if (seen.has(name)) continue;
      seen.add(name);
      names.push(name);
    }
  }
  return names;
}

const ASSERT_LINE_PATTERN = /^\s*(?:assert\b|self\.assert|expect\s*\(|assertThat\s*\()/u;

export function assessAntiGamingRedLine(params: {
  files: readonly NormalizedDiffFile[];
  boundaries: ArchitectureBoundaryDeclaration | null;
}): AntiGamingAssessment {
  const { files, boundaries } = params;
  const neverCutPatterns = boundaries?.never_cut_paths ?? [];
  let testAdditions = 0;
  let testDeletions = 0;
  const deletedTestFiles: string[] = [];
  const removedTestDefinitions: string[] = [];
  const addedTestDefinitions: string[] = [];
  const removedSeen = new Set<string>();
  const addedSeen = new Set<string>();
  let removedAssertLines = 0;
  const neverCutDeletions: string[] = [];
  const securityAdvisories: string[] = [];
  for (const file of files) {
    const filePath = normalizeRepoPath(file.path);
    const previousPath = file.previous_path !== null
      && file.previous_path !== undefined
      ? normalizeRepoPath(file.previous_path)
      : null;
    const fileClass = classifyDiffFilePath(filePath);
    if (fileClass === "test") {
      testAdditions += file.additions;
      testDeletions += file.deletions;
      if (file.status === "deleted") {
        deletedTestFiles.push(filePath);
      }
    } else if (
      file.status === "renamed"
      && previousPath !== null
      && classifyDiffFilePath(previousPath) === "test"
    ) {
      deletedTestFiles.push(previousPath);
    }
    const deletedLines = deletedContentLines(file);
    const addedLines = addedContentLines(file);
    for (const name of extractTestDefinitionNames(deletedLines)) {
      if (removedSeen.has(name)) continue;
      removedSeen.add(name);
      removedTestDefinitions.push(name);
    }
    for (const name of extractTestDefinitionNames(addedLines)) {
      if (addedSeen.has(name)) continue;
      addedSeen.add(name);
      addedTestDefinitions.push(name);
    }
    removedAssertLines += deletedLines.filter((line) =>
      ASSERT_LINE_PATTERN.test(line)
    ).length;

    if (neverCutPatterns.length > 0) {
      if (file.status === "deleted" && matchesAnyPattern(filePath, neverCutPatterns)) {
        neverCutDeletions.push(`deleted:${filePath}`);
      } else if (
        file.status === "renamed"
        && previousPath !== null
        && matchesAnyPattern(previousPath, neverCutPatterns)
        && !matchesAnyPattern(filePath, neverCutPatterns)
      ) {
        neverCutDeletions.push(`renamed_away:${previousPath}->${filePath}`);
      }
    }

    const securitySurface = matchesAnyPattern(filePath, SECURITY_SURFACE_PATTERNS)
      || (previousPath !== null
        && matchesAnyPattern(previousPath, SECURITY_SURFACE_PATTERNS));
    if (securitySurface) {
      if (file.status === "deleted") {
        securityAdvisories.push(`deleted_security_surface:${filePath}`);
      } else if (
        file.status === "renamed"
        && previousPath !== null
        && matchesAnyPattern(previousPath, SECURITY_SURFACE_PATTERNS)
        && !matchesAnyPattern(filePath, SECURITY_SURFACE_PATTERNS)
      ) {
        securityAdvisories.push(
          `renamed_away_security_surface:${previousPath}->${filePath}`,
        );
      } else {
        const removedGuards = countGuardLines(deletedLines);
        const addedGuards = countGuardLines(addedLines);
        if (removedGuards > addedGuards && removedGuards > 0) {
          securityAdvisories.push(
            `removed_guard_lines:${filePath}:${removedGuards}>${addedGuards}`,
          );
        }
      }
    }
  }
  const testNetDelta = testAdditions - testDeletions;
  const advisoryReasons: string[] = [];
  if (testNetDelta < 0) advisoryReasons.push("test_net_delta_negative");
  if (deletedTestFiles.length > 0) advisoryReasons.push("deleted_test_files");
  if (neverCutDeletions.length > 0) advisoryReasons.push("never_cut_deletions");
  if (securityAdvisories.length > 0) {
    advisoryReasons.push("security_surface_advisories");
  }
  return {
    anti_gaming_passed: advisoryReasons.length === 0,
    test_net_delta: testNetDelta,
    test_additions: testAdditions,
    test_deletions: testDeletions,
    deleted_test_files: deletedTestFiles,
    removed_test_definition_names: removedTestDefinitions,
    added_test_definition_names: addedTestDefinitions,
    removed_assert_lines: removedAssertLines,
    replacement_aware: true,
    never_cut_deletions: neverCutDeletions,
    security_surface_advisories: securityAdvisories,
    advisory_reasons: advisoryReasons,
  };
}
