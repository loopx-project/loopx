import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import {createHash} from "node:crypto";
import {mkdir, mkdtemp, writeFile, chmod, symlink, rm, link, readFile, lstat, open} from "node:fs/promises";
import {join} from "node:path";
import {test} from "node:test";
import {promisify} from "node:util";
import {
  openPrivateResponseSink, parseWindowsVerifiedFileIdentity, readPrivateJsonSnapshot,
  writePrivateResponse, MAX_LOCAL_SNAPSHOT_BYTES,
} from "../../loopx/control_plane/effect_runtime_snapshot.ts";
import {EffectRuntimeRequestError} from "../../loopx/control_plane/effect_runtime_errors.ts";
import {resolveTestPython} from "../../scripts/test-python.mjs";

const python = process.platform === "win32" ? resolveTestPython() : null;
if (python) process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN = python;
const execute = promisify(execFile);

async function createFixtureDirectory() {
  const local = join(process.cwd(), ".local");
  await mkdir(local, {recursive: true});
  return mkdtemp(join(local, "loopx-effect-"));
}

async function protectWindowsFixture(directory: string, path: string) {
  if (!python) return;
  const source = [
    "import sys",
    "from pathlib import Path",
    "from loopx.control_plane.runtime.private_permissions import protect_private_path",
    "protect_private_path(Path(sys.argv[1]), directory=True)",
    "protect_private_path(Path(sys.argv[2]))",
  ].join("\n");
  await execute(python, ["-c", source, directory, path], {timeout: 10_000});
}

// Use the same handle-based identity source on Windows as the production reader.
async function fixtureStat(path: string) {
  if (process.platform !== "win32") return lstat(path, {bigint: true});
  const file = await open(path, "r");
  try {
    return await file.stat({bigint: true});
  } finally {
    await file.close();
  }
}

async function removeFixture(directory: string) {
  await rm(directory, {recursive: true, force: true, maxRetries: 10, retryDelay: 100});
}

function hardLinkUnsupported(error: unknown): boolean {
  const code = typeof error === "object" && error && "code" in error ? String(error.code) : "";
  return ["EPERM", "ENOTSUP", "EOPNOTSUPP", "EXDEV", "ENOSYS"].includes(code);
}

/** Same-uid hard link of an outside sentinel into a private effect directory. */
async function hardLinkedPrivateLeaf(name: string): Promise<{
  directory: string; outside: string; path: string; sentinel: string; bytes: Buffer;
} | null> {
  const directory = await createFixtureDirectory();
  const outside = await mkdtemp(join(process.cwd(), ".local", "loopx-sentinel-"));
  try {
    const sentinel = join(outside, "sentinel.json");
    const bytes = Buffer.from(JSON.stringify({sentinel: "keep", leaf: name}));
    await writeFile(sentinel, bytes, {mode: 0o600});
    await chmod(sentinel, 0o600);
    await chmod(directory, 0o700);
    const path = join(directory, name);
    try {
      await link(sentinel, path);
    } catch (error) {
      if (!hardLinkUnsupported(error)) throw error;
      await removeFixture(directory);
      await removeFixture(outside);
      return null;
    }
    await protectWindowsFixture(directory, path);
    const entry = await fixtureStat(path);
    const external = await fixtureStat(sentinel);
    assert.equal(entry.isSymbolicLink(), false);
    assert.equal(entry.isFile(), true);
    assert.equal(entry.dev, external.dev);
    assert.equal(entry.ino, external.ino);
    assert.equal(entry.nlink, 2n);
    assert.deepEqual(await readFile(sentinel), bytes);
    return {directory, outside, path, sentinel, bytes};
  } catch (error) {
    await removeFixture(directory);
    await removeFixture(outside);
    throw error;
  }
}

