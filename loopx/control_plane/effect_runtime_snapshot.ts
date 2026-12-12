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

/** The inode identity the package-owned Windows helper verified by handle.
 * Every field arrives as fixed-width lowercase hex so a legal NTFS file
 * reference keeps its full width across the JSON boundary: sequence bits in
 * the high orders of the 64-bit reference legitimately exceed the 2^53 exact
 * Number range (MS-FSCC FILE_ID_INFO), so decoding goes through BigInt and
 * the comparison uses the same-caliber bigint handle stat. */
interface WindowsSnapshotIdentity {
  volumeSerialNumber: bigint;
  fileIndex: bigint;
  fileIndexHigh: bigint;
}

/** FILE_ID_INFO.VolumeSerialNumber (DWORD) is what libuv reports as st_dev. */
const VOLUME_SERIAL_HEX = /^[0-9a-f]{8}$/;
/** The low 64 bits of FILE_ID_INFO.FileId (FILE_ID_128) are what libuv
 * reports as st_ino on NTFS; the helper reports the high 64 bits separately
 * because uv_stat_t.st_ino cannot observe them. */
const FILE_INDEX_HEX = /^[0-9a-f]{16}$/;

function decodeHexIdentity(value: unknown, pattern: RegExp): bigint {
  if (typeof value !== "string" || !pattern.test(value)) {
    throw new Error("private snapshot helper facts are invalid");
  }
  return BigInt(`0x${value}`);
}

export function parseWindowsSnapshotIdentity(stdout: string): WindowsSnapshotIdentity {
  let parsed: unknown;
  try {
    parsed = JSON.parse(stdout);
  } catch {
    throw new Error("private snapshot helper facts are not JSON");
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    throw new Error("private snapshot helper facts are invalid");
  }
  const record = parsed as Record<string, unknown>;
  return {
    volumeSerialNumber: decodeHexIdentity(record["volume_serial_number"], VOLUME_SERIAL_HEX),
    fileIndex: decodeHexIdentity(record["file_index"], FILE_INDEX_HEX),
    fileIndexHigh: decodeHexIdentity(record["file_index_high"], FILE_INDEX_HEX),
  };
}

/** Match the opened handle against the helper-verified identity, same caliber
 * per side: libuv's bigint handle stat carries st_dev as the 32-bit volume
 * serial and st_ino as the low 64 bits of the file ID (FILE_ALL_INFORMATION
 * InternalInformation.IndexNumber, the zero-padded low half of the MS-FSCC
 * FILE_ID_INFO.FileId 128-bit value; CPython's os.fstat reports the recombined
 * 128-bit st_ino, which the helper splits back into halves). A nonzero high
 * half means the filesystem's identity exceeds the 64 bits the handle stat
 * can observe, so it cannot be pinned and fails closed instead of comparing. */
export function verifyWindowsSnapshotHandleIdentity(
  identity: WindowsSnapshotIdentity,
  handleStats: {isFile(): boolean; dev: bigint; ino: bigint},
): void {
  if (identity.fileIndexHigh !== 0n) {
    throw new Error("private snapshot file identity exceeds the observable handle width");
  }
  if (!handleStats.isFile() || handleStats.dev !== identity.volumeSerialNumber ||
      handleStats.ino !== identity.fileIndex) {
    throw new Error("invalid private snapshot file");
  }
}

async function verifyWindowsPrivateSnapshotLeaf(path: string): Promise<WindowsSnapshotIdentity> {
  const python = process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
  if (!python || !isAbsolute(python)) throw new Error("private snapshot ACL helper unavailable");
  // Fixed package-owned Win32 IO.
  const helper = fileURLToPath(new URL("./runtime/private_permissions.py", import.meta.url));
  const stdout = await new Promise<string>((resolve, reject) => {
    execFile(python, [helper, "--verify-snapshot", path],
      {timeout: 5000, windowsHide: true, maxBuffer: 4096, encoding: "utf8"},
      (error, stdoutText) => error ? reject(error) : resolve(stdoutText));
  });
  return parseWindowsSnapshotIdentity(stdout);
}

