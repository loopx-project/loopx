import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import { createHash } from "node:crypto";
import { linkSync } from "node:fs";
import { lstat, mkdir, mkdtemp, open, readFile, rm, stat, symlink, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test, { type TestContext } from "node:test";

import { EffectRuntimeRequestError } from "../../loopx/control_plane/effect_runtime_errors.ts";
import {
  MAX_MUTATION_LOCK_OWNER_BYTES,
  acquireFileMutationLock,
  appendJsonLine,
  appendJsonLineSync,
  claimFileMutationLock,
  mutationLockOwner,
  releaseFileMutationLock,
} from "../../loopx/control_plane/effect_runtime_io.ts";

async function workspace(t: TestContext): Promise<string> {
  const root = await mkdtemp(join(tmpdir(), "loopx-effect-runtime-io-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  return root;
}

for (const scenario of [
  {name: "Windows replacement open recovers", platform: "win32", contended: true, persistent: false, writeFault: false, timeout: 500, code: "EPERM", expected: null},
  {name: "Windows initial permission denial fails", platform: "win32", contended: false, persistent: true, writeFault: false, timeout: 500, code: "EPERM", expected: "EPERM"},
  {name: "Windows persistent replacement denial keeps its error", platform: "win32", contended: true, persistent: true, writeFault: false, timeout: 250, code: "EPERM", expected: "EPERM"},
  {name: "non-Windows replacement denial fails", platform: "linux", contended: true, persistent: false, writeFault: false, timeout: 500, code: "EPERM", expected: "EPERM"},
  {name: "unrelated Windows open failure fails", platform: "win32", contended: true, persistent: false, writeFault: false, timeout: 500, code: "EIO", expected: "EIO"},
  {name: "Windows failure after creation is not retried", platform: "win32", contended: true, persistent: false, writeFault: true, timeout: 500, code: "EPERM", expected: "EPERM"},
  {name: "zero-wait live contention does not gain a retry", platform: "win32", contended: true, persistent: false, writeFault: false, timeout: 0, code: "EPERM", expected: "mutation_lock_timeout"},
]) {
  test(scenario.name, async t => {
    const root = await workspace(t), target = join(root, "state");
    // The persistent replacement case advances its deadline at each injected
    // denial, so a slow first filesystem read cannot consume the retry window.
    // Lock bytes, handles, identities, live-owner checks and release still use
    // the production filesystem owner in an isolated child.
    const script = `
      import assert from "node:assert/strict";
      import * as fs from "node:fs/promises";
      import {mock} from "node:test";
      const [module, target, scenario] = JSON.parse(process.argv[1]);
      const path = target + ".ts-effect.lock";
      let attempts = 0;
      const controlsDeadline = scenario.contended && scenario.persistent;
      let now = Date.now();
      if (controlsDeadline) mock.method(Date, "now", () => now);
      if (scenario.contended) {
        await fs.writeFile(path, JSON.stringify({pid: process.pid, token: "live-holder"}));
      }
      const {default: ignored, ...namedExports} = fs;
      mock.module("node:fs/promises", {namedExports: {...namedExports,
        open: async (file, flags, ...args) => {
          if (file !== path || flags !== "wx") return fs.open(file, flags, ...args);
          attempts++;
          if (scenario.contended && attempts === 1) return fs.open(file, flags, ...args);
          if (scenario.contended && attempts === 2) await fs.rm(path);
          const fault = Object.assign(new Error("controlled filesystem failure"),
            {code: scenario.code, syscall: scenario.writeFault ? "write" : "open"});
          if (!scenario.writeFault && (scenario.persistent || attempts === 2)) {
            if (controlsDeadline) now += scenario.timeout / 2;
            throw fault;
          }
          const handle = await fs.open(file, flags, ...args);
          if (scenario.writeFault) handle.writeFile = async () => { throw fault; };
          return handle;
        },
      }});
      const io = await import(module);
      Object.defineProperty(process, "platform", {value: scenario.platform});
      let code = null;
      const started = Date.now(); // Match the acquisition deadline's clock.
      try {
        const lock = await io.acquireFileMutationLock(target, process.pid, scenario.timeout);
        assert.equal((await io.mutationLockOwner(target)).token, lock.token);
        assert.equal(await io.releaseFileMutationLock(target, lock.token), true);
        await assert.rejects(fs.stat(path), {code: "ENOENT"});
      } catch (error) { code = error.code ?? String(error); }
      if (scenario.writeFault) await assert.rejects(fs.stat(path), {code: "ENOENT"});
      console.log(JSON.stringify({code, attempts, elapsed: Date.now() - started}));
    `;
    const result = spawnSync(process.execPath, [
      "--no-warnings", "--experimental-test-module-mocks", "--experimental-strip-types",
      "--input-type=module", "-e", script,
      JSON.stringify([new URL("../../loopx/control_plane/effect_runtime_io.ts", import.meta.url).href,
        target, scenario]),
    ], {encoding: "utf8", timeout: 10_000});
    assert.equal(result.status, 0, result.stderr);
    const observed = JSON.parse(result.stdout.trim());
    assert.equal(observed.code, scenario.expected);
    if (scenario.expected === null) assert.equal(observed.attempts, 3);
    else if (!scenario.contended || scenario.timeout === 0) assert.equal(observed.attempts, 1);
    else if (scenario.persistent) {
      assert.equal(observed.attempts, 3);
      assert.equal(observed.elapsed, scenario.timeout);
    } else assert.equal(observed.attempts, 2);
  });
}

test("JSONL append starts a new row after an unterminated tail", async t => {
  const root = await workspace(t);
  const path = join(root, "index.jsonl");
  await writeFile(path, '{"interrupted":', "utf8");

  await appendJsonLine(path, {goal_id: "goal-a"});

  assert.equal(
    await readFile(path, "utf8"),
    '{"interrupted":\n{"goal_id":"goal-a"}\n',
  );
});

test("synchronous JSONL append starts a new row after an unterminated tail", async t => {
  const root = await workspace(t);
  const path = join(root, "index.jsonl");
  await writeFile(path, '{"interrupted":', "utf8");

  appendJsonLineSync(path, {goal_id: "goal-a"});

  assert.equal(
    await readFile(path, "utf8"),
    '{"interrupted":\n{"goal_id":"goal-a"}\n',
  );
});

function linkOrSkip(t: TestContext, existing: string, path: string): void {
  try {
    linkSync(existing, path);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "EPERM" || code === "ENOTSUP" || code === "EOPNOTSUPP" || code === "EXDEV" || code === "ENOSYS") {
      t.skip(`hard links are unavailable on this platform (${code})`);
    }
    throw error;
  }
}

async function symlinkOrSkip(t: TestContext, target: string, path: string): Promise<void> {
  try {
    await symlink(target, path);
  } catch (error) {
    const code = (error as NodeJS.ErrnoException).code;
    if (code === "EPERM" || code === "ENOTSUP" || code === "EOPNOTSUPP" || code === "ENOSYS") {
      t.skip(`symbolic links are unavailable on this platform (${code})`);
    }
    throw error;
  }
}

function assertExclusiveAppendRejected(error: unknown, reason: RegExp): void {
  assert.ok(error instanceof EffectRuntimeRequestError);
  assert.equal(error.code, "jsonl_append_not_exclusive");
  assert.match(error.message, reason);
}

for (const scenario of [
  {
    name: "JSONL append",
    append: (path: string, payload: {goal_id: string}) => appendJsonLine(path, payload),
  },
  {
    name: "synchronous JSONL append",
    append: async (path: string, payload: {goal_id: string}) => {
      appendJsonLineSync(path, payload);
    },
  },
]) {
  test(`${scenario.name} refuses a hard-linked target`, async t => {
    const root = await workspace(t);
    const outside = join(root, "outside.jsonl");
    const target = join(root, "runs", "index.jsonl");
    const sentinel = "SENTINEL-OUTSIDE\n";
    await mkdir(join(root, "runs"), { recursive: true });
    await writeFile(outside, sentinel, "utf8");
    linkOrSkip(t, outside, target);
    await assert.rejects(
      () => scenario.append(target, {goal_id: "goal-a"}),
      (error: unknown) => {
        assertExclusiveAppendRejected(error, /hard link/);
        return true;
      },
    );
    assert.equal(await readFile(outside, "utf8"), sentinel);
    assert.equal((await lstat(target)).nlink, 2);
  });

  test(`${scenario.name} refuses a symlink target`, async t => {
    const root = await workspace(t);
    const outside = join(root, "outside.jsonl");
    const target = join(root, "runs", "index.jsonl");
    const sentinel = "SENTINEL-OUTSIDE\n";
    await mkdir(join(root, "runs"), { recursive: true });
    await writeFile(outside, sentinel, "utf8");
    await symlinkOrSkip(t, outside, target);
    await assert.rejects(
      () => scenario.append(target, {goal_id: "goal-a"}),
      (error: unknown) => {
        assertExclusiveAppendRejected(error, /symbolic link/);
        return true;
      },
    );
    assert.equal(await readFile(outside, "utf8"), sentinel);
    assert.equal((await lstat(target)).isSymbolicLink(), true);
  });

  test(`${scenario.name} creates an exclusive file and appends another row`, async t => {
    const root = await workspace(t);
    const path = join(root, "runs", "index.jsonl");
    await scenario.append(path, {goal_id: "goal-a"});
    await scenario.append(path, {goal_id: "goal-b"});
    assert.equal(
      await readFile(path, "utf8"),
      '{"goal_id":"goal-a"}\n{"goal_id":"goal-b"}\n',
    );
    const created = await lstat(path);
    assert.equal(created.isSymbolicLink(), false);
    assert.equal(created.isFile(), true);
    assert.equal(created.nlink, 1);
  });
}

test("zero-wait acquisition retries a reclaimed dead owner but preserves a live owner", async t => {
  const root = await workspace(t), target = join(root, "state");
  const dead = spawnSync(process.execPath, ["-e", "process.exit(0)"]);
  assert.equal(dead.status, 0);
  await writeFile(`${target}.ts-effect.lock`, JSON.stringify({pid: dead.pid, token: "dead"}));
  const acquired = await acquireFileMutationLock(target, process.pid, 0);
  await assert.rejects(acquireFileMutationLock(target, process.pid, 0), {code: "mutation_lock_timeout"});
  assert.equal((await mutationLockOwner(target))?.token, acquired.token);
  assert.equal(await releaseFileMutationLock(target, acquired.token), true);
});

test("token-safe release cannot remove a replacement lock", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const first = await acquireFileMutationLock(target);
  assert.equal(await releaseFileMutationLock(target, first.token), true);

  const replacement = await acquireFileMutationLock(target);
  assert.equal(await releaseFileMutationLock(target, first.token), false);
  assert.deepEqual(await mutationLockOwner(target), {
    pid: process.pid,
    token: replacement.token,
  });
  assert.equal(await releaseFileMutationLock(target, replacement.token), true);
});

test("release cleans its claim when the lock owner is replaced", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const lockPath = `${target}.ts-effect.lock`;
  const first = await acquireFileMutationLock(target);
  const claim = await claimFileMutationLock(target, first.token);
  assert.ok(claim);

  // Simulate a replacement after fence_close has claimed the old token.  The
  // replacement must remain, while the old caller's claim must be retired.
  await writeFile(
    lockPath,
    JSON.stringify({ pid: process.pid, token: "replacement-token" }),
    "utf8",
  );
  assert.equal(
    await releaseFileMutationLock(target, first.token, claim, true),
    false,
  );
  await assert.rejects(stat(claim!.claimPath), { code: "ENOENT" });
  assert.deepEqual(await mutationLockOwner(target), {
    pid: process.pid,
    token: "replacement-token",
  });

  await rm(lockPath, { force: true });
});