test("local snapshot accepts exact private bytes and rejects altered or unsafe references", async () => {
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "params.json");
    const bytes = Buffer.from(JSON.stringify({context: "x".repeat(2_200_000)}));
    await writeFile(path, bytes, {mode: 0o600});
    await protectWindowsFixture(directory, path);
    const ref = {path, byte_count: bytes.length,
      sha256: createHash("sha256").update(bytes).digest("hex")};
    assert.deepEqual(await readPrivateJsonSnapshot(ref), JSON.parse(bytes.toString()));
    await assert.rejects(readPrivateJsonSnapshot({...ref, sha256: "0".repeat(64)}),
      /snapshot unavailable or invalid/);
    await assert.rejects(readPrivateJsonSnapshot({...ref, byte_count: bytes.length - 1}),
      /snapshot unavailable or invalid/);
    await assert.rejects(readPrivateJsonSnapshot({...ref, byte_count: MAX_LOCAL_SNAPSHOT_BYTES + 1}),
      /snapshot unavailable or invalid/);
    // Windows has no POSIX mode denial: the private-mode rejection is only
    // observable where process.getuid exists.
    if (process.getuid) {
      await chmod(path, 0o644);
      await assert.rejects(readPrivateJsonSnapshot(ref), /snapshot unavailable or invalid/);
    }
    // File symlink creation needs Developer Mode or admin on Windows.
    if (process.platform !== "win32") {
      const link = join(directory, "link.json");
      await symlink(path, link);
      await assert.rejects(readPrivateJsonSnapshot({...ref, path: link}),
        /snapshot unavailable or invalid/);
    }
  } finally {
    await removeFixture(directory);
  }
});

test("large response sink is private and digest-bound", async () => {
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await protectWindowsFixture(directory, path);
    const file = await openPrivateResponseSink(path);
    const bytes = Buffer.from(JSON.stringify({result: "a".repeat(2_200_000)}));
    try {
      const ref = await writePrivateResponse(file, bytes);
      assert.equal(ref.byte_count, bytes.length);
      assert.deepEqual(await readPrivateJsonSnapshot({...ref, path}),
        JSON.parse(bytes.toString()));
    } finally {
      await file.close();
    }
  } finally {
    await removeFixture(directory);
  }
});

test("hard-linked private snapshot is rejected and the external file stays unchanged", async (t) => {
  const fixture = await hardLinkedPrivateLeaf("params.json");
  if (fixture === null) {
    t.skip("this host cannot create a hard link");
    return;
  }
  const {directory, outside, path, sentinel, bytes} = fixture;
  try {
    const ref = {path, byte_count: bytes.length,
      sha256: createHash("sha256").update(bytes).digest("hex")};
    let value: unknown;
    let error: unknown;
    try {
      value = await readPrivateJsonSnapshot(ref);
    } catch (caught) {
      error = caught;
    }
    assert.deepEqual(await readFile(sentinel), bytes);
    assert.equal(value, undefined);
    assert.match(error instanceof Error ? error.message : "",
      /private snapshot unavailable or invalid/);
  } finally {
    await removeFixture(directory);
    await removeFixture(outside);
  }
});

test("hard-linked response sink is rejected without clobbering the external file", async (t) => {
  const fixture = await hardLinkedPrivateLeaf("response.json");
  if (fixture === null) {
    t.skip("this host cannot create a hard link");
    return;
  }
  const {directory, outside, path, sentinel, bytes} = fixture;
  try {
    const payload = Buffer.from(JSON.stringify({clobber: true}));
    let error: unknown;
    try {
      const file = await openPrivateResponseSink(path);
      try {
        await writePrivateResponse(file, payload);
      } finally {
        await file.close();
      }
    } catch (caught) {
      error = caught;
    }
    assert.deepEqual(await readFile(sentinel), bytes);
    assert.match(error instanceof Error ? error.message : "",
      /private response sink unavailable or invalid/);
  } finally {
    await removeFixture(directory);
    await removeFixture(outside);
  }
});

test("parseWindowsVerifiedFileIdentity decodes wide 64-bit NTFS IDs losslessly and rejects malformed shapes", () => {
  const wide = parseWindowsVerifiedFileIdentity(JSON.stringify({
    volume_serial_number: "ef21c578",
    file_index: "ffff000000000001",
    file_index_high: "0000000000000000",
  }));
  assert.equal(wide.volumeSerial, 0xef21c578n);
  assert.equal(wide.fileIndexLow, 0xffff000000000001n);
  assert.equal(wide.fileIndexHigh, 0n);

  const highHalf = parseWindowsVerifiedFileIdentity(JSON.stringify({
    volume_serial_number: "00000001",
    file_index: "0000000000000002",
    file_index_high: "0000000000000001",
  }));
  assert.equal(highHalf.fileIndexHigh, 1n);

  for (const bad of [
    "not-json",
    "{}",
    JSON.stringify({volume_serial_number: 123, file_index: "0".repeat(16), file_index_high: "0".repeat(16)}),
    JSON.stringify({volume_serial_number: "EF21C578", file_index: "0".repeat(16), file_index_high: "0".repeat(16)}),
    JSON.stringify({volume_serial_number: "ef21c57", file_index: "0".repeat(16), file_index_high: "0".repeat(16)}),
    JSON.stringify({volume_serial_number: "ef21c578", file_index: "0x00000000000001", file_index_high: "0".repeat(16)}),
    JSON.stringify({volume_serial_number: "ef21c578", file_index: "0".repeat(16), file_index_high: "0".repeat(16), extra: "1"}),
  ]) {
    assert.throws(() => parseWindowsVerifiedFileIdentity(bad), /win32_helper_facts_invalid/);
  }
});

