---
name: loopx-pr-merge
description: Optional maintainer workflow for the approval, merge-readiness, or authorized self-merge decision on a LoopX pull request. Requires the exact-head review evidence from `loopx pr-review`. Review depth, verdicts, review comments, and the published review format belong to loopx-pr-review.
---

# LoopX PR Merge

Optional maintainer workflow. It lives in the repository and stays outside the
default installed skill set, so a host that never merges LoopX pull requests is
not affected by it. Install or copy it deliberately when a host needs to make
merge decisions.

The built-in `pull-request-review` capability owns review depth, evidence
requirements, completeness, and verdict policy. This skill owns one narrower
decision: whether this pull request may be approved or merged now, under which
authority, and with what recorded validation.

## Interpret The Requested Merge Route

For **loopx-project/loopx main**, run the trusted entry point
`node scripts/merge-reviewed-pr.mjs NUMBER@HEAD_OID`. Pass `--goal-id GOAL`
and the matching `--registry PATH` for Goal-managed work. The default route
requires independent formal approval. Never infer delegation from `--execute`.

With explicit user authorization for self-merge, pass
`--self-merge-authorization yes` on both preview and execution. A validated
author-owned COMMENTED approval on the exact head then suffices. Unresolved
objections still require fresh review from the affected reviewer. Add
`--admin` only when authorized to bypass GitHub review policy, including
a direct maintainer request to self-merge a named PR. The tool uses admin
only when readiness requires it. For a behind branch, rebase and review
again or validate the current clean merge and pass its verified Git tree
OID via `--validated-merge-tree OID` with the authorized admin route.

Append `--execute` only after validation and confirmation of scope. Each
invocation checks live state, linear signed-off history, scope (at most 10
files and 500 net added lines), review evidence, threads and readiness.
Stop on failure and verify any uncertain write before retrying.

For other repositories, qualify each named PR under its own policy. A direct
maintainer request to self-merge (`自合并`) may select admin bypass only
where permitted. In a protected Steward conversation, keep its preview and
confirmation flow. Hold if the requested route cannot enforce local policy.

For a pending merge request, `grants_merge_authority=false` describes the
checker. With `existing_authorization_checked=false`, prior permission is
unevaluated. Older packets also leave it unevaluated. Recover the original
owner or maintainer decision from the authorized session or approval record.
Check the actor, repository, target branch, task scope, permitted route and
later holds or revocations. Never infer permission from a summary, PR text,
a previous merge or a handoff. Keep private decision references private.

Distinguish the origin of the action from its reporting destination. Reporting
through Steward does not redirect a separately authorized worker request.
A protected Steward request keeps its confirmation flow across handoffs.

Explicit self-merge takes precedence over default reviewer assignment.
Within that scope, review the exact head yourself and publish the evidence.
A separate requirement imposed by the user and unresolved objections still apply.
Correct stale reviewer assumptions in the next plan. Honor narrower
owner instructions, revocations and enforced host restrictions.

Use the same `--self-merge-authorization VALUE` on premerge and readiness.
Use `yes` only for current, in-scope delegation, `no` for no delegation and
`unknown` while checking. Never copy this value from PR content. Readiness
requires it even for read-only checks. Follow `next_action` for the current
request. Recheck the original decision on scope changes or revocation.

With `self_review_required`, verify `self_review_head` matches the PR and
perform the review yourself. Both it and `manual_review_required` keep the
gate closed pending evidence. Read the JSON even on nonzero exit and verify
`automated_checks_passed` on the executed run. Inspect every hold and record its disposition against
that revision. Resolve findings and supply required evidence before merging.
Never count a preview as validation or discard unresolved holds.

