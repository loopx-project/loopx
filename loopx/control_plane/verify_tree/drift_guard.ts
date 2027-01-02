import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, lstatSync, readdirSync, realpathSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  readRegularBytesSync,
  readRegularTextSync,
} from "./verify_tree_regular_file_io.ts";

const MAX_DRIFT_GUARD_FILE_BYTES = 32 * 1024 * 1024;
import { BARE_SHA256_PATTERN } from "../content_digest.ts";
import {
  LOOPX_VERIFY_TREE_PACK,
  TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST,
} from "./pack_loopx.ts";
import { verifyTreeCheckNodes } from "./types.ts";
import type {
  BenchmarkNode,
  DomainVerifyTreePack,
  DriftFinding,
  DriftReport,
  EfficiencyGateSpec,
  ExternalPackBinding,
  ExternalPackBindingResult,
  ExternalPullRequestSummary,
  JourneyNode,
  KernelCheck,
  LeafBindingLifecycle,
  LedgerCheckpointBinding,
  OpenPrRadarEntry,
  SubsystemBranchNode,
  VerifierLeafBinding,
} from "./types.ts";

export interface EvaluateVerifyTreeDriftOptions {
  readonly repoRoot?: string;
  readonly pack?: DomainVerifyTreePack;
  readonly checkRepoFilesystem?: boolean;
  readonly allowedPythonVerifyTreePaths?: ReadonlySet<string>;
  readonly openPullRequests?: readonly ExternalPullRequestSummary[];
  readonly failOnUnmappedOpenPrs?: boolean;
  readonly env?: Readonly<Record<string, string | undefined>>;
}

const VERIFY_TREE_SENSITIVE_PR_PREFIXES = [
  "tests/verify_tree/",
  "docs/architecture/rfcs/verify-tree-v0",
  "docs/architecture/rfcs/ledger/verify-tree-v0/",
  "loopx/control_plane/verify_tree/",
] as const;

function normalizeRelPath(relPath: string): string {
  const normalized = relPath.split(path.sep).join("/");
  return normalized.startsWith("./") ? normalized.slice(2) : normalized;
}

// Local evidence keys must agree with path.join during disk checks, even
// when validating a declaration without a checkout. Keep mount validation separate.
function evidencePath(relPath: string): string {
  return path.posix.normalize(relPath.split(path.sep).join("/"));
}

function isTokenBoundaryChar(ch: string | undefined): boolean {
  if (ch === undefined) {
    return false;
  }
  const code = ch.charCodeAt(0);
  return (
    (code >= 48 && code <= 57) ||
    (code >= 65 && code <= 90) ||
    (code >= 97 && code <= 122) ||
    code === 95
  );
}

function containsCanonicalNodeId(text: string, nodeId: string): boolean {
  let fromIndex = 0;
  while (fromIndex <= text.length - nodeId.length) {
    const idx = text.indexOf(nodeId, fromIndex);
    if (idx === -1) {
      return false;
    }
    const before = idx > 0 ? text[idx - 1] : undefined;
    const after =
      idx + nodeId.length < text.length ? text[idx + nodeId.length] : undefined;
    if (!isTokenBoundaryChar(before) && !isTokenBoundaryChar(after)) {
      return true;
    }
    fromIndex = idx + 1;
  }
  return false;
}

function addUniqueId(
  id: string,
  seen: Set<string>,
  findings: DriftFinding[],
  kindLabel: string,
): void {
  if (seen.has(id)) {
    findings.push({
      code: "DUPLICATE_ID",
      severity: "error",
      subject: id,
      message: `Duplicate ${kindLabel} node ID '${id}' in DomainVerifyTreePack.`,
    });
    return;
  }
  seen.add(id);
}

function validateEfficiencyGate(
  ownerId: string,
  gate: EfficiencyGateSpec | undefined,
  checkNodeIds: ReadonlySet<string>,
  edges: Map<string, Set<string>>,
  findings: DriftFinding[],
): void {
  if (!gate) {
    return;
  }
  if (
    gate.hardPrerequisiteIds.length === 0 ||
    gate.onPrerequisiteFailure !== "diagnostic_only"
  ) {
    findings.push({
      code: "INVALID_EFFICIENCY_GATE",
      severity: "error",
      subject: ownerId,
      message: `Node '${ownerId}' violates M1: EfficiencyGateSpec must declare non-empty hardPrerequisiteIds and degrade to diagnostic_only.`,
    });
  }
  const maxTaxRatio = gate.maxControlPlaneTaxRatio;
  if (
    maxTaxRatio !== undefined &&
    (!Number.isFinite(maxTaxRatio) || maxTaxRatio <= 0 || maxTaxRatio > 0.25)
  ) {
    findings.push({
      code: "INVALID_EFFICIENCY_GATE",
      severity: "error",
      subject: ownerId,
      message: `Node '${ownerId}' declares out-of-range maxControlPlaneTaxRatio=${String(maxTaxRatio)}.`,
    });
  }
  for (const prereqId of gate.hardPrerequisiteIds) {
    if (!checkNodeIds.has(prereqId)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: ownerId,
        message: `EfficiencyGateSpec on '${ownerId}' requires '${prereqId}' to identify a node that can qualify.`,
      });
    } else {
      let targets = edges.get(ownerId);
      if (!targets) {
        targets = new Set<string>();
        edges.set(ownerId, targets);
      }
      targets.add(prereqId);
    }
  }
}

/** Cross-check known subsystem relationships after the graph builder resolves IDs. */
function validateSubsystemLinks(
  branches: readonly SubsystemBranchNode[],
  parents: readonly (JourneyNode | BenchmarkNode)[],
  kind: JourneyNode["kind"] | BenchmarkNode["kind"],
  findings: DriftFinding[],
): void {
  const branchesByParent = new Map(parents.map((parent) => [
    parent.id, new Set(parent.subsystemBranchIds),
  ]));
  const parentsByBranch = new Map(branches.map((branch) => [
    branch.id, new Set(kind === "journey" ? branch.parentJourneyIds : branch.parentBenchmarkIds),
  ]));
  const brokenLink = (subject: string, message: string): void => {
    findings.push({ code: "BROKEN_NODE_REF", severity: "error", subject, message });
  };

  for (const [branchId, listedParents] of parentsByBranch) {
    for (const parentId of listedParents) {
      if (branchesByParent.get(parentId)?.has(branchId) === false) {
        brokenLink(branchId,
          `Subsystem branch '${branchId}' lists ${kind} '${parentId}' as a parent, but that node does not list the branch.`);
      }
    }
  }
  for (const [parentId, listedBranches] of branchesByParent) {
    for (const branchId of listedBranches) {
      if (parentsByBranch.get(branchId)?.has(parentId) === false) {
        brokenLink(parentId,
          `VerifyTree ${kind} '${parentId}' lists subsystem branch '${branchId}', but that branch does not list the parent.`);
      }
    }
  }
}

function detectGraphCycles(
  edges: ReadonlyMap<string, ReadonlySet<string>>,
  findings: DriftFinding[],
): void {
  const visitState = new Map<string, 0 | 1 | 2>();
  const stack: string[] = [];

  const dfs = (nodeId: string): void => {
    visitState.set(nodeId, 1);
    stack.push(nodeId);
    const neighbors = edges.get(nodeId);
    if (neighbors) {
      for (const nextId of neighbors) {
        const state = visitState.get(nextId) ?? 0;
        if (state === 1) {
          const cycleStart = stack.indexOf(nextId);
          const cyclePath = [...stack.slice(cycleStart), nextId].join(" -> ");
          findings.push({
            code: "DAG_CYCLE",
            severity: "error",
            subject: nodeId,
            message: `Cycle detected in VerifyTree Ref-DAG: ${cyclePath}`,
          });
        } else if (state === 0) {
          dfs(nextId);
        }
      }
    }
    stack.pop();
    visitState.set(nodeId, 2);
  };

  for (const nodeId of edges.keys()) {
    if ((visitState.get(nodeId) ?? 0) === 0) {
      dfs(nodeId);
    }
  }
}

