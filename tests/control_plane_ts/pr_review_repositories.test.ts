import assert from "node:assert/strict";
import test from "node:test";

import {
  normalizePrReviewConfiguration,
  orderPrReviewQueue,
  prReviewConfiguration,
} from "../../loopx/control_plane/capabilities/pr_review_order.ts";

test("repositories normalizes, deduplicates, lowercases, and rejects invalid slugs", () => {
  const normalized = normalizePrReviewConfiguration(
    {
      repositories: [
        "LoopX-Project/loopx",
        "loopx-project/loopx-verify-trees",
        "loopx-project/LOOPX",
      ],
    },
    true,
  );
  assert.deepEqual(normalized, {
    repositories: ["loopx-project/loopx", "loopx-project/loopx-verify-trees"],
  });

  const empty = normalizePrReviewConfiguration({repositories: []}, true);
  assert.deepEqual(empty, {repositories: []});

  const absent = normalizePrReviewConfiguration({wait_for_ci: false}, true);
  assert.equal(Object.hasOwn(absent, "repositories"), false);

  for (const invalid of [
    "loopx-project/loopx",
    [123],
    ["loopx-project"],
    ["https://github.com/loopx-project/loopx"],
    ["loopx-project/loopx/extra"],
    ["loopx-project/loopx "],
    [" loopx-project/loopx"],
    ["-bad-owner/repo"],
    ["owner/."],
    ["owner/.."],
    [`${"a".repeat(40)}/repo`],
  ]) {
    assert.throws(
      () => normalizePrReviewConfiguration({repositories: invalid}, true),
      /repositories/,
    );
  }
});

test("repositories patch and resolve preserve default-off parity and dual-agent overrides", () => {
  const defaultResolved = prReviewConfiguration({
    action: "resolve",
    machine: null,
    goal: null,
    agent_id: null,
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(Object.hasOwn(defaultResolved, "repositories"), false);

  const patched = prReviewConfiguration({
    action: "patch",
    current: {
      repositories: ["loopx-project/loopx", "loopx-project/loopx-verify-trees"],
      agent_orders: {"review-a": "reverse", "review-b": "forward"},
    },
    patch: {wait_for_ci: false},
    registered_agents: ["review-a", "review-b"],
  });
  assert.deepEqual(patched.repositories, [
    "loopx-project/loopx",
    "loopx-project/loopx-verify-trees",
  ]);
  assert.equal(patched.wait_for_ci, false);

  const reviewA = prReviewConfiguration({
    action: "resolve",
    machine: {repositories: ["machine-owner/repo"]},
    goal: patched,
    agent_id: "review-a",
    registered_agents: ["review-a", "review-b"],
  });
  assert.deepEqual(reviewA.repositories, [
    "loopx-project/loopx",
    "loopx-project/loopx-verify-trees",
  ]);
  assert.equal(reviewA.review_order, "reverse");

  const reviewB = prReviewConfiguration({
    action: "resolve",
    machine: {repositories: ["machine-owner/repo"]},
    goal: patched,
    agent_id: "review-b",
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(reviewB.review_order, "forward");

  const clearedGoal = prReviewConfiguration({
    action: "patch",
    current: patched,
    patch: {repositories: []},
    registered_agents: ["review-a", "review-b"],
  });
  const clearedResolved = prReviewConfiguration({
    action: "resolve",
    machine: {repositories: ["machine-owner/repo"]},
    goal: clearedGoal,
    agent_id: "review-a",
    registered_agents: ["review-a", "review-b"],
  });
  assert.deepEqual(clearedResolved.repositories, []);
});

test("repositories preserves exact declared insertion order without alphabetical sorting", () => {
  const highFirst = normalizePrReviewConfiguration(
    {
      repositories: ["Org/Z-High-Priority", "org/a-main", "org/high-priority", "org/main"],
    },
    true,
  );
  assert.deepEqual(highFirst, {
    repositories: ["org/z-high-priority", "org/a-main", "org/high-priority", "org/main"],
  });

  const privateFirst = normalizePrReviewConfiguration(
    {
      repositories: ["org/high-priority", "org/main"],
    },
    true,
  );
  assert.deepEqual(privateFirst, {
    repositories: ["org/high-priority", "org/main"],
  });
});

test("orderPrReviewQueue enforces strict repository priority tiers under forward and reverse", () => {
  const items = [
    // Already sorted by scheduling_sort_key across repos:
    // index 0: public external PR #1 (oldest, highest within single-repo forward)
    {index: 0, repository: "org/public-core", review_action_kind: "review_pull_request_exact_head"},
    // index 1: private owner PR #10 (older within private)
    {index: 1, repository: "Org/Private-Verify-Trees", review_action_kind: "review_pull_request_exact_head"},
    // index 2: public PR #2 (newer within public)
    {index: 2, repository: "org/public-core", review_action_kind: "review_pull_request_exact_head"},
    // index 3: private PR #20 (newer within private)
    {index: 3, repository: "org/private-verify-trees", review_action_kind: "review_pull_request_exact_head"},
    // index 4: unmatched repo actionable PR
    {index: 4, repository: "org/unlisted", review_action_kind: "review_pull_request_exact_head"},
    // index 5: private inactive/draft PR
    {index: 5, repository: "org/private-verify-trees", review_action_kind: null},
    // index 6: public inactive/draft PR
    {index: 6, repository: "org/public-core", review_action_kind: null},
  ];
  const privateFirst = ["org/private-verify-trees", "org/public-core"];
  const publicFirst = ["org/public-core", "org/private-verify-trees"];

  // Forward: private actionable [1, 3], public actionable [0, 2], unmatched [4], then inactive by tier [5, 6].
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "forward", repositories: privateFirst}),
    {indices: [1, 3, 0, 2, 4, 5, 6]},
  );

  // Reverse: private actionable reversed [3, 1], public actionable reversed [2, 0], unmatched [4], inactive [5, 6].
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "reverse", repositories: privateFirst}),
    {indices: [3, 1, 2, 0, 4, 5, 6]},
  );

  // Swapping repositories flips which repo tier comes first under both forward and reverse.
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "forward", repositories: publicFirst}),
    {indices: [0, 2, 1, 3, 4, 6, 5]},
  );
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "reverse", repositories: publicFirst}),
    {indices: [2, 0, 3, 1, 4, 6, 5]},
  );

  // Single-repo / empty repositories retains exact legacy global forward/reverse ordering.
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "forward", repositories: []}),
    {indices: [0, 1, 2, 3, 4, 5, 6]},
  );
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "reverse", repositories: ["org/public-core"]}),
    {indices: [4, 3, 2, 1, 0, 5, 6]},
  );
  assert.deepEqual(
    orderPrReviewQueue({items, review_order: "reverse", repositories: ["Org/Public-Core", "org/public-core"]}),
    {indices: [4, 3, 2, 1, 0, 5, 6]},
  );

  assert.throws(
    () => orderPrReviewQueue({items: [{index: 0, repository: 42, review_action_kind: null}], review_order: "forward"}),
    /repository/,
  );
});

