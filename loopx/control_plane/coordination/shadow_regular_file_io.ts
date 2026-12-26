/** Fail-closed regular-file readers for coordination shadow management and outbox artifacts.
 * Rejects live/dangling symlinks, non-regular files, hard links, inode swaps, and oversized inputs. */
import { createHash } from "node:crypto";
import { constants, type Stats } from "node:fs";
import { lstat, open, type FileHandle } from "node:fs/promises";
import { COORDINATION_STATE_CONTRACT } from "./coordination_state_contract.generated.ts";

export const SHADOW_MAX_ARTIFACT_BYTES = COORDINATION_STATE_CONTRACT.source_transfer_limits.max_bytes;
export const SHADOW_MAX_STORE_DOCUMENT_BYTES = 256 * 1024 * 1024;

const READ_CHUNK_BYTES = 64 * 1024;
const NOFOLLOW_NONBLOCK_FLAGS =
  constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);

export class ShadowRegularFileError extends Error {
  readonly kind: string;

  constructor(kind: string, message: string) {
    super(message);
    this.name = "ShadowRegularFileError";
    this.kind = kind;
  }
}

export interface ReadExclusiveRegularFileOptions {
  maxBytes?: number;
  optional?: boolean;
  allowHardLinks?: boolean;
}

function errnoCode(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

function validateStats(stats: Stats, maxBytes: number, allowHardLinks: boolean, path: string): void {
  if (stats.isSymbolicLink()) {
    throw new ShadowRegularFileError("symlink", `refusing symbolic link at ${path}`);
  }
  if (!stats.isFile()) {
    throw new ShadowRegularFileError("not_regular", `refusing non-regular file at ${path}`);
  }
  if (!allowHardLinks && process.platform !== "win32" && stats.nlink > 1) {
    throw new ShadowRegularFileError("hard_link", `refusing hard-linked file at ${path}`);
  }
  if (stats.size > maxBytes) {
    throw new ShadowRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
  }
}

async function openExclusiveRegularFile(
  path: string,
  maxBytes: number,
  optional: boolean,
  allowHardLinks: boolean,
): Promise<{ handle: FileHandle; before: Stats } | null> {
  let before: Stats;
  try {
    before = await lstat(path);
  } catch (error) {
    if (optional && errnoCode(error) === "ENOENT") return null;
    throw error;
  }
  validateStats(before, maxBytes, allowHardLinks, path);

  let handle: FileHandle;
  try {
    handle = await open(path, NOFOLLOW_NONBLOCK_FLAGS);
  } catch (error) {
    const code = errnoCode(error);
    if (code === "ELOOP") {
      throw new ShadowRegularFileError("symlink", `refusing symbolic link at ${path}`);
    }
    if (code === "EISDIR") {
      throw new ShadowRegularFileError("not_regular", `refusing non-regular file at ${path}`);
    }
    if (optional && code === "ENOENT") return null;
    throw error;
  }

  try {
    const opened = await handle.stat();
    validateStats(opened, maxBytes, allowHardLinks, path);
    if (opened.dev !== before.dev || opened.ino !== before.ino) {
      throw new ShadowRegularFileError("changed", `file changed before open at ${path}`);
    }
    return { handle, before };
  } catch (error) {
    await handle.close();
    throw error;
  }
}

export async function readExclusiveRegularFile(
  path: string,
  options: ReadExclusiveRegularFileOptions = {},
): Promise<Buffer | null> {
  const maxBytes = options.maxBytes ?? SHADOW_MAX_ARTIFACT_BYTES;
  const optional = options.optional ?? false;
  const allowHardLinks = options.allowHardLinks ?? false;
  const opened = await openExclusiveRegularFile(path, maxBytes, optional, allowHardLinks);
  if (opened === null) return null;

  const { handle } = opened;
  try {
    const chunks: Buffer[] = [];
    let total = 0;
    for (;;) {
      const remaining = maxBytes - total;
      const chunk = Buffer.allocUnsafe(Math.min(READ_CHUNK_BYTES, remaining + 1));
      const { bytesRead } = await handle.read(chunk, 0, chunk.length, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) {
        throw new ShadowRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      chunks.push(bytesRead === chunk.length ? chunk : chunk.subarray(0, bytesRead));
    }
    const after = await handle.stat();
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ShadowRegularFileError("changed", `file changed during read at ${path}`);
    }
    return chunks.length === 1 ? chunks[0]! : Buffer.concat(chunks, total);
  } finally {
    await handle.close();
  }
}

export async function readExclusiveRegularText(
  path: string,
  options: ReadExclusiveRegularFileOptions = {},
): Promise<string | null> {
  const bytes = await readExclusiveRegularFile(path, options);
  if (bytes === null) return null;
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

export async function hashExclusiveRegularFile(
  path: string,
  options: ReadExclusiveRegularFileOptions = {},
): Promise<{ size: number; sha256: string } | null> {
  const maxBytes = options.maxBytes ?? SHADOW_MAX_STORE_DOCUMENT_BYTES;
  const optional = options.optional ?? false;
  const allowHardLinks = options.allowHardLinks ?? false;
  const opened = await openExclusiveRegularFile(path, maxBytes, optional, allowHardLinks);
  if (opened === null) return null;

  const { handle } = opened;
  try {
    const hash = createHash("sha256");
    const buffer = Buffer.allocUnsafe(READ_CHUNK_BYTES);
    let total = 0;
    for (;;) {
      const remaining = maxBytes - total;
      const toRead = Math.min(buffer.length, remaining + 1);
      const { bytesRead } = await handle.read(buffer, 0, toRead, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) {
        throw new ShadowRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      hash.update(bytesRead === buffer.length ? buffer : buffer.subarray(0, bytesRead));
    }
    const after = await handle.stat();
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ShadowRegularFileError("changed", `file changed during hash at ${path}`);
    }
    return { size: total, sha256: `sha256:${hash.digest("hex")}` };
  } finally {
    await handle.close();
  }
}