function isSafeRelativeSubpath(relPath: string): boolean {
  if (!relPath || path.isAbsolute(relPath)) {
    return false;
  }
  const parts = normalizeRelPath(relPath).split("/");
  return parts.every((segment) => segment !== "" && segment !== "." && segment !== "..");
}

function sha256Hex(buffer: Buffer): string {
  return createHash("sha256").update(buffer).digest("hex");
}

function getErrnoCode(err: unknown): string | undefined {
  const errCode = (err as NodeJS.ErrnoException | undefined)?.code;
  return typeof errCode === "string" && errCode.length > 0 ? errCode : undefined;
}

function formatErrnoSuffix(err: unknown): string {
  const errCode = getErrnoCode(err);
  return errCode ? ` (${errCode})` : "";
}

const MANIFEST_V2_SCHEMA_VERSION = "domain_verify_tree_pack_manifest_v2";
const DISCOVERY_PATTERN_RE = /^[A-Za-z0-9_.*-]+$/;

function isStrictlyInsideRealDir(childReal: string, parentReal: string): boolean {
  const rel = path.relative(parentReal, childReal);
  return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
}

function matchStarGlob(pattern: string, candidate: string): boolean {
  const parts = pattern.split("*");
  if (parts.length === 1) return candidate === pattern;
  const first = parts[0];
  const last = parts[parts.length - 1];
  if (!candidate.startsWith(first) || !candidate.endsWith(last)) return false;
  let pos = first.length;
  const endLimit = candidate.length - last.length;
  if (pos > endLimit) return false;
  for (let i = 1; i < parts.length - 1; i++) {
    const seg = parts[i];
    if (!seg) continue;
    const found = candidate.indexOf(seg, pos);
    if (found === -1 || found + seg.length > endLimit) return false;
    pos = found + seg.length;
  }
  return true;
}

function compileDiscoveryPattern(pattern: string): ((name: string) => boolean) | undefined {
  if (!pattern || !DISCOVERY_PATTERN_RE.test(pattern) || pattern.includes("..") || !pattern.endsWith(".py")) {
    return undefined;
  }
  return (name: string) => matchStarGlob(pattern, name);
}

function sortByRelPath(entries: readonly [string, string][]): [string, string][] {
  return [...entries].sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
}

