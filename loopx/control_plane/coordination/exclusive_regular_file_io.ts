/**
 * Exclusive regular-file inspection and O_NOFOLLOW read helpers shared by
 * local coordination authority stores, provider selectors, and writer fences.
 */
import { constants, type Stats } from "node:fs";
import { type FileHandle, lstat, open } from "node:fs/promises";

function nodeErrorCode(error: unknown): string | undefined {
  return error instanceof Error && "code" in error && typeof error.code === "string"
    ? error.code
    : undefined;
}

function assertExclusiveRegularStats(
  info: Stats,
  label: string,
  expected: Stats | null = null,
): void {
  if (info.isSymbolicLink()) {
    throw new Error(`${label} must not be a symbolic link`);
  }
  if (info.isDirectory()) {
    throw Object.assign(
      new Error(`EISDIR: illegal operation on a directory, read`),
      { code: "EISDIR", syscall: "read" },
    );
  }
  if (!info.isFile()) {
    throw new Error(`${label} must be an exclusive regular file`);
  }
  if (info.nlink !== 1) {
    throw new Error(`${label} must not be a hard link`);
  }
  if (
    expected !== null &&
    (expected.dev !== 0 || expected.ino !== 0) &&
    (info.dev !== 0 || info.ino !== 0) &&
    (info.dev !== expected.dev || info.ino !== expected.ino)
  ) {
    throw new Error(`${label} changed before it was opened`);
  }
}

/**
 * Inspect `path` via `lstat` without following symbolic links.
 * Returns `null` only when `path` is genuinely absent (`ENOENT`).
 * Rejects live symlinks, dangling symlinks, hard links, directories, and
 * non-regular files fail-closed.
 */
export async function inspectExclusiveRegularFile(
  path: string,
  label: string,
): Promise<Stats | null> {
  let info: Stats;
  try {
    info = await lstat(path);
  } catch (error) {
    if (nodeErrorCode(error) === "ENOENT") return null;
    throw error;
  }
  assertExclusiveRegularStats(info, label);
  return info;
}

/**
 * Read an exclusive regular file with `O_NOFOLLOW` and `fstat` identity
 * verification, returning `null` only when the path is genuinely absent.
 * When `maxBytes` is supplied, fails closed before buffering unbounded bytes.
 */
export async function readExclusiveRegularBytes(
  path: string,
  options: { label: string; maxBytes?: number },
): Promise<Buffer | null> {
  const { label, maxBytes } = options;
  const expected = await inspectExclusiveRegularFile(path, label);
  if (expected === null) return null;
  if (maxBytes !== undefined && expected.size > maxBytes) {
    throw new Error(`${label} exceeds maximum size (${maxBytes} bytes)`);
  }
  let handle: FileHandle;
  try {
    handle = await open(path, constants.O_RDONLY | (constants.O_NOFOLLOW ?? 0));
  } catch (error) {
    const code = nodeErrorCode(error);
    if (code === "ENOENT") return null;
    if (code === "ELOOP") {
      throw new Error(`${label} must not be a symbolic link`);
    }
    throw error;
  }
  try {
    const opened = await handle.stat();
    assertExclusiveRegularStats(opened, label, expected);
    if (maxBytes !== undefined) {
      if (opened.size > maxBytes) {
        throw new Error(`${label} exceeds maximum size (${maxBytes} bytes)`);
      }
      const buffer = Buffer.allocUnsafe(maxBytes + 1);
      let total = 0;
      while (total < buffer.length) {
        const { bytesRead } = await handle.read(buffer, total, buffer.length - total, total);
        if (bytesRead === 0) break;
        total += bytesRead;
      }
      if (total > maxBytes) {
        throw new Error(`${label} exceeds maximum size (${maxBytes} bytes)`);
      }
      return buffer.subarray(0, total);
    }
    return await handle.readFile();
  } finally {
    await handle.close().catch(() => {});
  }
}

export async function readExclusiveRegularUtf8(
  path: string,
  options: { label: string; maxBytes?: number },
): Promise<string | null> {
  const bytes = await readExclusiveRegularBytes(path, options);
  return bytes === null ? null : bytes.toString("utf8");
}
