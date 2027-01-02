/**
 * Domain-neutral generic `LeafRunner` primitives for Goal `AcceptanceTree`
 * and `VerifyTree` execution:
 *
 * 1. Turn-0 Out-of-Tree Read-Only Holdout Sealing (`freezeOutOfTreeSealedHoldout` &
 *    `verifyOutOfTreeSealedHoldout`):
 *    - Freezes holdout slices outside the solver's writable worktree boundary using
 *      POSIX hardlinks (`fs.linkSync` / `os.link`), refusing symbolic links and
 *      locking file modes to read-only (`0o444` files, `0o555` directories).
 *    - Attests exact per-file SHA-256 digests and write-boundary isolation before
 *      and after candidate evaluation so an autonomous solver cannot modify or
 *      overfit the exam sheet.
 *
 * 2. High-Jitter `ABBA` Same-Parent Paired Runner (`probeMetricVariance`,
 *    `runPairedAbbaLeaf`, `runAdaptiveMetricLeaf`):
 *    - Dual Turn-0 baseline probe detects relative measurement jitter `> 1%`
 *      (`PAIRED_ABBA_VARIANCE_THRESHOLD`) and automatically escalates from
 *      `single_shot` to interleaved same-parent `ABBA` rounds (`[A, B, B, A]`),
 *      cancelling linear thermal and background-load drift without penalizing
 *      deterministic metrics.
 */

import { createHash, randomUUID } from "node:crypto";
import {
  chmodSync,
  existsSync,
  lstatSync,
  mkdirSync,
  realpathSync,
  renameSync,
  rmSync,
} from "node:fs";
import path from "node:path";
import {
  PAIRED_ABBA_VARIANCE_THRESHOLD,
  type MetricRunnerStrategy,
} from "../goals/acceptance_tree.ts";
import {
  createExclusiveRegularBytesSync,
  createExclusiveRegularTextSync,
  pathPresentSync,
  readRegularFileWithStatSync,
} from "./verify_tree_regular_file_io.ts";

const MAX_SEALED_HOLDOUT_FILE_BYTES = 64 * 1024 * 1024;

export const OUT_OF_TREE_SEAL_SCHEMA_VERSION = "loopx_out_of_tree_seal_v0" as const;

export interface SealedHoldoutFileEntry {
  readonly relative_path: string;
  readonly sha256: string;
  readonly size_bytes: number;
  readonly inode: number;
}

export interface OutOfTreeSealedHoldoutManifest {
  readonly schema_version: typeof OUT_OF_TREE_SEAL_SCHEMA_VERSION;
  readonly seal_id: string;
  readonly seal_digest: string;
  readonly sealed_root: string;
  readonly files: readonly SealedHoldoutFileEntry[];
}

export interface FreezeOutOfTreeHoldoutOptions {
  readonly sealId: string;
  /** Source directory containing the holdout files to freeze at Turn-0. */
  readonly sourceRoot: string;
  /** Relative file paths under `sourceRoot` to seal via hardlink (`os.link`). */
  readonly relativePaths: readonly string[];
  /** Out-of-tree destination root (must be strictly outside `solverWritableRoot`). */
  readonly sealDestinationRoot: string;
  /** The solver's writable workspace/worktree root; overlap is deterministically refused. */
  readonly solverWritableRoot: string;
}

function sha256Hex(bytes: Uint8Array | string): string {
  return createHash("sha256").update(bytes).digest("hex");
}

function normalizeSafeRelPath(relPath: string): string {
  const normalized = relPath.replace(/\\/g, "/").trim();
  if (
    !normalized ||
    normalized.startsWith("/") ||
    normalized.includes("\0") ||
    normalized.split("/").some((part) => !part || part === "." || part === "..")
  ) {
    throw new Error(`Unsafe holdout relative path '${relPath}'`);
  }
  return normalized;
}

function pathsOverlap(dirA: string, dirB: string): boolean {
  const relAB = path.relative(dirA, dirB);
  if (relAB === "" || (!relAB.startsWith("..") && !path.isAbsolute(relAB))) {
    return true;
  }
  const relBA = path.relative(dirB, dirA);
  if (relBA === "" || (!relBA.startsWith("..") && !path.isAbsolute(relBA))) {
    return true;
  }
  return false;
}

export function assertNoSymlinkChain(rootDir: string, relPath: string): string {
  let cursor = rootDir;
  for (const segment of relPath.split("/")) {
    cursor = path.join(cursor, segment);
    const st = lstatSync(cursor);
    if (st.isSymbolicLink()) {
      throw new Error(`Holdout path '${relPath}' must not traverse symbolic links`);
    }
  }
  return cursor;
}

