import assert from "node:assert/strict";
import test from "node:test";

import {
  SLOW_LANE_ANTI_ENTROPY_REVIEW_CHECKLIST,
  antiEntropySemanticReviewChecklist,
  classifyPrReviewRiskLane,
  headBindingExplicitlyBindsCurrentHead,
  isCommentedRequestChangesObjection,
  parseReviewEscalationMarker,
  planPrReviewApprovalCloseout,
  selectPrReviewConclusion,
} from "../../loopx/control_plane/capabilities/pr_review_approval_closeout.ts";
import {observeStewardSignalMonitor} from "../../loopx/control_plane/collaboration/steward_signal_monitor.ts";

const HEAD = "a".repeat(40);
const OLD = "b".repeat(40);

function makeOpinion(
  reviewId: number,
  {
    login = "loopx-agent",
    state = "COMMENTED",
    head = HEAD,
    time = reviewId,
    association = "MEMBER",
    isBot = false,
    valid = false,
    verdict = "COMMENT",
    commentProvenance = undefined as string | undefined,
    threadReplyOnly = false,
    family = null as string | null,
    reviewBodyValid = false,
  } = {},
) {
  return {
    state,
    login,
    head,
    time,
    review_id: reviewId,
    url: `https://github.com/loopx-project/loopx/pull/9038#pullrequestreview-${reviewId}`,
    association,
    is_bot: isBot,
    submitted_at: `2026-11-26T21:16:${String(reviewId).padStart(2, "0")}Z`,
    conclusion: {valid, verdict, reviewer: login, state},
    ...(commentProvenance !== undefined ? {comment_provenance: commentProvenance} : {}),
    ...(threadReplyOnly ? {thread_reply_only: true} : {}),
    ...(family !== null ? {review_model_family: family, review_body_valid: reviewBodyValid} : {}),
  };
}

test("thread-reply-only COMMENTED wrapper on PR opened by another author does not establish independent_review", () => {
  const result = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    include_independent_coverage: true,
    reviews: [
      makeOpinion(6, {login: "loopx-agent", state: "COMMENTED", head: HEAD, threadReplyOnly: true}),
      makeOpinion(4, {login: "loopx-agent", state: "CHANGES_REQUESTED", head: OLD, verdict: "REQUEST_CHANGES"}),
    ],
  });
  assert.equal(result.independent_review, undefined);
  assert.deepEqual(result.independent_review_activity_ids, []);
  assert.deepEqual(result.independent_coverage_review_ids, []);
});

test("later thread-reply-only COMMENTED wrapper does not overwrite earlier current-head opinion", () => {
  const priorFormal = makeOpinion(10, {
    login: "loopx-agent",
    state: "CHANGES_REQUESTED",
    head: HEAD,
    valid: true,
    verdict: "REQUEST_CHANGES",
    family: "gpt",
    reviewBodyValid: true,
  });
  const replyWrapper = makeOpinion(12, {
    login: "loopx-agent",
    state: "COMMENTED",
    head: HEAD,
    threadReplyOnly: true,
  });

  for (const ordered of [[priorFormal, replyWrapper], [replyWrapper, priorFormal]]) {
    const result = selectPrReviewConclusion({
      author: "cocolord",
      head: HEAD,
      reviews_complete: true,
      include_independent_coverage: true,
      reviews: ordered,
    });
    assert.deepEqual(result.independent_review, {
      reviewer: "loopx-agent",
      association: "MEMBER",
      state: "CHANGES_REQUESTED",
      head_oid: HEAD,
      review_id: 10,
      url: "https://github.com/loopx-project/loopx/pull/9038#pullrequestreview-10",
      submitted_at: "2026-11-26T21:16:10Z",
      source_complete: true,
      grants_approval: false,
      grants_merge_authority: false,
    });
    assert.deepEqual(result.independent_review_activity_ids, [10]);
    assert.deepEqual(result.independent_coverage_review_ids, [10]);
  }
});

test("genuine inline-root COMMENTED review without thread_reply_only still establishes independent_review", () => {
  const result = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    reviews: [
      makeOpinion(1, {login: "contributor", association: "CONTRIBUTOR", state: "COMMENTED", head: HEAD}),
    ],
  });
  assert.equal((result.independent_review as {review_id: number}).review_id, 1);
  assert.equal((result.independent_review as {state: string}).state, "COMMENTED");
});

test("qualified COMMENTED conclusion is preserved even if thread_reply_only flag is present", () => {
  const result = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    reviews: [
      makeOpinion(7, {
        login: "peer",
        state: "COMMENTED",
        head: HEAD,
        valid: true,
        verdict: "APPROVE",
        threadReplyOnly: true,
      }),
    ],
  });
  assert.equal((result.independent_review as {review_id: number}).review_id, 7);
});

test("unknown comment_provenance on same reply-only snapshot never certifies independent_review", () => {
  const result = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    include_independent_coverage: true,
    reviews: [
      makeOpinion(6, {login: "loopx-agent", state: "COMMENTED", head: HEAD, commentProvenance: "unknown"}),
      makeOpinion(4, {login: "loopx-agent", state: "CHANGES_REQUESTED", head: OLD, verdict: "REQUEST_CHANGES"}),
    ],
  });
  assert.equal(result.independent_review, undefined);
  assert.deepEqual(result.independent_review_activity_ids, []);
  assert.deepEqual(result.independent_coverage_review_ids, []);
});

test("inline_root comment_provenance explicitly establishes independent_review while unknown preserves prior formal opinion", () => {
  const rootResult = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    reviews: [
      makeOpinion(1, {login: "contributor", association: "CONTRIBUTOR", state: "COMMENTED", head: HEAD, commentProvenance: "inline_root"}),
    ],
  });
  assert.equal((rootResult.independent_review as {review_id: number}).review_id, 1);
  assert.equal((rootResult.independent_review as {source_complete: boolean}).source_complete, true);

  const priorFormal = makeOpinion(10, {
    login: "loopx-agent",
    state: "CHANGES_REQUESTED",
    head: HEAD,
    valid: true,
    verdict: "REQUEST_CHANGES",
    family: "gpt",
    reviewBodyValid: true,
  });
  const unknownWrapper = makeOpinion(12, {
    login: "loopx-agent",
    state: "COMMENTED",
    head: HEAD,
    commentProvenance: "unknown",
  });
  for (const ordered of [[priorFormal, unknownWrapper], [unknownWrapper, priorFormal]]) {
    const result = selectPrReviewConclusion({
      author: "cocolord",
      head: HEAD,
      reviews_complete: true,
      include_independent_coverage: true,
      reviews: ordered,
    });
    assert.equal((result.independent_review as {review_id: number}).review_id, 10);
    assert.equal((result.independent_review as {source_complete: boolean}).source_complete, true);
  }
});

