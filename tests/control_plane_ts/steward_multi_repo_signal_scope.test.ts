import assert from "node:assert/strict";
import test from "node:test";

import {
  normalizeStewardSignalMonitorScope,
  observeStewardSignalMonitor,
} from "../../loopx/control_plane/collaboration/steward_signal_monitor.ts";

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

test("observeStewardSignalMonitor enforces required_approver_declarations=['gpt','openai'] across multiple repos and rejects Gemini-only and undeclared legacy approvals", () => {
  const scope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: [
      "example-org/alpha-core",
      "example-org/beta-cloud",
      "example-org/gamma-verify",
    ],
    pr_filter: {
      exclude_drafts: true,
      exclude_conflicting: false,
      effective_verdicts: ["APPROVE"],
      required_approver_declarations: ["gpt", "openai"],
    },
  };

  // Admitted: GPT/OpenAI independent formal APPROVED in alpha-core.
  const gptIndependent = {
    repository: "example-org/alpha-core",
    number: 101,
    title: "GPT independent formal approval",
    headRefOid: "gpt-ind-101",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "contributor-a" },
    review_summary: {
      effective_verdict: "APPROVE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-101",
          state: "APPROVED",
          verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "reviewer-bot",
          author_is_pr_author: false,
          author_association: "COLLABORATOR",
        },
      ],
    },
  };

  // Admitted: GPT/OpenAI author_owned_fallback even when CONFLICTING (exclude_conflicting=false).
  const gptConflicting = {
    ...makeApprovedPr(202, "gpt-conf-202", {
      repository: "example-org/gamma-verify",
      declaration: "model_agent · gpt-6.2-sol · OpenAI",
    }),
    mergeable: "CONFLICTING",
  };

  // Excluded: non-author formal APPROVED with Gemini/Antigravity declaration.
  const geminiFormalIndependent = {
    repository: "example-org/gamma-verify",
    number: 303,
    title: "Gemini formal independent approval",
    headRefOid: "gem-ind-303",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "contributor-b" },
    review_summary: {
      effective_verdict: "APPROVE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-303",
          state: "APPROVED",
          verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gemini-4-pro · Antigravity",
          author_login: "reviewer-gemini",
          author_is_pr_author: false,
          author_association: "COLLABORATOR",
        },
      ],
    },
  };

  // Excluded: legacy bilingual COMMENTED approval with no model declaration.
  const legacyUndeclared = makeApprovedPr(404, "leg-404", {
    repository: "example-org/beta-cloud",
    declaration: "",
  });

  // Excluded: GPT approval shadowed by active same-head REQUEST_CHANGES conflict.
  const gptWithRequestChanges = {
    repository: "example-org/alpha-core",
    number: 505,
    title: "GPT approval with active request changes",
    headRefOid: "gpt-rc-505",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "loopx-agent" },
    review_summary: {
      effective_verdict: "REQUEST_CHANGES",
      has_review_conflict: true,
      exact_head_reviews: [
        {
          id: "rev-505-a",
          state: "COMMENTED",
          verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "loopx-agent",
          author_is_pr_author: true,
        },
        {
          id: "rev-505-b",
          state: "CHANGES_REQUESTED",
          verdict: "REQUEST_CHANGES",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "maintainer-x",
          author_is_pr_author: false,
        },
      ],
    },
  };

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
      items: [
        gptIndependent,
        gptConflicting,
        geminiFormalIndependent,
        legacyUndeclared,
        gptWithRequestChanges,
      ],
    },
  });

  assert.equal(baseline.observation_incomplete, false);
  assert.deepEqual(
    (baseline.scoped_repository_items as Array<{ repository: string; number: number }>).map(
      (item) => `${item.repository}#${item.number}`,
    ),
    [
      "example-org/alpha-core#101",
      "example-org/gamma-verify#202",
    ],
  );

  // Churn on excluded Gemini-only or undeclared legacy PRs must NOT change result_hash or trigger material_change.
  const nonGptChurn = observeStewardSignalMonitor({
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
        gptIndependent,
        gptConflicting,
        { ...geminiFormalIndependent, headRefOid: "gem-ind-303-v2" },
        makeApprovedPr(404, "leg-404-v2", {
          repository: "example-org/beta-cloud",
          declaration: "",
        }),
        makeApprovedPr(606, "gem-self-606", {
          repository: "example-org/alpha-core",
          declaration: "model_agent · gemini-4 · Antigravity",
        }),
      ],
    },
  });
  assert.equal(nonGptChurn.result_hash, baseline.result_hash);
  assert.equal(nonGptChurn.material_change, false);
});