test("malformed stale lock owners are reclaimable without path traversal", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const lockPath = `${target}.ts-effect.lock`;
  await writeFile(
    lockPath,
    JSON.stringify({ pid: process.pid, token: "   " }),
    "utf8",
  );
  const old = new Date(Date.now() - 60_000);
  await utimes(lockPath, old, old);

  const claim = await claimFileMutationLock(target, "../unsafe/token");
  assert.ok(claim);
  assert.match(claim!.claimPath, /\.claim\.[a-f0-9]{64}$/u);
  await rm(claim!.claimPath, { force: true });

  const acquired = await acquireFileMutationLock(target);
  assert.equal((await mutationLockOwner(target))?.token, acquired.token);
  assert.equal(await releaseFileMutationLock(target, acquired.token), true);
});

test("invalid UTF-8 follows the same publication grace and reclaim path as malformed JSON", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const lockPath = `${target}.ts-effect.lock`;
  const owner = {pid: process.pid, token: "valid-\uFFFD"};
  await writeFile(lockPath, JSON.stringify(owner));
  assert.deepEqual(await mutationLockOwner(target), owner);

  // Lossy UTF-8 decoding would still leave a parseable record with a live PID.
  const truncated = Buffer.concat([
    Buffer.from(`{"pid":${process.pid},"token":"truncated-`),
    Buffer.from([0xc3]),
    Buffer.from('"}'),
  ]);
  await writeFile(lockPath, truncated);
  assert.equal(await mutationLockOwner(target), null);
  await assert.rejects(acquireFileMutationLock(target, process.pid, 0), {code: "mutation_lock_timeout"});
  assert.deepEqual(await readFile(lockPath), truncated);

  const old = new Date(Date.now() - 60_000);
  await utimes(lockPath, old, old);
  const acquired = await acquireFileMutationLock(target, process.pid, 0);
  assert.deepEqual(await mutationLockOwner(target), {pid: process.pid, token: acquired.token});
  await assert.rejects(acquireFileMutationLock(target, process.pid, 0), {code: "mutation_lock_timeout"});
  assert.equal(await releaseFileMutationLock(target, acquired.token), true);
  await assert.rejects(stat(lockPath), {code: "ENOENT"});
});

