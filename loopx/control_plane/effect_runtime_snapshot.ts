/** Private same-UID files for complete local facts that exceed the RPC wire.
 * The digest covers the bytes used by the typed owner; paths are never evidence. */
import {createHash} from "node:crypto";
import {execFile} from "node:child_process";
import {fileURLToPath} from "node:url";
import {constants} from "node:fs";
import {lstat, open, type FileHandle} from "node:fs/promises";
import {basename, dirname, isAbsolute} from "node:path";
import {EffectRuntimeRequestError} from "./effect_runtime_errors.ts";
import {requireJsonObject, requireNonEmptyString} from "./runtime_decode.ts";
import { BARE_SHA256_PATTERN } from "./content_digest.ts";

export const MAX_LOCAL_SNAPSHOT_BYTES = 64 * 1024 * 1024;
export const MAX_INLINE_RESPONSE_BYTES = 8 * 1024 * 1024;

const WIN32_HELPER_TIMEOUT_MS = 10_000;
const HEX_32_PATTERN = /^[0-9a-f]{8}$/;
const HEX_64_PATTERN = /^[0-9a-f]{16}$/;
const SAFE_ERROR_CODE_PATTERN = /^[A-Z0-9_]{1,32}$/;

export interface WindowsVerifiedFileIdentity {
  readonly volumeSerial: bigint;
  readonly fileIndexLow: bigint;
  readonly fileIndexHigh: bigint;
}

export interface PrivateFileAdmissionOptions {
  readonly platform?: NodeJS.Platform;
  readonly runWin32Helper?: (path: string) => Promise<string>;
}

class PrivateFileAdmissionError extends Error {
  readonly stage: string;
  readonly details: readonly string[];

  constructor(stage: string, details: readonly string[] = []) {
    super(stage);
    this.stage = stage;
    this.details = details;
  }
}

function safeErrorCode(error: unknown): string | null {
  if (typeof error !== "object" || error === null) return null;
  const code = (error as {code?: unknown}).code;
  return typeof code === "string" && SAFE_ERROR_CODE_PATTERN.test(code) ? code : null;
}

function privateAdmissionDetails(error: unknown): string[] {
  if (error instanceof PrivateFileAdmissionError) {
    return [`stage=${error.stage}`, ...error.details];
  }
  const code = safeErrorCode(error);
  return code ? ["stage=io_error", `error_code=${code}`] : ["stage=admission_rejected"];
}

export function parseWindowsVerifiedFileIdentity(stdout: string): WindowsVerifiedFileIdentity {
  let parsed: unknown;
  try {
    parsed = JSON.parse(stdout);
  } catch {
    throw new PrivateFileAdmissionError("win32_helper_facts_invalid");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new PrivateFileAdmissionError("win32_helper_facts_invalid");
  }
  const record = parsed as Record<string, unknown>;
  const keys = Object.keys(record);
  const vol = record.volume_serial_number;
  const low = record.file_index;
  const high = record.file_index_high;
  if (keys.length !== 3 ||
      typeof vol !== "string" || !HEX_32_PATTERN.test(vol) ||
      typeof low !== "string" || !HEX_64_PATTERN.test(low) ||
      typeof high !== "string" || !HEX_64_PATTERN.test(high)) {
    throw new PrivateFileAdmissionError("win32_helper_facts_invalid");
  }
  return {
    volumeSerial: BigInt(`0x${vol}`),
    fileIndexLow: BigInt(`0x${low}`),
    fileIndexHigh: BigInt(`0x${high}`),
  };
}

