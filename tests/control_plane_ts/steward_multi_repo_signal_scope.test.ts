import assert from "node:assert/strict";
import test from "node:test";

import {
  normalizeStewardSignalMonitorScope,
  observeStewardSignalMonitor,
} from "../../loopx/control_plane/collaboration/steward_managed_mode.ts";

function makeApprovedPr(
  number: number,
  headRefOid: string,
  options: { repository?: string; declaration?: string } = {},
) {
  const declaration = options.declaration ?? "model_agent · gpt-6.2-sol · OpenAI";
  return {
    ...(options.repository !== undefined ? { repository: options.repository } : {}),
    number,
    title: `PR #${number}`,
    headRefOid,
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "loopx-agent" },
    review_summary: {
      effective_verdict: "APPROVE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: `rev-${options.repository ?? "single"}-${number}-${headRefOid}`,
          state: "COMMENTED",
          verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: declaration,
          author_login: "loopx-agent",
          author_is_pr_author: true,
        },
      ],
    },
  };
}

test("normalizeStewardSignalMonitorScope validates, deduplicates, and sorts repositories", () => {
  const normalized = normalizeStewardSignalMonitorScope({
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: [
      " example-org/gamma-verify ",
      "example-org/alpha-core",
      "example-org/beta-cloud",
      "example-org/alpha-core",
    ],
    pr_filter: {
      exclude_drafts: true,
      effective_verdicts: ["APPROVE"],
    },
  });
  assert.deepEqual(normalized?.repositories, [
    "example-org/alpha-core",
    "example-org/beta-cloud",
    "example-org/gamma-verify",
  ]);

  // Omitted repositories keeps legacy single-repo shape without extra keys.
  const legacy = normalizeStewardSignalMonitorScope({
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
  });
  assert.equal("repositories" in (legacy ?? {}), false);

  for (const invalid of [
    [],
    "example-org/alpha-core",
    ["not-a-repo"],
    ["owner/repo/extra"],
    ["../escape"],
    ["owner/.."],
    ["https://github.com/example-org/alpha-core"],
    [""],
  ]) {
    assert.throws(
      () =>
        normalizeStewardSignalMonitorScope({
          schema_version: "steward_signal_monitor_scope_v0",
          repositories: invalid,
        }),
      /signal_scope\.repositories/,
    );
  }
});

test("observeStewardSignalMonitor aggregates 3 repos without same-PR-number collision and detects private-repo-only changes", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: [
      "example-org/alpha-core",
      "example-org/gamma-verify",
      "example-org/beta-cloud",
    ],
    pr_filter: {
      exclude_drafts: true,
      exclude_conflicting: false,
      effective_verdicts: ["APPROVE"],
    },
  };

  const publicPr2 = makeApprovedPr(2, "aaaa1111", { repository: "example-org/alpha-core" });
  const verifyPr2 = makeApprovedPr(2, "bbbb2222", { repository: "example-org/gamma-verify" });
  const cloudPr3 = makeApprovedPr(3, "cccc3333", { repository: "example-org/beta-cloud" });

  const baseline = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: null,
    repository_snapshot: {
      status: "ok",
      truncated: false,
      repositories: [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
      ],
      items: [verifyPr2, cloudPr3, publicPr2],
    },
  });

  assert.equal(baseline.observation_incomplete, false);
  assert.equal(baseline.material_change, true);
  assert.deepEqual(
    (baseline.scoped_repository_items as Array<{ repository: string; number: number }>).map(
      (item) => `${item.repository}#${item.number}`,
    ),
    [
      "example-org/alpha-core#2",
      "example-org/beta-cloud#3",
      "example-org/gamma-verify#2",
    ],
  );
  assert.deepEqual(baseline.approval_source_buckets, {
    declared_gpt_openai: [
      "example-org/alpha-core#2",
      "example-org/beta-cloud#3",
      "example-org/gamma-verify#2",
    ],
  });

  // Order-invariant hash: reordered input with same items must yield material_change=false.
  const reordered = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: baseline.result_hash,
    repository_snapshot: {
      status: "ok",
      truncated: false,
      repositories: [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
      ],
      items: [publicPr2, verifyPr2, cloudPr3],
    },
  });
  assert.equal(reordered.result_hash, baseline.result_hash);
  assert.equal(reordered.material_change, false);

  // Private-repo-only head change must change result_hash and trigger material_change=true.
  const privateChanged = observeStewardSignalMonitor({
    signal_scope: scope,
    previous_hash: baseline.result_hash,
    repository_snapshot: {
      status: "ok",
      truncated: false,
      repositories: [
        "example-org/alpha-core",
        "example-org/beta-cloud",
        "example-org/gamma-verify",
      ],
      items: [
        publicPr2,
        makeApprovedPr(2, "bbbb9999", { repository: "example-org/gamma-verify" }),
        cloudPr3,
      ],
    },
  });
  assert.equal(privateChanged.material_change, true);
  assert.notEqual(privateChanged.result_hash, baseline.result_hash);
});

test("observeStewardSignalMonitor preserves numeric approval_source_buckets for single-repo legacy scope", () => {
  const legacyScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    pr_filter: {
      exclude_drafts: true,
      effective_verdicts: ["APPROVE"],
    },
  };
  const single = observeStewardSignalMonitor({
    signal_scope: legacyScope,
    previous_hash: null,
    repository_snapshot: {
      status: "ok",
      truncated: false,
      items: [makeApprovedPr(2, "aaaa1111"), makeApprovedPr(10, "dddd4444")],
    },
  });
  assert.equal(single.observation_incomplete, false);
  assert.deepEqual(single.approval_source_buckets, {
    declared_gpt_openai: [2, 10],
  });
});

test("observeStewardSignalMonitor fails closed when aggregated multi-repo snapshot is unavailable or truncated", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: ["example-org/alpha-core", "example-org/gamma-verify"],
    pr_filter: { exclude_drafts: true, effective_verdicts: ["APPROVE"] },
  };
  for (const snapshot of [
    { status: "unavailable", truncated: false, items: [] },
    { status: "ok", truncated: true, items: [] },
  ]) {
    const obs = observeStewardSignalMonitor({
      signal_scope: scope,
      previous_hash: "sha256:prev",
      repository_snapshot: snapshot,
    });
    assert.equal(obs.observation_incomplete, true);
    assert.equal(obs.material_change, false);
    assert.equal(obs.result_hash, "sha256:prev");
  }
});