test("malformed or contradictory comment_provenance fails closed", () => {
  const malformed = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    reviews: [
      makeOpinion(1, {login: "contributor", state: "COMMENTED", head: HEAD, commentProvenance: "bogus"}),
    ],
  });
  assert.equal(malformed.independent_review, undefined);

  const contradictory = selectPrReviewConclusion({
    author: "cocolord",
    head: HEAD,
    reviews_complete: true,
    reviews: [
      makeOpinion(1, {
        login: "contributor",
        state: "COMMENTED",
        head: HEAD,
        commentProvenance: "inline_root",
        threadReplyOnly: true,
      }),
    ],
  });
  assert.equal(contradictory.independent_review, undefined);
});

test("later OLD-head reply_only wrapper retains current-head formal opinion while inline_root and newer unknown retire it", () => {
  const headFormal = makeOpinion(10, {
    login: "peer",
    state: "APPROVED",
    head: HEAD,
    valid: true,
    verdict: "APPROVE",
    family: "gpt",
    reviewBodyValid: true,
  });

  const oldReplyOnly = makeOpinion(11, {
    login: "peer",
    state: "COMMENTED",
    head: OLD,
    commentProvenance: "reply_only",
  });
  for (const ordered of [[headFormal, oldReplyOnly], [oldReplyOnly, headFormal]]) {
    const result = selectPrReviewConclusion({
      author: "cocolord",
      head: HEAD,
      reviews_complete: true,
      include_independent_coverage: true,
      reviews: ordered,
    });
    assert.equal((result.independent_review as {review_id: number}).review_id, 10);
    assert.equal((result.independent_review as {source_complete: boolean}).source_complete, true);
    assert.deepEqual(result.independent_coverage_review_ids, [10]);
    assert.deepEqual(result.independent_review_activity_ids, [10]);
  }

  for (const provenance of ["inline_root", "unknown"] as const) {
    const oldDisplacement = makeOpinion(11, {
      login: "peer",
      state: "COMMENTED",
      head: OLD,
      commentProvenance: provenance,
    });
    for (const ordered of [[headFormal, oldDisplacement], [oldDisplacement, headFormal]]) {
      const result = selectPrReviewConclusion({
        author: "cocolord",
        head: HEAD,
        reviews_complete: true,
        include_independent_coverage: true,
        reviews: ordered,
      });
      assert.equal(result.independent_review, undefined);
      assert.deepEqual(result.independent_coverage_review_ids, []);
    }
  }

  const earlierOldUnknown = makeOpinion(9, {
    login: "peer",
    state: "COMMENTED",
    head: OLD,
    commentProvenance: "unknown",
  });
  for (const ordered of [[earlierOldUnknown, headFormal], [headFormal, earlierOldUnknown]]) {
    const result = selectPrReviewConclusion({
      author: "cocolord",
      head: HEAD,
      reviews_complete: true,
      include_independent_coverage: true,
      reviews: ordered,
    });
    assert.equal((result.independent_review as {review_id: number}).review_id, 10);
    assert.equal((result.independent_review as {source_complete: boolean}).source_complete, true);
    assert.deepEqual(result.independent_coverage_review_ids, [10]);
  }
});