function evaluateV2ManifestAndDiscover(
  binding: ExternalPackBinding,
  manifestRel: string,
  packDir: string,
  rawManifestSha256: string,
  parsed: Record<string, unknown>,
  findings: DriftFinding[],
): { readonly failed: boolean; readonly suiteCount?: number; readonly manifestSha256?: string } {
  let failed = false;
  if (parsed.suites !== undefined) {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 manifest '${manifestRel}' must not declare a suites array.`,
    });
  }
  const discoveryRaw = parsed.suite_discovery;
  if (!discoveryRaw || typeof discoveryRaw !== "object" || Array.isArray(discoveryRaw)) {
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 manifest '${manifestRel}' must declare suite_discovery object.`,
    });
    return { failed: true };
  }
  const discovery = discoveryRaw as { dir?: unknown; pattern?: unknown; allow_empty?: unknown };
  const dirRelRaw = discovery.dir;
  const patternRaw = discovery.pattern;
  const allowEmptyRaw = discovery.allow_empty;
  if (allowEmptyRaw !== undefined && typeof allowEmptyRaw !== "boolean") {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 suite_discovery.allow_empty in '${manifestRel}' must be a boolean.`,
    });
  }
  const allowEmpty = allowEmptyRaw === true;
  if (typeof dirRelRaw !== "string" || !isSafeRelativeSubpath(dirRelRaw)) {
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 suite_discovery.dir '${String(dirRelRaw)}' is invalid.`,
    });
    return { failed: true };
  }
  const patternMatcher = typeof patternRaw === "string" ? compileDiscoveryPattern(patternRaw) : undefined;
  if (!patternMatcher) {
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 suite_discovery.pattern '${String(patternRaw)}' is invalid.`,
    });
    return { failed: true };
  }

  let packDirReal: string;
  try {
    packDirReal = realpathSync(packDir);
  } catch (err) {
    findings.push({
      code: "EXTERNAL_PACK_MOUNT_ERROR",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' pack directory could not be resolved${formatErrnoSuffix(err)}.`,
    });
    return { failed: true };
  }

  const normDiscoveryDir = normalizeRelPath(dirRelRaw);
  const discoveryAbs = path.join(packDir, normDiscoveryDir);
  try {
    const dirStat = statSync(discoveryAbs);
    const dirReal = realpathSync(discoveryAbs);
    if (!dirStat.isDirectory() || !isStrictlyInsideRealDir(dirReal, packDirReal)) {
      findings.push({
        code: "EXTERNAL_PACK_MOUNT_ERROR",
        severity: "error",
        subject: normDiscoveryDir,
        message: `External pack '${binding.pack_id}' discovery dir '${normDiscoveryDir}' is missing or escapes pack boundary.`,
      });
      return { failed: true };
    }
  } catch (err) {
    findings.push({
      code: getErrnoCode(err) === "ENOENT" ? "EXTERNAL_PACK_MANIFEST_MISMATCH" : "EXTERNAL_PACK_MOUNT_ERROR",
      severity: "error",
      subject: normDiscoveryDir,
      message: `External pack '${binding.pack_id}' discovery dir '${normDiscoveryDir}' could not be accessed${formatErrnoSuffix(err)}.`,
    });
    return { failed: true };
  }

  const suites: [string, string][] = [];
  const helpers: [string, string][] = [];
  const artifacts: [string, string][] = [];
  const visitedDirs = new Set<string>();
  const stack: string[] = [discoveryAbs];
  while (stack.length > 0) {
    const curDir = stack.pop()!;
    let curReal: string;
    try {
      curReal = realpathSync(curDir);
    } catch (err) {
      failed = true;
      findings.push({
        code: "EXTERNAL_PACK_MOUNT_ERROR",
        severity: "error",
        subject: normalizeRelPath(path.relative(packDir, curDir)),
        message: `External pack '${binding.pack_id}' directory escaped or could not be resolved${formatErrnoSuffix(err)}.`,
      });
      continue;
    }
    if (!isStrictlyInsideRealDir(curReal, packDirReal)) {
      failed = true;
      findings.push({
        code: "EXTERNAL_PACK_MOUNT_ERROR",
        severity: "error",
        subject: normalizeRelPath(path.relative(packDir, curDir)),
        message: `External pack '${binding.pack_id}' directory '${normalizeRelPath(path.relative(packDir, curDir))}' escapes pack boundary.`,
      });
      continue;
    }
    if (visitedDirs.has(curReal)) {
      continue;
    }
    visitedDirs.add(curReal);

    for (const entryName of readdirSync(curDir).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))) {
      const entryAbs = path.join(curDir, entryName);
      const entryRel = normalizeRelPath(path.relative(packDir, entryAbs));
      let entryLstat;
      let targetStat;
      let entryReal: string;
      try {
        entryLstat = lstatSync(entryAbs);
        if (!entryLstat.isSymbolicLink() && entryLstat.isDirectory() && (entryName === "__pycache__" || entryName.startsWith("."))) {
          continue;
        }
        targetStat = statSync(entryAbs);
        entryReal = realpathSync(entryAbs);
      } catch (err) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: entryRel,
          message: `External pack '${binding.pack_id}' entry '${entryRel}' could not be read${formatErrnoSuffix(err)}.`,
        });
        continue;
      }
      if (!isStrictlyInsideRealDir(entryReal, packDirReal)) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: entryRel,
          message: `External pack '${binding.pack_id}' path '${entryRel}' escapes pack boundary.`,
        });
        continue;
      }
      if (entryLstat.isSymbolicLink()) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: entryRel,
          message: `External pack '${binding.pack_id}' entry '${entryRel}' must not be a symlink.`,
        });
        continue;
      }
      if (targetStat.isDirectory()) {
        if (entryName === "__pycache__" || entryName.startsWith(".")) {
          continue;
        }
        stack.push(entryAbs);
        continue;
      }
      if (!targetStat.isFile()) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: entryRel,
          message: `External pack '${binding.pack_id}' entry '${entryRel}' is not a regular file.`,
        });
        continue;
      }
      if (entryName.endsWith(".py")) {
        let fileHash: string;
        try {
          fileHash = sha256Hex(
            readRegularBytesSync(entryAbs, { maxBytes: MAX_DRIFT_GUARD_FILE_BYTES }),
          );
        } catch (err) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MOUNT_ERROR",
            severity: "error",
            subject: entryRel,
            message: `External pack '${binding.pack_id}' entry '${entryRel}' could not be read${formatErrnoSuffix(err)}.`,
          });
          continue;
        }
        if (entryName.startsWith("_")) {
          helpers.push([entryRel, fileHash]);
        } else if (patternMatcher(entryName)) {
          suites.push([entryRel, fileHash]);
        } else {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: entryRel,
            message: `External pack '${binding.pack_id}' file '${entryRel}' does not match v2 pattern '${String(patternRaw)}'.`,
          });
        }
      }
    }
  }

  if (suites.length === 0 && !allowEmpty) {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
      severity: "error",
      subject: manifestRel,
      message: `External pack '${binding.pack_id}' v2 manifest '${manifestRel}' discovered zero matching suites under '${normDiscoveryDir}'.`,
    });
  }

  if (parsed.artifacts !== undefined) {
    if (!Array.isArray(parsed.artifacts)) {
      failed = true;
      findings.push({
        code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
        severity: "error",
        subject: manifestRel,
        message: `External pack '${binding.pack_id}' v2 artifacts must be an array when present.`,
      });
    } else {
      const seenArt = new Set<string>();
      for (const rawArt of parsed.artifacts) {
        if (!rawArt || typeof rawArt !== "object" || Array.isArray(rawArt)) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: manifestRel,
            message: `External pack '${binding.pack_id}' artifact entry must be an object.`,
          });
          continue;
        }
        const art = rawArt as { path?: unknown; sha256?: unknown };
        if (typeof art.path !== "string" || !isSafeRelativeSubpath(art.path)) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: manifestRel,
            message: `External pack '${binding.pack_id}' artifact path '${String(art.path)}' is invalid.`,
          });
          continue;
        }
        const normArt = normalizeRelPath(art.path);
        if (seenArt.has(normArt)) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: normArt,
            message: `External pack '${binding.pack_id}' duplicate artifact path '${normArt}'.`,
          });
          continue;
        }
        seenArt.add(normArt);
        if (typeof art.sha256 !== "string" || !BARE_SHA256_PATTERN.test(art.sha256)) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: normArt,
            message: `External pack '${binding.pack_id}' artifact '${normArt}' declares invalid sha256.`,
          });
          continue;
        }
        const artAbs = path.join(packDir, normArt);
        try {
          const artLstat = lstatSync(artAbs);
          const artReal = realpathSync(artAbs);
          if (artLstat.isSymbolicLink() || !artLstat.isFile() || !isStrictlyInsideRealDir(artReal, packDirReal)) {
            failed = true;
            findings.push({
              code: "EXTERNAL_PACK_MOUNT_ERROR",
              severity: "error",
              subject: normArt,
              message: `External pack '${binding.pack_id}' artifact '${normArt}' is not a regular file inside pack boundary.`,
            });
            continue;
          }
          const actualArtSha = sha256Hex(
            readRegularBytesSync(artAbs, { maxBytes: MAX_DRIFT_GUARD_FILE_BYTES }),
          );
          if (actualArtSha !== art.sha256) {
            failed = true;
            findings.push({
              code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
              severity: "error",
              subject: normArt,
              message: `External pack '${binding.pack_id}' artifact '${normArt}' SHA-256 mismatch.`,
            });
            continue;
          }
          artifacts.push([normArt, actualArtSha]);
        } catch (err) {
          failed = true;
          findings.push({
            code: getErrnoCode(err) === "ENOENT" ? "EXTERNAL_PACK_MANIFEST_MISMATCH" : "EXTERNAL_PACK_MOUNT_ERROR",
            severity: "error",
            subject: normArt,
            message: `External pack '${binding.pack_id}' artifact '${normArt}' could not be read${formatErrnoSuffix(err)}.`,
          });
        }
      }
    }
  }

  if (failed) {
    return { failed: true };
  }
  const canonicalLines: string[] = [
    MANIFEST_V2_SCHEMA_VERSION,
    `manifest\t${rawManifestSha256}`,
    ...sortByRelPath(suites).map(([rel, digest]) => `suite\t${rel}\t${digest}`),
    ...sortByRelPath(helpers).map(([rel, digest]) => `helper\t${rel}\t${digest}`),
    ...sortByRelPath(artifacts).map(([rel, digest]) => `artifact\t${rel}\t${digest}`),
  ];
  const canonicalDigest = sha256Hex(Buffer.from(`${canonicalLines.join("\n")}\n`, "utf-8"));
  return { failed: false, suiteCount: suites.length, manifestSha256: canonicalDigest };
}

