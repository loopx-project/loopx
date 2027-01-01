/**
 * Domain-neutral Turn-0 Out-of-Tree Read-Only Holdout Seal (`out_of_tree_seal`).
 *
 * Isolates evaluation holdout fixtures outside a solver's writable workspace using
 * POSIX hardlinks (`fs.linkSync` / `os.link`) when source files are already read-only
 * or independent read-only inodes (`copyFileSync` + `0o444`) when source files are
 * writable—guaranteeing caller source file permissions are never mutated on success
 * or staging failure.
 *
 * Pre- and post-execution verification detects missing files, injected extra files,
 * symlink swaps, permission escalation, content tampering, manifest drift, and
 * workspace-boundary overlap.
 */

import { createHash, randomUUID } from "node:crypto";
import {
  chmodSync,
  copyFileSync,
  existsSync,
  linkSync,
  lstatSync,
  mkdirSync,
  readdirSync,
  realpathSync,
  renameSync,
  rmSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from "node:fs";
import path from "node:path";
import {
  ControlPlaneRegularFileError,
  readExclusiveRegularFileSync,
} from "../control_plane_regular_file_io.ts";

export const OUT_OF_TREE_SEAL_SCHEMA_VERSION = "loopx_out_of_tree_seal_v1" as const;

export const SEAL_LINK_MODES = ["hardlink_or_copy", "hardlink_strict"] as const;
export type SealLinkMode = (typeof SEAL_LINK_MODES)[number];

export const SEAL_LINK_STRATEGIES = ["hardlink", "isolated_copy"] as const;
export type SealLinkStrategy = (typeof SEAL_LINK_STRATEGIES)[number];

export interface SealedFileEntry {
  readonly relative_path: string;
  readonly sha256: string;
  readonly size_bytes: number;
  readonly inode: number;
  readonly link_strategy: SealLinkStrategy;
}

export interface OutOfTreeSealManifest {
  readonly schema_version: typeof OUT_OF_TREE_SEAL_SCHEMA_VERSION;
  readonly seal_id: string;
  readonly seal_digest: string;
  readonly sealed_root: string;
  readonly files: readonly SealedFileEntry[];
}

export interface FreezeOutOfTreeSealOptions {
  readonly sealId: string;
  /** Source directory containing the holdout files to freeze. */
  readonly sourceRoot: string;
  /** Explicit relative file paths under `sourceRoot` to seal (1..512). */
  readonly relativePaths: readonly string[];
  /** Out-of-tree parent directory where `<sealId>` will be atomically published. */
  readonly sealDestinationRoot: string;
  /** Solver's writable workspace root; any containment overlap is refused fail-closed. */
  readonly solverWritableRoot: string;
  /**
   * - `hardlink_or_copy` (default): uses zero-copy `os.link` for already read-only sources
   *   and falls back to an independent `0o444` inode copy for writable sources or cross-device
   *   mounts so original source permissions are never mutated.
   * - `hardlink_strict`: requires `os.link` and fails closed if any source file is writable
   *   or resides on a different filesystem.
   */
  readonly linkMode?: SealLinkMode;
}

export interface VerifyOutOfTreeSealOptions {
  readonly solverWritableRoot?: string;
}

export interface VerifyOutOfTreeSealResult {
  readonly ok: boolean;
  readonly seal_digest: string;
  readonly checked_file_count: number;
  readonly violations: readonly string[];
}

const SEAL_MANIFEST_FILENAME = ".seal_manifest.json";
const SAFE_SEAL_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/;

function sha256Hex(bytes: Uint8Array | string): string {
  return createHash("sha256").update(bytes).digest("hex");
}

function normalizeSafeRelPath(relPath: string): string {
  const normalized = relPath.replace(/\\/g, "/").trim();
  if (
    !normalized ||
    normalized.startsWith("/") ||
    normalized.includes("\0") ||
    normalized === SEAL_MANIFEST_FILENAME ||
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

function assertNoSymlinkChain(rootDir: string, relPath: string): string {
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

function computeSealDigest(
  sealId: string,
  files: readonly Pick<SealedFileEntry, "relative_path" | "sha256" | "size_bytes">[],
): string {
  const canonicalPayload = JSON.stringify({
    schema_version: OUT_OF_TREE_SEAL_SCHEMA_VERSION,
    seal_id: sealId,
    files: files.map((entry) => ({
      relative_path: entry.relative_path,
      sha256: entry.sha256,
      size_bytes: entry.size_bytes,
    })),
  });
  return `sha256:${sha256Hex(canonicalPayload)}`;
}

function isWritableMode(mode: number): boolean {
  return (mode & 0o222) !== 0;
}

function removeDirectoryTreeWithoutMutatingHardlinks(rootDir: string): void {
  if (!existsSync(rootDir)) return;
  const walkAndUnlink = (dir: string): void => {
    try {
      chmodSync(dir, 0o755);
    } catch {
      // Best-effort unlock for teardown.
    }
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const fullPath = path.join(dir, entry.name);
      const st = lstatSync(fullPath);
      if (st.isDirectory() && !st.isSymbolicLink()) {
        walkAndUnlink(fullPath);
      } else {
        // Unlink directory entry directly without chmodding file inodes (preserves hardlinked sources).
        unlinkSync(fullPath);
      }
    }
  };
  walkAndUnlink(rootDir);
  rmSync(rootDir, { recursive: true, force: true });
}

/**
 * Atomically freezes explicit holdout files outside `solverWritableRoot` and returns
 * a content-addressed manifest for pre- and post-execution verification.
 */
export function freezeOutOfTreeSeal(options: FreezeOutOfTreeSealOptions): OutOfTreeSealManifest {
  if (!SAFE_SEAL_ID_RE.test(options.sealId)) {
    throw new Error("sealId must be a safe opaque identifier (1..128 chars)");
  }
  if (options.relativePaths.length === 0 || options.relativePaths.length > 512) {
    throw new Error("relativePaths must contain 1..512 explicit holdout files");
  }
  const linkMode: SealLinkMode = options.linkMode ?? "hardlink_or_copy";
  if (!SEAL_LINK_MODES.includes(linkMode)) {
    throw new Error(`Unsupported linkMode '${String(linkMode)}'`);
  }

  const normalizedPaths = options.relativePaths.map(normalizeSafeRelPath);
  const sortedRelPaths = [...new Set(normalizedPaths)].sort();
  if (sortedRelPaths.length !== normalizedPaths.length) {
    throw new Error("relativePaths contains duplicate holdout file paths");
  }

  const sourceRoot = realpathSync(options.sourceRoot);
  const solverRoot = realpathSync(options.solverWritableRoot);
  mkdirSync(options.sealDestinationRoot, { recursive: true });
  const destParent = realpathSync(options.sealDestinationRoot);
  const sealedRoot = path.join(destParent, options.sealId);

  if (pathsOverlap(sealedRoot, solverRoot)) {
    throw new Error(
      "Out-of-tree seal destination must reside strictly outside the solver writable workspace",
    );
  }
  if (existsSync(sealedRoot)) {
    throw new Error(`Sealed holdout '${options.sealId}' already exists and is immutable`);
  }

  const stagingRoot = path.join(
    destParent,
    `.${options.sealId}.staging-${process.pid}-${randomUUID().slice(0, 8)}`,
  );
  mkdirSync(stagingRoot, { recursive: true, mode: 0o755 });
  const stagingDirs = new Set<string>([stagingRoot]);

  try {
    const entries: SealedFileEntry[] = [];
    for (const relPath of sortedRelPaths) {
      const srcFile = assertNoSymlinkChain(sourceRoot, relPath);
      const srcStat = statSync(srcFile);
      if (!srcStat.isFile()) {
        throw new Error(`Holdout source '${relPath}' must be a regular file`);
      }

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

      const sourceReadOnly = !isWritableMode(srcStat.mode);
      let linkStrategy: SealLinkStrategy;
      if (sourceReadOnly) {
        try {
          linkSync(srcFile, dstFile);
          linkStrategy = "hardlink";
        } catch (err) {
          const code = (err as NodeJS.ErrnoException | undefined)?.code;
          if (code === "EXDEV" && linkMode === "hardlink_or_copy") {
            copyFileSync(srcFile, dstFile);
            chmodSync(dstFile, 0o444);
            linkStrategy = "isolated_copy";
          } else {
            throw err;
          }
        }
      } else {
        if (linkMode === "hardlink_strict") {
          throw new Error(
            `source_file_must_be_readonly_for_hardlink: '${relPath}' has writable mode; lock source to read-only or use hardlink_or_copy`,
          );
        }
        // Copy to an independent inode before locking 0o444 so the caller's source inode mode is never mutated.
        copyFileSync(srcFile, dstFile);
        chmodSync(dstFile, 0o444);
        linkStrategy = "isolated_copy";
      }

      const dstStat = lstatSync(dstFile);
      if (dstStat.isSymbolicLink() || !dstStat.isFile()) {
        throw new Error(`Sealed holdout file '${relPath}' failed post-seal verification`);
      }
      if (isWritableMode(dstStat.mode)) {
        throw new Error(`Sealed holdout file '${relPath}' is still writable after sealing`);
      }
      const bytes = readExclusiveRegularFileSync(dstFile, {
        allowHardLinks: linkStrategy === "hardlink",
        maxBytes: 256 * 1024 * 1024,
      });
      entries.push({
        relative_path: relPath,
        sha256: sha256Hex(bytes),
        size_bytes: dstStat.size,
        inode: Number(dstStat.ino),
        link_strategy: linkStrategy,
      });
    }

    const sealDigest = computeSealDigest(options.sealId, entries);
    const manifest: OutOfTreeSealManifest = {
      schema_version: OUT_OF_TREE_SEAL_SCHEMA_VERSION,
      seal_id: options.sealId,
      seal_digest: sealDigest,
      sealed_root: sealedRoot,
      files: entries,
    };
    const stagingManifestPath = path.join(stagingRoot, SEAL_MANIFEST_FILENAME);
    writeFileSync(stagingManifestPath, `${JSON.stringify(manifest, null, 2)}\n`, { mode: 0o444 });
    chmodSync(stagingManifestPath, 0o444);

    if (existsSync(sealedRoot)) {
      throw new Error(`Sealed holdout '${options.sealId}' already exists and is immutable`);
    }
    renameSync(stagingRoot, sealedRoot);

    const publishedDirs = [...stagingDirs]
      .map((dir) => (dir === stagingRoot ? sealedRoot : path.join(sealedRoot, path.relative(stagingRoot, dir))))
      .sort((a, b) => b.length - a.length);
    for (const dir of publishedDirs) {
      chmodSync(dir, 0o555);
    }

    return manifest;
  } catch (err) {
    try {
      removeDirectoryTreeWithoutMutatingHardlinks(stagingRoot);
    } catch {
      // Preserve original error if staging teardown fails.
    }
    throw err;
  }
}

/**
 * Verifies that an out-of-tree seal remains intact, read-only, free of symlinks and
 * injected files, byte-identical to its Turn-0 SHA-256 manifest, and strictly outside
 * the solver's writable workspace.
 */
export function verifyOutOfTreeSeal(
  manifest: OutOfTreeSealManifest,
  options: VerifyOutOfTreeSealOptions = {},
): VerifyOutOfTreeSealResult {
  const violations: string[] = [];

  if (manifest.schema_version !== OUT_OF_TREE_SEAL_SCHEMA_VERSION) {
    violations.push(`Unsupported seal schema_version '${String(manifest.schema_version)}'`);
  }
  const expectedDigest = computeSealDigest(manifest.seal_id, manifest.files);
  if (manifest.seal_digest !== expectedDigest) {
    violations.push("Manifest seal_digest does not match canonical file digest list");
  }
  let rootLstat;
  try {
    rootLstat = lstatSync(manifest.sealed_root);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      return {
        ok: false,
        seal_digest: manifest.seal_digest,
        checked_file_count: 0,
        violations: [...violations, "Sealed holdout root directory is missing"],
      };
    }
    throw error;
  }
  if (rootLstat.isSymbolicLink() || !rootLstat.isDirectory()) {
    return {
      ok: false,
      seal_digest: manifest.seal_digest,
      checked_file_count: 0,
      violations: [...violations, "Sealed holdout root must be a real directory, not a symlink"],
    };
  }
  const realSealedRoot = realpathSync(manifest.sealed_root);
  if (options.solverWritableRoot) {
    const realSolverRoot = realpathSync(options.solverWritableRoot);
    if (pathsOverlap(realSealedRoot, realSolverRoot)) {
      violations.push("Sealed holdout overlaps solverWritableRoot");
    }
  }
  if (isWritableMode(rootLstat.mode)) {
    violations.push("Sealed holdout root directory has writable permission bits");
  }

  // Inspect on-disk .seal_manifest.json for tampering.
  const manifestPath = path.join(realSealedRoot, SEAL_MANIFEST_FILENAME);
  let mStat = null;
  try {
    mStat = lstatSync(manifestPath);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") {
      violations.push("On-disk .seal_manifest.json is missing");
    } else {
      violations.push("On-disk .seal_manifest.json is unreadable");
    }
  }
  if (mStat !== null) {
    if (mStat.isSymbolicLink() || !mStat.isFile()) {
      violations.push("On-disk .seal_manifest.json is not a regular file");
    } else if (process.platform !== "win32" && mStat.nlink > 1) {
      violations.push("On-disk .seal_manifest.json must not be hard-linked");
    } else {
      if (isWritableMode(mStat.mode)) {
        violations.push("On-disk .seal_manifest.json has writable permission bits");
      }
      try {
        const manifestBytes = readExclusiveRegularFileSync(manifestPath, {
          allowHardLinks: false,
          maxBytes: 16 * 1024 * 1024,
        });
        const diskManifest = JSON.parse(
          new TextDecoder("utf-8", { fatal: true }).decode(manifestBytes),
        ) as Partial<OutOfTreeSealManifest>;
        if (diskManifest.seal_digest !== manifest.seal_digest || diskManifest.seal_id !== manifest.seal_id) {
          violations.push("On-disk .seal_manifest.json digest or seal_id differs from expected manifest");
        }
      } catch {
        violations.push("On-disk .seal_manifest.json is unreadable or invalid JSON");
      }
    }
  }

  // Walk entire sealed directory tree to detect injected extra files, symlinks, or writable subdirs.
  const expectedFiles = new Map(manifest.files.map((entry) => [entry.relative_path, entry] as const));
  const expectedDirs = new Set<string>([""]);
  for (const relPath of expectedFiles.keys()) {
    const segments = relPath.split("/");
    for (let i = 1; i < segments.length; i++) {
      expectedDirs.add(segments.slice(0, i).join("/"));
    }
  }

  const seenFiles = new Set<string>();
  const walkSealed = (absDir: string, relPrefix: string): void => {
    for (const entry of readdirSync(absDir, { withFileTypes: true })) {
      const rel = relPrefix ? `${relPrefix}/${entry.name}` : entry.name;
      const fullPath = path.join(absDir, entry.name);
      const st = lstatSync(fullPath);
      if (st.isSymbolicLink()) {
        violations.push(`Unexpected symbolic link inside sealed holdout: '${rel}'`);
        continue;
      }
      if (st.isDirectory()) {
        if (!expectedDirs.has(rel)) {
          violations.push(`Unexpected subdirectory inside sealed holdout: '${rel}'`);
        }
        if (isWritableMode(st.mode)) {
          violations.push(`Sealed subdirectory '${rel}' has writable permission bits`);
        }
        walkSealed(fullPath, rel);
        continue;
      }
      if (rel === SEAL_MANIFEST_FILENAME) {
        continue;
      }
      if (!expectedFiles.has(rel)) {
        violations.push(`Unexpected injected file inside sealed holdout: '${rel}'`);
        continue;
      }
      seenFiles.add(rel);
      const expected = expectedFiles.get(rel)!;
      if (!st.isFile()) {
        violations.push(`Sealed file '${rel}' is not a regular file`);
        continue;
      }
      if (expected.link_strategy === "isolated_copy" && process.platform !== "win32" && st.nlink > 1) {
        violations.push(`Sealed isolated_copy file '${rel}' has unexpected hard link count (${st.nlink})`);
      }
      if (isWritableMode(st.mode)) {
        violations.push(`Sealed file '${rel}' has writable permission bits`);
      }
      if (st.size !== expected.size_bytes) {
        violations.push(`Sealed file '${rel}' size mismatch (${st.size} != ${expected.size_bytes})`);
      }
      try {
        const bytes = readExclusiveRegularFileSync(fullPath, {
          allowHardLinks: expected.link_strategy === "hardlink",
          maxBytes: Math.max(expected.size_bytes, 256 * 1024 * 1024),
        });
        const actualHash = sha256Hex(bytes);
        if (actualHash !== expected.sha256) {
          violations.push(`Sealed file '${rel}' SHA-256 content mismatch`);
        }
      } catch (error) {
        if (error instanceof ControlPlaneRegularFileError) {
          violations.push(`Sealed file '${rel}' failed safe regular-file verification (${error.kind})`);
        } else {
          violations.push(`Sealed file '${rel}' is unreadable`);
        }
      }
    }
  };
  walkSealed(realSealedRoot, "");

  for (const relPath of expectedFiles.keys()) {
    if (!seenFiles.has(relPath)) {
      violations.push(`Sealed file '${relPath}' is missing`);
    }
  }

  return {
    ok: violations.length === 0,
    seal_digest: manifest.seal_digest,
    checked_file_count: seenFiles.size,
    violations,
  };
}

/**
 * Safely tears down a disposable sealed directory without mutating the permissions
 * of any hardlinked read-only source files.
 */
export function releaseOutOfTreeSeal(sealedRoot: string): void {
  removeDirectoryTreeWithoutMutatingHardlinks(sealedRoot);
}