test("same-head COMMENTED REQUEST_CHANGES parity across Steward, selectPrReviewConclusion, and planPrReviewApprovalCloseout", () => {
  const rcScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: ["example/repo-a"],
    pr_filter: {exclude_drafts: true, exclude_conflicting: false, effective_verdicts: ["REQUEST_CHANGES"]},
  };
  const approveScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: ["example/repo-a"],
    pr_filter: {exclude_drafts: true, exclude_conflicting: false, effective_verdicts: ["APPROVE"]},
  };

  type SyntheticReview = {
    id: number;
    login: string;
    association: string;
    state: "APPROVED" | "CHANGES_REQUESTED" | "COMMENTED" | "DISMISSED";
    head: string;
    time: number;
    valid: boolean;
    verdict: "APPROVE" | "REQUEST_CHANGES" | null;
    reviewerDeclaration: string | null;
  };

  function evaluateAllTsEntrypoints(
    prAuthor: string,
    reviews: readonly SyntheticReview[],
    reviewDecision: string | null = "APPROVED",
    initialEffectiveVerdict: "APPROVE" | "NONE" = "APPROVE",
  ) {
    const newestFirst = [...reviews].sort((a, b) => b.time - a.time || b.id - a.id);
    const conclusionSelection = selectPrReviewConclusion({
      author: prAuthor,
      head: HEAD,
      reviews_complete: true,
      reviews: newestFirst.map((row) => ({
        state: row.state,
        login: row.login,
        head: row.head,
        time: row.time,
        review_id: row.id,
        url: `https://github.com/example/repo-a/pull/10611#pullrequestreview-${row.id}`,
        association: row.association,
        is_bot: false,
        submitted_at: `2026-12-08T06:00:${String(row.time).padStart(2, "0")}Z`,
        ...(row.reviewerDeclaration ? {reviewer_declaration: row.reviewerDeclaration} : {}),
        conclusion: {
          valid: row.valid,
          verdict: row.verdict,
          reviewer: row.login,
          state: row.state,
        },
      })),
    });
    const selectedReview = newestFirst[conclusionSelection.index as number];

    const closeout = planPrReviewApprovalCloseout({
      repository: "example/repo-a",
      expected_exact_head: `10611@${HEAD}`,
      pull_request: {
        number: 10611,
        headRefOid: HEAD,
        state: "OPEN",
        author: {login: prAuthor},
        reviewDecision,
      },
      readback_head: HEAD,
      reviews_complete: true,
      reviews: reviews.map((row) => ({
        id: row.id,
        state: row.state,
        user: {login: row.login},
        commit_id: row.head,
        submitted_at: `2026-12-08T06:00:${String(row.time).padStart(2, "0")}Z`,
        html_url: `https://github.com/example/repo-a/pull/10611#pullrequestreview-${row.id}`,
      })),
      review_conclusions: reviews.map((row) => ({
        review_id: row.id,
        valid: row.valid,
        verdict: row.verdict,
        reviewer: row.login,
        state: row.state,
        ...(row.reviewerDeclaration ? {reviewer_declaration: row.reviewerDeclaration} : {}),
      })),
    });

    const chronologicalHeadReviews = [...reviews]
      .filter((row) => row.head === HEAD)
      .sort((a, b) => a.time - b.time || a.id - b.id);
    const snapshot = {
      status: "ok",
      truncated: false,
      repositories: ["example/repo-a"],
      items: [
        {
          repository: "example/repo-a",
          number: 10611,
          title: "Parity test PR",
          headRefOid: HEAD,
          isDraft: false,
          mergeable: "MERGEABLE",
          author: {login: prAuthor},
          review_summary: {
            effective_verdict: initialEffectiveVerdict,
            has_review_conflict: false,
            exact_head_reviews: chronologicalHeadReviews.map((row) => ({
              id: `rev-${row.id}`,
              state: row.state,
              verdict: row.verdict,
              formal_github_verdict: row.login.toLowerCase() === prAuthor.toLowerCase()
                ? null
                : row.state === "APPROVED"
                  ? "APPROVE"
                  : row.state === "CHANGES_REQUESTED"
                    ? "REQUEST_CHANGES"
                    : null,
              valid_verdict_review: row.valid,
              reviewer_declaration: row.reviewerDeclaration,
              author_login: row.login,
              author_association: row.association,
              author_is_pr_author: row.login.toLowerCase() === prAuthor.toLowerCase(),
            })),
          },
        },
      ],
    };
    const stewardRc = observeStewardSignalMonitor({
      signal_scope: rcScope,
      previous_hash: null,
      repository_snapshot: snapshot,
    });
    const stewardApprove = observeStewardSignalMonitor({
      signal_scope: approveScope,
      previous_hash: null,
      repository_snapshot: snapshot,
    });
    return {
      selectedReview,
      closeout,
      stewardRcCount: (stewardRc.scoped_repository_items as unknown[]).length,
      stewardApproveCount: (stewardApprove.scoped_repository_items as unknown[]).length,
    };
  }

  // (1) Non-author unformatted COMMENTED REQUEST_CHANGES alongside valid APPROVED (both orders).
  for (const [approveTime, rcTime] of [[10, 20], [20, 10]] as const) {
    const out = evaluateAllTsEntrypoints("pr-author", [
      {
        id: 101,
        login: "approver",
        association: "MEMBER",
        state: "APPROVED",
        head: HEAD,
        time: approveTime,
        valid: true,
        verdict: "APPROVE",
        reviewerDeclaration: "model_agent · gemini-3.1-pro · Google",
      },
      {
        id: 102,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "COMMENTED",
        head: HEAD,
        time: rcTime,
        valid: false,
        verdict: "REQUEST_CHANGES",
        reviewerDeclaration: null,
      },
    ]);
    assert.equal(out.stewardRcCount, 1);
    assert.equal(out.stewardApproveCount, 0);
    assert.equal(out.selectedReview.id, 102);
    assert.equal(out.closeout.status, "verification_required");
    assert.deepEqual(
      (out.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
        (r) => ({review_id: r.review_id, on_approved_head: r.on_approved_head}),
      ),
      [{review_id: 102, on_approved_head: true}],
    );
  }

  // (2) Shared-account PR author with two declared reviewers: valid COMMENTED APPROVE + unformatted COMMENTED REQUEST_CHANGES (both orders).
  for (const [approveTime, rcTime] of [[10, 20], [20, 10]] as const) {
    const out = evaluateAllTsEntrypoints(
      "shared-agent",
      [
        {
          id: 201,
          login: "shared-agent",
          association: "MEMBER",
          state: "COMMENTED",
          head: HEAD,
          time: approveTime,
          valid: true,
          verdict: "APPROVE",
          reviewerDeclaration: "model_agent · gemini-3.1-pro · Google · runtime_reported",
        },
        {
          id: 202,
          login: "shared-agent",
          association: "MEMBER",
          state: "COMMENTED",
          head: HEAD,
          time: rcTime,
          valid: false,
          verdict: "REQUEST_CHANGES",
          reviewerDeclaration: "model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh",
        },
      ],
      "REVIEW_REQUIRED",
    );
    assert.equal(out.stewardRcCount, 1);
    assert.equal(out.stewardApproveCount, 0);
    assert.equal(out.selectedReview.id, 202);
    assert.equal(out.closeout.status, "verification_required");
    assert.deepEqual(
      (out.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
        (r) => ({review_id: r.review_id, on_approved_head: r.on_approved_head}),
      ),
      [{review_id: 202, on_approved_head: true}],
    );
  }

  const sharedReviewer = "model_agent · gpt-6.2-sol · OpenAI · runtime_reported · xhigh";
  for (const [approveTime, objectionTime] of [[10, 20], [20, 10]] as const) {
    const approval: SyntheticReview = {
      id: 251,
      login: "shared-agent",
      association: "MEMBER",
      state: "COMMENTED",
      head: HEAD,
      time: approveTime,
      valid: true,
      verdict: "APPROVE",
      reviewerDeclaration: sharedReviewer,
    };
    const objection: SyntheticReview = {
      ...approval,
      id: 252,
      time: objectionTime,
      verdict: "REQUEST_CHANGES",
    };
    for (const [previousReview, shouldBlock] of [
      [objection, true],
      [{...objection, id: 253, head: OLD}, false],
      [{...objection, id: 254, state: "DISMISSED", valid: false}, false],
    ] as const) {
      const result = evaluateAllTsEntrypoints("shared-agent", [approval, previousReview], "REVIEW_REQUIRED");
      assert.equal(result.selectedReview.id, shouldBlock ? objection.id : approval.id, "queue verdict");
      assert.equal(result.closeout.status, shouldBlock ? "verification_required" : "clear", "closeout status");
      assert.equal((result.closeout.approval_snapshot as {review_id: number}).review_id, approval.id);
      assert.deepEqual(
        (result.closeout.blocking_reviews as Array<{review_id: number}>).map((row) => row.review_id),
        shouldBlock ? [objection.id] : [],
      );
      assert.equal(result.stewardRcCount, Number(shouldBlock), "Steward changes-requested signal");
      assert.equal(result.stewardApproveCount, Number(!shouldBlock), "Steward approval signal");
    }
  }

  // (3) Negative: unformatted COMMENTED APPROVE still cannot approve anywhere.
  const invalidApprove = evaluateAllTsEntrypoints(
    "pr-author",
    [
      {
        id: 301,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "COMMENTED",
        head: HEAD,
        time: 10,
        valid: false,
        verdict: "APPROVE",
        reviewerDeclaration: "model_agent · gpt-6.2-sol · OpenAI",
      },
    ],
    "REVIEW_REQUIRED",
    "NONE",
  );
  assert.equal(invalidApprove.stewardRcCount, 0);
  assert.equal(invalidApprove.stewardApproveCount, 0);
  assert.equal(invalidApprove.selectedReview.valid, false);
  assert.equal(invalidApprove.closeout.status, "hold");
  assert.ok((invalidApprove.closeout.hold_reasons as string[]).includes("exact_head_approval_missing"));

  // (4) Negative: ordinary non-verdict follow-up comment does not override an existing APPROVED or CHANGES_REQUESTED verdict.
  const ordinaryFollowUp = evaluateAllTsEntrypoints("pr-author", [
    {
      id: 401,
      login: "approver",
      association: "MEMBER",
      state: "APPROVED",
      head: HEAD,
      time: 10,
      valid: true,
      verdict: "APPROVE",
      reviewerDeclaration: null,
    },
    {
      id: 402,
      login: "peer-reviewer",
      association: "MEMBER",
      state: "COMMENTED",
      head: HEAD,
      time: 20,
      valid: false,
      verdict: null,
      reviewerDeclaration: null,
    },
  ]);
  assert.equal(ordinaryFollowUp.stewardRcCount, 0);
  assert.equal(ordinaryFollowUp.stewardApproveCount, 1);
  assert.equal(ordinaryFollowUp.selectedReview.id, 401);
  assert.equal(ordinaryFollowUp.closeout.status, "clear");
  assert.deepEqual(ordinaryFollowUp.closeout.blocking_reviews, []);

  const ordinaryFollowUpAfterRc = evaluateAllTsEntrypoints(
    "pr-author",
    [
      {
        id: 411,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "CHANGES_REQUESTED",
        head: HEAD,
        time: 10,
        valid: false,
        verdict: "REQUEST_CHANGES",
        reviewerDeclaration: null,
      },
      {
        id: 412,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "COMMENTED",
        head: HEAD,
        time: 20,
        valid: false,
        verdict: null,
        reviewerDeclaration: null,
      },
    ],
    "CHANGES_REQUESTED",
  );
  assert.equal(ordinaryFollowUpAfterRc.stewardRcCount, 1);
  assert.equal(ordinaryFollowUpAfterRc.stewardApproveCount, 0);
  assert.equal(ordinaryFollowUpAfterRc.selectedReview.id, 411);
  assert.equal(ordinaryFollowUpAfterRc.closeout.status, "hold");
  assert.deepEqual(
    (ordinaryFollowUpAfterRc.closeout.blocking_reviews as Array<{review_id: number}>).map((r) => r.review_id),
    [411],
  );

  // (5) Negative: PR author's own undeclared COMMENTED REQUEST_CHANGES without valid formatting is ignored.
  const undeclaredAuthorRc = evaluateAllTsEntrypoints("pr-author", [
    {
      id: 501,
      login: "approver",
      association: "MEMBER",
      state: "APPROVED",
      head: HEAD,
      time: 10,
      valid: true,
      verdict: "APPROVE",
      reviewerDeclaration: null,
    },
    {
      id: 502,
      login: "pr-author",
      association: "OWNER",
      state: "COMMENTED",
      head: HEAD,
      time: 20,
      valid: false,
      verdict: "REQUEST_CHANGES",
      reviewerDeclaration: null,
    },
  ]);
  assert.equal(undeclaredAuthorRc.stewardRcCount, 0);
  assert.equal(undeclaredAuthorRc.stewardApproveCount, 1);
  assert.equal(undeclaredAuthorRc.selectedReview.id, 501);
  assert.equal(undeclaredAuthorRc.closeout.status, "clear");
  assert.deepEqual(undeclaredAuthorRc.closeout.blocking_reviews, []);

  // (6) Formal CHANGES_REQUESTED on OLD head is preserved alongside a later COMMENTED REQUEST_CHANGES on HEAD
  // by the same reviewer, and a subsequent formal APPROVED by that same actor retires both.
  const preservedFormal = evaluateAllTsEntrypoints(
    "pr-author",
    [
      {
        id: 601,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "CHANGES_REQUESTED",
        head: OLD,
        time: 10,
        valid: false,
        verdict: "REQUEST_CHANGES",
        reviewerDeclaration: null,
      },
      {
        id: 602,
        login: "peer-reviewer",
        association: "MEMBER",
        state: "COMMENTED",
        head: HEAD,
        time: 20,
        valid: false,
        verdict: "REQUEST_CHANGES",
        reviewerDeclaration: null,
      },
      {
        id: 603,
        login: "approver",
        association: "MEMBER",
        state: "APPROVED",
        head: HEAD,
        time: 30,
        valid: true,
        verdict: "APPROVE",
        reviewerDeclaration: null,
      },
    ],
    "CHANGES_REQUESTED",
  );
  assert.equal(preservedFormal.selectedReview.id, 602);
  assert.deepEqual(
    (preservedFormal.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
      (r) => ({review_id: r.review_id, on_approved_head: r.on_approved_head}),
    ),
    [
      {review_id: 601, on_approved_head: false},
      {review_id: 602, on_approved_head: true},
    ],
  );

  // Direct helper sanity check.
  assert.equal(
    isCommentedRequestChangesObjection({state: "COMMENTED", verdict: "REQUEST_CHANGES", isPrAuthor: false}),
    true,
  );
  assert.equal(
    isCommentedRequestChangesObjection({
      state: "COMMENTED",
      verdict: "REQUEST_CHANGES",
      isPrAuthor: false,
      coversHeadCommit: false,
      explicitlyBindsHead: false,
    }),
    false,
  );
  assert.equal(
    isCommentedRequestChangesObjection({
      state: "COMMENTED",
      verdict: "REQUEST_CHANGES",
      isPrAuthor: false,
      coversHeadCommit: false,
      explicitlyBindsHead: true,
    }),
    true,
  );
  assert.equal(
    isCommentedRequestChangesObjection({state: "COMMENTED", verdict: "APPROVE", isPrAuthor: false}),
    false,
  );
  assert.equal(
    isCommentedRequestChangesObjection({state: "COMMENTED", verdict: "REQUEST_CHANGES", isPrAuthor: true}),
    false,
  );
  assert.equal(
    isCommentedRequestChangesObjection({
      state: "COMMENTED",
      verdict: "REQUEST_CHANGES",
      isPrAuthor: true,
      reviewerDeclaration: "model_agent · gpt-6.2-sol · OpenAI",
    }),
    true,
  );
});