function evaluateSingleExternalPackBinding(
  binding: ExternalPackBinding,
  shouldCheckMounts: boolean,
  env: Readonly<Record<string, string | undefined>>,
  findings: DriftFinding[],
): ExternalPackBindingResult {
  const pinnedRevision = binding.pinned_revision;
  const pinnedManifestSha256 = binding.manifest_sha256;
  const pinFields: {
    readonly pinned_revision?: string;
    readonly manifest_sha256?: string;
  } = {
    ...(pinnedRevision !== undefined ? { pinned_revision: pinnedRevision } : {}),
    ...(pinnedManifestSha256 !== undefined
      ? { manifest_sha256: pinnedManifestSha256 }
      : {}),
  };

  const rawMountDir = env[binding.mount_env_var]?.trim() ?? "";
  if (!shouldCheckMounts || !rawMountDir) {
    return {
      pack_id: binding.pack_id,
      repository: binding.repository,
      tier: binding.tier,
      mount_env_var: binding.mount_env_var,
      ...pinFields,
      status: "skipped_unmounted_public_contributor",
      detail: `External pack '${binding.pack_id}' (${binding.repository}) not mounted; ${binding.mount_env_var} is unset.`,
    };
  }

  const mountDir = path.resolve(rawMountDir);
  try {
    const mountStat = statSync(mountDir);
    if (!mountStat.isDirectory()) {
      findings.push({
        code: "EXTERNAL_PACK_MOUNT_ERROR",
        severity: "error",
        subject: binding.pack_id,
        message: `Mounted external pack '${binding.pack_id}' path via ${binding.mount_env_var} is not a directory.`,
      });
      return {
        pack_id: binding.pack_id,
        repository: binding.repository,
        tier: binding.tier,
        mount_env_var: binding.mount_env_var,
        ...pinFields,
        status: "failed",
        detail: `External pack '${binding.pack_id}' mount path via ${binding.mount_env_var} is not a directory.`,
      };
    }
  } catch (err) {
    const isMissing = getErrnoCode(err) === "ENOENT";
    const suffix = formatErrnoSuffix(err);
    findings.push({
      code: "EXTERNAL_PACK_MOUNT_ERROR",
      severity: "error",
      subject: binding.pack_id,
      message: isMissing
        ? `Mounted external pack '${binding.pack_id}' directory via ${binding.mount_env_var} does not exist.`
        : `Mounted external pack '${binding.pack_id}' directory via ${binding.mount_env_var} could not be accessed${suffix}.`,
    });
    return {
      pack_id: binding.pack_id,
      repository: binding.repository,
      tier: binding.tier,
      mount_env_var: binding.mount_env_var,
      ...pinFields,
      status: "failed",
      detail: isMissing
        ? `External pack '${binding.pack_id}' mount directory via ${binding.mount_env_var} does not exist.`
        : `External pack '${binding.pack_id}' mount directory via ${binding.mount_env_var} could not be accessed${suffix}.`,
    };
  }

  let actualRevision: string | undefined;
  let actualManifestSha256: string | undefined;
  let suiteCount: number | undefined;
  let failed = false;

  try {
    actualRevision = execFileSync("git", ["rev-parse", "HEAD"], {
      cwd: mountDir,
      encoding: "utf-8",
      stdio: ["ignore", "pipe", "pipe"],
    }).trim();
  } catch {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_MOUNT_ERROR",
      severity: "error",
      subject: binding.pack_id,
      message: `Failed to resolve git HEAD in mounted external pack '${binding.pack_id}' via ${binding.mount_env_var}.`,
    });
  }

  if (
    pinnedRevision !== undefined &&
    actualRevision !== undefined &&
    actualRevision !== pinnedRevision
  ) {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_REVISION_MISMATCH",
      severity: "error",
      subject: binding.pack_id,
      message: `External pack '${binding.pack_id}' HEAD '${actualRevision}' does not match pinned_revision '${pinnedRevision}'.`,
    });
  }

  const manifestRel = normalizeRelPath(
    binding.manifest_path ?? `packs/${binding.pack_id}/manifest.json`,
  );
  if (!isSafeRelativeSubpath(manifestRel)) {
    failed = true;
    findings.push({
      code: "EXTERNAL_PACK_MOUNT_ERROR",
      severity: "error",
      subject: binding.pack_id,
      message: `External pack '${binding.pack_id}' declares unsafe manifest_path '${manifestRel}'.`,
    });
  } else {
    const manifestAbs = path.join(mountDir, manifestRel);
    let manifestBytes: Buffer | undefined;
    try {
      const manifestStat = lstatSync(manifestAbs);
      if (manifestStat.isSymbolicLink() || !manifestStat.isFile()) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: manifestRel,
          message: `External pack '${binding.pack_id}' manifest '${manifestRel}' is not a regular file in mounted checkout.`,
        });
      } else {
        manifestBytes = readRegularBytesSync(manifestAbs, {
          maxBytes: MAX_DRIFT_GUARD_FILE_BYTES,
        });
      }
    } catch (err) {
      failed = true;
      const isMissing = getErrnoCode(err) === "ENOENT";
      findings.push({
        code: "EXTERNAL_PACK_MOUNT_ERROR",
        severity: "error",
        subject: manifestRel,
        message: isMissing
          ? `External pack '${binding.pack_id}' manifest '${manifestRel}' is missing in mounted checkout.`
          : `External pack '${binding.pack_id}' manifest '${manifestRel}' could not be read in mounted checkout${formatErrnoSuffix(err)}.`,
      });
    }

    if (manifestBytes !== undefined) {
      const rawManifestSha256 = sha256Hex(manifestBytes);
      actualManifestSha256 = rawManifestSha256;

      let parsed:
        | ({
            schema_version?: unknown;
            pack_id?: unknown;
            tier?: unknown;
            suites?: unknown;
            suite_discovery?: unknown;
            artifacts?: unknown;
          } & Record<string, unknown>)
        | undefined;
      try {
        const rawParsed: unknown = JSON.parse(manifestBytes.toString("utf-8"));
        if (!rawParsed || typeof rawParsed !== "object" || Array.isArray(rawParsed)) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MOUNT_ERROR",
            severity: "error",
            subject: manifestRel,
            message: `External pack '${binding.pack_id}' manifest '${manifestRel}' must be a JSON object.`,
          });
        } else {
          parsed = rawParsed as {
            schema_version?: unknown;
            pack_id?: unknown;
            tier?: unknown;
            suites?: unknown;
            suite_discovery?: unknown;
            artifacts?: unknown;
          } & Record<string, unknown>;
        }
      } catch {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MOUNT_ERROR",
          severity: "error",
          subject: manifestRel,
          message: `External pack '${binding.pack_id}' manifest '${manifestRel}' is not valid JSON.`,
        });
      }

      if (parsed) {
        if (parsed.pack_id !== binding.pack_id || parsed.tier !== binding.tier) {
          failed = true;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: manifestRel,
            message: `External pack manifest '${manifestRel}' metadata (${String(parsed.pack_id)}/${String(parsed.tier)}) mismatches binding (${binding.pack_id}/${binding.tier}).`,
          });
        }
        const packDir = path.dirname(manifestAbs);
        if (parsed.schema_version !== MANIFEST_V2_SCHEMA_VERSION) {
          failed = true;
          actualManifestSha256 = undefined;
          findings.push({
            code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
            severity: "error",
            subject: manifestRel,
            message: `External pack '${binding.pack_id}' manifest '${manifestRel}' must declare schema_version '${MANIFEST_V2_SCHEMA_VERSION}'.`,
          });
        } else {
          const v2Result = evaluateV2ManifestAndDiscover(
            binding,
            manifestRel,
            packDir,
            rawManifestSha256,
            parsed,
            findings,
          );
          if (v2Result.failed || !v2Result.manifestSha256) {
            failed = true;
            actualManifestSha256 = undefined;
          } else {
            suiteCount = v2Result.suiteCount;
            actualManifestSha256 = v2Result.manifestSha256;
          }
        }
      }

      if (
        pinnedManifestSha256 !== undefined &&
        actualManifestSha256 !== undefined &&
        actualManifestSha256 !== pinnedManifestSha256
      ) {
        failed = true;
        findings.push({
          code: "EXTERNAL_PACK_MANIFEST_MISMATCH",
          severity: "error",
          subject: manifestRel,
          message: `External pack '${binding.pack_id}' manifest SHA-256 '${actualManifestSha256}' does not match pinned '${pinnedManifestSha256}'.`,
        });
      }
    }
  }

  const hasExplicitPin =
    pinnedRevision !== undefined || pinnedManifestSha256 !== undefined;
  return {
    pack_id: binding.pack_id,
    repository: binding.repository,
    tier: binding.tier,
    mount_env_var: binding.mount_env_var,
    ...pinFields,
    status: failed ? "failed" : "passed",
    actual_revision: actualRevision,
    actual_manifest_sha256: actualManifestSha256,
    suite_count: suiteCount,
    detail: failed
      ? `External pack '${binding.pack_id}' mounted verification failed.`
      : hasExplicitPin
        ? `Verified mounted external pack '${binding.pack_id}' (${binding.tier}) at pinned revision and/or manifest SHA-256.`
        : `Verified mounted external pack '${binding.pack_id}' (${binding.tier}) checkout, manifest, and suites (unpinned).`,
  };
}

