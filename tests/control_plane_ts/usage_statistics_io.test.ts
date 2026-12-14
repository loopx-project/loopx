import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, mkdir, readFile, rm, stat, symlink, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import {
  configure,
  inspect,
  STATE_SCHEMA,
} from "../../loopx/control_plane/runtime/usage_statistics.ts";
import { readCodexTiming } from "../../loopx/control_plane/runtime/usage_statistics_codex.ts";
import { cycleObservations } from "../../loopx/control_plane/runtime/usage_statistics_cycles.ts";
import { goalPreview } from "../../loopx/control_plane/runtime/usage_statistics_goals.ts";
import { installationPreview } from "../../loopx/control_plane/runtime/usage_statistics_installation.ts";
import { openRegularFile, readBoundedRegularUtf8 } from "../../loopx/control_plane/runtime/usage_statistics_io.ts";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");
const CLI_ENTRY = join(REPO_ROOT, "loopx/control_plane/runtime/usage_statistics_cli.ts");
const VALID_UUID = "11111111-1111-4111-8111-111111111111";
const VALID_SHA = "a".repeat(64);
const TEST_CTX = {
  env: { LOOPX_USAGE_PING: "0" },
  version: "2.4.3",
  python: "3.12",
  channel: "source",
};

function makeFifo(targetPath: string): boolean {
  if (process.platform === "win32") return false;
  const result = spawnSync("mkfifo", [targetPath], { encoding: "utf8" });
  return result.status === 0;
}

test("readBoundedRegularUtf8 supports valid UTF-8, BOM, and symlinks while rejecting directories, oversized files, and invalid UTF-8", async () => {
  const root = await mkdtemp(join(tmpdir(), "loopx-usage-io-"));
  try {
    const regular = join(root, "valid.json");
    await writeFile(regular, Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), Buffer.from('{"ok":true}', "utf8")]));
    assert.equal(await readBoundedRegularUtf8(regular, 64, "too_large"), '{"ok":true}');

    const link = join(root, "link.json");
    await symlink(regular, link);
    assert.equal(await readBoundedRegularUtf8(link, 64, "too_large"), '{"ok":true}');

    const dir = join(root, "dir");
    await mkdir(dir);
    await assert.rejects(
      () => readBoundedRegularUtf8(dir, 64, "too_large"),
      /usage_state_not_regular_file|EISDIR/,
    );

    const large = join(root, "large.json");
    await writeFile(large, "x".repeat(128), "utf8");
    await assert.rejects(
      () => readBoundedRegularUtf8(large, 64, "custom_too_large"),
      /custom_too_large/,
    );

    const badUtf8 = join(root, "bad-utf8.json");
    await writeFile(badUtf8, Buffer.from([0xff, 0xfe, 0xfd]));
    await assert.rejects(() => readBoundedRegularUtf8(badUtf8, 64, "too_large"));
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("POSIX FIFOs never block usage_statistics readers, sidecar previews, Codex timing, or disable repair", async (t) => {
  if (process.platform === "win32") {
    t.skip("POSIX FIFOs are not supported on Windows");
    return;
  }
  const root = await mkdtemp(join(tmpdir(), "loopx-usage-fifo-"));
  try {
    const statePath = join(root, "usage-ping.json");
    if (!makeFifo(statePath)) {
      t.skip("mkfifo unavailable in test environment");
      return;
    }
    const fifoLink = join(root, "fifo-link.json");
    await symlink(statePath, fifoLink);

    const start = Date.now();
    await assert.rejects(() => openRegularFile(statePath), /usage_state_not_regular_file/);
    await assert.rejects(() => openRegularFile(fifoLink), /usage_state_not_regular_file/);
    await assert.rejects(() => inspect(statePath, TEST_CTX), /usage_state_invalid/);
    await assert.rejects(() => goalPreview(statePath, VALID_UUID), /usage_state_not_regular_file/);
    await assert.rejects(() => installationPreview(statePath, VALID_UUID, VALID_UUID), /usage_state_not_regular_file/);
    await assert.rejects(
      () => cycleObservations(statePath, VALID_UUID, Date.now(), {
        key: VALID_SHA,
        lane: VALID_SHA,
        turn: null,
        phase: "start",
        at: Date.now(),
        host: "codex",
      }),
      /usage_state_not_regular_file/,
    );
    await assert.rejects(
      () => readCodexTiming(statePath, "thread-1", undefined, Date.now(), VALID_SHA, "codex"),
      /usage_state_not_regular_file/,
    );
    assert.ok(Date.now() - start < 2000, "FIFO rejection must be non-blocking");

    // Explicit disable must repair a FIFO into a regular disabled JSON file.
    const repaired = await configure(statePath, TEST_CTX, "disable");
    assert.equal(repaired.consent, "disabled");
    assert.equal((await stat(statePath)).isFile(), true);
    const parsed = JSON.parse(await readFile(statePath, "utf8")) as { schema: string; consent: string };
    assert.equal(parsed.schema, STATE_SCHEMA);
    assert.equal(parsed.consent, "disabled");

    // Enabled state with FIFO sidecars (.goals / .installation) must still inspect promptly.
    await configure(statePath, TEST_CTX, "enable");
    assert.equal(makeFifo(statePath + ".goals"), true);
    assert.equal(makeFifo(statePath + ".installation"), true);
    const inspectStart = Date.now();
    const status = await inspect(statePath, TEST_CTX);
    assert.ok(Date.now() - inspectStart < 2000, "inspect with FIFO sidecars must not block");
    assert.equal(status.consent, "enabled");
    assert.equal(status.goal_preview, null);
    assert.equal(status.installation_preview, null);
  } finally {
    await rm(root, { recursive: true, force: true });
  }
});

test("usage_statistics_cli rejects blank and NUL-byte request paths without leaking details", () => {
  for (const badPath of ["", "   ", "\t\n", "/tmp/bad\0path.json"]) {
    const payload = JSON.stringify({
      action: "status",
      path: badPath,
      facts: { version: "2.4.3", python: "3.12", channel: "source" },
    });
    const proc = spawnSync(
      process.execPath,
      ["--no-warnings", "--experimental-strip-types", CLI_ENTRY],
      { input: payload, encoding: "utf8", timeout: 4000 },
    );
    assert.equal(proc.status, 1);
    assert.equal(proc.stderr, "");
    assert.deepEqual(JSON.parse(proc.stdout), { error: "usage_statistics_unavailable" });
  }
});