test("win32 admission accepts helper-verified nlink=2 leaves and fails closed on wide-ID mismatch, high half, or helper refusal", async (t) => {
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    const alias = join(directory, "response-same-dir.json");
    const payload = Buffer.from(JSON.stringify({ok: true, wide: "verified"}));
    await writeFile(path, payload, {mode: 0o600});
    await protectWindowsFixture(directory, path);
    try {
      await link(path, alias);
    } catch (error) {
      if (!hardLinkUnsupported(error)) throw error;
      t.skip("this host cannot create a hard link");
      return;
    }
    const stat = await fixtureStat(path);
    assert.equal(stat.nlink, 2n);
    const exactReceipt = JSON.stringify({
      volume_serial_number: (stat.dev & 0xffffffffn).toString(16).padStart(8, "0"),
      file_index: (stat.ino & 0xffffffffffffffffn).toString(16).padStart(16, "0"),
      file_index_high: "0".repeat(16),
    });

    // Helper-approved leaf with nlink=2 is admitted on win32 and writes/reads back cleanly.
    const sink = await openPrivateResponseSink(path, {
      platform: "win32",
      runWin32Helper: async () => exactReceipt,
    });
    try {
      const ref = await writePrivateResponse(sink, payload);
      assert.deepEqual(
        await readPrivateJsonSnapshot({...ref, path}, {
          platform: "win32",
          runWin32Helper: async () => exactReceipt,
        }),
        JSON.parse(payload.toString()),
      );
    } finally {
      await sink.close();
    }

    // Legal wide low-64 file ID (> Number.MAX_SAFE_INTEGER) reaches handle comparison (mismatch, not decode refusal).
    const wideLowReceipt = JSON.stringify({
      volume_serial_number: (stat.dev & 0xffffffffn).toString(16).padStart(8, "0"),
      file_index: "ffff000000000001",
      file_index_high: "0".repeat(16),
    });
    await assert.rejects(
      openPrivateResponseSink(path, {platform: "win32", runWin32Helper: async () => wideLowReceipt}),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError &&
        /private response sink unavailable or invalid/.test(err.message) &&
        Boolean(err.details?.includes("stage=handle_identity_mismatch")) &&
        !JSON.stringify(err.details).includes(directory),
    );

    // Non-zero high 64-bit FileId half cannot be observed by FileHandle.stat and fails closed.
    const nonZeroHighReceipt = JSON.stringify({
      volume_serial_number: (stat.dev & 0xffffffffn).toString(16).padStart(8, "0"),
      file_index: (stat.ino & 0xffffffffffffffffn).toString(16).padStart(16, "0"),
      file_index_high: "0000000000000001",
    });
    await assert.rejects(
      openPrivateResponseSink(path, {platform: "win32", runWin32Helper: async () => nonZeroHighReceipt}),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError &&
        Boolean(err.details?.includes("stage=identity_width_unobservable")),
    );

    // Malformed helper output fails closed with typed stage details.
    await assert.rejects(
      readPrivateJsonSnapshot(
        {path, byte_count: payload.length, sha256: createHash("sha256").update(payload).digest("hex")},
        {platform: "win32", runWin32Helper: async () => "malformed"},
      ),
      (err: unknown) =>
        err instanceof EffectRuntimeRequestError &&
        /private snapshot unavailable or invalid/.test(err.message) &&
        Boolean(err.details?.includes("stage=win32_helper_facts_invalid")),
    );
  } finally {
    await removeFixture(directory);
  }
});
