/** Fail-closed regular-file readers and streaming hashers for coordination archive,
 * migration, restore, cold-source, and remote-inspection artifacts. */
import { createHash } from "node:crypto";
import { constants, type Stats } from "node:fs";
import { lstat, open, type FileHandle } from "node:fs/promises";
import { COORDINATION_STATE_CONTRACT } from "./coordination_state_contract.generated.ts";

export const ARCHIVE_MAX_METADATA_BYTES = 64 * 1024;
export const ARCHIVE_MAX_ARTIFACT_BYTES = COORDINATION_STATE_CONTRACT.source_transfer_limits.max_bytes;
export const ARCHIVE_MAX_STORE_DOCUMENT_BYTES = 256 * 1024 * 1024;

const READ_CHUNK_BYTES = 64 * 1024;
const NOFOLLOW_NONBLOCK_FLAGS =
  constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);

export class ArchiveRegularFileError extends Error {
  readonly kind: string;

  constructor(kind: string, message: string) {
    super(message);
    this.name = "ArchiveRegularFileError";
    this.kind = kind;
  }
}

export interface ReadExclusiveRegularFileOptions {
  maxBytes?: number;
  optional?: boolean;
  allowHardLinks?: boolean;
}

export interface HashExclusiveRegularFileOptions {
  /** Pass null to stream arbitrarily large verified backup archives without a fixed byte ceiling. */
  maxBytes?: number | null;
  optional?: boolean;
  allowHardLinks?: boolean;
}

function errnoCode(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

function validateStats(
  stats: Stats,
  maxBytes: number | null,
  allowHardLinks: boolean,
  path: string,
): void {
  if (stats.isSymbolicLink()) {
    throw new ArchiveRegularFileError("symlink", `refusing symbolic link at ${path}`);
  }
  if (!stats.isFile()) {
    throw new ArchiveRegularFileError("not_regular", `refusing non-regular file at ${path}`);
  }
  if (!allowHardLinks && process.platform !== "win32" && stats.nlink > 1) {
    throw new ArchiveRegularFileError("hard_link", `refusing hard-linked file at ${path}`);
  }
  if (maxBytes !== null && stats.size > maxBytes) {
    throw new ArchiveRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
  }
}

async function openExclusiveRegularFile(
  path: string,
  maxBytes: number | null,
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
      throw new ArchiveRegularFileError("symlink", `refusing symbolic link at ${path}`);
    }
    if (code === "EISDIR") {
      throw new ArchiveRegularFileError("not_regular", `refusing non-regular file at ${path}`);
    }
    if (optional && code === "ENOENT") return null;
    throw error;
  }

  try {
    const opened = await handle.stat();
    validateStats(opened, maxBytes, allowHardLinks, path);
    if (opened.dev !== before.dev || opened.ino !== before.ino) {
      throw new ArchiveRegularFileError("changed", `file changed before open at ${path}`);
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
  const maxBytes = options.maxBytes ?? ARCHIVE_MAX_ARTIFACT_BYTES;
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
        throw new ArchiveRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      chunks.push(bytesRead === chunk.length ? chunk : chunk.subarray(0, bytesRead));
    }
    const after = await handle.stat();
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ArchiveRegularFileError("changed", `file changed during read at ${path}`);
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
  options: HashExclusiveRegularFileOptions = {},
): Promise<{ size: number; sha256Hex: string } | null> {
  const maxBytes = options.maxBytes === undefined ? ARCHIVE_MAX_STORE_DOCUMENT_BYTES : options.maxBytes;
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
      const toRead = maxBytes === null ? buffer.length : Math.min(buffer.length, maxBytes - total + 1);
      const { bytesRead } = await handle.read(buffer, 0, toRead, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (maxBytes !== null && total > maxBytes) {
        throw new ArchiveRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      hash.update(bytesRead === buffer.length ? buffer : buffer.subarray(0, bytesRead));
    }
    const after = await handle.stat();
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ArchiveRegularFileError("changed", `file changed during hash at ${path}`);
    }
    return { size: total, sha256Hex: hash.digest("hex") };
  } finally {
    await handle.close();
  }
}