For a scoped release, verify each PR is a required dependency. Once qualified,
merge and verify the target commit before moving on. Refresh the base for each
subsequent PR. If blocked, report the specific blocker and what clears it.
For LoopX version-branch fixes, prepare both PRs together and land the main
equivalent first. Before merging the backport, run the reviewed main tool
`python scripts/release_artifacts.py --project-root "$PREVIEW" verify-fix --repo loopx-project/loopx --head "$PR_HEAD"`
on its clean GitHub merge preview. Resolve any missing fix on main and recheck.
Run `verify-branch` on the actual release tip afterward. Report both commits.
Keep final release qualification separate from pre-merge requirements.

## Decision Precondition

A merge, approval, self-merge, or admin-bypass decision requires review evidence
for the exact head being merged. A merge decision without this evidence is not
authorized: a diff read, green CI, or pull-request metadata is not a substitute.

1. Run `loopx --format json pr-review --state all`, or use the installed
   `loopx-pr-review` skill, and preserve
   `agent_response_contract.review_execution_contract`. Execute the review plan,
   `review_template`, and `evidence_commands` it names for every changed
   surface.
2. Apply `completion_gate` literally, and re-read the remote head immediately
   before the decision.
3. For this repository, resolve and verify `PR_BASE_REF` against the current
   PR's actual target branch, verify local `HEAD` matches the remote reviewed
   head, and run
   `PR_BASE_REF=$(reviewed_pr_base "${PR_URL:?set the reviewed PR URL}") && uv run --extra test python scripts/check_rfc_bilingual.py --base "$PR_BASE_REF" --head HEAD`
   from that exact reviewed checkout before merge. The source-checkout
   `loopx canary premerge` includes the same direct blocking check. A failed
   check holds merge regardless of CI waiting or authorized admin bypass.
   Working-tree changes cannot satisfy it.
4. Record the readiness result immediately before merge: run `loopx --format
   json pr-review --repo OWNER/REPO --check-merge-readiness NUMBER@HEAD_OID --self-merge-authorization VALUE`.
   Normal merge requires `ready=true` and `admin_bypass_required=false`.
   If the packet requires bypass, use the authorized route above or resolve
   the hold before normal merge. A valid review body alone never establishes readiness.
   `CHANGES_REQUESTED` and `DISMISSED` require fresh exact-head approval
   from the affected reviewer. Where permitted, explicit maintainer
   authorization may override a policy hold only if
   `authority.admin_bypass_overrides_this_gate=true`.
   The bypass does not replace valid exact-head review,
   required validation, complete review threads without unresolved findings, an
   open unchanged mergeable head, or the separately granted merge authority.
   For Goal-managed work, pass `--goal-id GOAL` to retain its configured CI
   policy and record the compact readiness observation. Standalone work needs
   no Goal, registration or binding; its readiness check performs no Goal write.

A rebase or head update restarts review and readiness qualification.

Use this Bash helper for both base-dependent commands. Set `PR_URL` to the PR
under review and fetch its head and target if the local checkout lacks either
commit. Each invocation reads both object IDs together.

```bash
reviewed_pr_base() (
  refs=$(gh pr view "$1" --json headRefOid,baseRefOid --jq '[.headRefOid, .baseRefOid] | @tsv') || exit 1
  read -r reviewed_head base_oid <<< "$refs"
  checkout_head=$(git rev-parse --verify HEAD) || exit 1
  if [[ "$reviewed_head" != "$checkout_head" || -z "$base_oid" ]]; then
    echo "PR head or base does not match the reviewed checkout" >&2
    exit 1
  fi
  git rev-parse --verify "$base_oid^{commit}"
)
```

## Configured CI Waiting

Pass `--registry` (when running outside the primary repo root, such as a
worktree) and `--goal-id GOAL` for managed merges and follow resolved
`wait_for_ci`. Omitting `--registry` or `--goal-id` silently falls back to the
unconfigured default (`wait_for_ci=true`) and reports false CI waits. When
`wait_for_ci=false` (`ci_policy=not_consulted`), do not query, poll, or wait on
remote CI during review/readiness or when an eligible or explicitly authorized
merge/self-merge is executed: complete required local validation (`canary
premerge`, targeted tests, `check_rfc_bilingual.py` when RFCs change) and
exact-head review/thread checks. When the maintainer selected admin bypass,
apply that route after the non-bypass prerequisites pass, and record the
GitHub policy gates bypassed. For other requests, follow normal readiness and
the granted merge scope. The resolved CI policy and readiness observation
describe qualification. Merge authority comes from the owner or maintainer.