/**
 * Turn-0 out-of-tree read-only holdout sealing via POSIX hardlinks (`os.link` / `fs.linkSync`).
 * Refuses any destination overlapping `solverWritableRoot`, refuses symlinks,
 * locks sealed files to `0o444` and sealed directories to `0o555`, and returns
 * a content-addressed `OutOfTreeSealedHoldoutManifest`.
 */
export function freezeOutOfTreeSealedHoldout(
  options: FreezeOutOfTreeHoldoutOptions,
): OutOfTreeSealedHoldoutManifest {
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(options.sealId)) {
    throw new Error("sealId must be a safe opaque identifier");
  }
  if (options.relativePaths.length === 0 || options.relativePaths.length > 512) {
    throw new Error("relativePaths must contain 1..512 explicit holdout files");
  }

  const sortedRelPaths = [...new Set(options.relativePaths.map(normalizeSafeRelPath))].sort();
  if (sortedRelPaths.length !== options.relativePaths.length) {
    throw new Error("relativePaths contains duplicate holdout file paths");
  }

  const sourceRoot = realpathSync(options.sourceRoot);
  const solverRoot = realpathSync(options.solverWritableRoot);
  mkdirSync(options.sealDestinationRoot, { recursive: true });
  const destParent = realpathSync(options.sealDestinationRoot);
  const sealedRoot = path.join(destParent, options.sealId);

  if (pathsOverlap(sealedRoot, solverRoot)) {
    throw new Error(
      "Out-of-tree sealed holdout destination must reside strictly outside the solver writable workspace",
    );
  }
  if (pathPresentSync(sealedRoot)) {
    throw new Error(`Sealed holdout '${options.sealId}' already exists and is immutable`);
  }

  const stagingRoot = path.join(
    destParent,
    `.${options.sealId}.staging-${process.pid}-${randomUUID().slice(0, 8)}`,
  );
  mkdirSync(stagingRoot, { recursive: true, mode: 0o755 });
  const stagingDirs = new Set<string>([stagingRoot]);
  const stagedFiles: string[] = [];

  try {
    const entries: SealedHoldoutFileEntry[] = [];
    for (const relPath of sortedRelPaths) {
      const srcFile = assertNoSymlinkChain(sourceRoot, relPath);
      const { bytes, stat: srcStat } = readRegularFileWithStatSync(srcFile, {
        maxBytes: MAX_SEALED_HOLDOUT_FILE_BYTES,
      });

      const dstFile = path.join(stagingRoot, ...relPath.split("/"));
      const dstDir = path.dirname(dstFile);
      if (!stagingDirs.has(dstDir)) {
        mkdirSync(dstDir, { recursive: true, mode: 0o755 });
        let walk = dstDir;
        while (walk.startsWith(stagingRoot) && walk.length >= stagingRoot.length) {
          stagingDirs.add(walk);
          const parent = path.dirname(walk);
          if (parent === walk) break;
          walk = parent;
        }
      }

      // Create an isolated read-only regular file exclusively without symlink traversal,
      // then strip all write bits (`0o555` if executable, `0o444` otherwise) so caller source
      // file permissions (`st_mode`) remain 100% untouched across both failure cleanup and success.
      const targetMode = (srcStat.mode & 0o111) !== 0 ? 0o555 : 0o444;
      const dstStat = createExclusiveRegularBytesSync(dstFile, bytes, targetMode);
      stagedFiles.push(dstFile);
      chmodSync(dstFile, targetMode);

      const postStat = lstatSync(dstFile);
      if (
        postStat.isSymbolicLink() ||
        !postStat.isFile() ||
        postStat.nlink !== 1 ||
        postStat.dev !== dstStat.dev ||
        postStat.ino !== dstStat.ino
      ) {
        throw new Error(`Sealed holdout file '${relPath}' failed post-link verification`);
      }
      entries.push({
        relative_path: relPath,
        sha256: sha256Hex(bytes),
        size_bytes: dstStat.size,
        inode: Number(dstStat.ino),
      });
    }

    const canonicalPayload = JSON.stringify({
      schema_version: OUT_OF_TREE_SEAL_SCHEMA_VERSION,
      seal_id: options.sealId,
      files: entries.map((e) => ({
        relative_path: e.relative_path,
        sha256: e.sha256,
        size_bytes: e.size_bytes,
      })),
    });
    const sealDigest = `sha256:${sha256Hex(canonicalPayload)}`;
    const stagingManifestPath = path.join(stagingRoot, ".seal_manifest.json");
    const manifest: OutOfTreeSealedHoldoutManifest = {
      schema_version: OUT_OF_TREE_SEAL_SCHEMA_VERSION,
      seal_id: options.sealId,
      seal_digest: sealDigest,
      sealed_root: sealedRoot,
      files: entries,
    };
    createExclusiveRegularTextSync(stagingManifestPath, JSON.stringify(manifest, null, 2), 0o444);
    stagedFiles.push(stagingManifestPath);
    chmodSync(stagingManifestPath, 0o444);

    if (pathPresentSync(sealedRoot)) {
      throw new Error(`Sealed holdout '${options.sealId}' already exists and is immutable`);
    }
    // Atomically publish completed staging directory to final `sealedRoot`.
    renameSync(stagingRoot, sealedRoot);

    // Lock published directories deepest-first to read-only (`0o555`) so solver processes cannot unlink or inject files.
    const publishedDirs = [...stagingDirs]
      .map((d) => (d === stagingRoot ? sealedRoot : path.join(sealedRoot, path.relative(stagingRoot, d))))
      .sort((a, b) => b.length - a.length);
    for (const dir of publishedDirs) {
      chmodSync(dir, 0o555);
    }

    return manifest;
  } catch (err) {
    if (pathPresentSync(stagingRoot)) {
      for (const d of [...stagingDirs].sort((a, b) => a.length - b.length)) {
        try {
          chmodSync(d, 0o755);
        } catch {
          // Best-effort unlock before cleanup
        }
      }
      for (const f of stagedFiles) {
        try {
          chmodSync(f, 0o644);
        } catch {
          // Best-effort unlock before cleanup
        }
      }
      rmSync(stagingRoot, { recursive: true, force: true });
    }
    throw err;
  }
}

