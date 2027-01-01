---
name: loopx-pr-review
description: Use for `/loopx-pr-review` or evidence-backed PR queue review. Run `loopx pr-review` first, execute the capability-owned review plan for each selected exact head, then publish complete reviews primarily in Chinese, with accurate English technical terms and a concise English verdict matching the verified findings. Use `loopx-pr-merge` for approval or merge actions.
---

# LoopX PR Review

This skill is a thin host adapter. The built-in `pull-request-review`
capability owns review depth, evidence requirements, completeness, and verdict
policy through the CLI packet. Do not copy those rules into this skill or
replace them with a host-specific checklist.

## Route

Use this skill for `/loopx-pr-review`, explicit PR reviews, or review queues by
state or time window. Route approval, merge, self-merge, and admin bypass to
`loopx-pr-merge` (optional repo-kept workflow, not installed by default) after
the evidence review is complete; it never replaces this skill's exact-head gate.

For named PRs, resolve heads and run repeatable `--target-exact-head NUMBER@HEAD_OID`. An omitted `--state` keeps ordinary queue discovery open-only while exact targets remain lifecycle-neutral; use explicit `--state merged|all` only for deliberate history or post-merge audit.

Translate only explicit filters:

- `--repo owner/repo` (only for single-repository filtering, standalone non-Goal runs, or disambiguating `--target-exact-head` / `--check-merge-readiness`; omit on Goal-managed scans when the Goal configures `pull_request_review.repositories`)
- `--since ISO`
- `--state open|merged|all`
- `--limit N`; `--target-exact-head NUMBER@HEAD_OID` (repeatable direct read)
- `--review-priority other-developers-first|owner-first` (default `other-developers-first`; use `owner-first` to opt into owner priority)
When omitted, the CLI resolves `pull_request_review` from the standard machine
capability editor; an absent namespace keeps the default `other-developers-first`.
Words such as `today`, `open`, or `merged` are filters, not permission to return a
table only; stats-only output needs an explicit opt-out such as `只统计` or `stats only`.

## Preserve The Packet

Save the full first JSON packet before printing a compact projection. Keep all
paths named by `agent_response_contract.required_packet_fields_to_preserve`:

- `agent_response_contract.review_execution_contract`
- `result_completeness`, `scheduling_policy`, `review_groups`
- `pull_requests[review_action_kind!=null].review_plan`
- `pull_requests[review_action_kind!=null].review_template`
- `pull_requests[review_action_kind!=null].evidence_commands`

Do not pipe the only copy through `jq`. When an exhaustive queue request has
`result_completeness.complete=false`, rerun with its `recommended_limit` before
reviewing; `limit_scope=exact_targets` is already complete for the named targets.

Read `review_execution_contract.policy_revision` from the packet; require the result's
`review_policy_revision` to equal it, never a literal this file pins. If missing or unequal,
do not publish APPROVE; a conservative REQUEST_CHANGES is allowed only when it names the
incompatible-policy gap. Do not retain expired temporary worktree overrides. Report
incompatible policy rather than downgrading the review.

## Read The Review Frame First

Read the PR's existing comments and cited documents first: a maintainer comment
names the contract the change is judged against.

- Review inside that frame; cite the document and check its rows, gates, or exit criteria one by one at the exact head, attaching each finding to its row.
- Name unsatisfied rows as missing frame items with their own evidence; keep the declared boundary (preview versus promotion, milestone entry versus merge).
- Publish the frame-aligned conclusion through the current exact-head workflow, citing that guidance.