test("observeStewardSignalMonitor fails closed on COMMENTED REQUEST_CHANGES without weakening APPROVE", () => {
  const repos = ["example/repo-a", "example/repo-b"];
  const rcScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: repos,
    pr_filter: {
      exclude_drafts: true,
      exclude_conflicting: false,
      effective_verdicts: ["REQUEST_CHANGES"],
    },
  };
  const approveScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: repos,
    pr_filter: {
      exclude_drafts: true,
      exclude_conflicting: false,
      effective_verdicts: ["APPROVE"],
    },
  };

  // (a) Non-author COMMENTED review with explicit REQUEST_CHANGES and valid_verdict_review=false
  // MUST fail closed as REQUEST_CHANGES even if summary payload optimistically said NONE/APPROVE.
  const nonAuthorCommentedRc = {
    repository: "example/repo-a",
    number: 701,
    title: "Non-author commented RC without full bilingual headings",
    headRefOid: "rc-non-author-701",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "pr-author" },
    review_summary: {
      effective_verdict: "APPROVE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-701-approve",
          state: "APPROVED",
          verdict: "APPROVE",
          formal_github_verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "approver-one",
          author_association: "COLLABORATOR",
          author_is_pr_author: false,
        },
        {
          id: "rev-701-rc",
          state: "COMMENTED",
          verdict: "REQUEST_CHANGES",
          formal_github_verdict: null,
          valid_verdict_review: false,
          reviewer_declaration: null,
          author_login: "peer-reviewer",
          author_association: "CONTRIBUTOR",
          author_is_pr_author: false,
        },
      ],
    },
  };

  // (b) Author-account peer with non-empty reviewer_declaration + COMMENTED REQUEST_CHANGES
  // and valid_verdict_review=false MUST also fail closed as REQUEST_CHANGES.
  const declaredPeerCommentedRc = {
    repository: "example/repo-b",
    number: 702,
    title: "Declared shared-account peer commented RC",
    headRefOid: "rc-declared-peer-702",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "shared-agent" },
    review_summary: {
      effective_verdict: "NONE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-702-rc",
          state: "COMMENTED",
          verdict: "REQUEST_CHANGES",
          formal_github_verdict: null,
          valid_verdict_review: false,
          reviewer_declaration: "model_agent · gemini-4-pro · Antigravity",
          author_login: "shared-agent",
          author_is_pr_author: true,
        },
      ],
    },
  };

  // (c) Non-author COMMENTED APPROVE with valid_verdict_review=false MUST remain rejected
  // (fail-closed hardening for REQUEST_CHANGES never weakens approval gates).
  const nonAuthorCommentedApproveInvalid = {
    repository: "example/repo-a",
    number: 703,
    title: "Non-author commented APPROVE missing required headings",
    headRefOid: "approve-invalid-703",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "pr-author" },
    review_summary: {
      effective_verdict: "NONE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-703-approve",
          state: "COMMENTED",
          verdict: "APPROVE",
          formal_github_verdict: null,
          valid_verdict_review: false,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "peer-reviewer",
          author_association: "COLLABORATOR",
          author_is_pr_author: false,
        },
      ],
    },
  };

  // (d) PR author's own undeclared COMMENTED review with valid_verdict_review=false
  // MUST NOT falsely trigger REQUEST_CHANGES.
  const undeclaredAuthorCommented = {
    repository: "example/repo-b",
    number: 704,
    title: "Undeclared PR author comment quoting verdict text",
    headRefOid: "author-undeclared-704",
    isDraft: false,
    mergeable: "MERGEABLE",
    author: { login: "pr-author" },
    review_summary: {
      effective_verdict: "APPROVE",
      has_review_conflict: false,
      exact_head_reviews: [
        {
          id: "rev-704-approve",
          state: "APPROVED",
          verdict: "APPROVE",
          formal_github_verdict: "APPROVE",
          valid_verdict_review: true,
          reviewer_declaration: "model_agent · gpt-6.2-sol · OpenAI",
          author_login: "approver-one",
          author_association: "COLLABORATOR",
          author_is_pr_author: false,
        },
        {
          id: "rev-704-author-note",
          state: "COMMENTED",
          verdict: "REQUEST_CHANGES",
          formal_github_verdict: null,
          valid_verdict_review: false,
          reviewer_declaration: null,
          author_login: "pr-author",
          author_is_pr_author: true,
        },
      ],
    },
  };

  const snapshot = {
    status: "ok",
    truncated: false,
    repositories: repos,
    items: [
      nonAuthorCommentedRc,
      declaredPeerCommentedRc,
      nonAuthorCommentedApproveInvalid,
      undeclaredAuthorCommented,
    ],
  };

  const rcObs = observeStewardSignalMonitor({
    signal_scope: rcScope,
    previous_hash: null,
    repository_snapshot: snapshot,
  });
  assert.equal(rcObs.observation_incomplete, false);
  assert.deepEqual(
    (rcObs.scoped_repository_items as Array<{ repository: string; number: number }>).map(
      (item) => `${item.repository}#${item.number}`,
    ),
    ["example/repo-a#701", "example/repo-b#702"],
  );

  const approveObs = observeStewardSignalMonitor({
    signal_scope: approveScope,
    previous_hash: null,
    repository_snapshot: snapshot,
  });
  assert.equal(approveObs.observation_incomplete, false);
  assert.deepEqual(
    (approveObs.scoped_repository_items as Array<{ repository: string; number: number }>).map(
      (item) => `${item.repository}#${item.number}`,
    ),
    ["example/repo-b#704"],
  );
  assert.deepEqual(approveObs.approval_source_buckets, {
    declared_gpt_openai: ["example/repo-b#704"],
    independent_review: ["example/repo-b#704"],
  });
});