export interface VerifyOutOfTreeHoldoutResult {
  readonly ok: boolean;
  readonly seal_digest: string;
  readonly violations: readonly string[];
}

/**
 * Verifies that an out-of-tree sealed holdout remains intact, read-only, free of
 * symlinks, byte-identical to its Turn-0 SHA-256 manifest, and strictly outside
 * the solver's writable workspace.
 */
export function verifyOutOfTreeSealedHoldout(
  manifest: OutOfTreeSealedHoldoutManifest,
  solverWritableRoot?: string,
): VerifyOutOfTreeHoldoutResult {
  const violations: string[] = [];
  let rootStat;
  try {
    rootStat = lstatSync(manifest.sealed_root);
  } catch {
    return {
      ok: false,
      seal_digest: manifest.seal_digest,
      violations: ["Sealed holdout root directory is missing"],
    };
  }
  if (rootStat.isSymbolicLink()) {
    return {
      ok: false,
      seal_digest: manifest.seal_digest,
      violations: ["Sealed holdout root must not be a symbolic link"],
    };
  }
  if (!rootStat.isDirectory()) {
    return {
      ok: false,
      seal_digest: manifest.seal_digest,
      violations: ["Sealed holdout root is not a directory"],
    };
  }
  if ((rootStat.mode & 0o222) !== 0) {
    violations.push("Sealed holdout root directory is writable (expected read-only 0o555)");
  }

  const realSealedRoot = realpathSync(manifest.sealed_root);
  if (solverWritableRoot && existsSync(solverWritableRoot)) {
    const realSolverRoot = realpathSync(solverWritableRoot);
    if (pathsOverlap(realSealedRoot, realSolverRoot)) {
      violations.push(
        "Sealed holdout overlaps solver writable workspace boundary",
      );
    }
  }

  for (const entry of manifest.files) {
    try {
      const filePath = assertNoSymlinkChain(realSealedRoot, entry.relative_path);
      const { bytes, stat: st } = readRegularFileWithStatSync(filePath, {
        maxBytes: MAX_SEALED_HOLDOUT_FILE_BYTES,
        requireSingleLink: true,
      });
      if ((st.mode & 0o222) !== 0) {
        violations.push(`Sealed entry '${entry.relative_path}' is writable (expected 0o444)`);
      }
      const actualSha = sha256Hex(bytes);
      if (actualSha !== entry.sha256 || st.size !== entry.size_bytes) {
        violations.push(`Sealed entry '${entry.relative_path}' content digest drifted`);
      }
    } catch (err) {
      violations.push(
        `Sealed entry '${entry.relative_path}' verification error: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
  }

  const expectedDigest = `sha256:${sha256Hex(
    JSON.stringify({
      schema_version: OUT_OF_TREE_SEAL_SCHEMA_VERSION,
      seal_id: manifest.seal_id,
      files: manifest.files.map((e) => ({
        relative_path: e.relative_path,
        sha256: e.sha256,
        size_bytes: e.size_bytes,
      })),
    }),
  )}`;
  if (expectedDigest !== manifest.seal_digest) {
    violations.push("Manifest seal_digest does not match canonical file table");
  }

  return {
    ok: violations.length === 0,
    seal_digest: manifest.seal_digest,
    violations,
  };
}

export interface VarianceProbeResult {
  readonly sample_1: number;
  readonly sample_2: number;
  readonly mean: number;
  readonly relative_variance: number;
  readonly recommended_strategy: MetricRunnerStrategy;
}

/**
 * Dual Turn-0 baseline probe: runs the baseline metric twice (`A1`, `A2`) and
 * auto-escalates to `paired_abba` iff relative jitter exceeds `varianceThreshold`
 * (default `1%` = `0.01`). Pure deterministic metrics keep `single_shot`.
 */
export async function probeMetricVariance(
  measureBaseline: () => Promise<number>,
  varianceThreshold = PAIRED_ABBA_VARIANCE_THRESHOLD,
): Promise<VarianceProbeResult> {
  const s1 = await measureBaseline();
  const s2 = await measureBaseline();
  if (!Number.isFinite(s1) || !Number.isFinite(s2)) {
    throw new Error("Baseline variance probe produced a non-finite metric sample");
  }
  const mean = (s1 + s2) / 2;
  const denom = Math.max((Math.abs(s1) + Math.abs(s2)) / 2, 1e-9);
  const relativeVariance = Math.abs(s1 - s2) / denom;
  return {
    sample_1: s1,
    sample_2: s2,
    mean,
    relative_variance: relativeVariance,
    recommended_strategy:
      relativeVariance > varianceThreshold ? "paired_abba" : "single_shot",
  };
}

export interface PairedAbbaOptions {
  /** Measures parent baseline `A` under identical host conditions. */
  readonly measureBaseline: () => Promise<number>;
  /** Measures candidate `B` under identical host conditions. */
  readonly measureCandidate: () => Promise<number>;
  readonly higherIsBetter: boolean;
  /** Number of full `[A, B, B, A]` interleaved cycles (default 1 => 2 A + 2 B samples). */
  readonly rounds?: number;
}

export interface PairedAbbaResult {
  readonly runner_strategy: "paired_abba";
  readonly rounds: number;
  readonly execution_order: readonly ("A" | "B")[];
  readonly samples_a: readonly number[];
  readonly samples_b: readonly number[];
  readonly mean_a: number;
  readonly mean_b: number;
  readonly paired_delta: number;
  readonly relative_delta: number;
  readonly pooled_relative_variance: number;
  readonly improved: boolean;
}

function sampleRangeRatio(samples: readonly number[]): number {
  if (samples.length < 2) return 0;
  const min = Math.min(...samples);
  const max = Math.max(...samples);
  const meanAbs =
    samples.reduce((acc, v) => acc + Math.abs(v), 0) / samples.length;
  return (max - min) / Math.max(meanAbs, 1e-9);
}

/**
 * Same-parent `ABBA` interleaved paired LeafRunner (`[A, B, B, A]` per round).
 * Cancels monotonic linear drift (CPU thermal throttling, background load ramps)
 * because the mean sample timestamp of `A` (`(1 + 4)/2 = 2.5`) equals `B` (`(2 + 3)/2 = 2.5`).
 */
export async function runPairedAbbaLeaf(
  options: PairedAbbaOptions,
): Promise<PairedAbbaResult> {
  const rounds = options.rounds ?? 1;
  if (!Number.isSafeInteger(rounds) || rounds < 1 || rounds > 16) {
    throw new Error("ABBA rounds must be an integer in 1..16");
  }
  const samplesA: number[] = [];
  const samplesB: number[] = [];
  const order: ("A" | "B")[] = [];

  for (let r = 0; r < rounds; r++) {
    for (const arm of ["A", "B", "B", "A"] as const) {
      order.push(arm);
      const val =
        arm === "A"
          ? await options.measureBaseline()
          : await options.measureCandidate();
      if (!Number.isFinite(val)) {
        throw new Error(`ABBA arm '${arm}' returned a non-finite metric reading`);
      }
      if (arm === "A") samplesA.push(val);
      else samplesB.push(val);
    }
  }

  const meanA = samplesA.reduce((acc, v) => acc + v, 0) / samplesA.length;
  const meanB = samplesB.reduce((acc, v) => acc + v, 0) / samplesB.length;
  const pairedDelta = meanB - meanA;
  const relativeDelta = pairedDelta / Math.max(Math.abs(meanA), 1e-9);
  const pooledVariance = Math.max(
    sampleRangeRatio(samplesA),
    sampleRangeRatio(samplesB),
  );
  const improved = options.higherIsBetter ? meanB > meanA : meanB < meanA;

  return {
    runner_strategy: "paired_abba",
    rounds,
    execution_order: order,
    samples_a: samplesA,
    samples_b: samplesB,
    mean_a: meanA,
    mean_b: meanB,
    paired_delta: pairedDelta,
    relative_delta: relativeDelta,
    pooled_relative_variance: pooledVariance,
    improved,
  };
}

export interface AdaptiveMetricLeafOptions {
  readonly strategy: MetricRunnerStrategy | "auto";
  readonly higherIsBetter: boolean;
  readonly measureCandidate: () => Promise<number>;
  readonly measureBaseline?: () => Promise<number>;
  readonly abbaRounds?: number;
  readonly varianceThreshold?: number;
  readonly sealedHoldout?: {
    readonly manifest: OutOfTreeSealedHoldoutManifest;
    readonly solverWritableRoot?: string;
  };
}

export interface AdaptiveMetricLeafResult {
  readonly value: number;
  readonly baseline_value: number | null;
  readonly runner_strategy: MetricRunnerStrategy;
  readonly relative_variance: number | null;
  readonly seal_verified: boolean;
  readonly abba_detail: PairedAbbaResult | null;
}

/**
 * Unified adaptive metric LeafRunner:
 * - Verifies Turn-0 out-of-tree `os.link` holdout seal pre- and post-execution when bound.
 * - Auto-probes baseline jitter when `strategy === "auto"` (or honors already-escalated
 *   `paired_abba`), running fast `single_shot` for deterministic metrics and
 *   same-parent `ABBA` when jitter `> 1%`.
 */
export async function runAdaptiveMetricLeaf(
  options: AdaptiveMetricLeafOptions,
): Promise<AdaptiveMetricLeafResult> {
  if (options.sealedHoldout) {
    const pre = verifyOutOfTreeSealedHoldout(
      options.sealedHoldout.manifest,
      options.sealedHoldout.solverWritableRoot,
    );
    if (!pre.ok) {
      throw new Error(
        `Pre-execution sealed holdout integrity check failed: ${pre.violations.join("; ")}`,
      );
    }
  }

  let chosenStrategy: MetricRunnerStrategy;
  let probedVariance: number | null = null;
  let baselineMean: number | null = null;

  if (options.strategy === "auto") {
    if (options.measureBaseline) {
      const probe = await probeMetricVariance(
        options.measureBaseline,
        options.varianceThreshold ?? PAIRED_ABBA_VARIANCE_THRESHOLD,
      );
      chosenStrategy = probe.recommended_strategy;
      probedVariance = probe.relative_variance;
      baselineMean = probe.mean;
    } else {
      chosenStrategy = "single_shot";
    }
  } else {
    chosenStrategy = options.strategy;
  }

  let value: number;
  let abbaDetail: PairedAbbaResult | null = null;

  if (chosenStrategy === "paired_abba") {
    if (!options.measureBaseline) {
      throw new Error("paired_abba strategy requires measureBaseline");
    }
    abbaDetail = await runPairedAbbaLeaf({
      measureBaseline: options.measureBaseline,
      measureCandidate: options.measureCandidate,
      higherIsBetter: options.higherIsBetter,
      rounds: options.abbaRounds ?? 1,
    });
    value = abbaDetail.mean_b;
    baselineMean = abbaDetail.mean_a;
    probedVariance =
      probedVariance === null
        ? abbaDetail.pooled_relative_variance
        : Math.max(probedVariance, abbaDetail.pooled_relative_variance);
  } else {
    value = await options.measureCandidate();
    if (!Number.isFinite(value)) {
      throw new Error("single_shot metric leaf returned a non-finite value");
    }
  }

  if (options.sealedHoldout) {
    const post = verifyOutOfTreeSealedHoldout(
      options.sealedHoldout.manifest,
      options.sealedHoldout.solverWritableRoot,
    );
    if (!post.ok) {
      throw new Error(
        `Post-execution sealed holdout integrity check failed: ${post.violations.join("; ")}`,
      );
    }
  }

  return {
    value,
    baseline_value: baselineMean,
    runner_strategy: chosenStrategy,
    relative_variance: probedVariance,
    seal_verified: Boolean(options.sealedHoldout),
    abba_detail: abbaDetail,
  };
}
