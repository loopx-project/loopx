# Goal-scoped capability improvement (M1 backend preview)

Language: [中文](README.zh-CN.md).

This capability owns **improvement intent**, not capability enablement. It adds
bounded advisory guidance to the existing coordinator `before_plan` entry.
The quota path discloses a pending replan through that same entry. There is no
new phase, scheduler, memory/adoption store, installer or execution driver.
Applicable enabled capabilities remain directly usable without membership in a
portfolio and without opting into this policy.

## Original owner and configuration

The existing Goal registry owns `control_plane.capability_improvement`.
`configure-goal` and the Goal settings preview/apply/CAS API share the same
writer, configuration catalog, source revision and readback. Python adapts IO;
normalization, bounds and advisory decisions have one TypeScript owner in
`loopx/control_plane/capabilities/goal_capability_organization.ts`, inside the
packaged runtime fingerprint boundary. No machine-level override is introduced.

```sh
loopx configure-goal --goal-id example --capability-improvement-mode bounded \
  --capability-discovery-budget-minutes 5 --capability-max-trials 1
# Inspect preview, then explicitly repeat with --execute to apply.
loopx capability inspect --goal-id example --setting goal_capability_organization --format json
loopx configure-goal --goal-id example --clear-capability-improvement-configuration
# Explicit --execute clears the override and restores default off.
```

Absent configuration means off. `mode` is `off` or `bounded`;
`discovery_budget_minutes` is 1–30 (default 5); `max_trials` is 0–2 (default 1).
These bound the proposed discovery work, not a reservation or proof of quota
consumption. Existing Todo, lease, quota, capability/provider readiness and
protected-effect admission still apply. Changing this intent enables no other
capability. Invalid authoring fails before persistence; a corrupt stored policy
is visible as invalid, fails open in advice, and can be explicitly cleared.

## Progressive disclosure

An ordinary wake with no explicit Goal gap returns `no_goal_gap` and recommends
continuing current work. It does not scan a catalog, query a provider or create
work. A replan tag discloses context; it is not itself proof of a capability gap.
An explicit cold-path read can pass a public-safe stable gap reference and at
most eight candidate observations from their original owners:

```sh
loopx agent-context --goal-id example --agent-id coordinator --phase before_plan \
  --todo-id todo_example0001 --capability-planning-trigger replan --capability-gap-ref example/gap \
  --capability-candidate-json '{"capability_id":"example-source","applicable":true,"enabled":false,"configuration_ref":"owner/config-v1","effect_ref":"experiment/baseline","rollback_ref":"owner/rollback"}'
```

When managed Turn or attached quota supplies `agent_context.scope.todo_id`,
pass that ID on both the proposal and feedback reads. Omit `--todo-id` for a
Goal-wide read. Changing or dropping the ID makes task-specific feedback stale.
The caller supplies this scope for `before_plan` only. The read neither verifies
ownership nor claims work. It does not retrieve prior feedback automatically.

Use the setting ID from `capability show <id>` when available. For example,
`explore` uses `explore_harness`. If needed, list IDs with
`loopx capability inspect --goal-id example --setting` and append the exact ID.
When one Goal setting fully describes the relevant configuration, use that
row's `effective_configuration.effective_revision` as `configuration_ref`.
An unrelated edit can change `goal_configuration_revision`, while a catalog
entry can stay unchanged across mode changes. For other candidates, get the
reference from the configuration owner. Leave unknowns unset and verify the
specific operation separately. Explore evidence mode allows graph reads
and leaves branch planning disabled.

Mark a candidate `applicable` only when its inputs are verified for the current
step. For example, obtain and check the source revision before recommending a
comparison that needs it. If verification fails, leave that comparison out or
mark it inapplicable. Independent work can continue.

One enabled, applicable capability and configuration pair takes priority over
trials. Repeated copies of that pair give the same advice. With several distinct
pairs, the advisor returns `continue_current_work` with
`multiple_direct_capabilities` and leaves the choice to the caller. It neither
ranks by list position nor proposes a trial. The caller can use independent
operations directly under their owners' rules.

When there is no applicable enabled pair, the advisor considers trials.
A trial proposal requires explicit applicability, disabled state,
configuration-owner reference, effect-baseline reference and rollback reference.
Missing/unknown observations or zero trial budget recommend continuing current
work. No candidate list permits bounded discovery within the configured budget.
References and caller observations are **not authenticated execution grants**;
re-read the original owners before acting. Advice never authorizes a provider
call, installation, configuration mutation, order, signing or transfer.

