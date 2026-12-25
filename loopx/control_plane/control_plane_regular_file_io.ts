/** Fail-closed async and sync regular-file readers for control-plane recovery,
 * backup, locator retirement, capability memory, and holdout seal verification. */
import {
  closeSync,
  constants,
  fstatSync,
  lstatSync,
  openSync,
  readSync,
  type Stats,
} from "node:fs";
import { lstat, open, type FileHandle } from "node:fs/promises";

export const CONTROL_PLANE_DEFAULT_MAX_FILE_BYTES = 16 * 1024 * 1024;

const READ_CHUNK_BYTES = 64 * 1024;
const NOFOLLOW_NONBLOCK_FLAGS =
  constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0) | (constants.O_NONBLOCK ?? 0);

export class ControlPlaneRegularFileError extends Error {
  readonly kind: string;

  constructor(kind: string, message: string) {
    super(message);
    this.name = "ControlPlaneRegularFileError";
    this.kind = kind;
  }
}

export interface ControlPlaneRegularFileOptions {
  maxBytes?: number;
  optional?: boolean;
  allowHardLinks?: boolean;
}

function errnoCode(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

function validateStats(
  stats: Stats,
  maxBytes: number,
  allowHardLinks: boolean,
  path: string,
): void {
  if (stats.isSymbolicLink()) {
    throw new ControlPlaneRegularFileError("symlink", `refusing symbolic link at ${path}`);
  }
  if (!stats.isFile()) {
    throw new ControlPlaneRegularFileError("not_regular", `refusing non-regular file at ${path}`);
  }
  if (!allowHardLinks && process.platform !== "win32" && stats.nlink > 1) {
    throw new ControlPlaneRegularFileError("hard_link", `refusing hard-linked file at ${path}`);
  }
  if (stats.size > maxBytes) {
    throw new ControlPlaneRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
  }
}

export async function readExclusiveRegularFile(
  path: string,
  options: ControlPlaneRegularFileOptions = {},
): Promise<Buffer | null> {
  const maxBytes = options.maxBytes ?? CONTROL_PLANE_DEFAULT_MAX_FILE_BYTES;
  const optional = options.optional ?? false;
  const allowHardLinks = options.allowHardLinks ?? false;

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
      throw new ControlPlaneRegularFileError("symlink", `refusing symbolic link at ${path}`);
    }
    if (code === "EISDIR") {
      throw new ControlPlaneRegularFileError("not_regular", `refusing non-regular file at ${path}`);
    }
    if (optional && code === "ENOENT") return null;
    throw error;
  }

  try {
    const opened = await handle.stat();
    validateStats(opened, maxBytes, allowHardLinks, path);
    if (opened.dev !== before.dev || opened.ino !== before.ino) {
      throw new ControlPlaneRegularFileError("changed", `file changed before open at ${path}`);
    }
    const chunks: Buffer[] = [];
    let total = 0;
    for (;;) {
      const remaining = maxBytes - total;
      const chunk = Buffer.allocUnsafe(Math.min(READ_CHUNK_BYTES, remaining + 1));
      const { bytesRead } = await handle.read(chunk, 0, chunk.length, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) {
        throw new ControlPlaneRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      chunks.push(bytesRead === chunk.length ? chunk : chunk.subarray(0, bytesRead));
    }
    const after = await handle.stat();
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ControlPlaneRegularFileError("changed", `file changed during read at ${path}`);
    }
    return chunks.length === 1 ? chunks[0]! : Buffer.concat(chunks, total);
  } finally {
    await handle.close();
  }
}

export async function readExclusiveRegularText(
  path: string,
  options: ControlPlaneRegularFileOptions = {},
): Promise<string | null> {
  const bytes = await readExclusiveRegularFile(path, options);
  if (bytes === null) return null;
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

export function readExclusiveRegularFileSync(
  path: string,
  options: Omit<ControlPlaneRegularFileOptions, "optional"> = {},
): Buffer {
  const maxBytes = options.maxBytes ?? CONTROL_PLANE_DEFAULT_MAX_FILE_BYTES;
  const allowHardLinks = options.allowHardLinks ?? false;
  const before = lstatSync(path);
  validateStats(before, maxBytes, allowHardLinks, path);

  let fd: number;
  try {
    fd = openSync(path, NOFOLLOW_NONBLOCK_FLAGS);
  } catch (error) {
    const code = errnoCode(error);
    if (code === "ELOOP") {
      throw new ControlPlaneRegularFileError("symlink", `refusing symbolic link at ${path}`);
    }
    if (code === "EISDIR") {
      throw new ControlPlaneRegularFileError("not_regular", `refusing non-regular file at ${path}`);
    }
    throw error;
  }

  try {
    const opened = fstatSync(fd);
    validateStats(opened, maxBytes, allowHardLinks, path);
    if (opened.dev !== before.dev || opened.ino !== before.ino) {
      throw new ControlPlaneRegularFileError("changed", `file changed before open at ${path}`);
    }
    const chunks: Buffer[] = [];
    let total = 0;
    for (;;) {
      const remaining = maxBytes - total;
      const chunk = Buffer.allocUnsafe(Math.min(READ_CHUNK_BYTES, remaining + 1));
      const bytesRead = readSync(fd, chunk, 0, chunk.length, null);
      if (bytesRead === 0) break;
      total += bytesRead;
      if (total > maxBytes) {
        throw new ControlPlaneRegularFileError("too_large", `file exceeds ${maxBytes}-byte limit at ${path}`);
      }
      chunks.push(bytesRead === chunk.length ? chunk : chunk.subarray(0, bytesRead));
    }
    const after = fstatSync(fd);
    validateStats(after, maxBytes, allowHardLinks, path);
    if (after.size !== total) {
      throw new ControlPlaneRegularFileError("changed", `file changed during read at ${path}`);
    }
    return chunks.length === 1 ? chunks[0]! : Buffer.concat(chunks, total);
  } finally {
    closeSync(fd);
  }
}
