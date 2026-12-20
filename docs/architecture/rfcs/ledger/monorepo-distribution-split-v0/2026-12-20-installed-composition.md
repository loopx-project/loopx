# Installed composition checkpoint — 2026-12-20

This non-normative record supports the [distribution RFC](../../monorepo-distribution-split-v0.md)
and [TypeScript migration RFC](../../typescript-control-plane-migration-v0.md).
It qualifies a local candidate combination. Main adoption, public delivery and
completion of either RFC remain separate decisions.

## Fixed candidate and ownership

Base: `fb630e2b91820b86a717e36ad848a4975fa5278b`.
All 13 implementation heads merge locally without conflicts:

| PR | Built head |
| --- | --- |
| [#11637](https://github.com/loopx-project/loopx/pull/11637) | `dab065db84f258aedd70800badd614f3530b5e21` |
| [#11643](https://github.com/loopx-project/loopx/pull/11643) | `14ba9c6f4d7b8895002463dcc694e355d880e2d9` |
| [#11644](https://github.com/loopx-project/loopx/pull/11644) | `a88c82941535e836d0525471cfda2cb57bd45b90` |
| [#11646](https://github.com/loopx-project/loopx/pull/11646) | `07d3b4d8853437f8e29fa7b7d847b95e7259f277` |
| [#11653](https://github.com/loopx-project/loopx/pull/11653) | `af956c96d4fc6486e2bcd5e960d234f1669e3154` |
| [#11654](https://github.com/loopx-project/loopx/pull/11654) | `40d902d0b0c56dd3beb04e28f91c13811f10d8ab` |
| [#11657](https://github.com/loopx-project/loopx/pull/11657) | `0900af8a920eb4ee2ffdde33683de5c6b3990f6e` |
| [#11658](https://github.com/loopx-project/loopx/pull/11658) | `7985e4852dfd02d5ae8a7b7ed4b03ff2e3cc4c7e` |
| [#11660](https://github.com/loopx-project/loopx/pull/11660) | `1933270d8c50965a61bd190d9b529f833dae7eed` |
| [#11666](https://github.com/loopx-project/loopx/pull/11666) | `8dd3d3c9a802a44620667c5e6597a05dcb62001c` |
| [#11671](https://github.com/loopx-project/loopx/pull/11671) | `3c70f354dc1291f3658005f7022ef3c1b2bc8e6e` |
| [#11677](https://github.com/loopx-project/loopx/pull/11677) | `c2831c73868ce4c5bbedec6e2a11d68eb404a571` |
| [#11681](https://github.com/loopx-project/loopx/pull/11681) | `bdc1bcc190a7c61a9dee2c42a4fb0d907119b160` |

Build combination: `9cad8daef12007d3864b60bba938723264787381`, tree
`a4367de559ff8b530eaeec2ba5f5c9f2e495b49b`. The #11666 follow-up changes
only a test fixture's provider lookup to follow the loaded Python module;
installed Meta evidence below includes that fixture repair. Product payloads
remain those of the named build. Fixture head: `585fce8866cab9d4eb39de3a556f205616736a3e`.
The final local integration is `1d83c60c51b07aba6d9cdaeb970c76ff0109625f`; its only
delta from the build is that test file. No integration branch was published or merged.

The changes continue the original direction: keep optional Workspace/execution
imports out of Core entry, use existing TypeScript owners and reduce repeated
transport. The target-only Todo read still loads and validates the complete
provider snapshot; it does not establish indexed storage or retire the full
Python transaction facade. No parallel rule owner or new default is introduced.

## Current installed evidence

Nine matching 2.4.3 wheels were built from this combination on macOS arm64,
Python 3.13.5 and Node 24.24.0. Chat was rebuilt from matching locked dependencies.
The OAR bundle was reused only after production-builder source-contract validation.
Installed payload hashes and wheel RECORD ownership were checked; test helpers
are source-owned, while product imports resolve from the selected installation.

| Installation / entry | Executed result | Qualified boundary |
| --- | --- | --- |
| Core only | 22 selected cases passed, 88 deselected; 155 installed CLI calls; 6,202 runtime payloads verified | Deep Doctor, first checked task, process-loss recovery, saved-Turn retry, capability discovery, stop/resume, Goal-source reads without Workspace, optional-import isolation and admitted Codex request preparation. |
| Core + Workspace | Seven original browser scenarios passed; five checkpoint cases passed; 6,350 payloads verified | First Goal, draft confirmation/recovery, runtime readiness, suggestions, return summary, notifications and completed-history isolation use real CLI/HTTP/Chrome. Checkpoint parsing uses the minimal Core entry. |
| Core + Standard | Original three distribution cases passed in a complete replay | File/SQLite task identity, validation, installation/removal/replay, Doctor and damaged-package refusal. |
| Complete split metapackage | All nine distributions match; clean dependency check, deep Doctor and package-smoke workflow assertions pass | Local wheel installation and ownership. Test dependencies were added only after the clean-install receipt. |
| Complete metapackage with test dependencies | 117 selected cases passed after fixture repair and subprocess-origin hardening; 6,565 runtime payloads verified | Managed handoff, prior closeout, TS extension refusal/lifecycle, concurrent canonical create, exact-target refusal, validation binding and lost-response/process-exit recovery on real File/SQLite. |
| Source control-plane types | Strict typecheck passed | Current combined TypeScript boundary; not a full-suite receipt. |

Browser qualification observed 879 installed parent Python product files and
retained 22 captures. The existing isolated CLI launchers preserve child origin;
the parent audit is not represented as a trace of every descendant process.
Completed history reaches all 85 records, retains rows across HTTP 503 recovery,
and isolates scope and late reads. Reviewed 390px captures retain complete
history and visible notifications without horizontal overflow. These seven
scenarios do not requalify every historical browser journey.

The Meta run imports the verified installation before loading source tests.
Its Python children inherit `PYTHONSAFEPATH=1` with `PYTHONPATH`/`PYTHONHOME`
removed; each observed Python launch is checked, and a real child launched from
the source checkout confirms installed `loopx` origin. The Node corruption
fixture resolves its provider beside the loaded installed module. Parent module
origins and unchanged wheel bytes are checked again after the tests.

Models, conversation inputs and injected faults are synthetic. Python, Node,
File/SQLite, HTTP, Chrome and independent validators are real. There was no
real-model call, active user-state mutation, external delivery, release or merge.

## Failures and scope corrections retained

| Attempt | Observation | Resolution / remaining limit |
| --- | --- | --- |
| Standard initial run | Stopped by the unchanged 2 GiB disk floor; not a pass | Reclaimed reproducible task-owned environments/checkouts while retaining artifacts and receipts, then reran all three cases successfully. |
| Meta initial run | 113 passed / four failed: Node fixture borrowed a source provider | Follow the loaded module; the four original refusal cases then passed. The initial 113 results did not prove Python child origin. |
| Hardened Meta first attempt | Pytest rejected duplicate options from two worktree conftests before test execution | Applied the same fixture patch to the integration test tree and reran all 117 from one tree. No assertion or origin check was removed. |
| Historical attempts | Disk stops, source-install timeout, fixture mistakes, observer errors and prior browser failures remain tied to their original heads | The immutable history below preserves both failures and later bounded retries. Current results do not rewrite them. |

All stages retain the 2 GiB disk floor. Only reproducible task-owned artifacts
were reclaimed; wheels, hashes, original receipts and captures remain retained.

## Historical evidence by fixed revision

The [complete prior record](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md) preserves the earlier three-/nine-/ten-PR
combinations, per-head measurements, failures and all later caller follow-ups.
The [Chinese mirror](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.zh-CN.md) is frozen at the same revision.
This replaces repeated historical prose in the current tree with stable links;
existing RFC entry links remain unchanged, and no normative appendix is edited.

| Prior evidence | Immutable section |
| --- | --- |
| Core recovery, task control, backup, same-release environment switch | [Installed evidence](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-evidence) |
| Workspace request/result, running-stop boundaries, peer recovery/adoption | [Workspace](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#workspace-request-and-result-boundary), [peers](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-peer-recovery-and-result-adoption) |
| Passive discovery module/timing comparison | [Discovery](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#passive-discovery-follow-up) |
| Dependency resolution, Python versions, source-archive retry | [Dependency install](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#cold-dependency-install-and-supported-python-entry), [source retry](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#cold-source-archive-installation-retry) |
| Earlier combined wheels and optional Research/Review/Issue Fix/Recall/Benchmark installs | [Nine-PR composition](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#current-nine-pr-composition), [Research](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#independent-research-installation), [other capabilities](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#other-independent-capability-installations) |
| Todo preparation and complete CLI cost comparison | [Mutation preparation](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-todo-mutation-preparation) and #11666's paired migration RFC |
| Core entry, first-use commands, OAR archive recovery | [Runtime boundary](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#core-runtime-and-minimal-dependency-boundary), [first use](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#core-first-use-and-generated-command-continuity), [OAR](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-oar-bridge-and-archive-recovery) |
| Browser origin repairs and additional caller journeys | [Browser repair](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-browser-fixture-repair), [additional callers](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#additional-installed-callers-and-optional-research), subsequent sections through cadence/history/report |

Historical evidence keeps its exact inputs and is not promoted to the new
13-PR build. In particular, reduced imports or transport do not establish
whole-task savings. #11666's complete CLI comparison found transport/memory
benefit but median latency changes below 2.5%; no material speedup is claimed.

## Remaining acceptance

| Acceptance | Still required |
| --- | --- |
| R1/R2/M3 and original V1–V10 | Complete original user outcomes at the prescribed installation and runtime boundaries. Selected cases are not full acceptance. |
| D2/D5 and TS transaction payoff | Complete owning transaction cutover/retirement and whole-task costs, including retained provider work. |
| Real-model Session continuity | Real interruption, original-Session recovery and independent acceptance; intentionally not executed at the user's request. |
| App/IM lifecycle | Complete correction, pause/resume and result-return journeys, including external channels and native WebView. |
| Public distribution | Public split prerelease resolution/install/upgrade; local matching wheels do not establish this. |
| Research/provider outcomes | Real-provider behavior and live research quality; deterministic fixtures do not establish long-horizon benefit. |

Both RFCs remain open. No new default, release authorization or normative
acceptance change follows from this checkpoint.
