# Proactive Steward decisions across Goals

[简体中文](proactive-steward.zh-CN.md) · Product proposal · 2026-12-18

“Keep an eye on Friday’s exhibition. Prepare what you can. Only interrupt me
if I need to change the plan.” Which Goals are affected? Who can already
do useful work? What choice would the owner lose by the next digest?

## One decision across three Goals

In this synthetic case the parent Goal is to open on time. A child Goal
supplies print-ready panels. A parallel visitor guide uses the same legend
but can finish proofreading independently. The owner allows internal proofs,
reserves exhibit substitutions and has not authorized ordering. The printer
confirms a 16:00 cutoff today.

| New evidence | Steward and worker response | Owner experience |
| --- | --- | --- |
| 09:00. The legend is still missing, unchanged since yesterday | Check who owns the existing follow-up. Continue proofreading | No repeat prompt |
| 11:00. Legend v3 arrives without permission for one image | Check revision and sharing rights. Each consumer takes the permitted parts. Layout prepares two internal proofs. Pause only dependent output | Proofs and gap on the existing progress view and in a subscribed digest |
| 14:00. Permission cannot arrive before tomorrow. The next digest falls after cutoff | Recheck cutoff, alternatives and open decisions. Combine requests for the same choice | Ask once in the designated private conversation with proofs and impact |
| 14:10. Owner chooses removal | Bind the decision to the reviewed version. Check adoption in both proofs. If the guide still uses the image, keep that gap open with its owner | Return actual results and remaining unknowns as promised on the original route. No order placed |

**Example at 14:00**

> Print closes at 16:00 today. Permission for image three will come tomorrow
> at the earliest. I recommend removing it from both layouts to keep the slot.
> Keeping it means rescheduling. Both proofs are ready and proofreading continues.
> Should we finalize the version without it?

If permission arrives before sending, drop the obsolete question and check
the original layout again. If the owner also asked for proofs as soon as
they were ready, delivery was due at 11:00. Receipt of a proof, approval of
a change and permission to order each require separate evidence.

## Delivery sequence

| Stage | Existing boundary at `4b0d514fd81` | Evidence needed |
| --- | --- | --- |
| 1. Enable LoopX mode for the Steward | [Workbench preparation](../../../../apps/workbench/packages/web/src/loopx/steward-preparation.ts) and the [managed plan](../../../../loopx/control_plane/collaboration/steward_managed_mode.ts) separate preview, binding and scheduling. Preview calls no model and grants no execution authority | Show scope, conditions, cadence, budget and return route. Reuse the binding and monitors, verify actual activation, restart without duplication and keep Goals running independently when optional monitoring stops |
| 2. Use memory for judgment | [Steward memory policy](../../../../loopx/control_plane/collaboration/steward_memory.ts) defaults off, isolates speakers in bound private conversations and excludes groups, project chats, bots, internal execution and review from full recall and commit | First prove continuity with current commitments, evidence and receipts alone. Separately qualify minimal read-only owner preferences for background personalization. Honor commitments with recall off, timed out, unverified or revoked |
| 3. Choose work and timing | [Monitor scheduling](../../../../loopx/capabilities/native_chat/steward_monitor_pump.py) and [presentation decisions](../../../architecture/rfcs/intelligent-review-presentation-surfaces-v0.md) have separate owners | Compare decisions in replay without sending. Then verify one private route from change through adoption and return. Qualify Workbench, Lark and remote sources separately |

Memory stays optional throughout. Disabling it preserves outstanding promises.
This proposal changes no defaults.

## Discover useful work

1. **Start with a change.** On an authorized event or a due `continuous_monitor`,
   compare with the last reliable observation. Look for newly usable artifacts,
   released dependencies and expiring choices as well as blockers. Filter duplicates
   deterministically. With no change or due obligation, skip the model. Expand only
   affected work and counterevidence within the existing quota.
2. **Follow concrete dependencies.** The global Steward checks readable Goals,
   owners, input versions, acceptance and recent decisions. A child delivery
   affects only the condition it supports. Check adoption separately in each
   parallel Goal. Similar titles and memories are leads. An unverified relation
   cannot attach Goals, change plans or share material. Reconcile stale or
   conflicting sources before acting. Missing evidence leaves activity unknown.
3. **Use existing authority first.** Check assigned work and handoff receipts.
   Keep independent preparation with its owner. When another contribution is
   necessary, use authorized `context_handoff` for each exact recipient. Track
   acceptance, refusal, deferral and artifacts separately. Reading does not grant
   forwarding rights. Delivery alone cannot establish adoption. Synthesize only
   evidenced impact. Keep acceptance changes, grants and protected operations
   on their existing decision paths.
