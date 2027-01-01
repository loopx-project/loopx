import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import type { AuthorityStore } from "../../loopx/control_plane/coordination/authority_store.ts";
import { FileAuthorityStore } from "../../loopx/control_plane/coordination/file_authority_store.ts";
import { SqliteAuthorityStore } from "../../loopx/control_plane/coordination/sqlite_authority_store.ts";
import { closeSqliteAuthorityHandles } from "../../loopx/control_plane/coordination/sqlite_authority_pool.ts";
import { canonicalAuthoritySha256 } from "../../loopx/control_plane/coordination/authority_store_codec.ts";
import {
  classifyPromotionEvidence,
  commitPromotionAndReadBack,
  observePromotionReceipt,
  readPromotionReceipt,
  type PromotionEvidenceClass,
  type PromotionEvidenceObservation,
  type PromotionEvidenceVerdict,
} from "../../loopx/control_plane/coordination/promotion_receipt.ts";

const projection = { goal_id: "goal-a", todos: [], leases: [], handoff_mode: "hard_lease" };
const identity = {
  operation_id: "promotion",
  receipt: { schema_version: "promotion-test-receipt", operation_id: "promotion", plan: "reviewed" },
  projection_sha256: canonicalAuthoritySha256(projection),
};

const exact = "exact_match";
const absent = "confirmed_absence";
const unknown = "unknown";
const conflict = "contradictory";
const columns = ["empty", "other", "divergent", "matching", "unavailable"] as const;
const expected = {
  missing:     [absent, absent, conflict, conflict, unknown],
  matching:    [conflict, conflict, conflict, exact, unknown],
  mismatch:    [conflict, conflict, conflict, conflict, unknown],
  unavailable: [unknown, unknown, unknown, unknown, unknown],
} as const satisfies Record<PromotionEvidenceObservation["receipt"], readonly PromotionEvidenceClass[]>;
type Receipt = keyof typeof expected;
type Lineage = typeof columns[number];

const leanVerdict = { exact_match: "exactMatch", confirmed_absence: "confirmedAbsence", unknown, contradictory: conflict };
// Top-level node:test cases run serially. Batch their witnesses into one Lean invocation.
const examples: string[] = [];

function check(receipt: Receipt, lineage: Lineage, actual: PromotionEvidenceVerdict, revision?: string) {
  const evidence_class = expected[receipt][columns.indexOf(lineage)];
  const reason_code = receipt === "unavailable" ? "receipt_offline"
    : lineage === "unavailable" ? "journal_offline"
    : evidence_class === absent ? "local_authority_promotion_receipt_missing"
    : receipt === "mismatch" ? "local_authority_promotion_identity_mismatch"
    : "local_authority_promotion_lineage_mismatch";
  assert.deepEqual(actual, evidence_class === exact
    ? { evidence_class, provider_revision: revision, cursor: "1" }
    : { evidence_class, reason_code }, `${receipt} / ${lineage}`);
  examples.push(`example : classify .${receipt} .${lineage} = .${leanVerdict[actual.evidence_class]} := by decide`);
}

test("every receipt and lineage pair has exactly one recovery verdict", () => {
  for (const receipt of Object.keys(expected) as Receipt[]) {
    for (const column of columns) {
      const lineage = column === "unavailable" ? { reason_code: "journal_offline" } : column;
      const observation: PromotionEvidenceObservation = receipt === "unavailable"
        ? { receipt, reason_code: "receipt_offline", lineage }
        : receipt === "matching" ? { receipt, provider_revision: "r1", cursor: "1", lineage }
        : { receipt, lineage };
      check(receipt, column, classifyPromotionEvidence(observation), "r1");
    }
  }
});

function override(store: AuthorityStore, methods: Partial<AuthorityStore>): AuthorityStore {
  return new Proxy(store, {
    get(target, key) {
      const member = Reflect.get(methods, key) ?? Reflect.get(target, key);
      return typeof member === "function" ? member.bind(target) : member;
    },
  });
}

