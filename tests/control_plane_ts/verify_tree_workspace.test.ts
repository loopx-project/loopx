import assert from "node:assert/strict";
import test from "node:test";
import {
  withLocalVerifyTreeWorkspace,
  type VerifyTreeWorkspaceProvider,
} from "../../loopx/control_plane/verify_tree/index.ts";

const source = { repository: "fixture", commit: "a".repeat(40), preferSnapshotOrFork: true };

test("checkout identity and teardown are required before execution", async () => {
  let cleanups = 0;
  const checkout = {
    cwd: process.cwd(), commit: source.commit,
    async teardown() { cleanups++; },
  };
  const exec = async () => assert.fail("unexpected execution");
  for (const invalid of [{ commit: "b".repeat(40) }, { cwd: "relative" }]) {
    await assert.rejects(withLocalVerifyTreeWorkspace(source, exec, {
      prepare: async () => ({ ...checkout, ...invalid }),
    }), /requested commit/u);
  }
  assert.equal(cleanups, 2);
  // A JavaScript host can supply an incomplete handle.
  const incomplete = { prepare: async () => ({ cwd: checkout.cwd, commit: checkout.commit }) };
  // @ts-expect-error A prepared checkout must carry its release operation.
  await assert.rejects(withLocalVerifyTreeWorkspace(source, exec, incomplete), /requires teardown/u);
});

test("a failed teardown suppresses success and preserves any execution error", async () => {
  const cleanup = new Error("cleanup");
  const execution = new Error("execution");
  let attempts = 0;
  const provider: VerifyTreeWorkspaceProvider = {
    prepare: async ({ commit }) => ({
      cwd: process.cwd(), commit,
      async teardown() { attempts++; throw cleanup; },
    }),
  };
  await assert.rejects(withLocalVerifyTreeWorkspace(source, async () => 1, provider),
    error => error === cleanup);
  await assert.rejects(withLocalVerifyTreeWorkspace(source, async () => { throw execution; }, provider),
    error => error instanceof AggregateError && error.errors.length === 2 &&
      error.errors[0] === execution && error.errors[1] === cleanup);
  assert.equal(attempts, 2);
});