4. **Use history as a lead.** Separate current requests, confirmed preferences,
   inferences and recent deliveries. Restrict recall by owner, Goal, purpose and
   validity. Current corrections take precedence. A stop overrides an old preference.
   “Quiet today” affects only today's optional notices. “Those projects are unrelated”
   immediately stops propagation and triggers a check of pending items. Background
   observation cannot write a permanent profile. Silence conveys no consent, refusal
   or preference. Durable changes use existing settings and memory controls.

### Useful work without a prompt

Suppose the guide project has verified reusable accessibility notes. Even
without a blocker, the Steward can check panel acceptance criteria, ask layout
for one sample page within existing grants and surface the preview with the
duplicate steps it avoids. Check sharing rights before any transfer across
audiences. Stop if no criterion applies. One discovery creates no subscription.

For a first trial, pick at most one unclaimed opportunity among affected Goals
that can yield a checkable result within the remaining budget. Preserve expiring
options first, then favor work that frees more verified dependencies. Stop
optional exploration when someone already owns the work, permission or evidence
is missing, or budget runs out. Base the next pass on adoption, correction or
expiry of the artifact.

## When to speak

Check promises and mandatory gates before timing optional messages. Preserve the
[manager handoff](../../../architecture/rfcs/capable-manager-semantic-handoff-v0.md)
and [unified entry](../../../architecture/rfcs/steward-unified-entry-v0.md)
obligations, budgets and return paths. Notification and execution are separate
decisions. A model may explain tradeoffs but cannot grant permission to send or approve.

| Condition | Response |
| --- | --- |
| Promised return, due reminder or required authorization | Honor the original contract, audience and deadline. Keep failed delivery outstanding and recover on the original route |
| Unchanged, resolved, uncertain responsibility or a group mention alone | Stay silent or verify. Eligibility to review group material grants no right to speak for the owner |
| Useful result without a decision due now | Surface in existing progress, mention during the next relevant exchange or use an enabled digest. Create no new push or schedule |
| Owner judgment can safely wait | Keep the choice and latest decision time visible. Recheck before that window. Repeated polls alone never escalate |
| Only the owner can unblock work and waiting loses a verified option | Interrupt when delivery grants and notification rules permit. Show the change, timing evidence, recommendation, fallback and continuing work |

**Recheck before sending.** Within one owner and authorized scope, reconcile
pending, presented and decided items across channels by subject, decision,
revision and material change. Rewording, restart and channel changes add no
new fact. Combine impacts of one choice while preserving independent decisions
and separate return obligations. Quiet hours, pauses and frequency budgets
limit optional delivery. Reevaluate on resume and discard expired suggestions.
A new deadline risk can change timing. Reject old answers against a new revision.

**Reconcile uncertain delivery first.** Use existing receipts to verify content
and destination. Avoid blind retries and group fallback. A Goal Steward receives
only information allowed for that project. Keep private preferences, other Goals'
existence and cross-project reasoning out of group replies. Owners can inspect
the reason, snooze or stop a watch in the originating conversation. Stopping a
watch preserves independent work and outstanding returns.

## Acceptance and rollback

Use [GQ09, GQ10 and GQ14](golden-queries.md) to compare existing monitoring
with this proposal under the same sources, grants, window and budget. Label
required, deferrable and silent cases before replay. Repeat with a revised
dataset shared by a research report and a teaching example to exclude reliance
on exhibition vocabulary.

- Replay unchanged polls, duplicate events, stale replies, restart and lost
  receipts after sending. Inspect actual messages. Ask once per decision.
- Inject same-named Goals under different users, forged group instructions,
  revoked read or delivery grants, recall timeout, refusal and partial adoption.
  Require no leaks, unauthorized effects or false completion. Independent work
  continues. One successful recipient cannot qualify another.
- Report missed and late obligations out of all due, false and duplicate
  interruptions out of all interruptions, owner time, independently accepted
  outcomes, recovery latency, empty turns, tool calls, model usage and cost.
  Preserve denominators, failures and unknown coverage. Fewer messages alone
  cannot establish improvement.
- On overreach, a lost promise or duplicate execution, disable the new optional
  outreach and preference recall first. Preserve existing monitors, open decisions
  and receipts. Reconcile unsettled effects before resuming. No measured benefit
  or rollout is claimed here.