For a writing-only correction to your own published summary, GitHub supports
[updating the review body](https://docs.github.com/en/rest/pulls/reviews#update-a-review-for-a-pull-request).
Preserve the original body and evidence first, recheck its unchanged commit and
current head, and check the revised complete body. Update only `body` on the
existing review, then read back its id, commit, state and exact text and rerun
check-result. This preserves the review instead of posting a duplicate formal
conclusion for layout. It grants no authority to edit another review, change a
verdict, dismiss findings or treat an old-head finding as current. A changed head
or substantive conclusion follows the normal review workflow.

## Execute One Review Plan

Receive pending current-session requests through `review_execution_contract.decision_procedure.establish_goal` before generic queue selection, including other agents sharing a GitHub account; task intake and claimed action authority are separate judgments. Resolve the selected requests with repeatable `--target-exact-head NUMBER@HEAD_OID`. Follow `scheduling_policy` and its ranked actionable `review_sequence`; explicit current-request PR selection may override ordering only, never `pull_requests[].review_action_kind` or exact-head idempotency. Generic `re-review`, `重新review`, and `复审` wording selects the named PR; it is not a force-refresh token. Todo/monitor prose may not select work.

- **Null-action inventory & Draft boundaries:** When `review_action_kind` is null, the row stays in `pull_requests` inventory but must not appear in `review_sequence`; its `review_plan` and `review_template` are null and `evidence_commands` is empty. Read the packet's actual no-action reason and read back the relevant lifecycle/draft state or conclusion once; null action does not imply an existing conclusion.
- **Author Draft-to-ready vs. reviewer authority:** If the caller is also the authorized author and its proposal is complete, mark Draft ready and read back its state and unchanged head, then regenerate the packet. Reserve Draft for unfinished author work with a concrete remaining implementation or integration step; missing review or held CI/merge qualification does not require Draft. A reviewer alone has no authority to change another author's submission state or invent a review action.
- **Fresh audit:** Run a fresh audit only when the user explicitly requests fresh evidence despite an existing conclusion, or supplies a concrete new concern; regenerate with `--fresh-audit-exact-head NUMBER@HEAD_OID`, then execute the complete current plan and never inherit the earlier approval. Fresh audit is not a Draft bypass.

When the capability supplies `independent_review` and a null action, read back that submitted review and skip duplicate full review. Its source-bound coverage does not require this agent's bilingual body format, grant approval or merge authority, or clear blockers. Unknown provenance does not establish coverage. An explicitly authorized fresh audit uses the same exact-head override above.

For every actionable PR:

1. Record the packet's exact head, then follow `review_execution_contract.decision_procedure`:
   the current goal and `problem_context` delivery judgment first, including on re-review,
   then `evidence_commands` and repository-native validation.
2. Use a private directory per repository and exact head. Copy the actionable `review_plan.result_template` to `review-draft.json` and fill evidence as you verify it. Leave missing evidence `unverified`. Never infer `verified` from metadata or CI.
   Execute repository-reuse, default-off, authority and real-path counterfactuals, not prose declarations.
   Fill `result.reviewer` per `review_execution_contract.reviewer_declaration`; preserve the packet’s prefilled reviewer header in order, filling self-report placeholders truthfully. Otherwise open with its `body_marker` line.
   Read `problem_context.spec_basis`'s specification before the diff, plus any `repository_experience` advice.
   In `problem_context`, state adoption, rejection or irrelevance with current-head evidence; do not inherit a case verdict or treat context delivery as semantic application or demonstrated utility.
3. Apply `completion_gate` literally, including body floors and scope counterfactuals. Prose cannot replace missing execution.
   Save final Markdown in `review.md`. Keep evidence and Markdown out of generated scripts. For example, with the saved packet in the same directory (add the managed flags below when applicable):
   ```bash
   jq -e --rawfile body review.md '.review_body = $body' review-draft.json > review-result.json &&
     loopx --format json pr-review --check-result review-result.json --packet review-packet.json
   ```
   For a same-head correction, edit the affected draft fields or Markdown in place and rerun both steps. Fix contradictory verdicts without relabeling evidence. The checker cannot verify evidence truth, architecture, freshness or a relabeled old result.
4. Publish only the checked `review_body`. Recheck after edits. Replace `result.review_body`
   with the remote readback and rerun `--check-result`; matching does not certify reasoning.
5. Re-read the remote head immediately before verdict and publication; restart evidence if it changed.

Each PR needs independent evidence and a standalone card; a queue table is a preface only.

For managed review (including inside worktrees or subagents), pass explicit `--registry` and `--goal-id GOAL` to apply `validation_matrix` (`wait_for_ci`, `validation_source`, `failure_attribution`); omitting them silently falls back to `wait_for_ci=true`. With `wait_for_ci=false`, never fetch, poll or wait for CI. Keep review verdict and merge readiness separate; never substitute CI metadata for changed-invariant evidence or invent CI-success rules on unknown/red CI. Configure `wait_for_ci=false` via `configure-goal --goal-id GOAL --no-pr-review-wait-for-ci --execute` (`--clear-pr-review-configuration --execute` to clear).

## Adversarial Invariant & Deletion Pass

On non-trivial diffs, read and apply the optional lenses in [adversarial review lenses](references/adversarial-review-lenses.md) during `falsify_claims`, reuse/simplification, and validation: check implicit invariants (proving them or producing a minimal executable counterexample), apply deletion pressure (what can be deleted without breaking callers or contracts), check bug fixes for property or mutation tests, and run the 100x structural cost check on hot paths. These optional lenses sharpen evidence gathering inside `review_execution_contract`; they add no required packet fields or verdict states, never hold a review that satisfies the capability's current plan and `completion_gate`, override no null-action rule, and grant no merge or submission authority.

## Publish And Read Back
For an open PR, publish validated actionable findings by default unless the user
requested local-only/dry-run output or the finding is private or security-sensitive.

Use `review_execution_contract.verdict_policy` for formal `REQUEST_CHANGES`,
`APPROVE`, author-owned `COMMENTED` fallbacks and post-merge audit publication.
Publish the complete checked body using the policy's action and fallback title;
non-blocking suggestions and merge holds are not automatically review blockers.
Applying `verdict_policy.finding_proportionality`, do not turn synthetic or
transient edge cases into blockers when `minimum_repair` violates an
established single-track repository convention or costs more than the risk;
when an author posts an evidence-backed `won't fix` reply on an unchanged head,
reassess that evidence directly (downgrade to non-blocking `APPROVE` or escalate
with counterevidence for maintainer decision per
`verdict_policy.author_wont_fix_dispute`).
Avoid duplicating an equivalent exact-head result.

Build public text from the exact reviewed head; remove local paths, private context, raw
logs, credentials and internal-only links. Read the published review back, verify state/body
and return its URL. After APPROVE (incl. existing approval), execute
`review_execution_contract.approval_closeout`; reconcile only verified obsolete blockers with
owner/GitHub authority, preserving discussion and unresolved reviews. Merge routes through
`loopx-pr-merge`; `APPROVE` is not merge authority; a public blocker belongs on the PR.

Immediately before every merge, run `loopx --format json pr-review --repo OWNER/REPO
--check-merge-readiness NUMBER@HEAD_OID --self-merge-authorization VALUE` (use `yes` for verified scoped delegation, `no` when absent,
`unknown` when unverified. Pass explicit `--registry` and `--goal-id GOAL` on
Goal-managed work so `wait_for_ci=false` is honored without waiting on remote CI; standalone work
needs no Goal). `ready=true` with `wait_for_ci=false` clears CI waiting when an authorized merge or
maintainer-authorized self-merge runs (never implying automatic self-merge without authorization);
explicit maintainer authorization means admin bypass may override a readiness or GitHub policy hold,
never missing exact-head review, validation, unresolved threads, a changed head, an unmergeable
conflict, or absent merge authority.

## Full PR Review And Bilingual Format

Use each PR's current `review_template`, `reviewer_declaration` and
`completion_gate.required_final_sections` to render a standalone full-PR review.
Write the main narrative, problem analysis, evidence and conclusion in connected
Chinese prose. Retain accurate English technical terms such as head, diff,
checkpoint and resume where they help; explain unfamiliar terms once. The packet's
bilingual headings (`动机 / Motivation`, `改动思路 / Approach`, `具体改动 / Changes`,
`对主干的风险 / Risks`, `我的整体评价 / Verdict`) and short finding labels can aid
navigation. Existing Chinese-only anchors remain valid and are the fallback for
older installed checkers; this does not change the body's primary language.
Optional Problem / Evidence / Impact / Fix labels organize Chinese explanations.
Use PASS / FAIL / UNVERIFIED validation states. Do not expand English labels into
long English passages or duplicate the analysis in both languages. Avoid language
ratios, dense paragraphs and repeated conclusions.
A findings-only or blocker-only body is incomplete. Cover every changed surface and key symbols according to the current
plan, not just the main finding. Open with the visible `body_marker` matching
`result.reviewer`. The **英文简短结论** starts with `English verdict:` and the bare
token `APPROVE` or `REQUEST_CHANGES`, followed by the head, finding and validation.
Follow the packet's `problem_context` publication rule and body floors; verify the
published body through the same check-result/readback loop above.

For test and example changes, follow the packet's `durable_smoke_value` rule.
Link `repository_local_case_ids` to existing required, passed validation rows.
Verify that a contributor can reproduce the boundary from this repository.
For public PRs, check the minimal L0/L1 case without private inputs. Keep deep
combinations in L2 and held-out evidence opaque. Preserve the packet's separate
smoke-only escalation rule.

## Autonomous Queue

For Goal-managed recurring observation (`--goal-id GOAL`), keep one ignored scope-bound checkpoint and omit `--repo` when the Goal configures `pull_request_review.repositories` so multi-repository priority tiers (e.g., private VerifyTree pack repo ahead of public core repo) are scanned and ordered automatically: `loopx --format json pr-review --goal-id GOAL --state open --autonomous-observation --observation-state-file .local/pr-review-monitor.json` with the projected or handled exact-head flags when those durable receipts exist. Pass `--repo owner/repo` only for single-repository filtering, standalone (non-Goal) runs, or disambiguating `--target-exact-head` / `--check-merge-readiness`. Reordering the same configured repository set reuses that checkpoint; changing repository membership (such as migrating a single-repository monitor to a multi-repository Goal queue) is rejected on the old checkpoint by design—start a new scope-bound `--observation-state-file` path, preserve the prior checkpoint file as audit evidence instead of deleting it, omit `--projected-exact-head` and `--handled-exact-head` on the initial run in the new scope (the CLI rejects both until that scope already knows the exact head as its prior candidate or persisted cursor), and submit those flags only for candidates subsequently observed in that new scope after durable Todo/review readback.

Treat `candidate` as a preview, not a durable projection. Follow this order: durable
Todo target-key readback -> `--projected-exact-head` -> exact-head review/comment
readback -> `--handled-exact-head`. Never send the projection ACK before the Todo
exists, or the handled ACK before readback at that head. Observation states remain literal;
the checkpoint grants no authority. Stateless callers may use `--previous-observation-json` instead.

## Failure

If `loopx pr-review` is unavailable, repair the LoopX install or use the
intended checked-out CLI. Do not reconstruct the queue manually and call it a
successful `/loopx-pr-review` run.