test("blank mutation lock tokens are not treated as valid owners", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const lockPath = `${target}.ts-effect.lock`;
  await writeFile(
    lockPath,
    JSON.stringify({ pid: process.pid, token: "" }),
    "utf8",
  );
  assert.equal(await mutationLockOwner(target), null);
});

test("acquire rejects success when its lock inode is replaced before owner publication", async (t) => {
  const root = await workspace(t);
  const target = join(root, "state");
  const lockPath = `${target}.ts-effect.lock`;
  const replacement = { pid: process.pid, token: "replacement-token" };
  const probe = await open(join(root, "probe"), "w");
  const prototype = Object.getPrototypeOf(probe) as {
    writeFile(data: string, encoding: BufferEncoding): Promise<void>;
  };
  await probe.close();
  const writeFileToHandle = prototype.writeFile;
  let replaced = false;

  prototype.writeFile = async function (data, encoding) {
    if (!replaced) {
      replaced = true;
      await rm(lockPath, { force: true });
      await writeFile(lockPath, JSON.stringify(replacement), "utf8");
    }
    await writeFileToHandle.call(this, data, encoding);
  };

  try {
    await assert.rejects(
      acquireFileMutationLock(target, process.pid, 0),
      { code: "mutation_lock_timeout" },
    );
    assert.equal(replaced, true);
    assert.deepEqual(await mutationLockOwner(target), replacement);
  } finally {
    prototype.writeFile = writeFileToHandle;
    await rm(lockPath, { force: true });
  }
});

