# RFC: Open Stitch Loop × A2UI Goal Surfaces v0

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Owners:** Workbench presentation and daemon maintainers. Goal, Todo,
  acceptance and Reward Memory authority stay with their LoopX Core owners.
- **Created / last normative revision:** 2026-12-10
- **Implementation baseline:** `be7c918568`
- **Language mirror:** [中文版](open-stitch-loop-a2ui-goal-surfaces-v0.zh-CN.md) is the semantic mirror. Differences are defects.
- **Related contracts:** [Goal Workspace Surface](goal-workspace-surface-v0.md), [Intelligent Review and Dynamic Presentation Surfaces](intelligent-review-presentation-surfaces-v0.md), [TypeScript Control-Plane Migration](typescript-control-plane-migration-v0.md), [overall roadmap](loopx-overall-roadmap-v0.md), [design system](../../development/design.md), [frontend delivery](../../development/frontend-delivery.md), [public/private boundary](../../public-private-boundary.md)

Sections 1–10 are the design and acceptance contract; Section 4 records facts
audited at the implementation baseline. Section 11 is the delivery plan and
Section 12 lists unresolved decisions. Appendices are non-normative. Accepting
this RFC establishes a design basis. It approves no default change, no automatic
merge or release, no paid execution and no change to a LoopX Core capability.

## 1. Decision summary

1. **One Goal page whose layout follows the work.** A Goal in the Workbench
   (`apps/workbench`) can render an **A2UI Goal Surface**: a declarative JSON
   layout under the profile version `a2ui/0.9` and the catalog
   `loopx-workbench-v0`, drawn inside the existing `GoalDetails` panel. There
   is no separate Loops page. The mode is opt-in per Goal and per device and is
   off by default.
2. **Layout and data are two documents.** The Surface JSON says which
   whitelisted component sits where and which value each field reads through
   `{ "$bind": "<JSON Pointer>" }`. Every value lives in a
   `GoalSurfaceDataModel` that the Workbench daemon projects from the Goal and
   its Stitch Loop. A saved layout holds no measurement of its own, so it
   stays true when the data changes.
3. **Opening a page never calls a model.** A deterministic synthesizer derives
   the surface from the Goal, its stage and the DataModel. An agent can
   replace it through `goal_surface_put`; the override is validated when
   written and again when read.
4. **A Stitch Loop is bound to one Goal.** The loop runs
   `suggest → solution → build → reflect` against the repository and metric of
   an existing LoopX Goal and is keyed by `goalId`. TypeScript inside
   `apps/workbench` is the single owner of loop, cycle, probe, evidence and
   surface state. LoopX Core remains the only owner of Goal, Todo, acceptance
   and Reward Memory authority.
5. **The catalog fails closed.** Fifteen native primitives. An unknown
   component type, a malformed component graph, an unsafe pointer or an action
   outside the ten-action allowlist is refused before anything is drawn, and
   the page shows the classic `GoalDetails` tabs with the reason.
6. **A pull request is the ceiling.** Autonomy is `observe`, `propose` or
   `pr`. No vocabulary, route, action or tool contains a merge. Merging and
   releasing stay with the repository's human reviewers.

**Unchanged:** Goal, Todo, acceptance, quota and lifecycle authority in LoopX
Core; the classic tabs as the default; the existing proactive sandbox behavior
for personal tasks; the activation rules of every Core capability.
**Default boundary:** every part is additive and opt-in. No Stitch Loop exists
until the owner attaches one, and no surface is shown until the owner switches
that Goal to it. **Not approved here:** automatic merge, release or deployment;
a default-on surface; a second Goal, Todo or memory authority; paid execution;
container or remote sandbox tiers; team chat workflows.

## 2. Problem and motivation

A coding agent's job usually ends when its pull request merges. The work that
decides whether a product improves starts afterwards: a vulnerability counts as
closed only when the next scan is clean, a checkout flow is tuned only when its
conversion is measured again, and a fix is repeated when nobody remembers that
the same change failed a month earlier.

The owner of such a Goal has four questions: what did we observe, which
direction should I take, is this change safe to merge, and did it hold. The
Goal page answers none of them by shape. `GoalDetails` shows the same tabs to a
checkout-conversion Goal and to a security-hardening Goal, whatever stage the
work is in. Measurements sit in external tools, so an agent that proposes a fix
cannot cite them and an agent that reviews a merge cannot see whether the
previous fix worked.

A concrete case. A Goal asks for zero high-severity findings in a repository.
A scheduled scan finds one. Today the finding reaches the owner as text in a
thread. The comparison of two fixes, the sandbox diff, the test report, a
screenshot of the affected page and the later re-measurement are produced in
separate places and never meet on one page. When a similar finding appears six
weeks later, the earlier attempt has to be reconstructed by hand.

No current owner can solve this locally. [Goal Workspace
Surface](goal-workspace-surface-v0.md) owns the composition of one Goal page
and its summary figures and stops at projected facts. Intelligent presentation
owns item disclosure and review surfaces. The proactive service turns personal
tasks into sandbox branches and ends at a local merge. Reward Memory in LoopX
Core can hold lessons but is experimental, default-off, and has no producer of
post-merge outcomes. None of them owns a measurement loop around a Goal or a
page that follows its stage.

### Reference