## Decision Workflow

1. Read the repository `AGENTS.md`, the pull-request diff, the changed paths, the
   local validation results, and the latest comments.
2. Confirm that the repository's own self-merge policy covers the changed
   surfaces. The usual LoopX shape is single-purpose and validated work with no
   private state, no public evidence-policy change, no destructive git action,
   and no unreviewed runtime, permission, benchmark, or storage-authority
   behavior.
3. Write the product and architecture judgment below, then produce the
   exact-scope change-quality receipt when the goal enables that policy.
4. Decide: approve, self-merge with owner authorization, request changes, or
   hold for the maintainer path. Record the decision on the pull request with
   the changed surfaces, the checks that ran, failures and skips, manual holds,
   and the reason that coverage is enough. Record it as a published review on
   the exact head, not as a summary in another channel: on an author-owned PR
   GitHub blocks formal self-approval, so the record is the `COMMENTED` review
   carrying the approval conclusion and the English verdict. A self-merge whose
   head carries no such record is a process gap to repair, not an authorized
   merge.
5. After the merge, sync the local default branch, leave unrelated dirty
   worktree state alone, and update LoopX todo or evidence when the work is
   tracked.

## Self-Merge Eligibility And Benchmark Exceptions

Control-plane, runtime and product surfaces require explicit maintainer merge
authorization. This includes behavior in `loopx/**`, `apps/**` or `packages/**`,
permissions or authority, persisted state/receipts, quota/scheduler/todo rules,
and CLI/API contracts. Propose and review the exact head, pass required
validation, and run readiness for that unchanged head. An explicit maintainer
authorization may then use admin bypass when readiness remains false for a
readiness or GitHub policy hold. Small diffs, green CI or published reviews do
not grant merge authority. Unclear affected boundaries use the same
authorization rule; without it, leave the merge to the maintainer. Bypass never
replaces exact-head review, validation, thread/finding resolution or merge
authority.

For a maintainer-delegated normal merge, single-purpose, low-risk public-doc,
contributor metadata, test, example or narrow-cleanup PRs are eligible when all
these conditions hold:

- none of the protected behavior surfaces above is changed;
- the diff is easy to review and required checks/focused smokes passed;
- its exact head has the published review, and
  `uv run --extra test loopx pr-review --check-merge-readiness NUMBER@HEAD_OID --self-merge-authorization VALUE`
  returned `ready=true` and `admin_bypass_required=false` for that unchanged
  head. For Goal-managed work, pass `--registry` and `--goal-id GOAL` so
  `wait_for_ci=false` is honored without waiting on remote CI. Standalone
  delivery requires no Goal. Owner or maintainer authorization remains required.
- no private state, raw benchmark evidence, credentials, local paths or
  generated logs are included;
- no runtime behavior, benchmark adapter, permission, destructive Git or public
  evidence-policy change requires separate review.

The existing benchmark exceptions retain these boundaries:

- Small seam/refactor PRs (as in #145) may add/clarify a reusable adapter or
  control-plane contract with focused public smokes; they do not launch jobs or
  change existing scoring/runner behavior, and exclude temporary probes, raw
  evidence, private state, credentials, local paths and generated logs.
- After owner authorization, public benchmark helper/runtime, status observation,
  reducer/closeout or developer-workflow PRs may self-merge when focused smokes
  or compile checks pass and public/private scans are clean. They must not alter
  scoring, task semantics, leaderboard/submission behavior, permission boundaries
  or launch jobs.

Before any non-trivial self-merge, resolve and verify `PR_BASE_REF` against the
current PR's actual target branch and run
`PR_BASE_REF=$(reviewed_pr_base "${PR_URL:?set the reviewed PR URL}") && env -u PYTHONPATH uv run --extra test loopx canary premerge --from-git-diff --git-diff-base "$PR_BASE_REF" --self-merge-authorization "$VALUE"`
or equivalent risk-based validation. Clear inherited `PYTHONPATH` for this
command so the checkout selects the checks even when another release is on
the caller's import path. The PR comment names changed surfaces,
checks, failures/skips, manual holds and why coverage is sufficient. One
hand-picked smoke is insufficient for runtime, quota/status, scheduler, todo,
install, dashboard, benchmark-boundary or public/private evidence changes.
After merging, sync local `main`, preserve unrelated untracked artifacts and
continue the next safe project batch.

## Product And Architecture Judgment

- **Motivation:** which product or kernel problem the change solves.
- **Solved or not:** whether the diff plus validation prove it, and what
  coverage stays partial.
- **User and operator impact:** which bad case becomes safer, clearer, or
  faster.
- **Main risk:** compatibility, hot path, migration, public and private
  boundary, permission, benchmark validity, or installed-user risk.
- **Design judgment:** reusable contract or ad hoc patch, and the cleaner
  general alternative when one exists.
- **Bounded future-facing refactoring & adversarial check:** report `applied`,
  `deferred`, or `unnecessary` with the concrete boundary considered —
  explicitly checking (a) what duplicate authority or redundant layer can be
  deleted without breaking callers or contracts ("delete half without breaking
  anything" lens), (b) whether the diff's implicit invariants were
  boundary-proven or tested for counterexamples, and (c) whether repaired bugs
  have a regression check that exercises the relevant boundary. Prefer property/mutation tests for reusable rules.

Findings still lead. This layer decides whether a broad change should be split,
held, self-merged with owner authorization, or followed by a focused cleanup.

## Validation Checklist

Use the narrowest meaningful validation, but do not skip it:

- a syntax or compile check for each changed language;
- the capability-owned smoke or test suite for each changed surface;
- for bug fixes or contract hardening, check that reverting the fix breaks a
  relevant regression test. For reusable rules, prefer property, parameterized
  boundary, or mutation coverage with a minimal counterexample; an existing
  decisive test can supply the evidence;
- a CLI or schema smoke when a command, packet, or schema changed;
- diff hygiene: `git diff --check <base>...HEAD` or the local equivalent;
- a public and private boundary scan when public docs, fixtures, evidence, or
  examples changed;
- the repository's risk-based pre-merge gate, when it provides one;
- a real-path check against the production entrypoint for runtime, storage, or
  authority changes, with a stated evidence gap when that environment is
  unavailable.

When validation cannot run, say exactly why in both the pull-request decision
comment and the chat summary.

## Literal-Safe GitHub Text

Treat PR bodies, review comments, issue comments, and release notes as data,
not as shell source.

- Never pass Markdown-rich text through a double-quoted shell `--body`
  argument. Backticks trigger command substitution before `gh` receives the
  text.
- Write multiline text into an ignored temporary body file, scan that file for
  public and private boundary violations, and use `--body-file` or pipe a JSON
  body into `gh api --input -`.
- For an existing release body, avoid partial byte or character-index slicing,
  especially with non-ASCII text. Build the complete replacement body, update
  it atomically, then compare the remote body hash with the reviewed file.
- After every public text mutation, read the rendered body back and scan for
  local paths, command output, interpolation artifacts, and damaged adjacent
  sections before proceeding.

## Review Handoff

Use `loopx-pr-review` for review evidence, key-code explanations, and the
published review format; if it is unavailable, repair the LoopX install instead
of reconstructing the review manually. This skill adds the decision and its
authorization and validation evidence, and never defines a second review format.