test("anti_entropy_review normalizes booleans, rejects non-booleans, and inherits across Goal direction/CI overrides", () => {
  const defaultResolved = prReviewConfiguration({
    action: "resolve",
    machine: null,
    goal: null,
    agent_id: null,
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(Object.hasOwn(defaultResolved, "anti_entropy_review"), false);

  assert.deepEqual(normalizePrReviewConfiguration({anti_entropy_review: true}, false), {
    anti_entropy_review: true,
  });
  assert.deepEqual(normalizePrReviewConfiguration({anti_entropy_review: false}, true), {
    anti_entropy_review: false,
  });
  for (const invalid of ["true", 1, 0, null, [], {}]) {
    assert.throws(
      () => normalizePrReviewConfiguration({anti_entropy_review: invalid}, true),
      /anti_entropy_review must be a boolean/,
    );
  }

  // Machine enabled, Goal overrides wait_for_ci + review_order + agent_orders without anti_entropy_review:
  // machine anti_entropy_review must NOT be swallowed by legacy globalOverride.
  const inherited = prReviewConfiguration({
    action: "resolve",
    machine: {wait_for_ci: true, review_order: "forward", anti_entropy_review: true},
    goal: {
      wait_for_ci: false,
      review_order: "forward",
      agent_orders: {"review-b": "reverse"},
      repositories: ["loopx-project/loopx"],
    },
    agent_id: "review-b",
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(inherited.anti_entropy_review, true);
  assert.equal(inherited.wait_for_ci, false);
  assert.equal(inherited.review_order, "reverse");
  assert.deepEqual(inherited.repositories, ["loopx-project/loopx"]);

  // Explicit Goal false overrides machine true.
  const goalDisabled = prReviewConfiguration({
    action: "resolve",
    machine: {wait_for_ci: true, review_order: "forward", anti_entropy_review: true},
    goal: {wait_for_ci: false, anti_entropy_review: false, agent_orders: {"review-b": "reverse"}},
    agent_id: "review-b",
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(goalDisabled.anti_entropy_review, false);
  assert.equal(goalDisabled.wait_for_ci, false);
  assert.equal(goalDisabled.review_order, "reverse");

  // Explicit Goal true overrides machine false.
  const goalEnabled = prReviewConfiguration({
    action: "resolve",
    machine: {wait_for_ci: true, review_order: "forward", anti_entropy_review: false},
    goal: {anti_entropy_review: true},
    agent_id: "review-b",
    registered_agents: ["review-a", "review-b"],
  });
  assert.equal(goalEnabled.anti_entropy_review, true);
});
