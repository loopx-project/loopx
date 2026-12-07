import assert from "node:assert/strict";
import test from "node:test";

import {
  normalizePrReviewConfiguration,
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