function assertUnsafeMutationLockRejected(error: unknown, reason: RegExp): void {
  assert.ok(error instanceof EffectRuntimeRequestError);
  assert.equal(error.code, "mutation_lock_path_unsafe");
  assert.match(error.message, reason);
}

test("acquire fails closed on live symlink, dangling symlink, hard link, and directory lock paths", async (t) => {
  const root = await workspace(t);

  // Live symlink pointing to a stale victim file must not be followed or unlinked.
  const targetLive = join(root, "live-link-state");
  const lockLive = `${targetLive}.ts-effect.lock`;
  const victim = join(root, "victim.json");
  const victimBody = JSON.stringify({ pid: 999_999_999, token: "victim-token" });
  await writeFile(victim, victimBody, "utf8");
  const old = new Date(Date.now() - 60_000);
  await utimes(victim, old, old);
  await symlinkOrSkip(t, victim, lockLive);

  assert.equal(await mutationLockOwner(targetLive), null);
  await assert.rejects(
    () => acquireFileMutationLock(targetLive, process.pid, 500),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /symbolic link/);
      return true;
    },
  );
  assert.equal((await lstat(lockLive)).isSymbolicLink(), true);
  assert.equal(await readFile(victim, "utf8"), victimBody);
  assert.equal(await releaseFileMutationLock(targetLive, "victim-token"), false);
  assert.equal((await lstat(lockLive)).isSymbolicLink(), true);

  // Dangling symlink must fail immediately instead of spinning until lock timeout.
  const targetDangling = join(root, "dangling-link-state");
  const lockDangling = `${targetDangling}.ts-effect.lock`;
  await symlinkOrSkip(t, join(root, "missing-target"), lockDangling);
  await assert.rejects(
    () => acquireFileMutationLock(targetDangling, process.pid, 500),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /symbolic link/);
      return true;
    },
  );
  assert.equal((await lstat(lockDangling)).isSymbolicLink(), true);

  // Hard-linked lock file must fail closed without touching the outside file.
  const targetHard = join(root, "hard-link-state");
  const lockHard = `${targetHard}.ts-effect.lock`;
  const outside = join(root, "outside-hard.json");
  await writeFile(outside, victimBody, "utf8");
  await utimes(outside, old, old);
  linkOrSkip(t, outside, lockHard);
  assert.equal(await mutationLockOwner(targetHard), null);
  await assert.rejects(
    () => acquireFileMutationLock(targetHard, process.pid, 500),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /hard link/);
      return true;
    },
  );
  assert.equal(await readFile(outside, "utf8"), victimBody);
  assert.equal((await lstat(lockHard)).nlink, 2);

  // Directory at lock path must fail closed immediately and stay intact.
  const targetDir = join(root, "dir-lock-state");
  const lockDir = `${targetDir}.ts-effect.lock`;
  await mkdir(lockDir);
  await utimes(lockDir, old, old);
  assert.equal(await mutationLockOwner(targetDir), null);
  await assert.rejects(
    () => acquireFileMutationLock(targetDir, process.pid, 500),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /exclusive regular file/);
      return true;
    },
  );
  assert.equal((await lstat(lockDir)).isDirectory(), true);
});

