/**
 * Fail-closed regular-file I/O helpers local to control_plane/oar.
 *
 * Rejects symlinks (including dangling symlinks), FIFOs/non-regular files,
 * hard links (when requested), and oversized reads without blocking.
 */
import {
  closeSync,
  constants as fsConstants,
  fstatSync,
  lstatSync,
  openSync,
  readSync,
  writeSync,
} from "node:fs";

export class UnsafeRegularFileError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "UnsafeRegularFileError";
    this.code = code;
  }
}

function errnoCode(error: unknown): string | undefined {
  return (error as NodeJS.ErrnoException | null)?.code;
}

/**
 * Verify that `dirPath` is a genuine non-symlink directory when present.
 * Returns `false` if absent (`ENOENT`/`ENOTDIR`), `true` if a real directory,
 * and throws `UnsafeRegularFileError` for symlinks or non-directory entries.
 */
export function assertRegularDirectorySync(dirPath: string): boolean {
  let entry;
  try {
    entry = lstatSync(dirPath);
  } catch (error) {
    const code = errnoCode(error);
    if (code === "ENOENT" || code === "ENOTDIR") return false;
    throw error;
  }
  if (entry.isSymbolicLink()) {
    throw new UnsafeRegularFileError("ELOOP", `OAR directory must not be a symlink: ${dirPath}`);
  }
  if (!entry.isDirectory()) {
    throw new UnsafeRegularFileError("ENOTDIR", `OAR path must be a directory: ${dirPath}`);
  }
  return true;
}

/**
 * Verify that an existing target is a safe regular file before write/replace/unlink.
 * Returns `false` when missing and `allowMissing` is true.
 */
export function assertSafeRegularTargetSync(
  filePath: string,
  options: { readonly allowMissing?: boolean; readonly requireSingleLink?: boolean } = {},
): boolean {
  const allowMissing = options.allowMissing ?? true;
  const requireSingleLink = options.requireSingleLink ?? true;
  let entry;
  try {
    entry = lstatSync(filePath);
  } catch (error) {
    if (errnoCode(error) === "ENOENT") {
      if (allowMissing) return false;
      throw error;
    }
    throw error;
  }
  if (entry.isSymbolicLink()) {
    throw new UnsafeRegularFileError("ELOOP", `OAR file must not be a symlink: ${filePath}`);
  }
  if (!entry.isFile()) {
    throw new UnsafeRegularFileError("EINVAL", `OAR file must be a regular file: ${filePath}`);
  }
  if (requireSingleLink && entry.nlink !== 1) {
    throw new UnsafeRegularFileError("EINVAL", `OAR file must not be hard-linked: ${filePath}`);
  }
  return true;
}

/**
 * Open a regular file read-only without following symlinks or blocking on FIFOs.
 * Propagates `ENOENT` when absent; throws `UnsafeRegularFileError` for symlinks,
 * non-regular files, hard links (when required), or concurrent inode swaps.
 */
export function openRegularFileReadSync(
  filePath: string,
  options: { readonly requireSingleLink?: boolean } = {},
): { readonly fd: number; readonly size: number } {
  const requireSingleLink = options.requireSingleLink ?? false;
  assertSafeRegularTargetSync(filePath, { allowMissing: false, requireSingleLink });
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
      throw new UnsafeRegularFileError(code, `OAR file is not a readable regular file: ${filePath}`);
    }
    throw error;
  }
  try {
    const opened = fstatSync(fd);
    const entry = lstatSync(filePath);
    if (entry.isSymbolicLink()) {
      throw new UnsafeRegularFileError("ELOOP", `OAR file must not be a symlink: ${filePath}`);
    }
    if (!opened.isFile() || !entry.isFile()) {
      throw new UnsafeRegularFileError("EINVAL", `OAR file must be a regular file: ${filePath}`);
    }
    if (opened.dev !== entry.dev || opened.ino !== entry.ino) {
      throw new UnsafeRegularFileError("EINVAL", `OAR file changed while opening: ${filePath}`);
    }
    if (requireSingleLink && (opened.nlink !== 1 || entry.nlink !== 1)) {
      throw new UnsafeRegularFileError("EINVAL", `OAR file must not be hard-linked: ${filePath}`);
    }
    return { fd, size: opened.size };
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}

/**
 * Read a bounded UTF-8 regular file without following symlinks or blocking on FIFOs.
 */
export function readRegularTextFileSync(
  filePath: string,
  options: { readonly maxBytes: number; readonly requireSingleLink?: boolean },
): string {
  const { maxBytes, requireSingleLink = false } = options;
  const { fd, size } = openRegularFileReadSync(filePath, { requireSingleLink });
  try {
    if (size > maxBytes) {
      throw new UnsafeRegularFileError(
        "EFBIG",
        `OAR file exceeds maximum size (${maxBytes} bytes): ${filePath}`,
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
        throw new UnsafeRegularFileError(
          "EFBIG",
          `OAR file exceeds maximum size (${maxBytes} bytes): ${filePath}`,
        );
      }
      chunks.push(Buffer.from(buffer.subarray(0, read)));
    }
    return Buffer.concat(chunks, total).toString("utf8");
  } finally {
    closeSync(fd);
  }
}

/**
 * Exclusively create one new regular file without following symlinks.
 */
export function createExclusiveRegularFileSync(
  filePath: string,
  content: string,
  mode = 0o600,
): void {
  let existing;
  try {
    existing = lstatSync(filePath);
  } catch (error) {
    if (errnoCode(error) !== "ENOENT") throw error;
    existing = null;
  }
  if (existing !== null) {
    const code = existing.isSymbolicLink() ? "ELOOP" : "EEXIST";
    throw new UnsafeRegularFileError(code, `OAR file already exists or is a symlink: ${filePath}`);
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
      throw new UnsafeRegularFileError("EINVAL", `OAR file must be a new regular file: ${filePath}`);
    }
    const payload = Buffer.from(content, "utf8");
    let offset = 0;
    while (offset < payload.length) {
      const written = writeSync(fd, payload, offset, payload.length - offset);
      if (written <= 0) {
        throw new Error(`Short write while creating OAR file: ${filePath}`);
      }
      offset += written;
    }
  } finally {
    closeSync(fd);
  }
}