function runWindowsPrivateHelper(path: string): Promise<string> {
  const python = process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
  if (!python || !isAbsolute(python)) {
    return Promise.reject(new PrivateFileAdmissionError("win32_helper_unavailable"));
  }
  // Fixed package-owned Win32 IO.
  const helper = fileURLToPath(new URL("./runtime/private_permissions.py", import.meta.url));
  return new Promise<string>((resolve, reject) => {
    execFile(
      python,
      ["-I", helper, "--verify-snapshot", path],
      {timeout: WIN32_HELPER_TIMEOUT_MS, windowsHide: true, maxBuffer: 4096, encoding: "utf8"},
      (error, stdout) => {
        if (!error) {
          resolve(typeof stdout === "string" ? stdout : String(stdout));
          return;
        }
        const err = error as NodeJS.ErrnoException & {killed?: boolean; signal?: string | null};
        if (err.killed || err.signal || err.code === "ETIMEDOUT") {
          reject(new PrivateFileAdmissionError("win32_helper_timeout"));
          return;
        }
        const exitCode = (error as {code?: unknown}).code;
        if (typeof exitCode === "number" && Number.isInteger(exitCode)) {
          reject(new PrivateFileAdmissionError("win32_helper_rejected", [`helper_exit=${exitCode}`]));
          return;
        }
        const code = safeErrorCode(error);
        reject(new PrivateFileAdmissionError(
          "win32_helper_spawn_failed",
          code ? [`error_code=${code}`] : [],
        ));
      },
    );
  });
}

async function openFileChecked(path: string, flags: number): Promise<FileHandle> {
  try {
    return await open(path, flags | (constants.O_NOFOLLOW ?? 0));
  } catch (error) {
    const code = safeErrorCode(error);
    throw new PrivateFileAdmissionError("open_failed", code ? [`error_code=${code}`] : []);
  }
}

async function privateFile(
  path: string,
  flags: number,
  options?: PrivateFileAdmissionOptions,
): Promise<FileHandle> {
  if (!isAbsolute(path) || !basename(dirname(path)).startsWith("loopx-effect-")) {
    throw new PrivateFileAdmissionError("invalid_path");
  }
  const platform = options?.platform ?? process.platform;
  if (platform === "win32") {
    // On Windows, by-name lstat() uses GetFileInformationByName (which omits
    // guaranteed link counts and fails spuriously on FSLogix profiles), and
    // NTFS 8.3 aliases can make nlink === 1 false. Delegate directory/leaf
    // DACL and exclusive-name checks to the package-owned Win32 handle helper,
    // then pin the opened FileHandle against the lossless identity receipt.
    const helperRunner = options?.runWin32Helper ?? runWindowsPrivateHelper;
    const verified = parseWindowsVerifiedFileIdentity(await helperRunner(path));
    // libuv FileHandle.stat({bigint: true}) maps st_dev to the 32-bit
    // VolumeSerialNumber and st_ino to the 64-bit IndexNumber (low 64 bits of
    // FILE_ID_INFO.FileId). A non-zero high 64-bit half cannot be observed on
    // this handle stat path and must fail closed.
    if (verified.fileIndexHigh !== 0n) {
      throw new PrivateFileAdmissionError("identity_width_unobservable");
    }
    const file = await openFileChecked(path, flags);
    try {
      const stat = await file.stat({bigint: true});
      if (!stat.isFile()) {
        throw new PrivateFileAdmissionError("handle_not_regular_file");
      }
      if (stat.dev !== verified.volumeSerial || stat.ino !== verified.fileIndexLow) {
        throw new PrivateFileAdmissionError("handle_identity_mismatch");
      }
      return file;
    } catch (error) {
      await file.close();
      throw error;
    }
  }

  let parent;
  try {
    parent = await lstat(dirname(path));
  } catch (error) {
    const code = safeErrorCode(error);
    throw new PrivateFileAdmissionError("parent_lstat_failed", code ? [`error_code=${code}`] : []);
  }
  if (!parent.isDirectory() || (process.getuid &&
      (parent.uid !== process.getuid() || (parent.mode & 0o077) !== 0))) {
    throw new PrivateFileAdmissionError("invalid_parent_directory");
  }
  let entry;
  try {
    entry = await lstat(path, {bigint: true});
  } catch (error) {
    const code = safeErrorCode(error);
    throw new PrivateFileAdmissionError("leaf_lstat_failed", code ? [`error_code=${code}`] : []);
  }
  if (entry.isSymbolicLink()) throw new PrivateFileAdmissionError("leaf_is_symlink");
  // isFile() is true for a hard link. nlink === 1n is this inode's only name.
  if (!entry.isFile() || entry.nlink !== 1n) {
    throw new PrivateFileAdmissionError("invalid_leaf_file");
  }
  const file = await openFileChecked(path, flags);
  try {
    const stat = await file.stat({bigint: true});
    if (!stat.isFile() || stat.nlink !== 1n || stat.dev !== entry.dev || stat.ino !== entry.ino ||
        (process.getuid && (stat.uid !== BigInt(process.getuid()) || (stat.mode & 0o077n) !== 0n))) {
      throw new PrivateFileAdmissionError("handle_validation_failed");
    }
    return file;
  } catch (error) {
    await file.close();
    throw error;
  }
}

