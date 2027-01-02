/**
 * Fail-closed regular-file I/O helpers local to control_plane/verify_tree.
 *
 * Rejects symlinks (including dangling symlinks), FIFOs/non-regular files,
 * hard links (when requested), TOCTOU inode swaps, and oversized reads without
 * blocking on named pipes.
 */
import {
  closeSync,
  constants as fsConstants,
  fstatSync,
  lstatSync,
  openSync,
  readSync,
  writeSync,
  type Stats,
} from "node:fs";

export class VerifyTreeUnsafeFileError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "VerifyTreeUnsafeFileError";
    this.code = code;
  }
}

function errnoCode(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

/**
 * Return true for any existing directory entry, including dangling symlinks.
 */
export function pathPresentSync(filePath: string): boolean {
  try {
    lstatSync(filePath);
    return true;
  } catch (error) {
    const code = errnoCode(error);
    if (code === "ENOENT" || code === "ENOTDIR") return false;
    throw error;
  }
}

/**
 * Open a regular file read-only without following symlinks or blocking on FIFOs.
 * Propagates `ENOENT` when missing; throws `VerifyTreeUnsafeFileError` for
 * symlinks, non-regular files, hard links (when required), or inode swaps.
 */
export function openRegularFileReadSync(
  filePath: string,
  options: { readonly requireSingleLink?: boolean } = {},
): { readonly fd: number; readonly stat: Stats } {
  const requireSingleLink = options.requireSingleLink ?? false;
  const pre = lstatSync(filePath);
  if (pre.isSymbolicLink()) {
    throw new VerifyTreeUnsafeFileError("ELOOP", `VerifyTree path must not be a symlink: ${filePath}`);
  }
  if (!pre.isFile()) {
    throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree path must be a regular file: ${filePath}`);
  }
  if (requireSingleLink && pre.nlink !== 1) {
    throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree file must not be hard-linked: ${filePath}`);
  }

  const flags =
    fsConstants.O_RDONLY |
    (fsConstants.O_NOFOLLOW ?? 0) |
    (fsConstants.O_NONBLOCK ?? 0);
  let fd: number;
  try {
    fd = openSync(filePath, flags);
  } catch (error) {
    const code = errnoCode(error);
    if (code === "ELOOP" || code === "ENXIO") {
      throw new VerifyTreeUnsafeFileError(code, `VerifyTree path is not a readable regular file: ${filePath}`);
    }
    throw error;
  }
  try {
    const opened = fstatSync(fd);
    const entry = lstatSync(filePath);
    if (entry.isSymbolicLink()) {
      throw new VerifyTreeUnsafeFileError("ELOOP", `VerifyTree path must not be a symlink: ${filePath}`);
    }
    if (!opened.isFile() || !entry.isFile()) {
      throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree path must be a regular file: ${filePath}`);
    }
    if (opened.dev !== entry.dev || opened.ino !== entry.ino) {
      throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree file changed while opening: ${filePath}`);
    }
    if (requireSingleLink && (opened.nlink !== 1 || entry.nlink !== 1)) {
      throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree file must not be hard-linked: ${filePath}`);
    }
    return { fd, stat: opened };
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

/**
 * Read a bounded regular file as bytes along with its verified `fstat`.
 */
export function readRegularFileWithStatSync(
  filePath: string,
  options: { readonly maxBytes: number; readonly requireSingleLink?: boolean },
): { readonly bytes: Buffer; readonly stat: Stats } {
  const { maxBytes, requireSingleLink = false } = options;
  const { fd, stat } = openRegularFileReadSync(filePath, { requireSingleLink });
  try {
    if (stat.size > maxBytes) {
      throw new VerifyTreeUnsafeFileError(
        "EFBIG",
        `VerifyTree file exceeds maximum size (${maxBytes} bytes): ${filePath}`,
      );
    }
    const chunks: Buffer[] = [];
    let total = 0;
    const buffer = Buffer.allocUnsafe(Math.min(65536, Math.max(1, maxBytes + 1)));
    while (true) {
      const read = readSync(fd, buffer, 0, buffer.length, null);
      if (read <= 0) break;
      total += read;
      if (total > maxBytes) {
        throw new VerifyTreeUnsafeFileError(
          "EFBIG",
          `VerifyTree file exceeds maximum size (${maxBytes} bytes): ${filePath}`,
        );
      }
      chunks.push(Buffer.from(buffer.subarray(0, read)));
    }
    return { bytes: Buffer.concat(chunks, total), stat };
  } finally {
    closeSync(fd);
  }
}

export function readRegularBytesSync(
  filePath: string,
  options: { readonly maxBytes: number; readonly requireSingleLink?: boolean },
): Buffer {
  return readRegularFileWithStatSync(filePath, options).bytes;
}

export function readRegularTextSync(
  filePath: string,
  options: { readonly maxBytes: number; readonly requireSingleLink?: boolean },
): string {
  return readRegularFileWithStatSync(filePath, options).bytes.toString("utf8");
}

/**
 * Exclusively create one new regular file without following symlinks and return its `fstat`.
 */
export function createExclusiveRegularBytesSync(
  filePath: string,
  payload: Uint8Array,
  mode = 0o600,
): Stats {
  let existing;
  try {
    existing = lstatSync(filePath);
  } catch (error) {
    if (errnoCode(error) !== "ENOENT") throw error;
    existing = null;
  }
  if (existing !== null) {
    const code = existing.isSymbolicLink() ? "ELOOP" : "EEXIST";
    throw new VerifyTreeUnsafeFileError(code, `VerifyTree file already exists or is a symlink: ${filePath}`);
  }

  const flags =
    fsConstants.O_WRONLY |
    fsConstants.O_CREAT |
    fsConstants.O_EXCL |
    (fsConstants.O_NOFOLLOW ?? 0);
  const fd = openSync(filePath, flags, mode);
  try {
    const opened = fstatSync(fd);
    const entry = lstatSync(filePath);
    if (
      !opened.isFile() ||
      entry.isSymbolicLink() ||
      !entry.isFile() ||
      opened.nlink !== 1 ||
      entry.nlink !== 1 ||
      opened.dev !== entry.dev ||
      opened.ino !== entry.ino
    ) {
      throw new VerifyTreeUnsafeFileError("EINVAL", `VerifyTree file must be a new regular file: ${filePath}`);
    }
    let offset = 0;
    while (offset < payload.length) {
      const written = writeSync(fd, payload, offset, payload.length - offset);
      if (written <= 0) {
        throw new Error(`Short write while creating VerifyTree file: ${filePath}`);
      }
      offset += written;
    }
    return fstatSync(fd);
  } finally {
    closeSync(fd);
  }
}

export function createExclusiveRegularTextSync(
  filePath: string,
  content: string,
  mode = 0o600,
): Stats {
  return createExclusiveRegularBytesSync(filePath, Buffer.from(content, "utf8"), mode);
}