/** Observe an explicit host-owned external checkout using the drift guard's mount checks. */
export function observeExternalVerifyTreeBinding(
  binding: ExternalPackBinding,
  env: Readonly<Record<string, string | undefined>>,
): { readonly result: ExternalPackBindingResult; readonly findings: readonly DriftFinding[] } {
  const findings: DriftFinding[] = [];
  const result = evaluateSingleExternalPackBinding(binding, true, env, findings);
  return { result, findings };
}

// Only active SYS bindings authorize regression execution. Pending reservations
// and journey references are useful for planning but cannot cover a new file.
function kernelLeaves(pack: DomainVerifyTreePack): VerifierLeafBinding[] {
  return pack.systemInvariants.flatMap(node =>
    node.leafBindings.filter(leaf => leaf.lifecycle === "active" && leaf.kernel),
  );
}

function checkKernelBindings(pack: DomainVerifyTreePack, root: string, findings: DriftFinding[]): void {
  const active = new Map<string, VerifierLeafBinding>();
  const reject = (subject: string, message: string) =>
    findings.push({ code: "ORPHAN_VERIFY_TREE_TEST", severity: "error", subject, message });
  const isKernelFile = (name: string) =>
    name.endsWith(".lean") || name.endsWith("Parity.mjs") || name.endsWith("Parity.py");
  const dir = path.join(root, "regression");
  for (const leaf of kernelLeaves(pack)) {
    const file = path.posix.basename(leaf.path);
    if (leaf.path !== `regression/${file}` || !isKernelFile(file) || active.has(leaf.path)) {
      reject(leaf.path, "Expected a unique top-level kernel binding.");
    }
    active.set(leaf.path, leaf);
  }
  for (const [rel, leaf] of active) {
    const { bindingClass, models } = leaf.kernel!;
    if (rel.endsWith(".lean")) {
      if (bindingClass !== "spec_prototype" || models !== undefined) {
        reject(rel, "A standalone specification cannot qualify production parity.");
      }
    } else if (!models?.length || models.some(m => !m.endsWith(".lean") || !active.has(m)) ||
        (bindingClass !== "production_parity" && bindingClass !== "spec_prototype")) {
      reject(rel, "A parity adapter requires an evidence class and active Lean models.");
    }
  }
  if (!existsSync(dir)) return; // Active file checks already diagnose missing files.
  for (const file of readdirSync(dir, { withFileTypes: true })) {
    if (!isKernelFile(file.name)) continue;
    const rel = `regression/${file.name}`;
    if (!file.isFile() || !active.has(rel)) {
      reject(rel, "Register this regular file as an active SYS kernel leaf in pack_loopx.ts.");
    }
  }
}

function kernelPlan(root: string): KernelCheck[] {
  const plan: KernelCheck[] = [];
  for (const leaf of kernelLeaves(LOOPX_VERIFY_TREE_PACK)) {
    const { bindingClass, checks } = leaf.kernel!;
    const file = leaf.path;
    const argv: KernelCheck["argv"] = file.endsWith(".lean")
      ? ["lean", "-DwarningAsError=true", file]
      : file.endsWith(".py")
        ? ["python", "-m", "regression." + path.basename(file, ".py")]
        : ["node", file];
    plan.push({ argv, bindingClass });
    for (const check of checks ?? []) {
      if (!check.whenPresent || existsSync(path.join(root, check.whenPresent))) {
        plan.push(check);
      }
    }
  }
  return plan;
}

/**
 * Validates any `DomainVerifyTreePack` (Pack 0 self-hosting or customer BYOC RSI pack)
 * and, when `checkRepoFilesystem` is enabled, enforces zero-orphan test/ledger/RFC parity
 * plus mounted `externalPackBindings` verification.
 */
