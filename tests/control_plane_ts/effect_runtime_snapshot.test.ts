import assert from "node:assert/strict";
import {execFile} from "node:child_process";
import {createHash} from "node:crypto";
import {mkdir, mkdtemp, writeFile, chmod, symlink, rm, link, readFile, lstat} from "node:fs/promises";
import {join} from "node:path";
import {test} from "node:test";
import {promisify} from "node:util";
import {
  openPrivateResponseSink, readPrivateJsonSnapshot, writePrivateResponse,
  MAX_LOCAL_SNAPSHOT_BYTES,
} from "../../loopx/control_plane/effect_runtime_snapshot.ts";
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
    const entry = await lstat(path);
    const external = await lstat(sentinel);
    assert.equal(entry.isSymbolicLink(), false);
    assert.equal(entry.isFile(), true);
    assert.equal(entry.dev, external.dev);
    assert.equal(entry.ino, external.ino);
    assert.equal(entry.nlink, 2);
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

/** Stand-in for the package-owned Windows snapshot helper.
 * Its oracle contract: the helper owns existence, leaf type and the
 * exclusive-name verdict through real handles, then reports the verified
 * inode identity on stdout in the fixed-width hex receipt (volume serial as
 * 8 hex digits, file ID low and high 64-bit halves as 16 hex digits each).
 * Its verdict knobs stretch the numeric range so the suite can distinguish a
 * facts decode refusal from a real handle-identity mismatch. It never mirrors
 * the TS admission under test. */
const FAKE_WINDOWS_HELPER_SOURCE = `#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path


def main() -> int:
    # The interpreter receives [helper_script, "--verify-snapshot", path]; this
    # stand-in ignores the helper script argument and answers the request.
    if len(sys.argv) != 4 or sys.argv[2] != "--verify-snapshot":
        return 2
    leaf = Path(sys.argv[3])
    verdict = os.environ.get("LOOPX_TEST_SNAPSHOT_HELPER_VERDICT", "")
    if verdict == "reject":
        return 1
    if verdict == "garbage":
        sys.stdout.write("<not-json>")
        return 0
    if leaf.is_symlink() or not leaf.is_file():
        return 1
    with leaf.open("rb") as handle:
        info = os.fstat(handle.fileno())
    mask = (1 << 64) - 1
    volume = format(info.st_dev & 0xFFFFFFFF, "08x")
    low = info.st_ino & mask
    if verdict == "wrong-identity":
        low = (low + 1) & mask
    if verdict == "wide-identity":
        # A legal wide low-64 file reference above the 2^53 exact-Number
        # range: it must decode and reach the handle comparison.
        low = 0x0020000000000001
    if verdict == "wide-high-half":
        # A filesystem whose identity exceeds the 64 bits the handle stat can
        # observe: fail closed at the comparison, not at decode.
        sys.stdout.write(json.dumps({
            "volume_serial_number": volume,
            "file_index": format(low, "016x"),
            "file_index_high": "0000000000000001",
        }))
        return 0
    sys.stdout.write(json.dumps({
        "volume_serial_number": volume,
        "file_index": format(low, "016x"),
        "file_index_high": format(info.st_ino >> 64, "016x"),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
`;

/** The faked platform reaches the Windows admission branches on a POSIX host. */
function setProcessPlatformForTest(value: NodeJS.Platform): void {
  Object.defineProperty(process, "platform", {value, configurable: true});
}

/** Run one admission against the Windows branches with a faked helper. */
async function withFakeWindowsAdmission(run: () => Promise<void>): Promise<void> {
  const local = join(process.cwd(), ".local");
  await mkdir(local, {recursive: true});
  const fake = join(await mkdtemp(join(local, "loopx-fake-win-")), "fake-python.py");
  await writeFile(fake, FAKE_WINDOWS_HELPER_SOURCE, {mode: 0o700});
  const originalPlatform = process.platform;
  const originalPython = process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
  setProcessPlatformForTest("win32");
  process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN = fake;
  try {
    await run();
  } finally {
    setProcessPlatformForTest(originalPlatform);
    if (originalPython === undefined) delete process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
    else process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN = originalPython;
    await rm(join(fake, ".."), {recursive: true, force: true});
  }
}

async function rejectedSinkAdmission(path: string): Promise<Error & {
  details?: readonly string[]; code?: string;
}> {
  const caught = await openPrivateResponseSink(path).then(() => null, (error) => error);
  assert.ok(caught instanceof Error, "the sink admission must reject with an Error");
  assert.match(caught.message, /private response sink unavailable or invalid/);
  return caught as Error & {details?: readonly string[]; code?: string};
}