export async function readPrivateJsonSnapshot(
  value: unknown,
  options?: PrivateFileAdmissionOptions,
): Promise<unknown> {
  try {
    const ref = requireJsonObject(value, "private snapshot reference");
    const path = requireNonEmptyString(ref.path, "snapshot path");
    const digest = requireNonEmptyString(ref.sha256, "snapshot sha256");
    const size = ref.byte_count;
    if (!BARE_SHA256_PATTERN.test(digest) || typeof size !== "number" ||
        !Number.isSafeInteger(size) || size <= 0 || size > MAX_LOCAL_SNAPSHOT_BYTES) {
      throw new PrivateFileAdmissionError("invalid_snapshot_reference");
    }
    const file = await privateFile(path, constants.O_RDONLY, options);
    try {
      if ((await file.stat()).size !== size) throw new PrivateFileAdmissionError("snapshot_size_mismatch");
      const bytes = await file.readFile();
      if (bytes.length !== size || createHash("sha256").update(bytes).digest("hex") !== digest) {
        throw new PrivateFileAdmissionError("snapshot_digest_mismatch");
      }
      return JSON.parse(bytes.toString("utf8"));
    } finally {
      await file.close();
    }
  } catch (error) {
    throw new EffectRuntimeRequestError(
      "private snapshot unavailable or invalid; regenerate from the source",
      "invalid_request",
      privateAdmissionDetails(error),
    );
  }
}

/** A domain-owned source can exceed a wire frame; it still uses the same
 * private-file admission. The domain verifies its full source identity. */
export async function openPrivateSnapshotSource(
  path: unknown,
  options?: PrivateFileAdmissionOptions,
): Promise<FileHandle> {
  return privateFile(requireNonEmptyString(path, "source snapshot path"), constants.O_RDONLY, options);
}

export async function openPrivateResponseSink(
  path: unknown,
  options?: PrivateFileAdmissionOptions,
): Promise<FileHandle> {
  try {
    return await privateFile(requireNonEmptyString(path, "response sink"), constants.O_WRONLY, options);
  } catch (error) {
    throw new EffectRuntimeRequestError(
      "private response sink unavailable or invalid",
      "invalid_request",
      privateAdmissionDetails(error),
    );
  }
}

export async function writePrivateResponse(
  file: FileHandle, encoded: Buffer,
): Promise<{byte_count: number; sha256: string}> {
  if (encoded.length > MAX_LOCAL_SNAPSHOT_BYTES) {
    // The handler may already have committed. The caller must recover its
    // exact receipt rather than treating this as a safe request rejection.
    throw new Error("private response exceeds the local snapshot budget");
  }
  await file.truncate(0);
  await file.writeFile(encoded);
  await file.sync();
  return {byte_count: encoded.length, sha256: createHash("sha256").update(encoded).digest("hex")};
}