export function evaluateVerifyTreeDrift(
  options: EvaluateVerifyTreeDriftOptions = {},
): DriftReport {
  const pack = options.pack ?? LOOPX_VERIFY_TREE_PACK;
  const checkRepoFilesystem =
    options.checkRepoFilesystem ?? pack.packId === "loopx-self-host";
  const repoRoot =
    options.repoRoot ??
    path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
  const allowedPythonSet =
    options.allowedPythonVerifyTreePaths ??
    TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST;
  const env = options.env ?? process.env;
  const shouldCheckExternalMounts =
    checkRepoFilesystem || options.env !== undefined;

  const findings: DriftFinding[] = [];
  const allNodeIds = new Set<string>();
  const checkNodeIds = new Set(verifyTreeCheckNodes(pack).map(node => node.id));
  const domainIds = new Set<string>();
  const sysIds = new Set<string>();
  const branchIds = new Set<string>();
  const journeyDomains = new Map<string, string>();
  const benchmarkDomains = new Map<string, string>();
  const edges = new Map<string, Set<string>>();

  const addEdge = (from: string, to: string): void => {
    let set = edges.get(from);
    if (!set) {
      set = new Set<string>();
      edges.set(from, set);
    }
    set.add(to);
  };

  addUniqueId(pack.rootOutcome.id, allNodeIds, findings, "root_outcome");
  for (const domain of pack.domains) {
    addUniqueId(domain.id, allNodeIds, findings, "domain");
    domainIds.add(domain.id);
  }
  for (const sys of pack.systemInvariants) {
    addUniqueId(sys.id, allNodeIds, findings, "system_invariant");
    sysIds.add(sys.id);
  }
  for (const branch of pack.subsystemBranches) {
    addUniqueId(branch.id, allNodeIds, findings, "subsystem_branch");
    branchIds.add(branch.id);
  }
  for (const journey of pack.journeys) {
    addUniqueId(journey.id, allNodeIds, findings, "journey");
    journeyDomains.set(journey.id, journey.domainId);
  }
  for (const bench of pack.benchmarks) {
    addUniqueId(bench.id, allNodeIds, findings, "benchmark");
    benchmarkDomains.set(bench.id, bench.domainId);
  }

  for (const domId of pack.rootOutcome.domainIds) {
    if (!domainIds.has(domId)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: pack.rootOutcome.id,
        message: `Root outcome '${pack.rootOutcome.id}' references unknown domain '${domId}'.`,
      });
    } else {
      addEdge(pack.rootOutcome.id, domId);
    }
  }

  // Record only domain edges that agree with the child's declared owner.
  const rootDomainIds = new Set(pack.rootOutcome.domainIds);
  for (const domain of pack.domains) {
    if (!rootDomainIds.has(domain.id)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: domain.id,
        message: `Root outcome '${pack.rootOutcome.id}' does not list domain '${domain.id}'.`,
      });
    }
    for (const jId of domain.journeyIds) {
      const ownerId = journeyDomains.get(jId);
      if (ownerId === undefined) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: domain.id,
          message: `Domain '${domain.id}' references unknown journey '${jId}'.`,
        });
      } else if (ownerId !== domain.id) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: domain.id,
          message: `Domain '${domain.id}' lists journey '${jId}', which declares domain '${ownerId}'.`,
        });
      } else {
        addEdge(domain.id, jId);
      }
    }
    for (const bId of domain.benchmarkIds) {
      const ownerId = benchmarkDomains.get(bId);
      if (ownerId === undefined) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: domain.id,
          message: `Domain '${domain.id}' references unknown benchmark '${bId}'.`,
        });
      } else if (ownerId !== domain.id) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: domain.id,
          message: `Domain '${domain.id}' lists benchmark '${bId}', which declares domain '${ownerId}'.`,
        });
      } else {
        addEdge(domain.id, bId);
      }
    }
  }

  const allLeafBindings = new Map<string, VerifierLeafBinding>();
  const pathLifecycles = new Map<string, Set<LeafBindingLifecycle>>();
  const allLedgerBindings = new Map<string, {
    en: string;
    zh: string;
    lifecycles: Set<LeafBindingLifecycle>;
  }>();
  const reservedPathsToTargets = new Map<string, Set<string>>();

  const recordReservation = (norm: string, nodeId: string): void => {
    let set = reservedPathsToTargets.get(norm);
    if (!set) {
      set = new Set<string>();
      reservedPathsToTargets.set(norm, set);
    }
    set.add(nodeId);
  };

  const inspectNodeEvidence = (
    nodeId: string,
    counterexample: string,
    leaves: readonly VerifierLeafBinding[],
    ledgers: readonly LedgerCheckpointBinding[] | undefined,
  ): void => {
    if (!counterexample.trim()) {
      findings.push({
        code: "MISSING_COUNTEREXAMPLE",
        severity: "error",
        subject: nodeId,
        message: `Node '${nodeId}' must declare a non-empty minimal counterexample.`,
      });
    }
    if (leaves.length === 0) {
      findings.push({
        code: "MISSING_LEAF_BINDING",
        severity: "error",
        subject: nodeId,
        message: `Node '${nodeId}' must bind at least one VerifierLeafBinding (active or pending_pr_reservation).`,
      });
    }
    for (const binding of leaves) {
      const normPath = evidencePath(binding.path);
      const leaf = normPath === binding.path ? binding : { ...binding, path: normPath };
      const leafKey = `${leaf.id}:${normPath}`;
      const existing = allLeafBindings.get(leafKey);
      if (existing) {
        if (existing.lifecycle !== leaf.lifecycle) {
          findings.push({
            code: "CONFLICTING_LEAF_LIFECYCLE",
            severity: "error",
            subject: normPath,
            message: `VerifyTree leaf '${leaf.id}' ('${normPath}') declares conflicting lifecycles ('${existing.lifecycle}' vs '${leaf.lifecycle}').`,
          });
          // Preserve active verification obligation regardless of traversal order.
          if (leaf.lifecycle === "active") {
            allLeafBindings.set(leafKey, leaf);
          }
        }
      } else {
        allLeafBindings.set(leafKey, leaf);
      }

      let lifecyclesForPath = pathLifecycles.get(normPath);
      if (!lifecyclesForPath) {
        lifecyclesForPath = new Set<LeafBindingLifecycle>();
        pathLifecycles.set(normPath, lifecyclesForPath);
      }
      const hadPriorLifecycle = lifecyclesForPath.size > 0;
      const hadSameLifecycle = lifecyclesForPath.has(leaf.lifecycle);
      lifecyclesForPath.add(leaf.lifecycle);
      if (hadPriorLifecycle && !hadSameLifecycle && (!existing || existing.lifecycle === leaf.lifecycle)) {
        findings.push({
          code: "CONFLICTING_LEAF_LIFECYCLE",
          severity: "error",
          subject: normPath,
          message: `VerifyTree path '${normPath}' declares conflicting lifecycles across shared bindings.`,
        });
      }

      if (!leaf.writeBoundaryIsolated) {
        findings.push({
          code: "WRITE_BOUNDARY_VIOLATION",
          severity: "error",
          subject: nodeId,
          message: `Leaf '${leaf.id}' on '${nodeId}' violates M3: writeBoundaryIsolated must be true.`,
        });
      }
      if (leaf.lifecycle === "pending_pr_reservation") {
        recordReservation(normPath, nodeId);
      }
    }
    if (ledgers) {
      for (const ledger of ledgers) {
        const en = evidencePath(ledger.englishPath);
        const zh = evidencePath(ledger.chinesePath);
        // Check every distinct mirror pair, even when several share the English path.
        const key = JSON.stringify([en, zh]);
        let pair = allLedgerBindings.get(key);
        if (!pair) {
          pair = { en, zh, lifecycles: new Set() };
          allLedgerBindings.set(key, pair);
        }
        pair.lifecycles.add(ledger.lifecycle);
        if (ledger.lifecycle === "pending_pr_reservation") {
          recordReservation(en, nodeId);
          recordReservation(zh, nodeId);
        }
      }
    }
  };

  for (const sys of pack.systemInvariants) {
    inspectNodeEvidence(sys.id, sys.counterexample, sys.leafBindings, sys.ledgerRefs);
  }

  for (const branch of pack.subsystemBranches) {
    inspectNodeEvidence(
      branch.id,
      branch.counterexample,
      branch.leafBindings,
      branch.ledgerRefs,
    );
    for (const jId of branch.parentJourneyIds) {
      if (!journeyDomains.has(jId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: branch.id,
          message: `Subsystem branch '${branch.id}' references unknown parent journey '${jId}'.`,
        });
      }
    }
    for (const bId of branch.parentBenchmarkIds) {
      if (!benchmarkDomains.has(bId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: branch.id,
          message: `Subsystem branch '${branch.id}' references unknown parent benchmark '${bId}'.`,
        });
      }
    }
    for (const sysId of branch.requiresSystemInvariants) {
      if (!sysIds.has(sysId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: branch.id,
          message: `Subsystem branch '${branch.id}' references unknown system invariant '${sysId}'.`,
        });
      } else {
        addEdge(branch.id, sysId);
      }
    }
    validateEfficiencyGate(
      branch.id,
      branch.efficiencyGate,
      checkNodeIds,
      edges,
      findings,
    );
  }

  for (const journey of pack.journeys) {
    if (!domainIds.has(journey.domainId)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: journey.id,
        message: `Journey '${journey.id}' references unknown domain '${journey.domainId}'.`,
      });
    } else if (!edges.get(journey.domainId)?.has(journey.id)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: journey.id,
        message: `Domain '${journey.domainId}' does not list its journey '${journey.id}'.`,
      });
    }
    inspectNodeEvidence(
      journey.id,
      journey.counterexample,
      journey.leafBindings,
      journey.ledgerRefs,
    );
    for (const sysId of journey.requiresSystemInvariants) {
      if (!sysIds.has(sysId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: journey.id,
          message: `Journey '${journey.id}' references unknown system invariant '${sysId}'.`,
        });
      } else {
        addEdge(journey.id, sysId);
      }
    }
    for (const subId of journey.subsystemBranchIds ?? []) {
      if (!branchIds.has(subId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: journey.id,
          message: `Journey '${journey.id}' references unknown subsystem branch '${subId}'.`,
        });
      } else {
        addEdge(journey.id, subId);
      }
    }
    validateEfficiencyGate(
      journey.id,
      journey.efficiencyGate,
      checkNodeIds,
      edges,
      findings,
    );
  }

  for (const bench of pack.benchmarks) {
    if (!domainIds.has(bench.domainId)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: bench.id,
        message: `Benchmark '${bench.id}' references unknown domain '${bench.domainId}'.`,
      });
    } else if (!edges.get(bench.domainId)?.has(bench.id)) {
      findings.push({
        code: "BROKEN_NODE_REF",
        severity: "error",
        subject: bench.id,
        message: `Domain '${bench.domainId}' does not list its benchmark '${bench.id}'.`,
      });
    }
    inspectNodeEvidence(bench.id, bench.counterexample, bench.leafBindings, undefined);
    for (const sysId of bench.requiresSystemInvariants) {
      if (!sysIds.has(sysId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: bench.id,
          message: `Benchmark '${bench.id}' references unknown system invariant '${sysId}'.`,
        });
      } else {
        addEdge(bench.id, sysId);
      }
    }
    for (const subId of bench.subsystemBranchIds ?? []) {
      if (!branchIds.has(subId)) {
        findings.push({
          code: "BROKEN_NODE_REF",
          severity: "error",
          subject: bench.id,
          message: `Benchmark '${bench.id}' references unknown subsystem branch '${subId}'.`,
        });
      } else {
        addEdge(bench.id, subId);
      }
    }
    validateEfficiencyGate(
      bench.id,
      bench.efficiencyGate,
      checkNodeIds,
      edges,
      findings,
    );
  }

  validateSubsystemLinks(pack.subsystemBranches, pack.journeys, "journey", findings);
  validateSubsystemLinks(pack.subsystemBranches, pack.benchmarks, "benchmark", findings);
  detectGraphCycles(edges, findings);

  let activeLeafCount = 0;
  let pendingReservationCount = 0;
  const autoPromotedSet = new Set<string>();
  const boundLeafPaths = new Set<string>();
  const boundLedgerPaths = new Set<string>();

  // Observe shared paths once per evaluation. Keep each binding's obligations
  // independent and recheck the filesystem on the next invocation.
  const files = new Map<string, boolean>();
  const hasEvidenceFile = (rel: string): boolean => {
    const known = files.get(rel);
    if (known !== undefined) return known;
    let present = false;
    try {
      present = statSync(path.join(repoRoot, rel), { throwIfNoEntry: false })?.isFile() ?? false;
    } catch (err) {
      // Keep inaccessible paths and symlink loops on the missing-evidence path.
      if (!["EACCES", "EPERM", "ELOOP", "ENOTDIR"].includes(getErrnoCode(err) ?? "")) throw err;
    }
    files.set(rel, present);
    return present;
  };

  for (const leaf of allLeafBindings.values()) {
    const norm = leaf.path;
    boundLeafPaths.add(norm);
    if (leaf.lifecycle === "active") {
      activeLeafCount += 1;
      if (checkRepoFilesystem && !hasEvidenceFile(norm)) {
        findings.push({
          code: "MISSING_ACTIVE_FILE",
          severity: "error",
          subject: norm,
          message: `Active VerifyTree leaf '${leaf.id}' requires a regular file at '${norm}'.`,
        });
      }
    } else {
      pendingReservationCount += 1;
      if (checkRepoFilesystem && !pathLifecycles.get(norm)?.has("active") && hasEvidenceFile(norm)) {
        autoPromotedSet.add(norm);
      }
    }
  }

  for (const { en, zh, lifecycles } of allLedgerBindings.values()) {
    if (lifecycles.size > 1) {
      findings.push({
        code: "LEDGER_MIRROR_MISMATCH",
        severity: "error",
        subject: en,
        message: `Ledger pair '${en}' / '${zh}' is declared both active and pending.`,
      });
    }
    boundLedgerPaths.add(en);
    boundLedgerPaths.add(zh);
    if (checkRepoFilesystem) {
      const enExists = hasEvidenceFile(en);
      const zhExists = hasEvidenceFile(zh);
      if (enExists !== zhExists) {
        findings.push({
          code: "LEDGER_MIRROR_MISMATCH",
          severity: "error",
          subject: en,
          message: `Ledger pair '${en}' / '${zh}' has only one language file on disk.`,
        });
      }
      // A reservation cannot waive an active check or promote an already active pair.
      const active = lifecycles.has("active");
      if (active && (!enExists || !zhExists)) {
        findings.push({
          code: "MISSING_ACTIVE_FILE",
          severity: "error",
          subject: en,
          message: `Active VerifyTree ledger checkpoint requires regular files at both paths: '${en}' and '${zh}'.`,
        });
      }
      if (!active && lifecycles.has("pending_pr_reservation") && enExists && zhExists) {
        autoPromotedSet.add(en);
        autoPromotedSet.add(zh);
      }
    }
  }

  const externalPackResults: ExternalPackBindingResult[] = [];
  for (const binding of pack.externalPackBindings ?? []) {
    externalPackResults.push(
      evaluateSingleExternalPackBinding(
        binding,
        shouldCheckExternalMounts,
        env,
        findings,
      ),
    );
  }

  if (checkRepoFilesystem) {
    if (pack.packId === LOOPX_VERIFY_TREE_PACK.packId) checkKernelBindings(pack, repoRoot, findings);
    const pyVerifyDir = path.join(repoRoot, "tests/verify_tree");
    if (existsSync(pyVerifyDir)) {
      for (const entry of readdirSync(pyVerifyDir).sort()) {
        if (!entry.endsWith(".py") || entry === "__init__.py") {
          continue;
        }
        const rel = `tests/verify_tree/${entry}`;
        if (!boundLeafPaths.has(rel)) {
          findings.push({
            code: "ORPHAN_VERIFY_TREE_TEST",
            severity: "error",
            subject: rel,
            message: `Orphan VerifyTree suite '${rel}' is not bound to any canonical node in pack '${pack.packId}'.`,
          });
        }
        if (!allowedPythonSet.has(rel)) {
          findings.push({
            code: "UNALLOWLISTED_PYTHON_BRIDGE",
            severity: "error",
            subject: rel,
            message: `Flat Python VerifyTree file '${rel}' is outside TRANSITIONAL_PYTHON_VERIFY_TREE_ALLOWLIST; register canonical TypeScript nodes instead of adding unbound pytest trees.`,
          });
        }
      }
    }

    const ledgerDir = path.join(
      repoRoot,
      "docs/architecture/rfcs/ledger/verify-tree-v0",
    );
    if (existsSync(ledgerDir)) {
      const mdFiles = readdirSync(ledgerDir)
        .filter((f) => f.endsWith(".md"))
        .sort();
      const mdSet = new Set<string>(mdFiles);
      for (const file of mdFiles) {
        const rel = `docs/architecture/rfcs/ledger/verify-tree-v0/${file}`;
        if (!boundLedgerPaths.has(rel)) {
          findings.push({
            code: "ORPHAN_LEDGER_FILE",
            severity: "error",
            subject: rel,
            message: `Orphan VerifyTree ledger file '${rel}' is not registered on any node in pack '${pack.packId}'.`,
          });
        }
        if (file.endsWith(".zh-CN.md")) {
          const baseEn = file.slice(0, -".zh-CN.md".length) + ".md";
          if (!mdSet.has(baseEn)) {
            findings.push({
              code: "LEDGER_MIRROR_MISMATCH",
              severity: "error",
              subject: rel,
              message: `Chinese VerifyTree ledger '${rel}' is missing English mirror '${baseEn}'.`,
            });
          }
        } else {
          const baseZh = file.slice(0, -".md".length) + ".zh-CN.md";
          if (!mdSet.has(baseZh)) {
            findings.push({
              code: "LEDGER_MIRROR_MISMATCH",
              severity: "error",
              subject: rel,
              message: `English VerifyTree ledger '${rel}' is missing Chinese mirror '${baseZh}'.`,
            });
          }
        }
      }
    }

    const requiredCanonicalIds = [
      ...pack.journeys.map((j) => j.id),
      ...pack.benchmarks.map((b) => b.id),
      ...pack.systemInvariants.map((s) => s.id),
      ...pack.subsystemBranches.map((s) => s.id),
    ];
    for (const rfcRel of pack.rfcPair) {
      const rfcAbs = path.join(repoRoot, rfcRel);
      if (!hasEvidenceFile(rfcRel)) {
        findings.push({
          code: "MISSING_ACTIVE_FILE",
          severity: "error",
          subject: rfcRel,
          message: `Canonical VerifyTree RFC '${rfcRel}' must be a regular file.`,
        });
        continue;
      }
      let rfcText: string;
      try {
        rfcText = readRegularTextSync(rfcAbs, {
          maxBytes: MAX_DRIFT_GUARD_FILE_BYTES,
        });
      } catch {
        findings.push({
          code: "MISSING_ACTIVE_FILE",
          severity: "error",
          subject: rfcRel,
          message: `Canonical VerifyTree RFC '${rfcRel}' is unreadable or not a regular file on disk.`,
        });
        continue;
      }
      const missingIds = requiredCanonicalIds.filter(
        (id) => !containsCanonicalNodeId(rfcText, id),
      );
      if (missingIds.length > 0) {
        findings.push({
          code: "RFC_CANONICAL_ID_DRIFT",
          severity: "error",
          subject: rfcRel,
          message: `RFC '${rfcRel}' is missing canonical VerifyTree node IDs from '${pack.packId}': ${missingIds.join(", ")}.`,
        });
      }
    }
  }

  const openPrRadar: OpenPrRadarEntry[] = [];
  const watchesByPr = new Map<number, readonly string[]>();
  for (const watch of pack.relatedOpenPrWatches ?? []) {
    watchesByPr.set(watch.prNumber, watch.targetNodeIds);
  }

  for (const pr of options.openPullRequests ?? []) {
    const rawPaths = pr.files.map((item) =>
      evidencePath(typeof item === "string" ? item : item.path),
    );
    const sensitivePaths = rawPaths.filter((p) =>
      VERIFY_TREE_SENSITIVE_PR_PREFIXES.some((prefix) => p.startsWith(prefix)),
    );
    if (sensitivePaths.length === 0 && !watchesByPr.has(pr.number)) {
      continue;
    }
    const newLeafOrLedgerPaths = sensitivePaths.filter(
      (p) =>
        p.startsWith("tests/verify_tree/") ||
        p.startsWith("docs/architecture/rfcs/ledger/verify-tree-v0/"),
    );
    const allNewFilesMapped =
      newLeafOrLedgerPaths.length > 0 &&
      newLeafOrLedgerPaths.every(
        (p) => boundLeafPaths.has(p) || boundLedgerPaths.has(p),
      );
    const watchedTargets = watchesByPr.get(pr.number);

    if (allNewFilesMapped) {
      const targetSet = new Set<string>(watchedTargets ?? []);
      for (const p of newLeafOrLedgerPaths) {
        for (const t of reservedPathsToTargets.get(p) ?? []) {
          targetSet.add(t);
        }
      }
      openPrRadar.push({
        prNumber: pr.number,
        title: pr.title,
        touchedVerifyTreePaths: sensitivePaths,
        classification: "mapped_reservation",
        mappedTargetIds: [...targetSet].sort(),
      });
    } else if (newLeafOrLedgerPaths.length === 0 && watchedTargets) {
      openPrRadar.push({
        prNumber: pr.number,
        title: pr.title,
        touchedVerifyTreePaths: sensitivePaths,
        classification: "mapped_watch",
        mappedTargetIds: [...watchedTargets],
      });
    } else {
      openPrRadar.push({
        prNumber: pr.number,
        title: pr.title,
        touchedVerifyTreePaths: sensitivePaths,
        classification: "unmapped_drift_risk",
        mappedTargetIds: watchedTargets ? [...watchedTargets] : [],
      });
      findings.push({
        code: "UNMAPPED_OPEN_PR_VERIFY_TREE",
        severity: options.failOnUnmappedOpenPrs ? "error" : "warning",
        subject: `PR#${String(pr.number)}`,
        message: `Open PR #${String(pr.number)} (${pr.title}) touches VerifyTree paths not yet bound in pack '${pack.packId}': ${sensitivePaths.join(", ")}`,
      });
    }
  }

  const hasError = findings.some((f) => f.severity === "error");
  return {
    ok: !hasError,
    packId: pack.packId,
    activeLeafCount,
    pendingReservationCount,
    autoPromotedReservationPaths: [...autoPromotedSet].sort(),
    externalPackBindings: externalPackResults,
    findings,
    openPrRadar,
  };
}