test("windows sink admission accepts the helper verdict for a leaf the by-name stat miscounts", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  // Root cause: a Windows by-name stat can misreport nlink (8.3 alias, filter
  // fast path), so the admission must not add its own nlink gate on top of
  // the helper's exclusive-name verdict.
  const fixture = await hardLinkedPrivateLeaf("response.json");
  if (fixture === null) {
    t.skip("this host cannot create a hard link");
    return;
  }
  const {directory, outside, path, sentinel, bytes} = fixture;
  try {
    await withFakeWindowsAdmission(async () => {
      const file = await openPrivateResponseSink(path);
      try {
        const stat = await file.stat();
        assert.equal(stat.isFile(), true);
        assert.equal(stat.nlink, 2);
        const external = await lstat(sentinel);
        assert.equal(stat.dev, external.dev);
        assert.equal(stat.ino, external.ino);
        assert.deepEqual(await readFile(sentinel), bytes);
      } finally {
        await file.close();
      }
    });
  } finally {
    await removeFixture(directory);
    await removeFixture(outside);
  }
});

test("windows sink admission stays fail-closed when the helper rejects", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await withFakeWindowsAdmission(async () => {
      process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT = "reject";
      try {
        const error = await rejectedSinkAdmission(path);
        assert.deepEqual(error.details, ["private snapshot admission stage: helper; helper exit: 1"]);
      } finally {
        delete process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT;
      }
    });
  } finally {
    await removeFixture(directory);
  }
});

test("windows sink admission pins the opened leaf to the helper-verified identity", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await withFakeWindowsAdmission(async () => {
      process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT = "wrong-identity";
      try {
        const error = await rejectedSinkAdmission(path);
        assert.deepEqual(error.details, ["private snapshot admission stage: leaf-admission"]);
      } finally {
        delete process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT;
      }
    });
  } finally {
    await removeFixture(directory);
  }
});

test("windows sink admission rejects unparseable helper facts", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await withFakeWindowsAdmission(async () => {
      process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT = "garbage";
      try {
        const error = await rejectedSinkAdmission(path);
        assert.deepEqual(error.details, ["private snapshot admission stage: helper-facts"]);
      } finally {
        delete process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT;
      }
    });
  } finally {
    await removeFixture(directory);
  }
});

test("windows sink admission reports a missing helper with a typed recovery hint", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    const originalPlatform = process.platform;
    const originalPython = process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
    delete process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
    try {
      setProcessPlatformForTest("win32");
      const error = await rejectedSinkAdmission(path);
      assert.deepEqual(error.details, ["private snapshot admission stage: helper-availability"]);
      assert.equal(error.code, "invalid_request");
    } finally {
      setProcessPlatformForTest(originalPlatform);
      if (originalPython === undefined) delete process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN;
      else process.env.LOOPX_EFFECT_RUNTIME_PYTHON_BIN = originalPython;
    }
  } finally {
    await removeFixture(directory);
  }
});

// A legal wide low-64 NTFS file reference just above the 2^53 exact-Number
// boundary: sequence bits push real IDs past it, so every identity hop is
// exercised at full width.
const WIDE_LEGAL_FILE_INDEX = 0x0020000000000001n;

test("windows sink admission reaches the handle comparison for a legal wide file id", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  // The receipt keeps the full width, so the admission must not refuse it at
  // decode; the mismatch against this host's real handle is typed downstream.
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await withFakeWindowsAdmission(async () => {
      process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT = "wide-identity";
      try {
        const error = await rejectedSinkAdmission(path);
        assert.deepEqual(error.details, ["private snapshot admission stage: leaf-admission"]);
      } finally {
        delete process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT;
      }
    });
  } finally {
    await removeFixture(directory);
  }
});

test("windows sink admission fails closed when the file identity exceeds the handle width", async (t) => {
  if (process.platform === "win32") {
    t.skip("the fake helper executable needs a POSIX host");
    return;
  }
  const directory = await createFixtureDirectory();
  try {
    const path = join(directory, "response.json");
    await writeFile(path, "", {mode: 0o600});
    await withFakeWindowsAdmission(async () => {
      process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT = "wide-high-half";
      try {
        const error = await rejectedSinkAdmission(path);
        assert.deepEqual(error.details, ["private snapshot admission stage: identity-width"]);
      } finally {
        delete process.env.LOOPX_TEST_SNAPSHOT_HELPER_VERDICT;
      }
    });
  } finally {
    await removeFixture(directory);
  }
});
