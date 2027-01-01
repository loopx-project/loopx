import assert from "node:assert/strict";
import {spawnSync} from "node:child_process";
import {mkdtemp, readFile, rm} from "node:fs/promises";
import {tmpdir} from "node:os";
import {join} from "node:path";
import test from "node:test";
import type {JsonObject} from "../../loopx/control_plane/effect_program.ts";
import {canonicalAuthoritySha256} from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {FileAuthorityStore} from "../../loopx/control_plane/coordination/file_authority_store.ts";
import {SqliteAuthorityStore} from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import {closeAllSqliteAuthorityHandles} from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import {HANDOFF_MODES, EXECUTION_HANDOFF_MODES} from "../../loopx/control_plane/coordination/handoff_mode_policy.ts";
import {executeHandoffModeSet} from "../../loopx/control_plane/coordination/handoff_mode_transaction.ts";
import {authorityProjectionFixture} from "./authority_projection_fixture.ts";

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  test(`${Store.name}: handoff receipt must describe the sealed transition`, async t => {
    const root = await mkdtemp(join(tmpdir(), "mode-receipt-"));
    const close = () => {
      if (Store === SqliteAuthorityStore) closeAllSqliteAuthorityHandles();
    };
    t.after(async () => {
      close();
      await rm(root, {recursive: true, force: true});
    });
    const examples: string[] = [];
    for (const previous of HANDOFF_MODES) {
      for (const target of EXECUTION_HANDOFF_MODES) {
        const goal_id = `mode-${previous}-${target}`;
        const reopen = () => {
          close();
          return new Store(root, goal_id);
        };
        const request = {goal_id, operation_id: "set-mode", requested_mode: target,
          observed_at: "2026-09-13T00:00:00Z", dry_run: false};
        const initial = {...authorityProjectionFixture(goal_id, []), handoff_mode: previous};
        const seed = await reopen().commitAuthority({operation_id: "seed", expected_provider_revision: null,
          next_projection: initial, events: [], receipts: []});
        assert.equal(seed.status, "applied");
        const changed = previous !== target;
        const decision = {goal_id, operation_id: request.operation_id, previous_mode: previous,
          previous_mode_valid: true, handoff_mode: target, changed};
        const preview = await executeHandoffModeSet(reopen(), {...request, dry_run: true});
        assert.partialDeepStrictEqual(preview, {...decision, status: "planned"});
        assert.deepEqual(await reopen().readReceipt(request.operation_id), {status: "missing"});

        // Flip only the historical bit on read. Leave the durable transaction intact.
        const contradictory = () => {
          const store = reopen();
          const read = store.readReceipt.bind(store);
          store.readReceipt = async id => {
            const row = await read(id);
            if (row.status !== "found") return row;
            const copy = structuredClone(row);
            (copy.receipts[0].decision as JsonObject).changed = !changed;
            return copy;
          };
          return store;
        };
        const result = await executeHandoffModeSet(contradictory(), request);
        assert.partialDeepStrictEqual(result, {status: "failed", changed: false,
          reason_code: "invalid_coordination_command_receipt"}, goal_id);

        const observe = async () => ({
          head: await reopen().loadAuthority(),
          page: await reopen().scanCommitted(null, 3),
          receipt: await reopen().readReceipt(request.operation_id),
        });
        const after = await observe();
        assert.equal(after.head.status, "loaded");
        assert.deepEqual(after.head.head, {...initial, handoff_mode: target});
        assert.equal(after.page.status, "page");
        assert.equal(after.page.has_more, false);
        assert.deepEqual(after.page.transactions.map(row => row.operation_id), ["seed", request.operation_id]);
        const [before, sealed] = after.page.transactions;
        assert.deepEqual(before.projection, initial);
        assert.deepEqual(sealed.projection, after.head.head);
        assert.deepEqual(sealed.events, changed ? [{schema_version: "loopx_handoff_mode_changed_v0", ...decision}] : []);
        const receipts = [{schema_version: "loopx_coordination_handoff_mode_receipt_v0", goal_id,
          operation_id: request.operation_id, request_sha256: canonicalAuthoritySha256({goal_id, requested_mode: target}),
          decision}];
        assert.deepEqual(sealed.receipts, receipts);
        assert.deepEqual(after.receipt, {status: "found", cursor: after.head.cursor,
          provider_revision: after.head.provider_revision, receipts});

        assert.equal(after.receipt.status, "found");
        const recorded = after.receipt.receipts[0].decision as JsonObject;
        const modes = `.${before.projection.handoff_mode} .${request.requested_mode}`;
        examples.push(`example : transition ${modes} = (${preview.changed}, .${sealed.projection.handoff_mode}, ${sealed.events.length}) := rfl`);
        for (const flip of [false, true]) {
          const replay = await executeHandoffModeSet(flip ? contradictory() : reopen(), request);
          assert.equal(replay.changed, false);
          if (flip) {
            assert.equal(replay.status, "failed");
            assert.equal(replay.reason_code, "invalid_coordination_command_receipt");
          } else {
            assert.equal(replay.status, "replayed");
            assert.equal(replay.projection_delivery, changed ? "pending" : "not_required");
          }
          assert.deepEqual(await observe(), after);
          const outcome = replay.status === "failed" ? "reject" :
            replay.projection_delivery === "pending" ? "pending" : "notRequired";
          examples.push(`example : recover ${modes} ${flip ? !recorded.changed : recorded.changed} = .${outcome} := rfl`);
        }
      }
    }
    await t.test("Lean agrees with six transitions and twelve replay outcomes", async t => {
      assert.equal(examples.length, 18);
      const model = await readFile(new URL("../models/handoff_mode/HandoffModeReceipt.lean", import.meta.url), "utf8");
      const check = spawnSync(process.env.LEAN_BIN ?? "lean", ["-DwarningAsError=true", "--stdin"],
        {input: [model, "open HandoffModeReceipt", ...examples, ""].join("\n"), encoding: "utf8"});
      if (check.error && "code" in check.error && check.error.code === "ENOENT") return t.skip("Lean unavailable");
      assert.ifError(check.error);
      assert.equal(check.status, 0, check.stdout + check.stderr);
    });
  });
}