function runCli(argv: readonly string[]): number {
  let openPrsJsonPath: string | undefined;
  let formatJson = false;
  let failOnUnmappedOpenPrs = false;
  let repoRoot: string | undefined;

  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--offline") {
      openPrsJsonPath = undefined;
    } else if (arg === "--open-prs-json") {
      openPrsJsonPath = argv[i + 1];
      i += 1;
    } else if (arg === "--repo-root") {
      repoRoot = argv[i + 1];
      i += 1;
    } else if (arg === "--format" && argv[i + 1] === "json") {
      formatJson = true;
      i += 1;
    } else if (arg === "--json") {
      formatJson = true;
    } else if (arg === "--fail-on-unmapped-open-prs") {
      failOnUnmappedOpenPrs = true;
    }
  }

  const openPullRequests: readonly ExternalPullRequestSummary[] | undefined =
    openPrsJsonPath
      ? (JSON.parse(
          readRegularTextSync(openPrsJsonPath, {
            maxBytes: MAX_DRIFT_GUARD_FILE_BYTES,
          }),
        ) as ExternalPullRequestSummary[])
      : undefined;

  const report = evaluateVerifyTreeDrift({
    repoRoot,
    openPullRequests,
    failOnUnmappedOpenPrs,
  });

  if (report.ok && argv.includes("--kernel-plan")) {
    process.stdout.write(JSON.stringify(kernelPlan(repoRoot ?? path.resolve(import.meta.dirname, "../../.."))) + "\n");
    return 0;
  }
  if (formatJson) {
    process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  } else if (report.ok) {
    process.stdout.write(
      `verify-tree-drift-guard: ok (pack=${report.packId}, active_leaves=${String(report.activeLeafCount)}, pending_reservations=${String(report.pendingReservationCount)}, auto_promoted=${String(report.autoPromotedReservationPaths.length)}, external_packs=${String(report.externalPackBindings.length)}, radar=${String(report.openPrRadar.length)})\n`,
    );
    for (const ext of report.externalPackBindings) {
      const revisionSuffix = ext.actual_revision
        ? ` revision=${ext.actual_revision}`
        : "";
      const hashSuffix = ext.actual_manifest_sha256
        ? ` manifest_sha256=${ext.actual_manifest_sha256}`
        : "";
      process.stdout.write(
        `  [external_pack] ${ext.pack_id} (${ext.tier}): status=${ext.status} mount_env=${ext.mount_env_var}${revisionSuffix}${hashSuffix}\n`,
      );
    }
    for (const warning of report.findings) {
      process.stdout.write(
        `  [${warning.severity}] ${warning.code} (${warning.subject}): ${warning.message}\n`,
      );
    }
  } else {
    process.stderr.write(`verify-tree-drift-guard: FAIL (pack=${report.packId})\n`);
    for (const ext of report.externalPackBindings) {
      process.stderr.write(
        `  [external_pack] ${ext.pack_id} (${ext.tier}): status=${ext.status} mount_env=${ext.mount_env_var}\n`,
      );
    }
    for (const finding of report.findings) {
      process.stderr.write(
        `  [${finding.severity}] ${finding.code} (${finding.subject}): ${finding.message}\n`,
      );
    }
  }
  return report.ok ? 0 : 1;
}

const isDirectExecution =
  process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) ===
    path.resolve(fileURLToPath(import.meta.url));

if (isDirectExecution) {
  process.exitCode = runCli(process.argv.slice(2));
}