### Trial feedback through the same planning entry

Save the proposal's scope, gap and `trial_basis_digest`. If two versions share
the same capability and references, use the selected `candidate_revision` in
the proposal. Leave it absent when the original candidate had no revision.
Only supply public-safe revision identifiers.

When preparing an [agreed Todo handoff](../../../docs/architecture/rfcs/cross-session-memory-substrate-v0.md#rich-handoff-context),
record the attempt in `approaches_tried`. Include the original `trial_basis_digest`
and a public-safe reference to the owner's result in the same context's
`source_refs`. Two proposals can produce identical error output. Keep the
mapping for each trial in the owner's record if several attempts share a note.

Run `handoff inspect` with this Turn's CLI, keeping `--registry` and
`--runtime-root` when present. If `note_state=current`, check
`digest.approaches_tried` and `digest.source_refs` against the original
records. If the match is ambiguous, continue independent work and verify
the trial before reporting feedback or retrying it. A change of Agent makes
the old feedback stale even when the Todo and its history travel together.

For a later read, recheck applicability and enabled state with the original
owner. Keep the selected version, configuration, effect and rollback references
together. Once the owner records a result, attach `trial_feedback` to that
candidate in `--capability-candidate-json` using the original digest.

```json
{"outcome_ref":"owner/outcome-v1","trial_basis_digest":"sha256:0000000000000000000000000000000000000000000000000000000000000000","status":"failed"}
```

Replace the illustrative digest with the previous proposal's digest. The planning provider
hashes UTF-8 `JSON.stringify` of an object in this order: `goal_id`, `agent_id`,
`todo_id`, `gap_ref`, `capability_id`, `candidate_revision`, `configuration_ref`,
`effect_ref`, `rollback_ref`. Absent scope fields or revision are `null`.
`candidate_revision` is optional; it and `outcome_ref` follow the existing bounded
reference format. The digest has 64 lowercase hexadecimal characters after
`sha256:`. Existing applicability and enabled-state requirements still apply.

| Caller-declared feedback | Advice for that candidate |
| --- | --- |
| Exact basis, `failed` or `no_evidence` | Continue work; do not propose the unchanged trial again |
| Exact basis, `succeeded` | Inspect the original owner's outcome; no utility or adoption inference |
| Different scope, revision or reference | Inspect stale feedback with the original owner |
| No feedback | Preserve the existing trial proposal behavior |
| Malformed feedback | Isolate optional advice failure; a fresh owner observation can recover it |

Within one request, a catalog row and a feedback row can describe the same
trial. The planner computes each eligible row's current basis digest. A row
with feedback takes precedence over copies without feedback in either order.
Changing the revision or any owner reference gives the trial a distinct basis.
An independent candidate without feedback remains eligible. An enabled
direct candidate wins before feedback validation; off skips feedback entirely.
The digest identifies declarations. Original admission and effect review
remain required. Records, retirement and rollback stay with their existing owners.

Scope refinement references
[Rethinking the Evaluation of Harness Evolution for Agents](https://arxiv.org/html/2607.12227v3):
bounded tool feedback, task improvement, transfer and total development/evaluation
cost need separate evidence. Deterministic tests establish no empirical utility.

Retain the use/result/effect and retirement decision through existing Todo,
outcome and capability owners. A useful result must improve a declared outcome
or cost against its baseline; invocation, a PR or a successful test is not utility.
Unknown effect remains unknown. Roll back via the original capability owner,
without deleting historical evidence. Empty, invalid or over-budget advice stays
isolated and must not block useful work or weaken existing admission.

## Delivery and qualification boundary

CLI configuration, readback, shared Goal settings API and live quota injection
are implemented. The existing schema-driven App editor receives the new fields;
**packaged App interaction/localization and Lark control/guidance are companion
work, so this is partial product delivery**. The same projection must be reused,
not copied into a new UI/chat source. No real-domain utility, default adoption,
autonomous evolution or complete portfolio milestone is claimed.

This is the improvement-intent M1 backend slice, not the similarly numbered
external-evidence/connector milestone in the
[portfolio RFC](../../../docs/architecture/rfcs/goal-scoped-capability-portfolio-v0.md).
It supports that RFC's direct-first path without a new composition DSL.
Validate deterministic policy and real CLI/configuration behavior with:

```sh
node --experimental-strip-types --test tests/control_plane_ts/goal_capability_organization.test.ts
LOOPX_USAGE_PING=0 uv run --extra test python -m pytest tests/capabilities/test_capability_improvement.py -q
```