test("reattributed pre-head short COMMENTED objection retains historical attribution while genuine current short objection and formal CHANGES_REQUESTED still block", () => {
  const HEAD_COMMITTED_AT = "2026-12-08T10:00:00Z";
  const PRE_HEAD_AT = "2026-12-08T09:00:00Z";
  const POST_HEAD_RC_AT = "2026-12-08T10:15:00Z";
  const POST_HEAD_APPROVE_AT = "2026-12-08T10:30:00Z";

  const rcScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: ["example/repo-a"],
    pr_filter: {exclude_drafts: true, exclude_conflicting: false, effective_verdicts: ["REQUEST_CHANGES"]},
  };
  const approveScope = {
    schema_version: "steward_signal_monitor_scope_v0",
    include_portfolio: false,
    include_inbox: false,
    repositories: ["example/repo-a"],
    pr_filter: {exclude_drafts: true, exclude_conflicting: false, effective_verdicts: ["APPROVE"]},
  };

  type TimedReview = {
    id: number;
    login: string;
    state: "APPROVED" | "CHANGES_REQUESTED" | "COMMENTED";
    head: string;
    submittedAt: string;
    valid: boolean;
    verdict: "APPROVE" | "REQUEST_CHANGES" | null;
    invalidReasons?: string[];
    reviewerDeclaration?: string;
    explicitlyBindsHead?: boolean;
    headBindingSource?: string;
  };

  function runScenario(
    prAuthor: string,
    reviews: readonly TimedReview[],
    reviewDecision: string | null,
  ) {
    const headBindingFor = (row: TimedReview) => ({
      exact_head_mentioned: row.explicitlyBindsHead === true || row.valid,
      source: row.headBindingSource ?? "review_body_visible_text",
    });
    const newestFirst = [...reviews].sort(
      (a, b) => Date.parse(b.submittedAt) - Date.parse(a.submittedAt) || b.id - a.id,
    );
    const selected = selectPrReviewConclusion({
      author: prAuthor,
      head: HEAD,
      head_committed_at: HEAD_COMMITTED_AT,
      reviews_complete: true,
      reviews: newestFirst.map((row) => ({
        state: row.state,
        login: row.login,
        head: row.head,
        time: Math.floor(Date.parse(row.submittedAt) / 1000),
        review_id: row.id,
        url: `https://github.com/example/repo-a/pull/10611#pullrequestreview-${row.id}`,
        association: "MEMBER",
        is_bot: false,
        submitted_at: row.submittedAt,
        ...(row.reviewerDeclaration ? {reviewer_declaration: row.reviewerDeclaration} : {}),
        conclusion: {
          valid: row.valid,
          verdict: row.verdict,
          reviewer: row.login,
          state: row.state,
          submitted_at: row.submittedAt,
          head_binding: headBindingFor(row),
          ...(row.invalidReasons ? {invalid_reasons: row.invalidReasons} : {}),
        },
      })),
    });
    const selectedReview = newestFirst[selected.index as number];

    const closeout = planPrReviewApprovalCloseout({
      repository: "example/repo-a",
      expected_exact_head: `10611@${HEAD}`,
      head_committed_at: HEAD_COMMITTED_AT,
      pull_request: {
        number: 10611,
        headRefOid: HEAD,
        state: "OPEN",
        author: {login: prAuthor},
        reviewDecision,
      },
      readback_head: HEAD,
      reviews_complete: true,
      reviews: reviews.map((row) => ({
        id: row.id,
        state: row.state,
        user: {login: row.login},
        commit_id: row.head,
        submitted_at: row.submittedAt,
        html_url: `https://github.com/example/repo-a/pull/10611#pullrequestreview-${row.id}`,
        ...(row.reviewerDeclaration ? {reviewer_declaration: row.reviewerDeclaration} : {}),
      })),
      review_conclusions: reviews.map((row) => ({
        review_id: row.id,
        valid: row.valid,
        verdict: row.verdict,
        reviewer: row.login,
        state: row.state,
        submitted_at: row.submittedAt,
        head_binding: headBindingFor(row),
        ...(row.invalidReasons ? {invalid_reasons: row.invalidReasons} : {}),
        ...(row.reviewerDeclaration ? {reviewer_declaration: row.reviewerDeclaration} : {}),
      })),
    });

    const chronologicalHeadReviews = [...reviews]
      .filter((row) => row.head === HEAD)
      .sort((a, b) => Date.parse(a.submittedAt) - Date.parse(b.submittedAt) || a.id - b.id);
    const snapshot = {
      status: "ok",
      truncated: false,
      repositories: ["example/repo-a"],
      items: [
        {
          repository: "example/repo-a",
          number: 10611,
          title: "Reattributed review test",
          headRefOid: HEAD,
          headCommitCommittedAt: HEAD_COMMITTED_AT,
          isDraft: false,
          mergeable: "MERGEABLE",
          author: {login: prAuthor},
          review_summary: {
            effective_verdict: "APPROVE",
            has_review_conflict: false,
            exact_head_reviews: chronologicalHeadReviews.map((row) => ({
              id: `rev-${row.id}`,
              state: row.state,
              verdict: row.verdict,
              formal_github_verdict: row.login.toLowerCase() === prAuthor.toLowerCase()
                ? null
                : row.state === "APPROVED"
                  ? "APPROVE"
                  : row.state === "CHANGES_REQUESTED"
                    ? "REQUEST_CHANGES"
                    : null,
              valid_verdict_review: row.valid,
              head_binding: headBindingFor(row),
              explicitly_binds_head: row.explicitlyBindsHead === true || row.valid,
              reviewer_declaration: row.reviewerDeclaration ?? null,
              author_login: row.login,
              author_association: "MEMBER",
              author_is_pr_author: row.login.toLowerCase() === prAuthor.toLowerCase(),
              submitted_at: row.submittedAt,
            })),
          },
        },
      ],
    };
    const stewardRc = observeStewardSignalMonitor({
      signal_scope: rcScope,
      previous_hash: null,
      repository_snapshot: snapshot,
    });
    const stewardApprove = observeStewardSignalMonitor({
      signal_scope: approveScope,
      previous_hash: null,
      repository_snapshot: snapshot,
    });
    return {
      selectedReview,
      closeout,
      stewardRcCount: (stewardRc.scoped_repository_items as unknown[]).length,
      stewardApproveCount: (stewardApprove.scoped_repository_items as unknown[]).length,
    };
  }

  // (1) Reattributed pre-head short COMMENTED objection (no current SHA in body, submitted before HEAD)
  // alongside a valid current-head APPROVED: must NOT block HEAD anywhere.
  const reattributed = runScenario(
    "pr-author",
    [
      {
        id: 701,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD, // GitHub reattributed reported commit to current HEAD
        submittedAt: PRE_HEAD_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: [
          "review_body_missing_standalone_bilingual_format",
          "review_body:missing_exact_head",
        ],
      },
      {
        id: 702,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "APPROVED",
  );
  assert.equal(reattributed.selectedReview.id, 702);
  assert.equal(reattributed.closeout.status, "clear");
  assert.deepEqual(reattributed.closeout.blocking_reviews, []);
  assert.equal(reattributed.stewardRcCount, 0);
  assert.equal(reattributed.stewardApproveCount, 1);

  // (2) Genuine current-head short COMMENTED objection (submitted AFTER HEAD, even without full SHA)
  // MUST block HEAD across all consumers.
  const currentShort = runScenario(
    "pr-author",
    [
      {
        id: 711,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD,
        submittedAt: POST_HEAD_RC_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: [
          "review_body_missing_standalone_bilingual_format",
          "review_body:missing_exact_head",
        ],
      },
      {
        id: 712,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "APPROVED",
  );
  assert.equal(currentShort.selectedReview.id, 711);
  assert.equal(currentShort.closeout.status, "verification_required");
  assert.deepEqual(
    (currentShort.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
      (row) => ({review_id: row.review_id, on_approved_head: row.on_approved_head}),
    ),
    [{review_id: 711, on_approved_head: true}],
  );
  assert.equal(currentShort.stewardRcCount, 1);
  assert.equal(currentShort.stewardApproveCount, 0);

  // (3a) Pre-head timestamp with explicit current-head SHA binding on a short comment (clock skew) blocks HEAD.
  const explicitHeadBound = runScenario(
    "pr-author",
    [
      {
        id: 721,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD,
        submittedAt: PRE_HEAD_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: [
          "review_body_missing_standalone_bilingual_format",
          "review_body:missing_section:动机",
        ],
        explicitlyBindsHead: true,
      },
      {
        id: 722,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "APPROVED",
  );
  assert.equal(explicitHeadBound.selectedReview.id, 721);
  assert.equal(explicitHeadBound.closeout.status, "verification_required");
  assert.equal(explicitHeadBound.stewardRcCount, 1);

  // (3b) Pre-head timestamp with full compliant bilingual body explicitly bound to HEAD (only formal_review_state_required,
  // zero review_body:* failures) MUST block HEAD identically across all consumers.
  const explicitHeadFullBilingual = runScenario(
    "pr-author",
    [
      {
        id: 723,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD,
        submittedAt: PRE_HEAD_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: ["formal_review_state_required"],
        explicitlyBindsHead: true,
      },
      {
        id: 724,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "APPROVED",
  );
  assert.equal(explicitHeadFullBilingual.selectedReview.id, 723);
  assert.equal(explicitHeadFullBilingual.closeout.status, "verification_required");
  assert.deepEqual(
    (explicitHeadFullBilingual.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
      (row) => ({review_id: row.review_id, on_approved_head: row.on_approved_head}),
    ),
    [{review_id: 723, on_approved_head: true}],
  );
  assert.equal(explicitHeadFullBilingual.stewardRcCount, 1);
  assert.equal(explicitHeadFullBilingual.stewardApproveCount, 0);

  // (3c) Untrusted head_binding provenance fails closed under clock skew across all consumers.
  assert.equal(
    headBindingExplicitlyBindsCurrentHead({exact_head_mentioned: true, source: "review_body_visible_text"}),
    true,
  );
  assert.equal(
    headBindingExplicitlyBindsCurrentHead({exact_head_mentioned: false, source: "review_body_visible_text"}),
    false,
  );
  assert.equal(
    headBindingExplicitlyBindsCurrentHead({exact_head_mentioned: true, source: "untrusted"}),
    false,
  );
  const untrustedBinding = runScenario(
    "pr-author",
    [
      {
        id: 725,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD,
        submittedAt: PRE_HEAD_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: ["formal_review_state_required"],
        explicitlyBindsHead: true,
        headBindingSource: "untrusted",
      },
      {
        id: 726,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "APPROVED",
  );
  assert.equal(untrustedBinding.selectedReview.id, 726);
  assert.equal(untrustedBinding.closeout.status, "clear");
  assert.deepEqual(untrustedBinding.closeout.blocking_reviews, []);
  assert.equal(untrustedBinding.stewardRcCount, 0);
  assert.equal(untrustedBinding.stewardApproveCount, 1);

  // (4) Existing formal CHANGES_REQUESTED on OLD head is NOT overwritten by either a reattributed
  // pre-head short COMMENTED review or a genuine current-head short COMMENTED review by the same reviewer.
  const formalPlusReattributed = runScenario(
    "pr-author",
    [
      {
        id: 731,
        login: "peer-reviewer",
        state: "CHANGES_REQUESTED",
        head: OLD,
        submittedAt: "2026-12-08T08:00:00Z",
        valid: false,
        verdict: "REQUEST_CHANGES",
      },
      {
        id: 732,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD, // reattributed pre-head short comment
        submittedAt: PRE_HEAD_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: [
          "review_body_missing_standalone_bilingual_format",
          "review_body:missing_exact_head",
        ],
      },
      {
        id: 733,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "CHANGES_REQUESTED",
  );
  assert.equal(formalPlusReattributed.selectedReview.id, 733);
  assert.equal(formalPlusReattributed.closeout.status, "verification_required");
  assert.deepEqual(
    (formalPlusReattributed.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
      (row) => ({review_id: row.review_id, on_approved_head: row.on_approved_head}),
    ),
    [{review_id: 731, on_approved_head: false}],
  );

  const formalPlusCurrentShort = runScenario(
    "pr-author",
    [
      {
        id: 741,
        login: "peer-reviewer",
        state: "CHANGES_REQUESTED",
        head: OLD,
        submittedAt: "2026-12-08T08:00:00Z",
        valid: false,
        verdict: "REQUEST_CHANGES",
      },
      {
        id: 742,
        login: "peer-reviewer",
        state: "COMMENTED",
        head: HEAD,
        submittedAt: POST_HEAD_RC_AT,
        valid: false,
        verdict: "REQUEST_CHANGES",
        invalidReasons: [
          "review_body_missing_standalone_bilingual_format",
          "review_body:missing_exact_head",
        ],
      },
      {
        id: 743,
        login: "approver",
        state: "APPROVED",
        head: HEAD,
        submittedAt: POST_HEAD_APPROVE_AT,
        valid: true,
        verdict: "APPROVE",
      },
    ],
    "CHANGES_REQUESTED",
  );
  assert.equal(formalPlusCurrentShort.selectedReview.id, 742);
  assert.equal(formalPlusCurrentShort.closeout.status, "verification_required");
  assert.deepEqual(
    (formalPlusCurrentShort.closeout.blocking_reviews as Array<{review_id: number; on_approved_head: boolean}>).map(
      (row) => ({review_id: row.review_id, on_approved_head: row.on_approved_head}),
    ),
    [
      {review_id: 741, on_approved_head: false},
      {review_id: 742, on_approved_head: true},
    ],
  );
});

test("anti-entropy checklist is opt-in slow_lane only and default output stays unchanged", () => {
  const fastRequest = {
    changed_files: 10,
    additions: 540,
    deletions: 40,
    paths: ["apps/workbench/packages/web/src/components/Button.tsx"],
    in_flight_overlaps: [],
    escalation_texts: ["Clean fast-lane UI slice."],
  };
  const fast = classifyPrReviewRiskLane(fastRequest);
  assert.equal(fast.risk_lane, "fast_lane");
  assert.equal(fast.fast_lane_eligible, true);
  assert.equal("anti_entropy_review_checklist" in fast, false);
  const fastOptIn = classifyPrReviewRiskLane({...fastRequest, anti_entropy_review: true});
  assert.equal(fastOptIn.risk_lane, "fast_lane");
  assert.equal("anti_entropy_review_checklist" in fastOptIn, false);

  const slowRequest = {
    changed_files: 3,
    additions: 90,
    deletions: 10,
    paths: ["loopx/control_plane/quota/turn_envelope.ts"],
    in_flight_overlaps: [],
    escalation_texts: [],
  };
  const slowDefault = classifyPrReviewRiskLane(slowRequest);
  assert.equal(slowDefault.risk_lane, "slow_lane");
  assert.equal("anti_entropy_review_checklist" in slowDefault, false);
  const slowExplicitOff = classifyPrReviewRiskLane({...slowRequest, anti_entropy_review: false});
  assert.equal("anti_entropy_review_checklist" in slowExplicitOff, false);

  const slow = classifyPrReviewRiskLane({...slowRequest, anti_entropy_review: true});
  assert.equal(slow.risk_lane, "slow_lane");
  const checklist = slow.anti_entropy_review_checklist as Array<{
    id: string;
    label: string;
    instruction: string;
  }>;
  assert.deepEqual(
    checklist.map((item) => item.id),
    [
      "cross_stack_duplicate_implementation",
      "single_authority_source",
      "delete_first",
      "temporary_directory_ttl",
    ],
  );
  for (const item of checklist) {
    assert.ok(item.label.trim());
    assert.ok(item.instruction.trim());
    assert.ok(/PASS/.test(item.instruction) || /FINDING/.test(item.instruction));
  }
  assert.match(checklist[0].instruction, /outside the changed files/);
  assert.match(checklist[0].instruction, /other language stacks/);
  assert.deepEqual(antiEntropySemanticReviewChecklist("slow_lane"), []);
  assert.deepEqual(antiEntropySemanticReviewChecklist("fast_lane", true), []);
  assert.deepEqual(
    antiEntropySemanticReviewChecklist("slow_lane", true),
    SLOW_LANE_ANTI_ENTROPY_REVIEW_CHECKLIST.map((item) => ({...item})),
  );
  assert.notEqual(
    antiEntropySemanticReviewChecklist("slow_lane", true)[0],
    SLOW_LANE_ANTI_ENTROPY_REVIEW_CHECKLIST[0],
  );

  const slowBySize = classifyPrReviewRiskLane({
    changed_files: 11,
    additions: 100,
    deletions: 10,
    paths: ["docs/guide.md"],
    in_flight_overlaps: [],
    escalation_texts: [],
    anti_entropy_review: true,
  });
  assert.equal(slowBySize.risk_lane, "slow_lane");
  assert.deepEqual(slowBySize.reasons, ["exceeds_fast_lane_file_limit"]);
  assert.equal(
    (slowBySize.anti_entropy_review_checklist as unknown[]).length,
    4,
  );
});

test("shared-queue risk-lane invariants: overlap-only stays fast_lane with observation scope, while redlines and verified escalations route to slow_lane", () => {
  const base = {
    changed_files: 3,
    additions: 197,
    deletions: 84,
    paths: [
      "loopx/control_plane/verify_tree/drift_guard.ts",
      "loopx/control_plane/verify_tree/domain_pack_validate_cli.ts",
      "tests/control_plane/test_verify_tree_release_invariants.py",
    ],
    escalation_texts: ["Deterministic drift guard and domain pack CLI validation."],
  };
  const single = classifyPrReviewRiskLane({...base, in_flight_overlaps: [], overlap_observation_status: "unobserved_target_query"});
  const partial = classifyPrReviewRiskLane({...base, in_flight_overlaps: [{number: 11982}], overlap_observation_status: "incomplete_queue"});
  const full = classifyPrReviewRiskLane({...base, in_flight_overlaps: [{number: 10803}, {number: 11982}], overlap_observation_status: "observed", anti_entropy_review: true});
  for (const row of [single, partial, full]) {
    assert.equal(row.risk_lane, "fast_lane");
    assert.equal(row.fast_lane_eligible, true);
    assert.equal(row.escalation_target, "cross_seat_fast_lane");
    assert.deepEqual(row.reasons, []);
    assert.equal("anti_entropy_review_checklist" in row, false);
  }
  assert.deepEqual([single.overlap_observation_status, single.advisory_reasons], ["unobserved_target_query", []]);
  assert.deepEqual([partial.overlap_observation_status, partial.advisory_reasons], ["incomplete_queue", ["in_flight_module_collision"]]);
  assert.deepEqual([full.overlap_observation_status, full.advisory_reasons], ["observed", ["in_flight_module_collision"]]);

  const slowCases: Array<[string, Record<string, unknown>, string, "gpt" | "maintainer"]> = [
    ["files>10", {...base, changed_files: 11}, "exceeds_fast_lane_file_limit", "gpt"],
    ["net>500", {...base, additions: 585, deletions: 84}, "exceeds_fast_lane_net_additions", "gpt"],
    ["del>300", {...base, additions: 400, deletions: 301}, "exceeds_fast_lane_deletions", "gpt"],
    ["redline", {...base, paths: ["loopx/control_plane/scheduler/pump.ts"]}, "touches_redline_surface", "gpt"],
    ["rename_redline", {...base, paths: ["docs/note.md"], previous_paths: ["loopx/control_plane/permission_policy.ts"]}, "touches_redline_surface", "gpt"],
    ["bloat", {changed_files: 4, additions: 1600, deletions: 20, paths: ["packages/demo/index.ts"]}, "architecture_bloat_pure_additive", "gpt"],
    ["esc_gpt", {...base, in_flight_overlaps: [{number: 11982}], escalation_texts: ["- **Review-Escalation**: gpt（核心配额路径转交复核）"]}, "explicit_review_escalation_gpt", "gpt"],
    ["esc_maint", {...base, escalation_texts: ["Review-Escalation: maintainer"]}, "explicit_review_escalation_maintainer", "maintainer"],
  ];
  for (const [name, input, reason, target] of slowCases) {
    const out = classifyPrReviewRiskLane(input);
    assert.equal(out.risk_lane, "slow_lane", name);
    assert.equal(out.escalation_target, target, name);
    assert.ok((out.reasons as string[]).includes(reason), name);
  }
  assert.equal(parseReviewEscalationMarker([
    "> Review-Escalation: gpt",
    "```markdown\nReview-Escalation: maintainer\n```",
    "~~~text\nReview-Escalation: gpt\n~~~",
    "Template: `Review-Escalation: gpt`",
  ]), null);
  assert.equal(parseReviewEscalationMarker(["> Review-Escalation: maintainer\nReview-Escalation: gpt"]), "gpt");
});


test("change-window preflight is shadow-only, typed, and backward compatible", () => {
  const schema = "pr_review_change_window_preflight_v0";
  const base = {changed_files: 2, additions: 40, deletions: 5,
    paths: ["loopx/control_plane/runtime/result_reader.py"],
    in_flight_overlaps: [{number: 301}], escalation_texts: []};
  const withoutPreflight = classifyPrReviewRiskLane(base);
  assert.equal("change_window_preflight" in withoutPreflight, false);
  assert.deepEqual(withoutPreflight.advisory_reasons, ["in_flight_module_collision"]);
  const peer = (overrides: Record<string, unknown>) => ({
    number: 301, title: "peer", peer_state: "OPEN",
    overlapping_modules: ["loopx/control_plane/runtime"],
    overlapping_files: [], overlapping_symbols: [], pending_base_pr: false,
    pending_base_overlap: false,
    same_scope_duplicate: false, within_recent_window: true, ...overrides});
  const out = classifyPrReviewRiskLane({...base, change_window_preflight: {schema_version: schema,
    shadow: true, recent_window_hours: 48, peers: [
      peer({overlapping_files: ["loopx/control_plane/runtime/result_reader.py"]}),
      peer({number: 302, pending_base_pr: true, pending_base_overlap: true,
        overlapping_files: ["loopx/control_plane/runtime/safe_state_io.py"]}),
      peer({number: 303, same_scope_duplicate: true}),
      peer({number: 304, peer_state: "MERGED",
        overlapping_files: ["loopx/control_plane/runtime/safe_state_io.py"],
        overlapping_symbols: ["read_bounded_regular_bytes"]}),
      peer({number: 305, peer_state: "MERGED", within_recent_window: false, overlapping_files: ["x"]})]}});
  assert.equal(out.risk_lane, "fast_lane");
  assert.deepEqual(out.reasons, []);
  assert.deepEqual(out.advisory_reasons, ["in_flight_module_collision", "file_overlap_with_open_pr",
    "pending_base_overlap", "same_scope_duplicate_open_pr", "file_overlap_with_recent_pr"]);
  const preflight = out.change_window_preflight as {
    shadow: boolean; blocking: boolean; reasons: string[]; peer_count: number; recent_window_hours: number};
  assert.equal(preflight.shadow, true);
  assert.equal(preflight.blocking, false);
  assert.deepEqual([preflight.peer_count, preflight.recent_window_hours], [5, 48]);
  assert.deepEqual(preflight.reasons, ["file_overlap_with_open_pr", "pending_base_overlap",
    "same_scope_duplicate_open_pr", "file_overlap_with_recent_pr"]);
  const moduleOnly = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [peer({})]}});
  assert.deepEqual(moduleOnly.advisory_reasons, ["in_flight_module_collision"]);
  const unrelatedPendingScope = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [
      peer({pending_base_pr: true, overlapping_modules: ["loopx/capabilities/pr_review_queue"]})]}});
  assert.deepEqual(unrelatedPendingScope.advisory_reasons, ["in_flight_module_collision"]);
  const symbolOnlyOpen = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [
      peer({overlapping_modules: [], overlapping_files: [], overlapping_symbols: ["shared_helper"]})]}});
  assert.equal((symbolOnlyOpen.advisory_reasons as string[]).includes("file_overlap_with_open_pr"), false);
  const moduleSymbolOpen = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [
      peer({overlapping_modules: ["loopx/control_plane/runtime"], overlapping_files: [],
        overlapping_symbols: ["shared_helper"]})]}});
  assert.equal((moduleSymbolOpen.advisory_reasons as string[]).includes("file_overlap_with_open_pr"), true);
  const symbolOnlyMerged = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [
      peer({peer_state: "MERGED", overlapping_modules: ["loopx/control_plane/runtime"],
        overlapping_files: [], overlapping_symbols: ["shared_helper"]})]}});
  assert.equal((symbolOnlyMerged.advisory_reasons as string[]).includes("file_overlap_with_recent_pr"), false);
  const closedPendingBase = classifyPrReviewRiskLane({...base,
    change_window_preflight: {schema_version: schema, shadow: true, peers: [
      peer({peer_state: "MERGED", pending_base_pr: true, pending_base_overlap: true})]}});
  assert.equal((closedPendingBase.advisory_reasons as string[]).includes("pending_base_overlap"), false);
  for (const malformed of [
    {schema_version: "wrong", shadow: true, peers: []},
    {schema_version: schema, shadow: false, peers: []},
    {schema_version: schema, shadow: true, blocking: true, peers: []},
    {schema_version: schema, shadow: true, peers: "bad"},
    {schema_version: schema, shadow: true, peers: [peer({pending_base_pr: "yes"})]},
    {schema_version: schema, shadow: true, peers: [peer({pending_base_overlap: "yes"})]},
    {schema_version: schema, shadow: true, recent_window_hours: -1, peers: []}]) {
    const malformedOut = classifyPrReviewRiskLane({...base, change_window_preflight: malformed});
    assert.equal("change_window_preflight" in malformedOut, false);
    assert.deepEqual(malformedOut.advisory_reasons, ["in_flight_module_collision"]);
  }
  const closedOnly = classifyPrReviewRiskLane({...base, in_flight_overlaps: [{number: 302, peer_state: "MERGED"}]});
  assert.equal(closedOnly.in_flight_collision, false);
  assert.deepEqual(closedOnly.advisory_reasons, []);
});