test("claimFileMutationLock fails closed on symlinked or hard-linked claim paths", async (t) => {
  const root = await workspace(t);
  const target = join(root, "claim-target");
  const token = "claim-test-token";
  const tokenDigest = createHash("sha256").update(token, "utf8").digest("hex");
  const claimPath = `${target}.ts-effect.lock.claim.${tokenDigest}`;
  const victim = join(root, "claim-victim.txt");
  await writeFile(victim, "preserve-me\n", "utf8");

  await symlinkOrSkip(t, victim, claimPath);
  await assert.rejects(
    () => claimFileMutationLock(target, token),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /symbolic link/);
      return true;
    },
  );
  assert.equal((await lstat(claimPath)).isSymbolicLink(), true);
  assert.equal(await readFile(victim, "utf8"), "preserve-me\n");
  await rm(claimPath);

  linkOrSkip(t, victim, claimPath);
  await assert.rejects(
    () => claimFileMutationLock(target, token),
    (error: unknown) => {
      assertUnsafeMutationLockRejected(error, /hard link/);
      return true;
    },
  );
  assert.equal((await lstat(claimPath)).nlink, 2);
  assert.equal(await readFile(victim, "utf8"), "preserve-me\n");
});

test("symlinked or hard-linked abandonment markers cannot steal a live mutation lock", async (t) => {
  const root = await workspace(t);
  const target = join(root, "abandon-target");
  const lockPath = `${target}.ts-effect.lock`;
  const held = await acquireFileMutationLock(target);
  const digest = createHash("sha256").update(held.token, "utf8").digest("hex");
  const abandonment = `${lockPath}.abandoned.${digest}`;
  const victim = join(root, "abandon-victim.txt");
  await writeFile(victim, "victim\n", "utf8");

  try {
    await symlinkOrSkip(t, victim, abandonment);
    await assert.rejects(
      acquireFileMutationLock(target, process.pid, 0),
      { code: "mutation_lock_timeout" },
    );
    assert.deepEqual(await mutationLockOwner(target), {
      pid: process.pid,
      token: held.token,
    });
    assert.equal((await lstat(abandonment)).isSymbolicLink(), true);
    assert.equal(await readFile(victim, "utf8"), "victim\n");
    await rm(abandonment);

    linkOrSkip(t, victim, abandonment);
    await assert.rejects(
      acquireFileMutationLock(target, process.pid, 0),
      { code: "mutation_lock_timeout" },
    );
    assert.deepEqual(await mutationLockOwner(target), {
      pid: process.pid,
      token: held.token,
    });
    assert.equal((await lstat(abandonment)).nlink, 2);
    await rm(abandonment);

    // A genuine exclusive regular abandonment marker still allows reclaim.
    await writeFile(abandonment, "", "utf8");
    const reclaimed = await acquireFileMutationLock(target, process.pid, 0);
    assert.notEqual(reclaimed.token, held.token);
    await assert.rejects(lstat(abandonment), { code: "ENOENT" });
    assert.equal(await releaseFileMutationLock(target, reclaimed.token), true);
  } finally {
    await releaseFileMutationLock(target, held.token, null, true);
  }
});

test("oversized or non-positive-pid mutation lock owners are rejected safely", async (t) => {
  const root = await workspace(t);
  const target = join(root, "bounded-owner");
  const lockPath = `${target}.ts-effect.lock`;

  for (const invalidPid of [0, -1]) {
    await writeFile(lockPath, JSON.stringify({ pid: invalidPid, token: "bad-pid" }), "utf8");
    assert.equal(await mutationLockOwner(target), null);
  }

  const oversized = JSON.stringify({
    pid: process.pid,
    token: "valid-token",
    padding: "x".repeat(MAX_MUTATION_LOCK_OWNER_BYTES + 64),
  });
  await writeFile(lockPath, oversized, "utf8");
  assert.equal(await mutationLockOwner(target), null);
  await assert.rejects(
    acquireFileMutationLock(target, process.pid, 0),
    { code: "mutation_lock_timeout" },
  );

  const old = new Date(Date.now() - 60_000);
  await utimes(lockPath, old, old);
  const acquired = await acquireFileMutationLock(target, process.pid, 0);
  assert.deepEqual(await mutationLockOwner(target), {
    pid: process.pid,
    token: acquired.token,
  });
  assert.equal(await releaseFileMutationLock(target, acquired.token), true);
});