async function privateFile(path: string, flags: number): Promise<FileHandle> {
  if (!isAbsolute(path) || !basename(dirname(path)).startsWith("loopx-effect-")) {
    throw new Error("invalid private snapshot path");
  }
  if (process.platform === "win32") {
    // By-name stat fields are not trustworthy for a fresh private leaf on
    // Windows: the fast stat query can answer a spurious ENOENT or an
    // unreliable nlink under profile/filter drivers (libuv#4844, FSLogix), and
    // an NTFS 8.3 alias is a legitimate second link. The package-owned helper
    // verifies existence, type, DACL and the full exclusive-name set through
    // real handles, then reports the verified inode identity for this open.
    const identity = await verifyWindowsPrivateSnapshotLeaf(path);
    const file = await open(path, flags);
    try {
      // bigint keeps the handle identity in the same caliber the helper
      // reported; a Number comparison would lose legal wide IDs.
      verifyWindowsSnapshotHandleIdentity(identity, await file.stat({bigint: true}));
      return file;
    } catch (error) {
      await file.close();
      throw error;
    }
  }
  const parent = await lstat(dirname(path));
  if (!parent.isDirectory() || (process.getuid &&
      (parent.uid !== process.getuid() || (parent.mode & 0o077) !== 0))) {
    throw new Error("invalid private snapshot directory");
  }
  const entry = await lstat(path);
  if (entry.isSymbolicLink()) throw new Error("private snapshot is a symlink");
  // isFile() is true for a hard link. nlink === 1 is this inode's only name.
  if (!entry.isFile() || entry.nlink !== 1) throw new Error("invalid private snapshot file");
  const file = await open(path, flags | (constants.O_NOFOLLOW ?? 0));
  try {
    const stat = await file.stat();
    if (!stat.isFile() || stat.nlink !== 1 || stat.dev !== entry.dev || stat.ino !== entry.ino ||
        (process.getuid && (stat.uid !== process.getuid() || (stat.mode & 0o077) !== 0))) {
      throw new Error("invalid private snapshot file");
    }
    return file;
  } catch (error) {
    await file.close();
    throw error;
  }
}

const PRIVATE_SNAPSHOT_FAILURE_STAGES: Readonly<Record<string, string>> = {
  "invalid private snapshot path": "path-shape",
  "invalid private snapshot directory": "parent-admission",
  "private snapshot is a symlink": "leaf-admission",
  "invalid private snapshot file": "leaf-admission",
  "private snapshot file identity exceeds the observable handle width": "identity-width",
  "private snapshot ACL helper unavailable": "helper-availability",
  "private snapshot helper facts are not JSON": "helper-facts",
  "private snapshot helper facts are invalid": "helper-facts",
};

function privateSnapshotFailureDetail(error: unknown): string | null {
  if (!(error instanceof Error)) return null;
  const stage = PRIVATE_SNAPSHOT_FAILURE_STAGES[error.message];
  if (stage) return `private snapshot admission stage: ${stage}`;
  const code = (error as {code?: unknown}).code;
  if (typeof code === "string" && code !== "") {
    // Bounded OS error class only; never the raw message, command or paths.
    return `private snapshot admission stage: open; os error class: ${code}`;
  }
  if (typeof code === "number" && Number.isSafeInteger(code)) {
    return `private snapshot admission stage: helper; helper exit: ${code}`;
  }
  return null;
}

export async function readPrivateJsonSnapshot(value: unknown): Promise<unknown> {
  try {
    const ref = requireJsonObject(value, "private snapshot reference");
    const path = requireNonEmptyString(ref.path, "snapshot path");
    const digest = requireNonEmptyString(ref.sha256, "snapshot sha256");
    const size = ref.byte_count;
    if (!BARE_SHA256_PATTERN.test(digest) || typeof size !== "number" ||
        !Number.isSafeInteger(size) || size <= 0 || size > MAX_LOCAL_SNAPSHOT_BYTES) {
      throw new Error("invalid private snapshot reference");
    }
    const file = await privateFile(path, constants.O_RDONLY);
    try {
      if ((await file.stat()).size !== size) throw new Error("snapshot size mismatch");
      const bytes = await file.readFile();
      if (bytes.length !== size || createHash("sha256").update(bytes).digest("hex") !== digest) {
        throw new Error("snapshot digest mismatch");
      }
      return JSON.parse(bytes.toString("utf8"));
    } finally {
      await file.close();
    }
  } catch (error) {
    const detail = privateSnapshotFailureDetail(error);
    throw new EffectRuntimeRequestError(
      "private snapshot unavailable or invalid; regenerate from the source",
      "invalid_request",
      detail ? [detail] : undefined,
    );
  }
}

/** A domain-owned source can exceed a wire frame; it still uses the same
 * private-file admission. The domain verifies its full source identity. */
export async function openPrivateSnapshotSource(path: unknown): Promise<FileHandle> {
  return privateFile(requireNonEmptyString(path, "source snapshot path"), constants.O_RDONLY);
}

export async function openPrivateResponseSink(path: unknown): Promise<FileHandle> {
  try {
    return await privateFile(requireNonEmptyString(path, "response sink"), constants.O_WRONLY);
  } catch (error) {
    const detail = privateSnapshotFailureDetail(error);
    throw new EffectRuntimeRequestError(
      "private response sink unavailable or invalid; recreate the sink by retrying the request",
      "invalid_request",
      detail ? [detail] : undefined,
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