[Stitch Loop](https://blog.google/innovation-and-ai/models-and-research/google-labs/stitch-loop/)
from Google Labs shows the shape of the loop.
[A2UI](https://a2ui.org/) contributes the declarative layout. LoopX takes the
ideas and keeps its own boundaries:

| Reference | Borrowed | Not copied |
| --- | --- | --- |
| Stitch Loop, a hosted product-optimization loop | Four steps per loop: Suggestions, Solutions, Build, Reflect; built-in security, latency and accessibility loops; product context that an external coding agent can read through a CLI or MCP; a pull request that a person must approve | Cloud hosting and single-vendor models; the catalog of hosted SaaS integrations; a cloud sandbox as the only place to build |
| A2UI, the Agent-to-User Interface protocol | A catalog of whitelisted components; a flat component list composed by id references; fields bound by JSON Pointer into a separate data model | The streaming message protocol, two-way binding and client-side functions. LoopX stores one whole document per Goal and stage and dispatches a fixed action allowlist |
| Fix-on-event agents | A finding that leads to an editable proposal and a pull request carrying its reproduction and verification | One event as the unit of work. LoopX keeps the baseline across rounds |

### Invariants

- **I1 Human merge gate.** The highest outcome of an autonomous run is an open
  pull request. No path merges.
- **I2 Layout never carries truth.** A surface holds topology and bindings.
  Values come from the DataModel, and a binding that resolves to nothing shows
  an unavailable state.
- **I3 Unknown is not zero.** A missing, failed or stale measurement is shown
  as such.
- **I4 Data is not instructions.** Telemetry, evidence text, issue text and
  agent-authored surfaces are data. They are validated, bounded and displayed,
  never executed or obeyed.
- **I5 Fail closed.** What the catalog cannot prove is refused, with the
  reason, and the classic page remains.
- **I6 Opening has no side effect.** Opening, refreshing, switching stage or
  opening the Inspector starts no probe, build, model call or Core write.
- **I7 One authority per fact.** Core owns Goal, Todo and Reward Memory; the
  Workbench owns loop, evidence and surface state; nothing is stored under two
  owners.
- **I8 Bounded unattended work.** Cadence, a run budget and a
  consecutive-failure breaker bound every loop, and a person resumes a tripped
  loop.
- **I9 Default-off parity.** With the mode off and no loop attached, the
  Workbench behaves as before.
- **I10 Public-safe outbound.** Nothing leaves for a public repository before
  the fail-closed scan passes.
- **I11 Grounded suggestions.** Every suggestion cites evidence with a source,
  an observation time and a freshness state; every option states trade-offs,
  risk and scope.
- **I12 Local marks stay local.** A checklist tick records the owner's mark and
  writes no acceptance, Todo status or merge decision.

## 3. Scope and non-goals

### In scope

- The A2UI surface profile: envelope, fifteen-component catalog, validator,
  pointer resolver, stage synthesizer and override store.
- `GoalSurfaceDataModel` and its projection from Goal status and Stitch Loop
  state.
- The default-off surface mode in `GoalDetails`, the renderer, the stage bar,
  the Inspector and the page-local fallback.
- The Stitch Loop engine: templates, autonomy modes, the cycle state machine,
  local probes, sandbox build, pull-request delivery, on-demand reflection,
  budget and breaker.
- The HTTP routes under `/api/loopx/goal-surfaces` and `/api/loopx/stitch-loops`.
- The seven-tool Open Loop surface and its write gates.
- Tests, demo fixtures and first-screen evidence for the above.

### Non-goals

- Automatic merge, release or deployment.
- Replacing monitoring or APM platforms. The loop keeps bounded snapshots and
  evidence references.
- Arbitrary HTML, scripts or iframes generated by a model.
- A parallel Loops page or a second navigation tree.
- New Goal, Todo or acceptance fields in LoopX Core.
- Changes to Loop starters and loop discovery, which keep their own meaning of
  "Loop".
- Team chat workflows, telemetry connector fleets and stronger sandbox
  isolation. Section 11 places them in a later slice with their own gates.

## 4. Current-system contract

Facts at `be7c918568`, under `apps/workbench/packages` unless a path says
otherwise:

| Area | Current owner / entry | Verified behavior | Gap for this RFC |
| --- | --- | --- | --- |
| Goal page shell | `web/src/components/GoalsPage.tsx`, `GoalDetailPanel.tsx`, `GoalDetails.tsx` | `GoalDetails` renders `DIRECT_PRIMARY_TABS` as `overview`, `tasks` and `files`, with conversations, controller profile, acceptance, research, reports and governance in a More menu | One fixed layout for every Goal and every stage |
| Goal status read | `web/src/loopx/goal-detail.ts` | `LoopxGoalDetail` read from `/api/loopx/status.json?goal_id=...`: title, status, waiting-on, recommended action, both todo lists, monitors | No metric, evidence or pull-request projection |
| Since you looked | `web/src/loopx/since-you-looked.ts` | Browser-local marker per status source and Goal, following [Goal Workspace Surface](goal-workspace-surface-v0.md) Section 5.7 | Reused; not replaced |
| Daemon routing | `daemon/src/http.ts` | Selected `/api/loopx/*` routes are answered by the daemon before `proxyToCore`; the rest is proxied or handled by `LoopxService` | No surface or loop route |
| Proactive sandbox | `daemon/src/proactive.ts`, `proactive-advance.ts`, `proactive-sandbox.ts` | A worktree branch per matter, changed-file stats, tests, and a `--no-ff` merge back into the repository; triggered by personal tasks on a schedule, with quiet hours and capacity limits | A local merge is the end of delivery; no pull request and no measurement afterwards |
| Agent runtime | `daemon/src/threads.ts`, `adapters/`, `scheduler.ts`, `relay.ts`, `hosts.ts` | Agent Turns through adapters with quota observation; scheduled work; remote hosts that connect out to the hub | No routing of a build stage |
| Preview and capture | `daemon/src/preview.ts`, `videos.ts`, `browser-computer.ts` | Isolated preview origin; recorded video; headless-browser capture when a browser is present | Before-and-after evidence is not attached to a review surface |
| MCP | `daemon/src/mcp.ts` | Reads and writes each agent's own MCP server configuration and a registry | Exposes no Workbench tools |
| Store | `daemon/src/store.ts` | `Store` over `node:sqlite` in the daemon data directory | No loop or surface records |
| Goal authority | `loopx/control_plane/goals/operator_actions.ts`, Todo projection | Typed lifecycle actions with confirmation and state fingerprint; `continuous_monitor` Todos | None. Read as is |
| Reward Memory | `loopx/capabilities/reward_memory` | Provider-neutral, experimental and default-off; enabled for a named Agent inside one Goal; corpus registry, candidate review, recall and outcome ingest with receipts | No producer of post-merge outcome lessons |
| Public-safe outbound | `loopx/capabilities/public_safe_outbound`, `apps/workbench/scripts/check-publish.mjs` | Fail-closed scan for credentials, private absolute paths and deployment-injected internal markers | Not applied to sandbox pull-request publishing |
| Repository health | `packages/loopx-repo-health` | Public-safe repository metric snapshots from the GitHub REST API | Not a loop metric source |
| Design system | [design system](../../development/design.md), `web/src/styles.css`, `web/src/components/icons.tsx`, `web/src/i18n/locales/` | Paper tokens `--bg: #f8f6f1` in light and `#1b1a18` in dark, selected by `data-theme` and `data-palette`; stroke SVG icons; `zh` is the source language, `en` and `ja` are added together | No declarative components |
| Meaning of "Loop" | `web/src/components/LoopStarters.tsx`, `daemon/src/loop-discovery.ts` | Starter templates and discovery from calendar, thread and git activity that create a Goal in one click | "Stitch Loop" must stay distinct from it |
| Single host | [overall roadmap](loopx-overall-roadmap-v0.md), architecture convergence P0-1 | The `apps/workbench` TypeScript daemon is the sole local interaction and control-plane host under Core write authority | None. Placement follows it |

## 5. Proposed architecture

### 5.1 Ownership and placement

Everything this RFC adds lives in `apps/workbench`: the React page in
`packages/web` and the persistent TypeScript daemon in `packages/daemon`. The
single-host decision makes that daemon the local interaction and control-plane
host under Core write authority, so a Goal-bound loop and its surface belong
there. v0 adds no LoopX capability, extension or provider. Core capabilities
are read or called through seams they already publish.

| Concern | Single owner | Where | Forbidden substitute |
| --- | --- | --- | --- |
| Goal, Todo, acceptance, lifecycle | LoopX Core | `loopx/control_plane/goals`, Todo projection | Workbench writing Goal or Todo state; a checklist tick treated as acceptance |
| Reward Memory | LoopX Core `loopx/capabilities/reward_memory` | Corpus registry, candidate review and ingest seams | Direct provider writes; a Workbench list presented as Reward Memory |
| Stitch Loop state: loop, cycle, metric snapshots, evidence, lessons | Workbench daemon | Engine module over the daemon store | A parallel Goal store; a Python decision owner |
| Surface contract: vocabularies, validator, pointer resolver, synthesizer, override store | Workbench TypeScript; the daemon validator is authoritative | Surface module in the daemon; the page mirrors the contract | Validating only in the browser; a model call at render time |
| Surface rendering | Workbench page | `GoalSurfaceRenderer` inside `GoalDetails` | Raw HTML, scripts, iframes |
| Actions | Workbench daemon route handlers over engine methods | Goal-surface and stitch-loop routes | State transitions computed in the browser; actions outside the allowlist |
| Probes and sandbox | Workbench daemon | Probe module; additions to `ProactiveSandbox` | A healthy value substituted for a failed probe; local merge as loop delivery |

### 5.2 Closed vocabularies

Every set is a closed TypeScript union. Status is never inferred from prose.

```ts
type A2UIVersion = 'a2ui/0.9';
type A2UICatalogId = 'loopx-workbench-v0';
type A2UIComponentType =
  | 'Stack' | 'Grid' | 'Section' | 'StatusBanner' | 'MetricCard' | 'TrendChart'
  | 'EvidenceList' | 'SolutionCompare' | 'VisualBeforeAfter' | 'DiffPreview'
  | 'Checklist' | 'DataTable' | 'HypothesisTree' | 'MemoryList' | 'ActionBar';
type GoalSurfaceStage = 'explore' | 'decide' | 'review' | 'watch';
type AllowedSurfaceActionId =
  | 'advance_stage' | 'run_probe' | 'select_solution' | 'dismiss_cycle' | 'start_build'
  | 'toggle_checklist' | 'refresh_reflect' | 'pause_loop' | 'resume_loop' | 'reset_surface';
type TelemetryFreshness = 'fresh' | 'stale' | 'unavailable';
type MetricDirection = 'higher_is_better' | 'lower_is_better';
type ReflectionVerdictKind = 'improved' | 'neutral' | 'regressed' | 'inconclusive';

type LoopTemplate = 'security' | 'latency' | 'accessibility' | 'repo_health' | 'custom';
type LoopAutonomyMode = 'observe' | 'propose' | 'pr';
type LoopHealthState = 'optimizing' | 'watching' | 'degraded' | 'paused' | 'unknown';
type CycleStage =
  | 'observing' | 'suggested' | 'solving' | 'awaiting_direction' | 'building'
  | 'pr_open' | 'reflecting' | 'settled' | 'dismissed' | 'failed';
```

Each set is a new Workbench-local contract, declared as such under the
[vocabulary advisory](../../../CONTRIBUTING.md#check-new-semantic-vocabulary-while-developing).
No Core vocabulary is extended. `passed`, `failed` and `untested` keep their
existing spellings for test status.

**Relation to A2UI.** A2UI is an open generative-UI protocol. This RFC takes
three of its ideas: a catalog of whitelisted components, a flat component list
composed by id references, and fields bound by JSON Pointer into a separate
data model. The Workbench surface is a stored-document profile of those ideas.
It is one JSON document per Goal and stage with a native catalog, absolute
pointers only and a fixed action allowlist dispatched to the Workbench daemon.
The literal `a2ui/0.9` names this profile's envelope. It does not claim wire
compatibility with an A2UI streaming renderer.

**Names.** A **Stitch Loop** is the measurement loop bound to one Goal. It is
distinct from Loop starters and loop discovery, which create a Goal in one
click, and from a LoopX Turn.

**Stage mapping.** The surface stage is a total function of the active cycle.
Nothing stored stands between the cycle and the page.

| `CycleStage` of the active cycle | `GoalSurfaceStage` |
| --- | --- |
| `observing`, `suggested` | `explore` |
| `solving`, `awaiting_direction` | `decide` |
| `building`, `pr_open`, `failed` | `review` |
| `reflecting`, `settled`, `dismissed` | `watch` |
| no active cycle | `watch` when the loop state is `watching`, otherwise `explore` |

A request may name one stage with `?stage=` to preview it. A preview is not
persisted and ends at the next open or engine event. With no loop attached the
stage is `explore`.

### 5.3 Surface JSON and DataModel

```ts
interface A2UISurfaceSpec {
  version: A2UIVersion;         // required
  catalogId?: A2UICatalogId;    // must equal loopx-workbench-v0 when present
  surfaceId?: string;           // informational name
  rootId: string;               // id of the root component
  components: A2UIComponent[];  // flat list, composed by id references
}
type A2UIComponent = {
  id: string;
  type: A2UIComponentType;
  children?: string[];
} & Record<string, unknown>;    // any other field: a literal or one binding
```

- A field value is a literal or one binding, `{ "$bind": "<pointer>" }`.
  Resolution is one level: the binding replaces the whole value.
- A pointer is an absolute JSON Pointer, RFC 6901, into the DataModel. Lookup
  reads own properties only. An array index must be a non-negative integer
  within range.
- A pointer that names `__proto__`, `constructor` or `prototype` in any
  segment is refused at validation and resolves to nothing at runtime.
- A binding that resolves to nothing yields `undefined`. The component shows
  its unavailable or empty state and substitutes no default number and no
  healthy status.
- A field the component does not define is ignored. An unknown component type
  is refused.
- Literals are for labels, order, tone and disclosure. The synthesizer binds
  every measured value. An authored surface must do the same; D7 decides
  whether the validator enforces it.
- A surface carries no HTML, script, function or style object. A URL is
  `http(s)` without credentials or a path on the Workbench origin.

### 5.4 Catalog of fifteen primitives

| Component | Role | Reads | Interaction |
| --- | --- | --- | --- |
| `Stack` | Layout | `children` | None |
| `Grid` | Layout | `children`, `columns` of 2 or 3 | None |
| `Section` | Disclosure | `title`, `open`, `children` | Collapse and expand; nothing is requested until opened |
| `StatusBanner` | Status | `tone` of `neutral`, `positive`, `warn`, `danger` or `info`, `title`, `subtitle` | None |
| `MetricCard` | Metric | `/metric`, `/secondaryMetric` | None |
| `TrendChart` | Chart | History or watch history, target, unit, direction, freshness | None |
| `EvidenceList` | Evidence | `/evidence` | Opens an evidence URL |
| `SolutionCompare` | Decision | `/solutions`, `/selectedSolutionId` | Selecting dispatches `select_solution` |
| `VisualBeforeAfter` | Visual | `/visual` | Switches between before and after |
| `DiffPreview` | Engineering | `/pr` | Opens the pull request |
| `Checklist` | Acceptance | `/checklist` | Ticking dispatches `toggle_checklist` |
| `DataTable` | Research | `/table` | None; rows with `hl` are highlighted |
| `HypothesisTree` | Research | `/hypotheses` | None |
| `MemoryList` | Memory | `/memory` | None |
| `ActionBar` | Action | `hint`, `actions` with a label, an `actionId` and a style | Dispatches one allowlisted `actionId` |

An `actionId` is a literal in the surface. Data can never choose which action
runs. A `TrendChart` draws a gap for a missing sample and never a zero point.

### 5.5 Fail-closed validation

| Rejected | Rule |
| --- | --- |
| Not an object | The document must be a JSON object |
| Wrong or missing `version` | Must be `a2ui/0.9` |
| Wrong `catalogId` | Must be `loopx-workbench-v0` when present |
| Missing `rootId` or `components` | `rootId` is a non-empty string and `components` is an array |
| Missing or duplicate component `id` | Every component has one non-empty id |
| Unknown `type` | Not one of the fifteen |
| `rootId` names no component | The root must be in the list |
| Dangling `children` reference | Every child id names a component |
| Cyclic `children` graph | No component is its own ancestor |
| A component placed twice, or the root placed as a child | Ids are render keys, so each component is drawn at most once |
| More than 128 components, or depth beyond 12 from the root | Bounds on size and nesting |
| A forbidden key anywhere in the document | `__proto__`, `constructor`, `prototype` |
| An unsafe `$bind` pointer | Section 5.3 |
| An `actionId` outside the allowlist | Including `merge_pr`, `auto_merge` and any other spelling of merge |

Validation runs in three places. The daemon validates on write, at `PUT` and
`goal_surface_put`. The daemon validates again on read: a stored override that
is unreadable or invalid is skipped, the envelope reports
`source: "synthesized"` with a `validationError`, and the page shows the
diagnostic. The page validates once more before drawing. Any refusal leaves the
owner on the classic `GoalDetails` tabs with an inline diagnostic naming the
defect's path and a one-click return.

A component that is not reachable from the root is inert. It is never drawn and
is still checked against the catalog, the key rules and the action allowlist.

### 5.6 Open path and stage synthesizer

```text
open a Goal in surface mode
        │
        ▼
GET /api/loopx/goal-surfaces/:goalId
        │
        ├─ stage      ◀── CycleStage mapping, or the requested preview stage
        ├─ DataModel  ◀── Stitch Loop state
        │              ╌╌ Core Goal status, bounded read, best effort
        └─ Surface    ◀── stored agent override, validated again
                       ╎   otherwise the stage synthesizer
        ▼
page validator ──▶ fifteen native primitives
                └─▶ classic GoalDetails with a diagnostic on refusal
```

The path contains no model call. A failed or timed-out Core read leaves local
loop evidence and stored overrides intact, and the page states what is missing.

The synthesizer is a pure function of `goalId`, the stage and the DataModel.
The same inputs yield the same surface, and every synthesized surface passes
Section 5.5.

| Stage | Question it answers | Synthesized regions | Actions offered |
| --- | --- | --- | --- |
| `explore` | What did we observe? | Status, current metric, trend, evidence, hypothesis tree collapsed | `run_probe`, `advance_stage` |
| `decide` | Which direction? | Status, options with trade-offs, before-and-after and comparison data when present, evidence and prior lessons collapsed | `dismiss_cycle`, `start_build` |
| `review` | Is the change safe to merge? | Status, metric, visual verification, diff and pull request, checklist | `refresh_reflect`, `advance_stage` |
| `watch` | Did it hold? | Status, after-metric, watch trend, lessons, archived data collapsed | None |

A region whose optional data is absent is left out. A bound list that is empty
shows an explicit empty state.

**Override lifecycle.**

- A surface override is written only by `PUT /api/loopx/goal-surfaces/:goalId`
  or by the `goal_surface_put` tool. It is validated before it is stored.
- It is keyed by the Goal and, optionally, one stage. The record keeps the
  author and the time.
- On read, a stage-specific override wins over a Goal-wide override, which wins
  over the synthesized surface. Each read validates again.
- `DELETE` with `?stage=` removes the override of that stage. `DELETE` without
  it removes every override of the Goal.
- The engine never calls a model to produce a layout. The designed occasion for
  an agent write is a stage transition, and the agent decides to call the tool.

### 5.7 The `GoalSurfaceDataModel`

The daemon builds the DataModel. It is the only document a `$bind` addresses.

| Pointer | Shape | Required |
| --- | --- | --- |
| `/goal` | `id`, `title`, `sinceDelta`, `stage`, `kind` | Yes |
| `/metric` | `GoalMetric` | Yes |
| `/secondaryMetric` | `GoalMetric` | No |
| `/evidence` | `GoalEvidence[]` | Yes |
| `/selectedSolutionId` | A string or `null` | Yes |
| `/solutions` | `GoalSolution[]` | Yes |
| `/visual` | `GoalVisual` | No |
| `/pr` | `GoalPr` | No |
| `/checklist` | `GoalChecklistItem[]` | Yes |
| `/hypotheses` | `GoalHypothesis[]` | Yes |
| `/table` | `GoalTable` | No |
| `/memory` | `GoalMemory[]` | Yes |
| `/loop` | `GoalLoopRef` or `null` | Yes |

| Shape | Fields |
| --- | --- |
| `GoalMetric` | `label`, `current` as a number or `null`, optional `after`, `unit`, `target` as a number or `null`, `direction`, optional `delta` and `afterDelta`, `freshness`, `history`, optional `watchHistory` and `observedAt` |
| `GoalEvidence` | Optional `id`, `source`, `severity` of `high`, `medium` or `low`, `title`, `detail`, optional `observedAt` and `url` |
| `GoalSolution` | `id`, `title`, `summary`, `risk` of `low`, `medium` or `high`, `scope`, optional `recommended` and `visualPreviewPath`, `tradeoffs` |
| `GoalVisual` | Before and after `Title`, `Tag`, `Tone`, `Rows` and `Cta`, optional `beforeImageUrl` and `afterImageUrl` |
| `GoalPr` | Optional `number` and `url`, `branch`, `stats`, `testReport`, optional `testStatus` of `passed`, `failed` or `untested`, `lines` of `hunk`, `add`, `del` or `ctx` with their text |
| `GoalChecklistItem` | `id`, `text`, `owner`, `done` |
| `GoalHypothesis` | `id`, `status` of `supported`, `testing` or `refuted`, `title`, `note` |
| `GoalTable` | `headers`, rows of `cells` with an optional `hl` |
| `GoalMemory` | Optional `id`, `verdict`, `text`, optional `createdAt` |
| `GoalLoopRef` | `id`, `template`, `autonomyMode`, `state`, `cycleId` or `null`, `cycleStage` or `null` |

- A consumer tolerates the absence of any path. A missing binding shows the
  unavailable state.
- `/goal/sinceDelta` is one bounded line about what changed. It uses the wording
  of the since-you-looked owner when that owner produces a delta and otherwise
  states the time of the last observation. It carries no cost and asserts no
  change that was not observed.
- `/goal` may also carry `status`, `recommendedAction` and `todoProgress`.
  These are additive and are what the page-local fallback binds.
- `/memory` holds the loop's own reflection lessons. It is evidence for Reward
  Memory and not Reward Memory itself; Section 5.10 defines the write-back.
- **Page-local fallback.** When the daemon has no surface for a Goal, is
  unreachable or runs in demo mode, the page synthesizes the same shape from
  the Goal's status read. It binds live `LoopxGoalDetail` and shows a loop with
  no reading as having none.

**No Silent Zero.** Freshness is carried by the producer and respected by the
page.

| Freshness | Meaning | Page |
| --- | --- | --- |
| `fresh` | Measured inside the probe's window | The value with its unit |
| `stale` | The last valid reading is older than its window | The value, marked with its age |
| `unavailable` | Nothing was measured: the probe failed, timed out, the target was unreachable or the tool is missing | An explicit unavailable state and the reason |

- A failed probe yields `value: null` with `freshness: "unavailable"`. It never
  yields `0` and never a healthy verdict.
- The page also treats a `null`, missing or non-finite value as unavailable
  whatever freshness is declared.
- A measured zero is a value and renders as `0`.
- A delta is computed only from two measured values.

### 5.8 Controlled actions

An `ActionBar` dispatches one of ten action ids. The daemon executes each one
and returns the updated envelope with a `toast` line that reads back what was
recorded.

| `actionId` | Effect | Requires |
| --- | --- | --- |
| `advance_stage` | Returns the envelope of the next stage in the fixed order for this view. It stores nothing and never changes `CycleStage`. There is no stage after `watch`, and the request is refused there | Nothing |
| `run_probe` | Runs the attached loop's probe now | A loop attached to the Goal |
| `select_solution` | Records the owner's chosen option on the active cycle. It never builds | An active cycle; `payload.solutionId` belongs to it |
| `dismiss_cycle` | Closes the active cycle and records `payload.reason` as a lesson | An active cycle |
| `start_build` | Starts the sandbox build for the selected option after one confirmation on the page | An attached loop in `propose` or `pr` mode, a selected option and a repository |
| `toggle_checklist` | Sets or flips the local done mark of `payload.itemId` | Nothing |
| `refresh_reflect` | Re-measures the active cycle and records the verdict and lesson from measurements. The payload carries cycle identity only | An active cycle past its build |
| `pause_loop` | Pauses the loop's cadence | An attached loop |
| `resume_loop` | Resumes the cadence and clears a tripped breaker | An attached loop |
| `reset_surface` | Deletes the Goal's persisted overrides and returns the synthesized surface | Nothing |

Loop actions find the loop by `payload.loopId` or by the Goal's most recently
updated loop. With no loop attached they answer 409 and change nothing.
`merge_pr` and `auto_merge` are not actions and cannot be added by data.

### 5.9 HTTP API

Both route families are registered in the Workbench daemon ahead of the Core
proxy, so they answer with LoopX Core attached or stopped. A request under
these prefixes that the router does not recognize fails with 404 and is never
forwarded as a Core write.

Every goal-surface route returns one envelope:

```json
{
  "ok": true,
  "goalId": "goal-1",
  "stage": "decide",
  "source": "agent_override",
  "surface": { "version": "a2ui/0.9", "catalogId": "loopx-workbench-v0", "surfaceId": "goal-1-decide", "rootId": "root", "components": [] },
  "dataModel": { "goal": { "id": "goal-1", "title": "Checkout conversion", "sinceDelta": "Last probe 09:12", "stage": "decide", "kind": "product" } },
  "loop": { "id": "loop-1", "template": "custom", "autonomyMode": "pr", "state": "optimizing", "cycleId": "cyc-1", "cycleStage": "solving" },
  "activeCycle": { "id": "cyc-1", "stage": "solving" },
  "updatedAt": "2026-12-10T09:12:00.000Z",
  "toast": "Solution direction recorded"
}
```

The `surface`, `activeCycle` and `dataModel` fields are abbreviated.
`source` is `agent_override` or `synthesized`. `validationError` appears only
with `synthesized`, when a stored override was skipped. `toast` appears only
after an action.

| Method and path | Body or query | Success |
| --- | --- | --- |
| `GET /api/loopx/goal-surfaces/:goalId` | Optional `?stage=` | The envelope for the resolved stage |
| `PUT /api/loopx/goal-surfaces/:goalId` | `{ surface, stage?, authoredBy? }` | The envelope with `source: "agent_override"`; 400 when the surface is invalid |
| `DELETE /api/loopx/goal-surfaces/:goalId` | Optional `?stage=` | The synthesized envelope |
| `POST /api/loopx/goal-surfaces/:goalId/action` | `{ actionId, payload? }` | The envelope and a `toast`; 400 for an unknown or disallowed `actionId` |
| `GET /api/loopx/stitch-loops` | Optional `?goalId=` | `{ ok, loops }` |
| `POST /api/loopx/stitch-loops` | Loop configuration | `{ ok, loop, activeCycle }` |
| `GET /api/loopx/stitch-loops/:loopId` | None | `{ ok, loop, activeCycle, history, memory }` |
| `PATCH /api/loopx/stitch-loops/:loopId` | Fields to update | `{ ok, loop }` |
| `POST /api/loopx/stitch-loops/:loopId/probe` | Optional `skipExternalTools` | `{ ok, loop, activeCycle, snapshot }` |
| `POST /api/loopx/stitch-loops/:loopId/ingest` | A telemetry payload | `{ ok, loop, activeCycle, snapshot }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/select` | `{ solutionId, build? }` | `{ ok, loop, activeCycle }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/dismiss` | `{ reason }` | `{ ok, loop, activeCycle, memory }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/build` | None | `{ ok, loop, activeCycle }` |
| `POST /api/loopx/stitch-loops/:loopId/cycles/:cycleId/reflect` | None | `{ ok, loop, activeCycle, memory }` |

Loop configuration names `template` and may carry `goalId`, `repoPath`,
`targetUrl`, `autonomyMode`, `targetValue`, `regressionThreshold`,
`cadenceMinutes`, `budget`, `name`, `testCommand`, `agent`, `model` and
`runInitialProbe`. A loop created with a `goalId` is attached to that Goal.
Attaching again with the same template and repository updates the existing loop
instead of adding a second one. A probe or an ingest returns the `snapshot` it
recorded: observation time, value, freshness, label and unit.

`select` with `build: true` is a selection followed by a build for an API
caller. The page always takes them as two separately confirmed actions.

A failure returns `{ ok: false, error }` with an HTTP status:

| Status | Meaning |
| --- | --- |
| 400 | Invalid surface, unknown or disallowed action, malformed input, an option that is not on the cycle |
| 404 | Unknown route, loop or cycle |
| 405 | Wrong method |
| 409 | No loop attached to the Goal, no active cycle, a build already running, a build from a stage or mode that does not allow it, an advance past the last stage |
| 413 | A signal over the size bound |
| 500 | Unexpected failure |
| 503 | The daemon has no loop service |

### 5.10 Stitch Loop engine

**Loop record.** A `ProductLoopRecord` holds `id`, `goalId`, `template`,
`repoPath`, an optional `targetUrl`, `autonomyMode`, `cadenceMinutes`, `paused`,
`state`, `failureStreak`, `circuitOpen`, the metric with its label, unit,
direction, target, regression threshold, current value, after value, freshness
and history, the active `LoopCycle`, `cycleHistory` and the loop's lessons.
`state` is the loop's health: `optimizing` while a cycle is open, `watching`
when the target is met, `degraded` after a regression, `paused` by the owner or
by the breaker, and `unknown` while telemetry is unavailable.

**Autonomy modes.** A build starts only by an explicit human action in every
mode.

| Mode | Options | Build | Delivery ceiling |
| --- | --- | --- | --- |
| `observe` | Not requested; the cycle ends at `suggested` | Refused | Evidence and a suggestion |
| `propose` | At least two with trade-offs, risk and scope | On the owner's action | A verified sandbox branch |
| `pr` | Same | On the owner's action | A pushed branch and an open pull request |

**Cycle transitions.**

| From | Event | To | Condition |
| --- | --- | --- | --- |
| None, `settled`, `dismissed` or `failed` | A probe finds evidence | `observing` | A new cycle with grounded findings |
| `observing` | Findings are recorded | `suggested` | Evidence with a source and a freshness state |
| `suggested` | Options are prepared | `awaiting_direction` | `propose` or `pr` mode; at least two options |
| `suggested` or `awaiting_direction` | The owner selects an option | `solving` | The option belongs to the cycle |
| `suggested`, `solving`, `awaiting_direction` or `failed` | The owner starts a build | `building` | A repository is attached and the mode allows a build |
| `building` | Verification passes | `pr_open` | Tests passed and changes are present |
| `building` | Verification fails or nothing changed | `failed` | No pull request is opened |
| `awaiting_direction` | The owner dismisses | `dismissed` | The reason is recorded as a lesson |
| `pr_open` | The owner requests reflection after merging | `reflecting` | The before-value is recorded on the cycle |
| `reflecting` | The after-value is measured and the target is met | `settled` | Verdict `improved`; the loop is `watching` |
| `reflecting` | The after-value is measured and the target is not met | `settled` | The lesson is recorded; a regression opens a follow-up observation |
| `reflecting` | The after-value is unavailable | `reflecting` | Verdict `inconclusive`; the failure streak counts one more |
| `observing` or `suggested` | A probe finds nothing and the target is met | `settled` | A fresh reading; the loop is `watching` |

Any other transition is refused with 409 and leaves the state unchanged. A
build holds the loop's lock, so a double click starts one build.

**Zero-SaaS local probes.** A probe runs with local tools and no SaaS account.
A tool that is missing is reported per source as `skipped` or `unavailable`.

| Template | Metric | Sources | `unavailable` when |
| --- | --- | --- | --- |
| `security` | High-severity findings | Static scan of the checkout; dependency auditors when installed | The path is missing or the scan fails or times out |
| `repo_health` | Repository hygiene findings | Local git reads; the `loopx-repo-health` snapshot provider when installed and authorized | The checkout is not readable git |
| `latency` | Response time | Live HTTP samples against `targetUrl` | No target URL, a non-success status or no valid sample |
| `accessibility` | Accessibility score | Static HTML checks; a headless browser when present | No HTML entry and no target URL, or no browser |
| `custom` | An ingested metric | External signals | Until a value with a freshness state is ingested |

**Build and delivery.**

- One sandbox worktree and one branch per loop and cycle, prepared by
  `ProactiveSandbox`. The primary checkout is never edited.
- The build is an ordinary agent Turn under existing quota admission. Its
  prompt carries the selected option, the evidence and the prior lessons as
  JSON data.
- Verification runs the loop's test command. `failed` or an empty change ends
  the cycle as `failed`, opens no pull request and keeps the evidence for
  inspection.
- In `pr` mode a passing build pushes only the sandbox branch and opens a pull
  request against the repository's default branch. The body carries the
  summary, the metric context, bounded evidence lines, changed files, the test
  report and visual-evidence references, and ends with the line that a human
  must review and merge.
- When the CLI or its authentication is missing, or the push fails, the
  verified local branch is kept and the cycle states why nothing was published.
- When a change touches a page or a route, the build captures before-and-after
  screenshots on desktop and narrow widths and records them on the cycle.
- No build path merges.

**Reflection.** A reflection re-measures and classifies from two measurements.

| Before and after | Verdict |
| --- | --- |
| Either value is `null`, or freshness is `unavailable` | `inconclusive` |
| Equal | `neutral` |
| After is better along the metric's direction | `improved` |
| After is worse | `regressed` |

- A verdict comes from measurements only. Text supplied with a request is not a
  verdict. An owner without automated telemetry ingests the measurement first.
- An `inconclusive` reflection is recorded as such and claims no improvement.
- A regressed or neutral result records what was tried and why it fell short.
  The next suggestion reads the recent lessons before it proposes.
- **Reward Memory write-back.** A settled lesson reaches LoopX Reward Memory
  only through that capability's existing ingest seam, under its own
  activation, receipts and identity rules. The Workbench never writes a
  provider corpus. With the capability off, lessons stay on the loop and the
  page says so.

**Budget and breaker.**

- `cadenceMinutes` bounds how often a loop probes: one probe per loop per
  interval, and a loop that is building is skipped.
- `budget.maxRunsPerDay` bounds probes per day. `budget.maxUsdPerWeek`, when
  set, bounds spend. Builds are agent Turns admitted by the quota owner.
- `budget.maxConsecutiveFailures`, 3 by default, trips the breaker after
  consecutive unavailable probes or failed and inconclusive reflections. The
  loop pauses itself, records `circuitOpen` and a reason, and the surface shows
  the paused state. Only `resume_loop` clears it.
- Quiet hours reuse the personal review setting that the proactive service
  already reads. A probe skipped for quiet hours is not a failure.

### 5.11 Open Loop tool surface

Seven tools let the Goal's own agent, or an external coding agent that speaks
MCP, read a loop and propose into it.

| Tool | Direction | Effect | Gate |
| --- | --- | --- | --- |
| `loop_list` | Read | Loops, optionally scoped to one Goal | Goal scope |
| `loop_get_context` | Read | Loop, active cycle, history, lessons and DataModel | The loop belongs to the Goal |
| `loop_get_suggestions` | Read | Findings, hypotheses and options of a cycle | The loop belongs to the Goal |
| `loop_ingest_signal` | Write | Bounded telemetry stored as structured evidence | Write authorization |
| `loop_submit_solution` | Write | Adds one option with trade-offs, risk and scope | Write authorization |
| `loop_link_pr` | Write | Associates an existing pull request with a cycle | Write authorization |
| `goal_surface_put` | Write | Validates and stores a surface override | Write authorization |

- Write authorization is explicit: a trusted local host may grant it for the
  whole bridge, otherwise each call carries its own grant.
- A bridge created for one Goal is fixed to that scope. A call naming another
  Goal is refused, and a loop of another Goal is not found.
- No tool merges, pushes, starts a build or changes autonomy. Choosing a
  direction stays with the owner, so `loop_submit_solution` adds an option and
  never selects one.

### 5.12 Presentation and design-system parity

- **Paper design system.** The fifteen primitives use the tokens at the top of
  `styles.css` only. Dark is the inverse of the same tokens.
- **Zero emojis.** Icons are the uniform stroke SVGs of `components/icons.tsx`.
- **Color for attention.** Normal states are neutral. Color is reserved for
  states that need the owner's attention.
- **Layout explains.** Control names, spacing and hierarchy carry the meaning.
  The production UI carries no slogans and no agent-instruction prose.
- **Untrusted text stays text.** Every bound string is rendered as text.
- **Responsive and themed.** Desktop at 1440×900 and mobile at 390×844, with no
  horizontal overflow at the narrow width, in light and dark.
- **Text in the catalog.** Interface strings live in
  `packages/web/src/i18n/locales/`: `zh` is the source and `en` and `ja` are
  added together.
- **Mode switch.** A compact control in the `GoalDetails` header chooses the
  surface or the classic tabs. The choice is kept per Goal and host in browser
  local storage and is off unless switched on.
- **Stage bar.** Four steps mark the current stage. Selecting a step previews
  that stage.
- **Loop control.** A subtle control attaches a Stitch Loop to the Goal,
  choosing template, autonomy mode and target, and runs the first probe.
- **Inspector.** An on-demand drawer edits the Surface JSON with live
  validation and Save and Reset, shows the DataModel read-only and inserts
  catalog components.
- **Feedback.** Every action ends in a readback line. A failure shows its
  reason and a recovery path, and is never shown as an empty success.

## 6. Alternatives and design choices

| Alternative | Decision | Reason |
| --- | --- | --- |
| A parallel `LoopsPage` beside Goals | Rejected | A second navigation tree, detached from Goal authority. The Goal page is the single destination, and a default-off mode inside `GoalDetails` keeps it one |
| A model generating arbitrary HTML or an iframe per Goal | Rejected | Untrusted content in the owner's session, no checkable boundary, and a layout that can carry its own claims. A whitelisted catalog gives the adaptivity with a proof |
| Model generation on every page open | Rejected | Latency and token cost on each open, layout that shifts between visits, and a call that can fail when the owner only wants to look. Deterministic synthesis with a stored override costs nothing at open and stays stable |
| The A2UI streaming wire protocol with an upstream renderer | Deferred | It is built for incremental agent-to-renderer updates, two-way binding and client-side functions. The Goal page needs one stored document that is validated as a whole, absolute pointers and a fixed action allowlist. This can reopen when an upstream renderer can learn the Workbench catalog |
| A Workbench-private loop table as a second Goal store | Rejected | Two owners for one Goal. A loop attaches by `goalId` |
| A LoopX Core capability for the engine now | Deferred | No second reader needs the data without the Workbench. D3 names the trigger |
| A Python owner for validation or synthesis | Rejected | TypeScript-first single authority |
| Local merge as the delivery end of a loop | Rejected for loops | The pull request is the review artifact and the human merge gate. The proactive service keeps its own behavior for personal tasks |
| A healthy value when telemetry is missing | Rejected | I3. An unavailable source must be visible |
| Auto-merge at the highest autonomy | Rejected | I1 |
| A container sandbox by default | Deferred | The worktree keeps setup light. Stronger isolation has its own gate in D4 |
| Direct writes to a Reward Memory provider | Rejected | Only through the capability's ingest seam, with its receipts |
| Validation in the daemon only, or in the page only | Rejected | The daemon is the authority for what is stored and served. The page needs its own check before drawing and for the page-local fallback |
| Three fixed layouts from the earlier prototype | Superseded | Appendix D |

## 7. Safety, privacy, and compatibility

**Human merge gate.** Autonomy ends at `observe`, `propose` and `pr`. The action
allowlist, the route handlers, the tool surface and the sandbox delivery path
are tested for the absence of any merge. A build's prompt and evidence text
confer no authority to merge.

**No Silent Zero.** Section 5.7 defines the three freshness states. The rule
holds at the probe, in the store, in the DataModel, in reflection and on the
page. A target comparison is not evaluated on a `null` value.

**Untrusted telemetry isolation.**

- External telemetry enters through `POST .../ingest` or `loop_ingest_signal`
  as one JSON object of at most 32 KiB.
- It is stored as bounded structured fields: `source`, `severity`, `title`,
  `detail`, `observedAt` and an `http(s)` URL. The original payload is kept as
  data after the same bounds.
- A payload changes the metric only with an explicit finite value and a
  freshness state. Anything else leaves the metric unchanged.
- Evidence placed in an agent prompt is a JSON data block introduced as data.
  A suggest or decide step holds no repository write permission.
- Evidence text is rendered as text. Its URLs are restricted as in Section 5.3.
- An agent-authored surface is data as well. It is validated and never
  executed.

**Budget and consecutive-failure breaker.** Section 5.10. A loop that trips the
breaker stays paused until a person resumes it.

**Default-off isolation.** With no loop attached and the mode off, the daemon
adds no wake, probe or build for a Goal, the page is byte-for-byte the classic
tabs, and every existing Goal, chat, settings and writing behavior is
unchanged. The routes exist and stay idle.

**Public/private outbound boundary.**

- A pull request title and body pass the `public_safe_outbound` scan before
  anything is pushed or opened. A hit keeps the verified local branch and
  states the reason. D1 covers a daemon without LoopX Core.
- Loop state, raw signal payloads, probe artifacts and surface overrides stay
  in the daemon data directory. None of them is a tracked file.
- Primary copy shows no protocol ids, machine paths, credentials or provider
  ids.

**Paper design system parity.** Section 5.12.

**Compatibility.** Every change is additive: new routes, a new store key, new
files in the data directory and a new page module. No Core record changes, and
an older daemon or page ignores the additions.

## 8. Migration and rollback

There is no data migration. A Goal keeps its `goalId`, its tabs and its visited
view. The first opt-in needs no preparation.

| Part | Rollback | Left behind |
| --- | --- | --- |
| Surface mode | Switch the Goal back to the classic tabs | A browser local-storage entry that can be deleted |
| Stored overrides | `DELETE /api/loopx/goal-surfaces/:goalId` | Nothing |
| Stitch Loops | Delete the loop records | Inert files in the daemon data directory |
| Code | Revert the change | The same inert files; an older daemon has no reader for them |

An override written for another profile version is rejected on read, and the
page shows the synthesized surface with the reason. Rollback never needs an
export, because no existing owner's data changed.

## 9. Validation and acceptance

| Claim | Test or evidence | Required result | Boundary |
| --- | --- | --- | --- |
| V1 Fail-closed validator | A fixture corpus written from Section 5.5, including `merge_pr` and `auto_merge` as action ids, run against the daemon validator and the page validator | Both refuse every invalid case with the path of the defect, accept every valid case and agree on every verdict | Does not qualify how each primitive draws |
| V2 Binding safety | Pointers with `~0` and `~1`, array indices, inherited properties and missing paths | Own-property lookup only; an unsafe or missing pointer yields the unavailable state and nothing is read from a prototype | — |
| V3 No model call on open | Network and trace assertions while opening, refreshing, switching stage and opening the Inspector in the packaged page with the real daemon | Only the surface envelope and existing status reads; no model call, probe, build or Core write | — |
| V4 Synthesizer determinism | The same `goalId`, stage and DataModel twice, and with reordered input | Byte-identical surfaces; all four stages pass V1 | Does not qualify layout quality |
| V5 Override lifecycle | Valid and invalid `PUT`, a corrupted stored file, readback, `DELETE` with and without `?stage=` | Invalid stores nothing and answers 400; corrupt yields `synthesized` with `validationError`; valid yields `agent_override` with author and time; `DELETE` returns to `synthesized` | — |
| V6 Default-off parity | The classic tabs before and after the change, on populated and narrow views | Identical tabs and behavior; the mode is off for every Goal until switched on for that Goal on that device | — |
| V7 No Silent Zero | Probe failure, timeout, unreachable target and missing tool; ingest without a value; history with gaps | `value: null` with `unavailable` and a reason; `MetricCard` shows unavailable; `TrendChart` shows gaps; no `0` appears; the verdict is `inconclusive` | — |
| V8 Freshness states | A fresh reading, one older than its window, a source that is down and a measured zero | `fresh`, `stale` with its age and `unavailable` are visibly different; a measured zero renders as `0` | The window length is per template |
| V9 Human merge gate | The action route, the validator, the tool bridge and the sandbox delivery path under test with a fake command runner | Merge action ids and unknown ids answer 400; no code path invokes a merge; only the sandbox branch is pushed; failing verification opens no pull request; a missing CLI leaves the local branch with a reason | Does not qualify a hosted git provider |
| V10 Autonomy modes | A loop in each mode taken through select and build | `observe` requests no options and refuses a build; `propose` ends at a verified local branch with nothing pushed; `pr` pushes and opens a pull request | — |
| V11 Cycle transitions | The table in Section 5.10, each legal transition and one illegal one per stage | Legal transitions are recorded with readback; illegal ones answer 409 and leave state unchanged; a double click starts one build | — |
| V12 Reflection verdict | Before-and-after pairs in both directions, `null`, `unavailable` and a verdict supplied in the request | The verdict follows measurements only; supplied text does not change it; a regression opens a follow-up observation; three inconclusive reflections trip the breaker | — |
| V13 Budget and breaker | Cadence bounds, the daily cap, quiet hours and three consecutive failures | The cap holds; the breaker pauses the loop with a reason; only a person resumes it; a probe skipped for quiet hours is not a failure | — |
| V14 Untrusted telemetry | Instruction-like text, an oversized payload, a non-`http(s)` URL and a payload without a value | Stored as bounded evidence; oversized answers 413; the metric is unchanged without a value; the text is displayed and never executed | — |
| V15 Public-safe outbound | Pull-request bodies with credential shapes, a home path and an internal marker | The scan fails closed; nothing is pushed or opened; the local branch is kept and the reason is surfaced | The marker set is deployment-injected |
| V16 Tool gates | Reads and writes with and without write authorization, a Goal-scope mismatch and a loop of another Goal | Reads succeed; writes answer 403 without a grant; a mismatch answers 403 or 404; no tool merges, pushes, builds or selects | — |
| V17 Core-independent routes | The daemon with Core stopped and attached | Both route families answer locally; an unknown action never reaches the Core proxy; a failed Core read leaves local data and shows what is missing | — |
| V18 Design parity and responsive | The four stages, an outage and a refused override in the packaged build, light and dark, 1440×900 and 390×844, `en` and `zh` | Tokens only; zero emojis; AA contrast; no horizontal overflow at 390; zero page errors; a diagnostic with a one-click return | Screenshots are public-safe and synthetic |
| V19 Text catalog | `i18n` parity check and typecheck | `zh`, `en` and `ja` complete | — |
| V20 Reward Memory write-back | A settled lesson with the capability on and off | On: the lesson enters through the ingest seam with a receipt. Off: it stays on the loop and the page says so | Does not qualify recall |
| V21 End-to-end journey | A disposable repository and Goal with the real daemon | Attach, a probe finds a real issue, at least two options, the owner selects, the sandbox build passes with screenshots, a pull request opens and stays unmerged, the owner merges, reflection measures and records a lesson; one negative run with failing tests opens no pull request | One repository is not product benefit |

Synthetic fixtures may prove V1 to V8 and V14 to V17. V11 and V12 run with
injected probe and build runners. V9, V10, V13 and V21 also need the real
owning backend on disposable state. A skipped row is not green.

## 10. Operational contract

| Limit | Value |
| --- | --- |
| Components per surface | 128 |
| Depth from the root | 12 |
| Loops per daemon | 60 |
| Cycles kept per loop | 30 |
| Lessons kept per loop | 50 |
| Evidence kept per cycle | 40 |
| Signals kept per cycle | 50 |
| One ingested signal | 32 KiB |
| Diff returned to the page | 256 KiB, then `truncated` |

- **Typed failures.** Each failure returns a status and `{ ok: false, error }`.
  The page shows the reason and a recovery path.
- **Visible state.** `pausedReason`, `circuitOpen`, `failureStreak`, the probe's
  per-source statuses and `validationError` are shown or available in the
  Inspector.
- **Refusals.** A refused surface or action is logged with its reason and
  never with its content.
- **Reads.** The page re-reads when the Goal status refreshes and after an
  action. It adds no polling loop and no wake policy. Loop probes run on the
  loop's cadence inside the daemon.
- **Core status.** The Core read is bounded by a timeout and reused briefly.
  Its failure degrades the page and never erases local evidence.
- **Recovery.** Loop records, overrides and probe artifacts live in the daemon
  data directory and follow its existing backup and recovery practice.
- **Cost.** A probe costs machine time. A build costs one agent Turn under the
  quota owner. Opening a page costs neither.

## 11. Normative delivery plan

| Milestone | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| Contract | This RFC and the index entries | — | Docs governance smoke and owner review | Revert docs |
| Slice 1: A2UI core and renderer | Closed vocabularies, validator in daemon and page, pointer resolver, stage synthesizer, override store, `GoalSurfaceDataModel`, the fifteen primitives, the default-off mode switch, stage bar, Inspector, page-local fallback and the goal-surface routes | Contract merged; design-system review of the fifteen primitives | V1 to V6, V17, V18, V19; first-screen evidence in the PR description | Switch the mode off; revert the composition |
| Slice 2: Probes, sandbox pull request and Goal-bound loops | Stitch Loop engine keyed by `goalId`, five templates, local probes, options, select and dismiss, sandbox build, pull-request delivery with local-branch fallback, on-demand reflection, budget and breaker, the stitch-loop routes, the loop control on the page and the tool handlers behind write gates | Slice 1; D1 decided | V7 to V17, V21 | Pause loops; detach; revert |
| Slice 3: Full reflect, Reward Memory, external MCP and team chat | Merge detection, observation windows and regression wake; Reward Memory write-back; the tool surface on an MCP transport for external agents; telemetry connectors; channel digests | Slice 2; D2, D4, D5 and D6 decided; approval of the Reward Memory and channel owners | V20, plus acceptance rows added with each part | Disable each part on its own |

Keep progress percentages and dated status reports out of this section. Dated
checkpoints live in the execution ledger.

## 12. Open decisions

| # | Decision | Owner | Options | Recommendation | Needed before |
| --- | --- | --- | --- | --- | --- |
| D1 | Public-safe scan on a daemon without LoopX Core | Workbench daemon maintainers with the `public_safe_outbound` owner | Publish only after the scan, so such a daemon stops at the verified local branch; port the scanner rules to TypeScript; publish on a TypeScript subset | The first option. A second copy of the rules would drift, and a subset publishes what it cannot see | Slice 2 exit |
| D2 | Reward Memory write-back seam | Reward Memory capability owner | Lessons as outcome-ingest events through the existing ingest seam under the capability's activation; a Goal-shared corpus; lessons stay Workbench-local | The first option. The capability's own contract already reserves a shared corpus for a separate owner | Slice 3 |
| D3 | Where Stitch Loop state lives | Architecture maintainers | The Workbench daemon store keyed by `goalId`; a LoopX Core capability now | The Workbench store until a second host needs the data without the Workbench, then a Core capability with its own RFC | Any non-Workbench reader |
| D4 | Sandbox isolation tiers | Runtime and daemon maintainers | Worktree only; a container tier; remote hosts through the existing relay | Worktree for Slice 2; a container tier before unattended security loops; remote hosts when a closed laptop must not stop a loop | Unattended loops |
| D5 | Team chat scope | Channel owner with the identity and authority owner | Read-only digests; digests with selection and build approval limited to repository approvers; no chat | Read-only digests first. A build from chat needs an approval contract of its own | Slice 3 chat |
| D6 | Telemetry connectors | Capability and extension maintainers | Ingest through the HTTP route and the tool; read-only MCP connectors per loop; both | Ingest first; connectors after D1 and D3 | Slice 3 connectors |
| D7 | Literal measurements in an authored surface | Presentation maintainers | The validator rejects literal values on `MetricCard.value`, `MetricCard.freshness` and `TrendChart.points`; an authoring rule only | The validator rule, before agent overrides are offered beyond opt-in | Agent overrides leave opt-in |
| D8 | Promoting the surface to the default | Presentation maintainers | Stay opt-in; become the default | Stay opt-in until Slice 3 acceptance, a populated-page review and evidence that owners find a decision faster | Any default change |

A recommendation remains non-authoritative until the decision log records
approval.

## Appendix A: Execution ledger

No measured slices yet. Dated entries belong in
[`ledger/open-stitch-loop-a2ui-goal-surfaces-v0/`](ledger/README.md).

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Sections |
| --- | --- | --- | --- | --- |
| 2026-12-10 | Propose a declarative Goal surface and a Goal-bound Stitch Loop over existing Core owners | This RFC's pull-request review | Section 6 and Appendix D | 1–12 |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline | Source | Result |
| --- | --- | --- | --- | --- |
| E1 | `GoalDetails` has three direct tabs and a More menu | `be7c918568` | `apps/workbench/packages/web/src/components/GoalDetails.tsx` | verified by reading |
| E2 | The daemon answers selected `/api/loopx/*` routes before the Core proxy | `be7c918568` | `apps/workbench/packages/daemon/src/http.ts` | verified by reading |
| E3 | The proactive sandbox ends in a local merge | `be7c918568` | `apps/workbench/packages/daemon/src/proactive-sandbox.ts` | verified by reading |
| E4 | Reward Memory is experimental and default-off | `be7c918568` | `loopx/capabilities/reward_memory/README.md` | verified by reading |
| E5 | Paper tokens are `#f8f6f1` and `#1b1a18` | `be7c918568` | `apps/workbench/packages/web/src/styles.css` | verified by reading |
| E6 | `apps/workbench` is the single local host under Core write authority | `be7c918568` | [overall roadmap](loopx-overall-roadmap-v0.md) | verified by reading |
| E7 | Stitch Loop runs Suggestions, Solutions, Build and Reflect, requires approval of each pull request and is readable through a CLI and MCP | Public product page, 2026-12-10 | [Stitch Loop announcement](https://blog.google/innovation-and-ai/models-and-research/google-labs/stitch-loop/) | verified by reading |
| E8 | A2UI composes a flat component list by id references and binds by JSON Pointer | Public specification, 2026-12-10 | [A2UI v0.9 protocol](https://github.com/a2ui-project/a2ui/blob/main/specification/v0_9/docs/a2ui_protocol.md) | verified by reading |

## Appendix D: Rejected or superseded alternatives

**A standalone loops page.** An earlier prototype rendered loops as a page of
its own with a four-stage state machine, a metric strip, solution cards and
delivery cards, in three layouts: a quiet stream with an on-demand drawer, a
pipeline studio with a stage canvas, and a chat-first steward with a live
artifact dock. It was set aside for three reasons. A second page took loops
away from the Goal that owns them. Each layout was hand-built per domain, so a
new kind of Goal needed new UI. The layout held its own numbers, which could
not be told apart from measured ones. A declarative surface inside `GoalDetails`
answers all three: one destination, a catalog that any domain composes, and
values that exist only in the DataModel.

**Three fixed layouts as the final form.** The stage bar keeps the linear
reading of the pipeline layout, and the collapsed `Section` keeps the quiet
stream's on-demand detail. Both are now compositions of the same fifteen
components rather than separate pages.