for (const Store of [FileAuthorityStore, SqliteAuthorityStore]) {
  async function createStore(t: test.TestContext) {
    const root = await mkdtemp(join(tmpdir(), "promotion-receipt-"));
    const open = () => new Store(root, "goal-a");
    const initial = open();
    const close = () => {
      if (initial instanceof SqliteAuthorityStore) closeSqliteAuthorityHandles(initial.path);
    };
    t.after(async () => { close(); await rm(root, { recursive: true, force: true }); });
    return { initial, reopen() { close(); return open(); } };
  }

  test(`${Store.name} empty journal confirms absence`, async t => {
    const { initial } = await createStore(t);
    check("missing", "empty", await observePromotionReceipt(initial, identity));
    assert.deepEqual(await readPromotionReceipt(initial, identity), {
      matched: false, reason_code: "local_authority_promotion_receipt_missing",
    });
  });

  async function fixture(t: test.TestContext) {
    const { initial, reopen } = await createStore(t);
    const { commit, readback } = await commitPromotionAndReadBack(initial, identity, projection, { kind: "promotion" });
    assert.equal(commit?.status, "applied");
    const revision = commit.provider_revision;
    assert.deepEqual(readback, { matched: true, provider_revision: revision, cursor: "1" });
    return { store: reopen(), reopen, revision };
  }

  test(`${Store.name} reopens the original proof before and after later commits`, async t => {
    const { store, reopen, revision } = await fixture(t);
    check("matching", "matching", await observePromotionReceipt(store, identity), revision);
    const later = await store.commitAuthority({
      expected_provider_revision: revision, operation_id: "later", events: [], receipts: [],
      next_projection: { ...projection, updated: true },
    });
    assert.equal(later.status, "applied");
    assert.equal(later.cursor, "2");
    const reopened = reopen();
    check("matching", "matching", await observePromotionReceipt(reopened, identity), revision);
    assert.deepEqual(await readPromotionReceipt(reopened, identity), {
      matched: true, provider_revision: revision, cursor: "1",
    });
  });

  // Inject faults at the read boundary, leaving the durable transaction untouched.
  for (const [mutation, receipt, lineage] of [
    ["receipt_revision", "matching", "divergent"],
    ["receipt_cursor", "matching", "divergent"],
    ["receipt_content", "mismatch", "matching"],
    ["first_revision", "matching", "divergent"],
    ["first_cursor", "matching", "divergent"],
    ["first_receipt", "matching", "divergent"],
    ["first_projection", "matching", "divergent"],
    ["first_operation", "matching", "other"],
    ["empty_lineage", "matching", "empty"],
    ["missing_receipt", "missing", "divergent"],
  ] as const) {
    test(`${Store.name} promotion proof rejects ${mutation} divergence`, async t => {
      const { store } = await fixture(t);
      const proxy = override(store, {
        async readReceipt(operation) {
          const found = await store.readReceipt(operation);
          assert.equal(found.status, "found");
          if (mutation === "missing_receipt") return { status: "missing" };
          if (mutation === "receipt_revision") return { ...found, provider_revision: "another-revision" };
          if (mutation === "receipt_cursor") return { ...found, cursor: "2" };
          if (mutation === "receipt_content") return { ...found, receipts: [{ wrong: true }] };
          return found;
        },
        async scanCommitted(after, limit) {
          assert.deepEqual([after, limit], [null, 1]);
          const page = await store.scanCommitted(after, limit);
          assert.equal(page.status, "page");
          const first = structuredClone(page.transactions[0]);
          if (mutation === "first_revision") first.provider_revision = "another-revision";
          if (mutation === "first_cursor") first.cursor = "2";
          if (mutation === "first_receipt") first.receipts = [{ wrong: true }];
          if (mutation === "first_projection") first.projection = { wrong: true };
          if (mutation === "first_operation") first.operation_id = "another-operation";
          return { ...page, transactions: mutation === "empty_lineage" ? [] : [first] };
        },
      });
      const before = await store.loadAuthority();
      const verdict = await observePromotionReceipt(proxy, identity);
      check(receipt, lineage, verdict);
      assert.equal(verdict.evidence_class, conflict);
      assert.deepEqual(await readPromotionReceipt(proxy, identity), { matched: false, reason_code: verdict.reason_code });
      assert.deepEqual(await store.loadAuthority(), before);
    });
  }

  test(`${Store.name} provider failures retain their reason even with missing receipts`, async t => {
    const { store } = await fixture(t);
    for (const status of ["failed", "unavailable"] as const) {
      for (const receipt of ["unavailable", "missing", "matching", "mismatch"] as const) {
        const proxy = override(store, {
          async readReceipt(operation) {
            if (receipt === "unavailable") return { status, reason_code: "receipt_offline", reason: "offline" };
            return store.readReceipt(operation);
          },
          async scanCommitted() {
            assert.notEqual(receipt, "unavailable");
            return { status, reason_code: "journal_offline", reason: "offline" };
          },
        });
        const request = receipt === "missing" ? { ...identity, operation_id: "other-operation" }
          : receipt === "mismatch" ? { ...identity, receipt: { wrong: true } } : identity;
        const verdict = await observePromotionReceipt(proxy, request);
        check(receipt, "unavailable", verdict);
        assert.equal(verdict.evidence_class, unknown);
        assert.deepEqual(await readPromotionReceipt(proxy, request), { matched: false, reason_code: verdict.reason_code });
      }
    }
    const throwing = override(store, { async readReceipt() { throw new Error("receipt transport unavailable"); } });
    await assert.rejects(readPromotionReceipt(throwing, identity), /receipt transport unavailable/);
  });

  test(`${Store.name} failed commit evidence cannot be upgraded by an unrelated successful receipt`, async t => {
    const { store } = await fixture(t);
    let attempts = 0;
    const proxy = override(store, {
      async commitAuthority() {
        attempts++;
        throw new Error("uncertain transport outcome");
      },
    });
    const other = { ...identity, operation_id: "other-operation" };
    const result = await commitPromotionAndReadBack(proxy, other, projection, {});
    assert.equal(result.interrupted, true);
    assert.equal(result.commit, null);
    assert.deepEqual(result.readback, { matched: false, reason_code: "local_authority_promotion_receipt_missing" });
    assert.equal(attempts, 1, "the helper never blindly retries a business commit");
    check("missing", "other", await observePromotionReceipt(store, other));
  });
}

test("Lean agrees with the decision table and both providers", async t => {
  if (!examples.length) return t.skip("No promotion evidence cases selected");
  const model = await readFile(new URL("../models/promotion_receipt/PromotionReceipt.lean", import.meta.url), "utf8");
  const lean = spawnSync(process.env.LEAN_BIN || "lean", ["-DwarningAsError=true", "--stdin"], {
    input: [model, "open PromotionReceipt", ...examples].join("\n"), encoding: "utf8",
  });
  if (lean.error && "code" in lean.error && lean.error.code === "ENOENT") return t.skip("Lean is not installed");
  assert.ifError(lean.error);
  assert.equal(lean.status, 0, lean.stdout + lean.stderr);
});
