# Installed composition checkpoint — 2026-12-20

This non-normative record supports the [distribution RFC](../../monorepo-distribution-split-v0.md)
and [TypeScript migration RFC](../../typescript-control-plane-migration-v0.md).
It qualifies a local candidate combination; it does not establish main adoption,
public delivery or completion of either RFC.

## Fixed candidate and ownership

Base: `284e96a43aad294b61703c4fa1439f113074c2a6`, combined with:

| Candidate | Exact head | Owning boundary |
| --- | --- | --- |
| [#11637](https://github.com/loopx-project/loopx/pull/11637) | `dab065db84f258aedd70800badd614f3530b5e21` | Existing Python evidence adapter and TS admission owner allow an interrupted selection only after verified executor handoff. |
| [#11643](https://github.com/loopx-project/loopx/pull/11643) | `14ba9c6f4d7b8895002463dcc694e355d880e2d9` | Standalone Core selects the existing public cadence CLI registrar and handler. |
| [#11644](https://github.com/loopx-project/loopx/pull/11644) | `a88c82941535e836d0525471cfda2cb57bd45b90` | The existing TS extension host honors explicit probe failure; the existing readiness owner refuses installation and revokes readiness. |

The local combination is `96ad4e5eed84dc67a2f1adbf99118274ef799c24`, tree
`1068b7585f45c0b8f7a2363ccd57f8a188049315`. None of these repairs adds a
parallel policy owner or state machine. This is integration evidence, not an
additional transaction cutover or a measured reduction in runtime overhead.

## Installed evidence

Source-built 2.4.3 wheels were qualified on macOS arm64, Python 3.13.5 and
Node 24.24.0, using isolated local state and offline wheel installation.

| Installation | Executed evidence | Result |
| --- | --- | --- |
| Core only | `tests/extensions/test_ts_extension_runtime.py`, including four probe exports × three explicit refusal forms, successful lifecycle and source invalidation | 15 passed; 6,201 wheel payloads, 24 loaded product modules and both real Node host launches verified from installation. |
| Core only: process-loss recovery | 16 unchanged cases from `tests/test_core_distribution.py` on File/SQLite: confirmed-result recovery after SIGKILL, renewed/released-lease refusal, missing adapter or invalid artifact refusal, saved-first-Turn retry and interrupted Goal publication | All 16 pass across runs; original identity, independent validation, single settlement and effect-free replay retained. All 6,201 payloads match the fixed wheel; 148 observed installed Python subprocesses use isolated mode. |
| Core only: task control and backup | 13 unchanged selected cases from `tests/test_core_distribution.py`: File/SQLite stop/resume and outer-controller refusal, configuration/state backup, and package-manager update ownership | All 13 passed. Stop prevents dispatch without losing Todo/lease; owner-authorized resume completes once. Stale fingerprints and missing authority cannot write. Backups remain verifiable after original paths disappear; digest mismatch is refused and restoration stays inert, without registration or execution authority. |
| Core + Workspace | Original `tests/capabilities/test_managed_executor_handoff.py` cases with public cadence CLI setup and isolated File/SQLite state | All 14 cases passed across two runs; no internal cadence setup substitution. All 6,349 installed payloads matched the wheels; product modules and Effect launches used the installation. |
| Core + Standard | Unmodified `tests/test_core_standard_distribution.py` | 3 passed: both storage backends retain the original task through capability installation/removal and replay; doctor, command discovery, fingerprint and damaged-package refusal remain consistent. |
| Complete split `loopx` metapackage | The clean split-release assertions from `.github/workflows/package-smoke.yml` | All nine LoopX distributions match 2.4.3; dependency check, deep installation doctor, preset listing and CLI-compat file ownership pass. An unreadable release manifest is rejected without release mutation. All 6,564 installed runtime payloads match their wheels. |

The fixed standalone Core also passes all 62 registered command help entries
without Node, with process/network/write rejection and installed-module origin
checks. The advertised standalone Python scanner help passes separately. The
unchanged installed-context regression passes partial delivery, lost ACK,
source revisions, compaction recovery and corrupt-capture refusal; revised stop
constraints and an integer above JavaScript's safe range survive exact readback.
These qualify command discovery and the context protocol, not every command's
execution, model retention or complete V3/V5. An initial probe incorrectly routed
the Python-module entry through `loopx`; its failure remains recorded separately.

The handoff suite initially passed 10 cases; four stopped during setup at the
unchanged 2 GiB free-space gate. After removing verified, reproducible old build
artifacts, only those four were rerun: 4 passed, 10 deselected. Preserve the
initial errors; this was not a single uninterrupted 14-case pass.
The process-loss group first passed 10 cases, then stopped at first-Goal setup:
the test driver forced a registry outside the selected project. The unchanged
main Core reproduced that refusal. Removing only test registry/runtime overrides
while retaining isolated HOME and per-project state allowed the remaining six
cases to pass; the initial failure is preserved. Actual SIGKILL and File/SQLite
storage were exercised, with synthetic host output and independent file checks.
This qualifies deterministic recovery boundaries, not real-model continuity or R1.
The reused Chat bundle's complete source-input contract matched the candidate.
Local CLI, storage, validators and Node runtimes were real; model responses
were synthetic. No rendered App journey was qualified by these checks.

These checks qualify stopping before host dispatch and resuming the original task, not interrupting a running model or rendered App/IM controls. The backup check proves an independently readable, inactive recovery copy, not restored execution. Source helpers match the fixed combination except an unselected cadence test; the initial whole-file hash refusal was resolved by verifying equality of every other AST node before execution.

The documented separate-environment switch additionally passes four File/SQLite
cases. The ordinary 2.4.3 wheel at `dab065db84f258aedd70800badd614f3530b5e21`
authors the task; either that environment or the fixed split combination executes
and independently validates it. After quiescing each execution owner, split
adoption, rollback to the original environment and split readoption retain the
same done Todo and Turn, one host invocation and one quota settlement. Registry,
journal, result, invocation record and run-index bytes remain unchanged on replay.
Both installations pass deep installation Doctor; all 6,561 ordinary and 6,564
split runtime payloads match their wheels. This covers same-release local
installation switching, not cross-version schemas, in-place replacement or public
release upgrades. The first case passed before the unchanged 2 GiB preparation
gate stopped continuation; after verified archival and cleanup, only the three
outstanding cases ran and passed. Preserve the initial interruptions. Hosts are
deterministic fixtures, with no model service or active user state involved.

## Workspace request and result boundary

The same fixed wheels additionally passed four installed File/SQLite cases
from `tests/test_core_workspace_distribution.py`: attached-session broker
binding/claim/completion and original-task readback/removal/replay. These use
real loopback Chat and status services, fetch the packaged HTML and JavaScript,
read the original done Todo and its evidence, reject missing or incompatible
Workspace files, and preserve Core registry/journal bytes after Workspace
removal and effect-free replay. Duplicate broker completion reuses its result.
The remaining six original cases now also pass: complete bundle ownership and
damaged-asset recovery, Core peer request/return on File/SQLite, and forwarding
the original context only to authorized peers without Workspace. The source
conversation stays unchanged. This follow-up first passed four cases, then hit
the unchanged 2 GiB setup gate (1,965 MiB available); after reclaiming verified
reproducible artifacts, only the two outstanding forwarding cases were rerun
and passed. All ten suite cases are covered across runs, not one uninterrupted run.

In the complete split metapackage, the unchanged three cases in
`tests/control_plane/test_chat_request_control.py` passed for both File and
SQLite (six cases). The real HTTP handlers and typed owners preserve preview,
revision fencing, duplicate-operation replay, source-session authority,
cancellation and revised-request return. Old interim results do not replace a
new revision's conclusion; its final return appears once in the original
conversation. All 1,306 loaded product modules and six Effect launches resolved
from the verified installation; only test helpers came from the checkout.

These checks qualify backend request correction/cancellation and result return.
They do not qualify pausing or resuming a running model. Browser connection and
discovery returned no available browser, so rendered interaction and visual
acceptance remain unverified; fetching HTML/JavaScript is not rendered evidence.
No real model, user runtime or external delivery was used.

The complete split installation also passes 12 unchanged running-Goal checks
from `tests/control_plane/test_codex_operation_launch.py` across File/SQLite:
owner stop, unavailable terminal inventory or authority, agent revocation,
changed work mode and changed workspace. The deterministic Codex app-server
process observes interruption and owned-terminal cleanup; an unconfirmed stop
remains explicitly unconfirmed, and no case spends quota. Terminal inventory is
synthetic. Two unchanged `tests/control_plane/test_host_process.py` cases separately
exercise real silent processes that handle or ignore SIGINT, preserving drained
versus unattributable readback. All 6,564 payloads match the fixed combination;
loaded product modules and Effect launches resolve from that installation.
Nine cases passed before the unchanged 2 GiB gate stopped the first run at
2,047 MiB. After digest-verified cache archival, only the remaining three and the
two process cases ran, all passing. These 14 cases span two runs. They qualify
installed stop/refusal boundaries, not real-model Session recovery, actual native
background-terminal inventory or rendered controls. Generic CLI admission still
checks before dispatch; this adds no running-stop guarantee to that adapter.

## Installed peer recovery and result adoption

The same complete metapackage additionally passes 24 unchanged source-test cases:
four from `tests/control_plane/test_peer_lease_handoff.py` and twenty selected
from `tests/control_plane/test_peer_source_store.py`. File/SQLite coverage includes
sole and mixed-link lease takeover, rejection of late old-owner completion and
invalid artifacts, independent validation, requester result adoption, host-start
recovery of the original source and one returned conclusion. Nine invalid-source
variants per backend remain unrecoverable, including revoked grants, wrong stores
and conflicting receipts. All 6,564 installed payloads, 1,193 loaded product
modules and 24 Effect launches were verified against the installation.

Only test helpers came from the checkout. Lease time, host authorization and
delivery acknowledgments use controlled test inputs; no real model or external
channel was exercised. This qualifies deterministic peer recovery/adoption
boundaries for V7, not long-horizon outcome improvement or full R3 acceptance.

## Passive discovery follow-up

[#11646](https://github.com/loopx-project/loopx/pull/11646), head
`07d3b4d8853437f8e29fa7b7d847b95e7259f277`, independently starts from the same
base. It defers CLI admission/history imports and reuses the capability package's
existing lazy exports for repository-change-window Git/interaction providers.
It is not part of the three-PR combination above. Separately installed main,
previous PR (`73cec64fc1`) and current Core wheels preserve list/show/missing-
capability output, diagnostics and exit codes, while loading 256 → 157 → 121
LoopX modules. This run's list wall-time medians are 538 → 494 → 410 ms
(p95 695 → 541 → 440 ms); show medians are 521 → 488 → 406 ms. List file
opens fall 650 → 444 → 370. Absolute timings vary between runs; these observations
replace the earlier two-version comparison. Each version/entry uses one warmup
and 12 samples in rotating order, fresh processes, warm filesystem cache,
no bytecode and no Node, on macOS arm64/Python 3.13.5. Separate audits reject
process launches, network access and writes; module origins match verified wheels.

The head covers 66 distinct source cases across runs and passes local premerge
(6 direct, 5 selected). The initial run had five Git-hook failures under inherited Git configuration.
One representative case reproduces on the previous implementation and passes
after isolating that configuration; the full candidate owner suite then passes.
Original failures remain recorded. The new import guards fail
on the previous head. All 18 public exports retain their owner identities and
import behavior. Bind/invoke and Goal inspection retain source-test coverage.
A separate installation of the current Core with the eight fixed companion
wheels from `96ad4e5eed84dc67a2f1adbf99118274ef799c24` passes all 21 unchanged
repository-change-window cases, including real Git hook install/refusal/removal,
linked worktrees and ledger behavior. Payload and loaded-module origins were
verified; this mixed-revision assembly is not the earlier three-PR combination.

This reduces default entry loading; providers still load on request. CLI, policy,
dependencies and persisted formats are unchanged. Global qualification limits below apply.

## Cold dependency install and supported Python entry

Independent [#11657](https://github.com/loopx-project/loopx/pull/11657), head
`0900af8a920eb4ee2ffdde33683de5c6b3990f6e`, supplies the tested Core wheel
from base `fb630e2b91820b86a717e36ad848a4975fa5278b`; it is not the earlier
three-PR combination. On macOS arm64/Python 3.13.5, `uv pip install` with an
initially empty cache, isolated HOME and disabled user configuration resolves
the local wheel's dependency from the explicit public PyPI index. The resulting
environment contains only Core 2.4.3 and packaging 26.4. The dependency install
succeeds; the Core wheel and Node runtime are local inputs, not public downloads.

That environment, plus separate Python 3.11.15 and 3.15.2 environments installed
offline from the same new cache, each pass two unchanged installed tests:
`test_installed_core_deep_doctor_verifies_distribution_ownership` and
`test_installed_core_starts_one_checked_task_from_goal_text`. The six executions
cover deep installation diagnosis, rejection of a copied launcher, no task writes
without Node, a checked first task, original-Turn replay, and one host invocation
and quota settlement. Each environment's 6,201 Core payloads match the wheel
before and after execution; each uses nine isolated installed-Python calls.
These deterministic CLI cases use no model. They qualify this bounded Core
entry on three Python versions, not every supported platform, native host,
in-place upgrade, cold source build or complete R1/M3 installation.

## Cold source-archive installation retry

On `main@fb630e2b91820b86a717e36ad848a4975fa5278b`, the unchanged
`codex-cli-packaged-install-smoke.py` passes through Canary in 109.407 seconds
with the original 120-second per-check budget, isolated HOME and empty npm
caches. The 2 GiB disk guard remains in place; minimum free space was
2,642,276,352 bytes. The installer, Chat builder, smoke and dashboard manifests
are byte-identical to the six corresponding inputs at the recorded failed
`2f1bd6dc43` revision. No product fix or timeout increase was made.

The smoke builds Chat from a local source archive, installs it and checks
Doctor, release identity, workflow skills and executable readback. A separate
empty-cache dashboard dependency preparation passed in 44.859 seconds; its
slowest package was the platform-specific Lightning CSS binary. These are
single-run observations, not a latency guarantee or a retrospective cause for
every timeout. The archive is local, Desktop installation is disabled and the
fixture omits Workbench: public source downloads, the full desktop build and
cross-version upgrades retain their separate acceptance.

## Current nine-PR composition

A second local combination starts from `main@fb630e2b91820b86a717e36ad848a4975fa5278b`
and pins the following open product PRs. The earlier combination and measurements
above retain their original scope.

| PR | Exact head |
| --- | --- |
| [#11637](https://github.com/loopx-project/loopx/pull/11637) | `dab065db84f258aedd70800badd614f3530b5e21` |
| [#11643](https://github.com/loopx-project/loopx/pull/11643) | `14ba9c6f4d7b8895002463dcc694e355d880e2d9` |
| [#11644](https://github.com/loopx-project/loopx/pull/11644) | `a88c82941535e836d0525471cfda2cb57bd45b90` |
| [#11646](https://github.com/loopx-project/loopx/pull/11646) | `07d3b4d8853437f8e29fa7b7d847b95e7259f277` |
| [#11653](https://github.com/loopx-project/loopx/pull/11653) | `86180bb3722a45acdf385525f3bfe615fce925c3` |
| [#11654](https://github.com/loopx-project/loopx/pull/11654) | `40d902d0b0c56dd3beb04e28f91c13811f10d8ab` |
| [#11657](https://github.com/loopx-project/loopx/pull/11657) | `0900af8a920eb4ee2ffdde33683de5c6b3990f6e` |
| [#11658](https://github.com/loopx-project/loopx/pull/11658) | `7985e4852dfd02d5ae8a7b7ed4b03ff2e3cc4c7e` |
| [#11660](https://github.com/loopx-project/loopx/pull/11660) | `1933270d8c50965a61bd190d9b529f833dae7eed` |

The combination is `ba4c68489d89f5c15d8573023078ebabe5e27ef1`, tree
`e4bf7f97daf6463d0d1d35c331496c79afefc974`. All twelve commits apply without
conflicts or additional product changes. All nine 2.4.3 wheels now come from
this one source tree, including a rebuilt and verified Chat bundle; 6,564 unique
runtime payloads match their wheel and source/build inputs. Installation uses
local wheels, isolated state and the unchanged 2 GiB disk floor on macOS arm64,
Python 3.13.5 and Node 24.24.0. This does not qualify public package delivery.

Standalone Core passes 18 unchanged installed cases covering first-task
execution, passive discovery, disabled context-strategy loading, File/SQLite
stop/resume, saved-Turn retry and confirmed-result recovery after process loss.
The 6,201 Core payloads match before and after execution; 131 observed CLI calls
use isolated installed Python and check every loaded product module's origin.
The initial semantic run passed but its added origin counter observed no calls:
pytest collected a second module identity. Binding the observer to the collected
module and rejecting zero observations qualified the same 18 cases on rerun.
The initial run is retained, not counted as an origin qualification.

Six installed File/SQLite notice cases retain freshness and authorization
rejection. The actual `effect_runtime_request` boundary observes zero summary
RPCs for no Todos and one batch for either one or four Todos. This preserves the
selected TS composition benefit; it does not establish elapsed-time improvement.
The combined source also passes 60 targeted TS cases, control-plane typecheck,
91 release-artifact tests and bilingual/diff checks.

The same-source Core + Standard installation passes all three unchanged
installation/removal and damaged-package cases, with 29 observed installed CLI
calls. Standalone capability discovery loads 121 LoopX modules while an audit
rejects process, network and write effects; it observes no attempted effects.

A fresh complete metapackage environment contains only the nine LoopX wheels
and their production dependency, packaging 26.4, during dependency check, deep
Doctor, preset discovery and the original package-workflow assertions. All pass,
including CLI-compat ownership and unreadable-release-manifest refusal. An
earlier environment also contained test dependencies; its successful result is
retained separately and is not the production-dependency qualification. Test
dependencies are added only after the clean production checks finish.

The complete installation then passes 47 unchanged cases across
`tests/capabilities/test_managed_executor_handoff.py`,
`tests/control_plane/test_prior_closeout_preflight_budget.py` and
`tests/extensions/test_ts_extension_runtime.py`. These retain executor-handoff
identity and refusal boundaries, File/SQLite prior-Turn lifecycle reads in at
most two requests, the default five-second preflight budget and extension
failure diagnostics. All 6,564 runtime payloads match before and after the run;
1,020 loaded product modules and 13 observed Effect server launches resolve
from the installation. Only test helpers come from the checkout. Executors use
synthetic transports; local storage, Python and Node execution are real. The
47-case run is uninterrupted, with minimum free space of 2,365,722,624 bytes.

The combination preserves the selected loading and RPC-count reductions while
repairing installation and recovery boundaries. It introduces no additional
policy owner, state machine or compatibility path, and does not establish
whole-task performance or the remaining TS transaction payoff. The ordinary
package and split Core remain mutually exclusive in one environment; switching
uses separate environments. All nine open PR heads and main still match the
pinned revisions at final readback. No product PR has been merged.

## Independent Research installation

The same nine-PR source combination also qualifies the narrower Core + Research
installation. A fresh offline environment contains only `loopx-core` 2.4.3,
`loopx-capability-research` 2.4.3 and packaging 26.4. Dependency check and deep
installation Doctor pass; all 6,234 runtime payloads match the same-source wheels.
No Workspace or other optional capability can supply a missing dependency.

Five unchanged installed cases from `tests/test_core_research_distribution.py`
pass: passive inventory/help without Node, optional Turn planning, version and
missing-file diagnosis, the primary Explore journey and evidence bridges, and
continuation of an existing research ledger. Twenty-one observed installed CLI
calls additionally check loaded-module origin. The ledger-continuation fixture
uses two source CLI calls to create its original record; subsequent readback,
resolution and report use the installation. The bridge cases retain Goal
isolation, source sanitization, idempotence and no source-ledger backwrite.
These fixtures use local evidence and no external research or model service.

Two additional unchanged File/SQLite cases remove and reinstall Research in
separate fresh environments. Original context references still read every
confirmed/refuted finding across pages after removal; stale revisions and
unregistered readers are rejected, and new writes require the companion.
Reinstallation restores authoring while the original capture, registry and
result-log bytes remain unchanged, with zero quota spends. Thirty-two observed
installed CLI calls check loaded-module origin; both restored environments'
6,234 payloads match the wheels before test cleanup. The first semantic run
passed but the driver's post-session inventory failed after normal fixture
cleanup removed the environments. That failed qualification is retained;
verification moved before teardown and the same two cases passed on rerun.
The rerun maintained the 2 GiB floor (minimum 2,404,204,544 bytes).

## Other independent capability installations

The current combined-source wheels are also checked as separate minimal
installations. Each non-Toolkit environment first contains only Core,
packaging 26.4 and the selected companion, if any; dependency check, deep
Doctor and full wheel-payload comparison precede its unchanged installed tests.
Test helpers prepare isolated stores; exercised CLI operations use installed
Python in isolated mode. Each environment is verified before test cleanup.

| Installation | Cases passed | Qualified behavior |
| --- | --- | --- |
| Core, without these companions | 7 | Missing Review/Issue Fix/Recall stays explicit; File/SQLite bound PR waits observe once and reuse the result, and bound memory reports unavailable without external writes. |
| Core + PR Review | 2 | Passive discovery and exact-head queue continuation; replay retains the candidate and never grants write authority. |
| Core + Issue Fix | 2 | Quiet ordinary startup and explicit workflow selection; the existing local Git-branch fixture proves failed reproduction before the fix and successful validation after it, without an external remote. |
| Core + Recall | 4 | File/SQLite recall and capture, disabled calls without provider requests, consent-bound use and deduplication retain original accounting; local provider fixtures observe no duplicate external calls. |
| Core + Benchmark Toolkit | 9 (8 installed, 1 wheel ownership) | File/SQLite checked-task replay and original-analysis readback survive removal/reinstallation. Missing files, omitted RECORD members and a changed initializer are rejected before activation; restoring bytes restores discovery and runtime identity. A damaged Toolkit does not prevent the checked Core task. |

The 23 installed cases observe 209 CLI calls with loaded-module origin checks.
Core/Review/Issue Fix/Recall/Toolkit payload counts are respectively
6,201/6,223/6,243/6,204/6,252. Each Toolkit case creates its own Core installation,
adds only the matching toolkit, and verifies the restored payloads before
teardown; the separate wheel-ownership case creates no installed environment.
All stages retain the 2 GiB disk floor, with minimum free space of
2,327,937,024 bytes. The original test assertions and product code are unchanged.
GitHub, model-host and memory-provider responses use local fixtures; no live
review, external research, model invocation or remote mutation is exercised.

Together with Research, all five packaged capabilities have selected same-source
independent installation evidence; broader acceptance stays in the final section.

## Installed Todo mutation preparation

The nine-PR candidate is extended with [#11666](https://github.com/loopx-project/loopx/pull/11666)
at `2c76687b474be6e1b29daa41cfabb201be9d786a` and the naming correction in
[#11653](https://github.com/loopx-project/loopx/pull/11653) at
`af956c96d4fc6486e2bcd5e960d234f1669e3154`. Other product heads and main remain
as pinned above. The final local combination is
`bb6824afc3840cb5cf9661b83df7fa1d30a286e7`, tree
`14bf1440dc88296c9039340a7f4a522e01829814`.

The default premerge gate initially rejected a schema-name collision in #11653:
Python's native read request retained the standalone reducer constant name.
Its name and reference now match the existing TS read-request constant. The
wire value, RPC, public response and persisted state are unchanged; no alias,
new owner or budget exception was added. The owning PR passes 19 focused
Python cases and default premerge; the corrected combination also passes
strict TS typecheck and all 19 selected premerge checks. The initial collision
failure remains recorded.

The final combination's rebuilt standalone Core 2.4.3 wheel is installed offline
in a fresh environment containing only Core and packaging 26.4. Dependency
check, deep installation Doctor and comparison of all 6,201 runtime payloads
pass before test dependencies are added.

The final wheel passes all **58** File/SQLite mutation cases in one run: first
validator binding and revision, target-only reads during update/create replay/
complete/supersede, large-target delivery, provider-offline refusal, exact
creation receipts, publication loss, corruption and process-exit recovery.
Assertions are unchanged; the installed adaptation selects the public Core
entrypoint, isolated Python, the installed TS provider and a disposable fixture
working directory. All 291 loaded product modules and 46 observed Effect
server launches resolve from the installation. Payloads match before and after.

Nine unchanged installed Core cases separately pass first checked-task
execution, File/SQLite confirmed-result recovery after process loss (including
renewed/released-lease refusal), and saved-first-Turn retry. The 71 observed
installed CLI calls check loaded-module origin. Original task identity,
independent artifact validation, one host invocation, single quota settlement
and effect-free replay remain enforced; all 6,201 payloads still match.

These checks retain the target-only mutation-preparation transport boundary,
including the 16 KiB response oracle with unrelated large records and private
snapshot delivery for a target larger than the ordinary 8 MiB response limit.
They do not establish indexed provider reads or end-to-end latency gains.
Markdown delivery and archive-revision reads retain their full-source needs;
Python remains the transport and I/O adapter to the existing TS authority.

Historical attempts are preserved separately: isolated HOME initially hid the
existing offline build cache; build attempts also stopped at the unchanged
2 GiB disk floor. After verified retirement of reproducible old test artifacts,
only unfinished build stages were retried. On the initial combination, 56
mutation cases passed and two process-exit cases were rejected by the added
process observer. Correcting that observer first passed their assertions but
failed its nonzero-launch requirement; the final targeted rerun passed both.
Those observer failures are not product failures or an uninterrupted 58-case
pass. The final rebuilt wheel's 58-case run and nine-case recovery run pass without
interruption; the successful build/install/test stages maintain at least
2,414,030,848 bytes free. Documentation premerge separately reached the disk
floor during concurrent installation smokes; its retry uses the same checks
serially after archiving the interrupted fixtures. That aggregate retry reached
its 240-second outer limit after all ten catalog checks and five risk checks
passed. The remaining three risk checks pass in targeted runs; final bilingual,
diff and public-boundary checks cover the delivered docs. These are checks
completed across runs, not a passing aggregate premerge receipt.

Python, Node, File/SQLite, process termination and validators are real; host output
and faults are synthetic. This section supplies no rendered App/IM evidence;
earlier optional-package and ordinary-installation results retain their own scope.

## Core runtime and minimal-dependency boundary

The same final combination and Core wheel are checked in another fresh offline
environment containing only `loopx-core==2.4.3` and `packaging==26.4` throughout
the run. Dependency check, deep Doctor and all 6,201 runtime payload hashes pass.
An external test process drives the unchanged installed tests; pytest and its
dependencies are not installed into Core. All **11 cases pass**, with 26
observed installed CLI calls checking loaded-module origin and the payload
hashes matching again after the tests.

- With no Node, configured and unconfigured empty status retain read-only
  discovery and report `node_unavailable`; projection-cache writes are refused.
  A runnable non-Node executable retains `node_probe_invalid_version`.
- Connect refuses before creating a registry. With an existing Goal, status
  and quota also refuse when Node is unavailable.
- Generic CLI and fake Codex first-task fixtures cover both cold and warm
  background runtimes. Missing or outdated caller Node refuses before Goal
  creation or host invocation. Restoring Node completes independent validation;
  replay keeps the original Turn, one host invocation and one quota settlement.
- Selected retained interfaces still import without the five optional
  capability wheels. Without tiktoken, default token counting returns no
  measurement and starts no runtime. Explicit fold fallback uses the packaged
  tokenizer, counts `hello world` as two tokens, and refuses inputs over 1 MiB.

The same 11 cases first passed in the earlier Core environment with test
dependencies; that result is retained separately. The fresh production-only
installation establishes the narrower dependency claim. Its installation and
test stages keep at least 2,813,321,216 bytes free under the unchanged 2 GiB
floor. No product source or test assertion changes were needed.

## Core first-use and generated-command continuity

The same production-only Core environment additionally passes **15 unchanged
installed cases** for guided startup, generated commands, configuration,
onboarding and first-task recovery. Shell and Trae CLI fixtures retain the
quoted/Unicode objective, new-agent collision refusal and original thread
binding. The complete generated activation and Doctor commands use their
original installation despite a foreign package on `PYTHONPATH`; an explicitly
selected CLI route still honors the caller's override.

Configuration preview is inert, apply verifies readback, and a stale plan
cannot change the stored configuration. Agent onboarding remains a preview.
Workflow skills install, repeat unchanged and uninstall without Node or Goal
creation. Missing validation, invalid adapters and outer-controller ownership
refuse before creating a Goal. Missing task/checker executables can be corrected
and retried; after successful validation, removing project-local executables
does not prevent effect-free replay of the original Turn.

File and SQLite role-task fixtures reject an unbounded timeout and a checker
inside the worker's writable directory. The fake Codex Controller and Worker
then produce an independently checked file; journal addressing preserves the
original Controller, rejects a Worker-session match, and retains one settlement
through replay. Changing the original start request is refused. These are
synthetic role sessions, not real-model continuity evidence.

All 6,201 installed payload hashes match before and after; 61 observed installed
CLI calls check loaded-module origin. The environment still contains only Core
and packaging. External pytest supplies test helpers.
The run keeps at least 3,098,402,816 bytes free under the 2 GiB floor. No product
source or original assertions change. This extends selected V2/V3 first-use
and recovery evidence; complete host adoption, V4/V6 and RFC acceptance remain
separate.

## Installed OAR bridge and archive recovery

The same production-only Core additionally passes 13 bridge lifecycle and
SQLite archive cases. The driver copies 11 original test functions with
AST-equivalent bodies and decorators into an isolated harness; external pytest
supplies only test dependencies. All 11 loaded product modules and 14 observed
daemon launches resolve from the installation. No checkout runtime or optional
companion supplies the bridge.

The cases cover streaming, one daemon under concurrent startup, private-locator
refusal, deadline/abort fencing, and a stale timed-out reader leaving another
client's newer Turn running. Loss of the Workbench owner socket releases only
its session; an ordinary session survives its launcher process exiting.
Status-only reads do not start a replacement host. Real process termination and
SQLite trigger failures preserve known archive-gap metadata across writer
loss, close the lost session on cold readback and leave a live peer usable.

The original fake Codex fixture and installed-session assertions separately
pass the packaged OAR adapter's health/open/prompt/close/shutdown roundtrip.
Its first attempt stopped before bridge startup because the local driver used
a symlink spelling of the environment path in a lexical containment assertion.
Using the same environment's canonical executable path passes without changing
the original assertions; both results are retained. The source wheel build and
offline-rebuild portions of that test are not included in this qualification.

After both runs, all 6,201 payload hashes match, the environment still contains
only Core and packaging, and retained fixture locators identify no live bridge
process. Successful stages keep at least 3,029,508,096 bytes free under the
2 GiB floor. Hosts are scripted or fake Codex; Python, the packaged Node bridge,
process termination and SQLite are real. This qualifies installed transport
and archive boundaries, not real-model Session continuity, managed task
settlement, rendered Workbench adoption or complete V4/V6.

## Installed browser provenance and first-Goal rendering

The six live browser launchers previously selected an installed interpreter but
forced checkout imports through PYTHONPATH; their auxiliary Todo CLI calls had
the same gap. [PR #11671](https://github.com/loopx-project/loopx/pull/11671),
at `0388911a5c`, reuses the existing isolated Python command
owner for both scripts and CLI calls. A negative case reproduces checkout
borrowing before the fix. The candidate passes 18 provenance/HTTP cases,
including source and missing-install cases for each launcher, plus five Python
interpreter-discovery checks. Two unrelated research-history tests were excluded.

A fresh production-only Core + Workspace environment contains only those two
distributions and packaging. Deep installation/dependency checks and all 6,349
payload hashes pass. Core is the final composition `bb6824afc384`; Workspace is
from `ba4c68489d89`, whose Workspace payload and build inputs are unchanged in
the final composition. This preserves their distinct artifact origins.

Using that installation, real local Chrome runs the existing scenario assertions.
First-Goal creation and Goal-draft confirmation/recovery pass: desktop/narrow
rendering, one Goal, lost-response readback, original-operation retry, and no
Goal writes with an unavailable Agent. Stub first-Turn failure stays visible.
The inspected captures and raw results remain local. Models and conversation
responses are synthetic; this is browser evidence, not native WebView or
real-model continuity.

The same run has **two passed and four failed** scenarios. Runtime readiness,
suggestions, since-you-looked and notifications stop while their shared Chat
action fixture imports `loopx.control_plane.testing`, which is intentionally
absent from the split installation. These are fixture-startup failures, not
passed installed journeys. Removing checkout borrowing exposes this next gap;
repair the fixture at its test owner without adding testing machinery to Core.
The four journeys' auxiliary CLI changes remain without installed end-to-end
acceptance. The rendering stage keeps at least 2,627,067,904 bytes free under
the 2 GiB floor. No product wheel, model execution, merge or release changes.

## Installed browser fixture repair

The follow-up to [PR #11671](https://github.com/loopx-project/loopx/pull/11671),
`942d5ed371`, repairs the four fixture-startup failures recorded above. The Chat
action smoke now explicitly loads the existing source canary helper without
changing the selected package search path. Four absolute imports let that
helper call the installed product. Its backup, prepare-import, apply-import
and canonical Todo readback assertions remain unchanged; testing machinery is
still absent from Core. No product wheel or dependency changes.

A new negative case reproduces the prior search-path mutation. The final
focused run passes 25 cases: 19 provenance/HTTP cases and six canary fixture
transport/environment cases, including File and SQLite. The original source
Chat action smoke, strict control-plane TypeScript typecheck, Ruff and the
quick canary premerge gate pass. This is not a standard/deep premerge result.
Two unrelated research-history cases and other unrelated transport cases are
outside the selected test run.

An independent installed fixture run executes the real saved-plan import and
readback. All 736 loaded product modules resolve within the installation; an
execution audit rejects checkout product code except the explicitly loaded
source canary helper. The fixture preserves the caller's package search path.
All 6,349 installed Core/Workspace payload hashes remain unchanged after the
browser runs.

The same real Chrome driver replays only the four previously failed scenarios,
which now pass their original assertions: runtime readiness/recheck, optional
user actions versus decision suggestions, since-you-looked changes, and
notification deduplication/opening. Desktop and narrow runtime-readiness captures
were inspected locally. The two first-Goal/Goal-draft successes above retain
their earlier tested revision; this follow-up does not alter those scenarios
or their backend. The initial four failures remain historical evidence.

The rendering replay keeps at least 2,310,217,728 bytes free under the 2 GiB
floor. Model hosts and conversation responses remain synthetic; the installed
backend, CLI, Node and Chrome are real; the default dependency closure is unchanged.

## Additional installed callers and optional Research

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) at `554d11c8fa`
removes forced checkout imports from six more existing callers, including
inline Python and auxiliary CLI calls. The task-creation negative case fails
before the fix; the final provenance/HTTP run passes 23 cases. The standard
local premerge gate passes seven selected catalog checks, eight risk-profile
checks, direct checks and the public boundary. The 16-file diff exceeds the
suggested fast-lane size and uses ordinary review; no new product owner or
module is added. Other direct Python launchers remain outside this qualification.

On the unchanged Core + Workspace installation, five original Chrome scenarios
pass: task creation preserves the draft after refused apply, reuses its preview
and reads exactly one default-priority task through the installed CLI; bound
user actions reject the wrong actor and recover completion/cancellation; missing
Agents and unmapped remote workspaces cannot create a Goal; PR-review settings
retain revision/inheritance semantics; image sends preserve bytes, prior-card
ordering and rejected drafts on desktop and narrow layouts. Scenario assertions
remain unchanged, and the inspected captures stay local.

External-evidence readback fails explicitly when optional Research is absent.
A separate Core + Workspace + Research installation then passes its original
desktop/narrow/reload assertions. Core remains from `bb6824afc384`; Research and
Workspace come from `ba4c68489d89`, with unchanged companion payload/build inputs
through the final composition. All 6,382 payload hashes match. Removing only
Research makes its runtime unavailable again; dependency/deep-doctor checks,
Workspace imports and all 6,349 remaining payload hashes still pass. The original
Core + Workspace environment is not modified to supply Research.

Successful rendering stages retain at least 2,445,414,400 bytes free; Research
removal retains at least 2,412,056,576 bytes, under the same 2 GiB floor. This
uses synthetic hosts, conversation responses and external-source receipts;
backend, CLI, Node, filesystem and Chrome are real. Prior scenarios retain their
own tested revisions.

## Installed Goal recovery and blocked-reason readback

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) at `1b753c91a5`
extends the same package-origin boundary to Goal acceptance recovery and blocked
reason readback. Avoiding forced `PYTHONPATH` alone was insufficient: ordinary
`-c`/`-m` children could still import the checkout through their working directory.
The blocked fixture now passes the existing isolated CLI plan into its child;
Goal setup explicitly loads the existing canary and canonical-authority test
helpers and reuses the in-process CLI entrypoint helper. Auxiliary readback and
cleanup also select their package explicitly. No testing package, optional
capability, product owner or new dependency moves into Core.

The provenance/HTTP suite passes 27 cases, including source/missing-install
startup for nine actual script callers and matching parent/child package origins
for blocked readback. Two unrelated research-history cases remain excluded.
On the unchanged Core + Workspace wheels, the original Goal recovery assertions
pass against real SQLite/HTTP/CLI and packaged Chrome rendering: committed write
with a lost reply, failed reconciliation, same-operation replay without duplicate
requirements, concurrent native refinement with explicit rebase, stale-basis
refusal, imported check configuration, lifetime reset and remote same-id isolation.
The 390px and keyboard assertions pass. A local driver changes only launcher/path
selection to use installed Chrome; it retains the original scenario assertions.
An execution audit observes 802 installed product Python files and rejects
checkout product execution, except the explicitly loaded source canary helper.

The original blocked-reason scenario passes on a real File authority in Chinese
and English, desktop and mobile: changed causes, missing optional reason, cycle
repair, blocked-to-open transition, completion/archive history and zero UI writes.
Inspected narrow captures preserve the recovery draft and make the blocker visible.
All 6,349 Core/Workspace payload hashes remain unchanged. The successful browser
stages retain at least 2,389,676,032 bytes free under the unchanged 2 GiB floor.
An initial local audit-driver syntax error prevented startup; it is retained as
a driver failure, followed by a successful corrected run and a successful replay
after fixture import cleanup. Ruff and final-head standard premerge pass: seven
catalog checks, eight risk checks, direct checks and public-boundary scan. The
cumulative 19-file diff uses ordinary review.

Transport failures and source/lifetime projections above are synthetic.

## Installed task editing and managed Session continuity

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) at `f549329a84`
repairs two further existing launchers. Task editing now uses the shared isolated
script/CLI commands; the managed Session fixture explicitly loads its canonical
test helper. The reused Chat runtime smoke adds checkout search paths only for
its direct, non-isolated source entry, never when loaded as a fixture. Its path
mutation reproduces in a negative test before the fix. No runtime policy, product
dependency or scenario assertion changes.

The final provenance/HTTP suite passes 30 cases, including ten actual script
callers and both Chat fixture search-path checks; two unrelated research-history
cases remain excluded. The original standalone source Chat runtime smoke passes,
including durable resume, idempotency and interruption with its synthetic host.
Ruff and changed JavaScript syntax checks pass. The cumulative code diff spans
23 files and uses ordinary review. Final-head standard premerge passed its direct
checks, compilation and two catalog checks before the unchanged 2 GiB floor
stopped the run. After reclaiming verified task-owned disposable environments,
only the five outstanding catalog checks, eight risk checks and public-boundary
scan were rerun. All 14 passed across targeted runs; the boundary ran separately
after a local remainder-driver argument error. Preserve those failures rather
than claiming one successful aggregate premerge run.

The unchanged Core + Workspace installation passes two original Chrome journeys:

- Task inspection preserves the complete original request, evidence and notes;
  stale, failed and late reads remain explicit across desktop/390px navigation
  and focus return. Editing reaches the real File/HTTP/typed writer: normalized
  Unicode limits, retained concurrent-conflict drafts, lost successful replies
  and unavailable journal recovery preserve the original operation. Readback
  does not issue another apply or start model work. Navigation/status fixtures
  are synthetic; the write and independent CLI readback are real.
- Managed Sessions use real SQLite/Core/Chat and a local synthetic protocol
  peer. Exact Session discovery, original-thread continuation, per-Session drafts,
  late-snapshot isolation, registration revocation, queue input editing,
  one active observer, external-Turn recovery and exact interruption pass.
  Browsing creates no model turn; scripted continuation uses the original native
  thread. This is synthetic host protocol continuity, not real-model continuity.

An execution audit observes 901 installed product Python files and rejects
checkout product execution except the explicitly loaded canary test helper.
All 6,349 Core/Workspace payload hashes remain unchanged. Narrow task and Session
captures were inspected locally. Browser stages retain at least 2,303,815,680
bytes free under the unchanged 2 GiB floor. The first task run failed because the
local audit wrapper lost `execFile`'s promisified result shape; preserving that
shape and rerunning only the failed task journey passes. The managed Session
success remains its original run, and the initial driver failure is retained.

## Installed configuration recovery and confirmation readback

These #11671 checkpoints reuse unchanged Core + Workspace: all 6,349 payload
hashes match, no checkout product code executes, and product dependencies,
authority and limits stay unchanged. Each row retains its own tested revision.

| Revision | Provenance/HTTP tests | Installed Python files observed | Change |
| --- | --- | --- | --- |
| `25c7f23fd3` | 34 passed; two unrelated research-history cases excluded | 766 | Backup and confirmation launchers reuse the origin owner. |
| `36ac9004c4` | Prior caller tests retain their revision | 738 | Correct the optional history expectation. |
| `7afdcba021` | 36 passed | 733 | Reuse the origin owner for Goal settings; restore final mobile viewport. |

At `25c7f23fd3`, bare source backup was wrongly treated as installed; confirmation
borrowed checkout via `PYTHONPATH`. Both failures reproduce before repair. The
34 cases cover eleven scripts and the inline backup backend. JavaScript/Ruff and
complete standard premerge pass: seven catalog, eight risk, direct and boundary
checks, no hold/bloat. The cumulative 25-file diff uses ordinary review and keeps
scenario assertions. Gate minimum free space is 2,430,996,480 bytes.

Original File/SQLite configuration journeys pass real HTTP/typed comparison,
complete digests at 390px, stale-candidate invalidation, corrupt input refusal
and isolated recovery. With original paths gone, one Todo, original provider
revision and cursor remain readable. Reload preserves captured measurements,
without re-verification, Goal registration or current-configuration changes.
Progressive-context default-on, saved opt-out/reload, refused apply and explicit
opt-in recovery pass. Confirmation covers canonical preparation, delivery,
confirmation, consumption, unknown-result reconciliation and expiry: neither
confirmation nor consumption means execution success; inspection writes nothing.
Both journeys cover desktop/narrow and English/Chinese. Channel/provider results
are synthetic, with no external card/executor. Provider captures are retained and
inspected. The shared page server first hit its unchanged 20-second startup limit
before any journey; after provenance tests ended, an identical retry passed all
three journeys. Cause remains unknown. Browser minimum free: 2,318,987,264 bytes.
The optional 20,001-history branch was unrun at this revision, then qualified below.

## Installed history above 20,000 commits

At `36ac9004c4`, real SQLite archives with 20,000/20,001 commits pass ordinary
backup and independent isolated CLI verification with complete history/exact cursor.
One-transaction fixture seeding uses owner codecs and a complete history audit.
The 20,000 archive-member limit is separate. The old browser assertion times out
waiting for refusal; its replacement passes HTTP/browser history, cursor, inactive
Goal, no execution authority/registration, prior historical readback and 390px
layout. Corruption/settings assertions remain; optional inputs are
`LOOPX_RECOVERY_HISTORY_ARCHIVE` / `LOOPX_RECOVERY_HISTORY_MANIFEST`.
Initial symlinked-destination refusal and a browser disk-floor stop remain recorded;
physical-path retry and task-owned temporary cleanup precede success. The 2 GiB
floor is unchanged throughout. Readable copies retain unknown capture consistency
and other state; none of these checkpoints qualifies activation or safe execution.

## Installed storage migration and settings scope

At `7afdcba021`, bare source startup fails before repair. Original File/SQLite cold
import passes unsettled-lease refusal, explicit outbox uncertainty, preserved
Markdown/outbox bytes, confirmation,
lost-response receipt recovery without reapply, fresh-context recovery and durable
dismissal. Scope tests make nine reads/zero writes: explicit target, reload,
missing/zero, foreign and late projections. Discovery/hostile responses are
synthetic; storage HTTP/typed owners are real. Fresh contexts had reset final
mobile captures to desktop; restored 390px/overflow checks pass both providers.
Original mislabeled captures remain recorded.

## Installed cadence, acceptance, history and report journeys

These #11671 slices reuse the isolated origin owner and existing typed owners;
Core/Workspace's 6,349 payloads stay unchanged. Test helpers load explicitly,
without distributing testing in Core. Real Chrome/HTTP/SQLite or File journeys
retain their original assertions; model transport, discovery, future monitor data and
injected faults are scripted. Scenario captures remain retained and inspected.

| Revision | Origin regression | Installed product Python files | Successful browser stage / minimum free |
| --- | --- | --- | --- |
| `8f775b26fa` | 42 passed; two research-history cases excluded; parent/child origin equality; two missing-install probes borrowed checkout before repair | 752; no checkout product execution | 45.274s / 2,296,127,488 bytes |
| `92b4f84da0` | Two focused cases pass; missing-install borrowing and absent testing import reproduced before repair | 763; explicit source canary helper separately allowed | 40.906s / 2,286,755,840 bytes |
| `2a14b33150` | Two focused cases pass; bare-source import failed before repair | 724; no checkout product execution | 28.727s / 2,236,796,928 bytes |
| `3c70f354dc` | Two focused cases pass; bare-source import failed before repair | 722 observed; no checkout product execution | 36.585s / 2,260,512,768 bytes |

Cadence duplicate submit commits once; explicit reductions, inheritance/peer
isolation, stale CAS refusal, refresh after unverified readback and owner waiting
timestamps pass. App timers stay unchanged. Monitor CLI→HTTP→drawer reads exact
responsibility, interval/UTC/expiry and unknown missing fields with zero schedule
writes in both languages/viewports. No collector or scheduler executes.

Independent acceptance preserves prepare-without-execution, one adoption/check,
exact source/input/output witness export, stale-output invalidation without execution,
checker failure/recovery, invalid configuration refusal and removal. Desktop/390px,
keyboard and reduced motion pass. The smoke opens the existing collapsed evidence
panel before export and jointly awaits click/response failures. Initial startup
timeout, hidden-button failure and diagnostic port collision remain recorded;
a startup-only diagnostic stopped at 50 seconds. The checker reads real files.

Retained history searches and paginates all 85 SQLite records, ignores late search
responses, preserves rows/query through 503 recovery, and serves cached pages while
another Goal's read is held. Remote saved-query/owner changes only filter their loaded
snapshot: no local history request, state mutation, apply or model Turn. Desktop/390px
captures were inspected. Initial shared-server startup hit the unchanged 20-second
limit; the original journey then passed with diagnostic tracing. A separate 7.173s
startup sampled installed runtime-fingerprint path resolution at 5s; this identifies
work in progress, not the cause of the earlier timeout. Subsequent installed
profiles measure 6,349 distinct file hashes (no duplicates): three unprofiled calls
range 4.006–6.041s with identical fingerprints. Hash/open dominates; path resolution
is 0.610s of the 6.914s profiled call. No integrity/cache change is justified.
All stages retain the 2 GiB floor.

Report download reuses the same isolated launcher. Original SQLite/HTTP/browser
assertions pass exact bytes/hash/name, catalog-before-body reads, keyboard/repeated
and 390px downloads, Blob failure recovery, source withdrawal/restoration and Goal
isolation, with unchanged authority and zero POST/apply/model Turns. Inputs are
synthetic; installed CLI completion and independent checks are real. The first
origin test stopped at the 2 GiB floor; its bounded retry preserves the pre-fix failure.

## Remaining acceptance

R1/R2/M3, the original V1–V10 scope, complete D2/D5 closure, whole-task costs
and TypeScript transaction payoff remain separately qualified. Live research quality,
real-provider behavior and public package resolution also remain unqualified. Real-model
Session continuity, full App/IM correction/pause/resume/return journeys and
public split prerelease installation remain open. The prior cold source-install
timeout remains a failed historical result; the later source-archive retry
qualifies only its explicitly named installation path. The bounded Core
dependency install and earlier offline installations retain their own scopes.
No active Goal, real model, native WebView, merge, release, new default or
normative acceptance change is qualified. Historical heads retain their own scope.
