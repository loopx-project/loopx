# LoopX for DeepSeek Harness

`dsh-loopx-plugin` is one independently versioned DSH package with four
cooperating surfaces (three Loader rows and one Client panel):

- the init row automatically installs or upgrades the LoopX CLI, installs the
  packaged workflow skills into `$DSH_AGENTS_HOME/skills` (default
  `~/.agents/skills`), and verifies the DSH-native `loopx` entry before DSH
  finishes loading it. `/loopx-init` remains the explicit repair command.
- a passive same-session Driver becomes eligible only after the exact current
  Session successfully invokes the exact `loopx` skill. It then asks LoopX
  whether another turn may run and queues the authoritative heartbeat task
  into that live DSH Agent.
- the package-root Host registers GoalBar at the authenticated
  `/api/loopx.goalbar` route required by DSH 0.1.5. Its web Client adds a compact
  GoalBar between DSH's native GoalBar and Queue dock rows, visible only for one
  exact live `(goalId, loopxAgentId)` binding.
- the web Client also adds one global sidebar entry, **LoopX**, whose central
  panel embeds the already-running personal workspace from
  `loopx dashboard` on loopback. The panel is presentation only: it starts no
  service, reads no LoopX state itself, and renders a recovery notice plus
  retry when that loopback service is absent.

Installing the plugin and starting DSH load and prepare these capabilities;
neither creates a binding nor activates the Driver. The GoalBar
does one bounded read when a browser row mounts, then watches exact-Session
`step/end` and `turn/end` boundaries. It rereads LoopX only when the opaque
revision of the authoritative binding or active Goal state changes; a watch
lease also detects changes written outside that Session. DSH Agent-status
events update an existing row without a LoopX business read. Until one exact
Session contains valid typed `loopx` invocation evidence, its Driver makes no
LoopX CLI, binding, quota, or heartbeat call, creates no timer, and queues no
followup.

The package does not expose LoopX model tools, a binding sidecar, or its own
Goal/Todo state. Models use the installed LoopX skills and call the LoopX CLI
directly. LoopX remains the only authority for Goal, Agent, Todo, quota,
activation, and durable thread-binding data. The GoalBar protocol and its
deferred atomicity limit are specified in the versioned
[DSH native LoopX design](../../docs/plans/2026-08-20-dsh-native-skill-driver.md).

## Install

Requirements are stable Node.js 24.21.0+ (excluding prereleases), `pnpm`,
Python 3.11+ with `pip`, and network access for the first DSH start when no
compatible LoopX CLI is already installed. LoopX itself is deliberately not a
prerequisite. The initializer
honors an explicit `PYTHON_BIN`; otherwise it tries `python3`, then discovers
`python3.<minor>` executables on the supplied `PATH` in descending numeric
order, then tries the bare name `python`. The last name is what a python.org
Windows install registers, so it keeps that host reachable when `python3` is
absent or is the `WindowsApps` App Execution Alias that never starts Python.
Unlike the versioned names it is not a `PATH` scan result; it is resolved when
the candidate runs. Installation still checks the Python version and pip;
reopening the managed runtime uses the same discovery and validates the LoopX
CLI. No hard-coded minor-version list is maintained. When selecting Python for
installation, an invalid explicit interpreter fails instead of falling back.
Managed-runtime readback keeps the existing CLI fallback behavior. If the
plugin must install or upgrade LoopX, it writes an isolated
copy under `$DSH_AGENTS_HOME/runtime/dsh-loopx-plugin` (default
`~/.agents/runtime/dsh-loopx-plugin`) and never mutates the system Python
environment. This works with externally managed Python distributions that
enforce PEP 668; the plugin does not use `--break-system-packages`.
The `0.1.1-beta.9` package retains the Core floor of LoopX 2.4.0
(`loopx>=2.4.0`) for the original-Turn `quota receipt` reader. LoopX 2.3.0
does not provide that command.
Bootstrap, Driver and GoalBar use the same
version floor; an older global or managed CLI is upgraded or rejected before
business commands run. An explicit outdated `LOOPX_BIN` must be upgraded by its
owner. Older plugin releases retain their original CLI requirements.
The continuation driver follows LoopX's context delivery setting.
When the guard returns a capture reference, the driver reads the
admission fields from that same capture.
The Driver uses Core's `--cli-bin` to keep thin heartbeat and quota settlement
commands on the same LoopX installation as admission. The resolver normalizes
relative `PATH` entries at discovery. On POSIX, the plugin-managed runtime
provides a launcher that runs the selected Python interpreter and managed
script by absolute path. If the plugin cannot bind a launcher (including on
Windows), or uses the `python -m loopx.cli` fallback, the Driver logs
`cli_route_unpinned` and Core renders bare `loopx` commands. Set `LOOPX_BIN`
to an absolute LoopX executable to pin those sessions.

After the beta.9 GitHub release lists its tarball, install the pinned
`0.1.1-beta.9` asset into the web profile. If the asset is not yet listed,
keep your installed version or use the source-build instructions below:

```bash
dsh plugin --profile web add \
  "https://github.com/loopx-project/loopx/releases/download/dsh-loopx-plugin-v0.1.1-beta.9/dsh-loopx-plugin-0.1.1-beta.9.tgz"
```

The `0.1.1-beta.9` package requires `loopx>=2.4.0`. The qualified DSH versions
are `0.3.0-rc.4`, `0.2.2-rc.3`, `0.2.2-rc.1`, `0.2.1-rc.2`, `0.2.1-rc.1`,
`0.2.0-rc.2`, `0.1.7-rc.2`, and `0.1.5`. The development host pins
Cordis 4.2.1 and, for DSH 0.3, React 19.3 and `@deepseek-ai/dsh-session-store`.
The exported legacy RPC registration remains available to explicit
callers, but plugin startup always uses the shared API. Its frozen development
host uses MCP client 2.3.0 and SDK 1.32.0 to address
[GHSA-6prh-2h8m-c8cw](https://github.com/advisories/GHSA-6prh-2h8m-c8cw).
These dependency overrides do not patch an independently installed DSH binary;
that host's owner must update its affected MCP dependencies separately.

For a compatible DSH source build, use:

```bash
cd packages/dsh-loopx-plugin
./install.sh
```

Start DSH on loopback (port `0` asks the OS for a free port) and open the
printed URL. The plugin finishes its idempotent LoopX CLI and skill bootstrap
before DSH publishes the Web URL through its native Loader readiness boundary.
The plugin gates only LoopX's Host and Driver on `loopxBootstrap`,
so disabling or uninstalling it keeps the shared Web server and runtime alive
(see the earlier published `0.1.1-beta.6` limitation under automatic
initialization):

```bash
dsh --profile web --port 0
```

Use `/loopx <task>` immediately. If automatic initialization reports a safe
failure in the DSH log, fix the named Python or package-manager problem and run
`/loopx-init` once to retry; normal installation does not require that command.

Installation is the GoalBar opt-in: there is no separate remote endpoint or
per-session grant. A row remains hidden until the exact DSH Session has one
unique LoopX binding. After invoking the installed `loopx` skill for that
Session, run the minimum authority readback inside that Session's DSH shell
(or replace `$DSH_SESSION_ID` with the exact Session id):

```bash
loopx --registry .loopx/registry.json --format json \
  resolve-agent-thread \
  --host-surface deepseek-harness-native \
  --thread-id "$DSH_SESSION_ID"
```

`status=bound` with one exact pair admits the row; missing or ambiguous results
fail closed and render nothing. `Start` resumes a stopped Goal and asks the
Driver to evaluate only when that exact live Session already contains typed
`loopx` skill activation evidence. It never activates an inactive Session.
`Pause` stops the Goal and retires only future queued/scheduled continuation;
it does not abort a claimed or running turn.

To start DSH from a terminal with this machine's stored LoopX provider
credential without placing the value in argv, shell history, or output:

```bash
loopx dsh-launch web
```

The launcher uses `DSH_HOME` when set, otherwise
`~/.local/state/loopx/dsh-home`. Ordinary DSH installation defaults to `~/.dsh`;
launching the isolated home does not reuse that home's installed plugins. To
reuse an ordinary installation, select its actual home explicitly:

```bash
loopx dsh-launch --dsh-home "${DSH_HOME:-$HOME/.dsh}" web
```

For a new isolated source installation, use the same home and package-local
host for installation, readback, launch, and removal:

```bash
cd packages/dsh-loopx-plugin
export DSH_HOME="$HOME/.local/state/loopx/dsh-home"
./install.sh
export DSH_BIN="$PWD/node_modules/.bin/dsh"
"$DSH_BIN" --profile web --dump-config
loopx dsh-launch --dsh-bin "$DSH_BIN" web
# When removing this installation:
"$DSH_BIN" plugin --profile web remove dsh-loopx-plugin
```

Use `--dsh-home <path>` to select profile and Session state,
`--dsh-agents-home <path>` to isolate installed skills, and `--dsh-bin <path>`
when `dsh` is not on `PATH`. Arguments after `--` are passed to DSH unchanged.
The launcher resolves the same write-only machine credential used by the
managed executor, then replaces itself with DSH so the credential exists only
in the child process environment.

Maintainers can validate the built and packed surfaces with:

```bash
pnpm build
pnpm smoke:mcp-transport
pnpm smoke:artifact
pnpm smoke:profile
pnpm smoke:runtime
pnpm smoke:docker
```

The runtime smoke creates an isolated temporary DSH profile. Its real web
process proves profile composition, automatic initialization before readiness,
immediate skill-catalog visibility, boot-manifest discovery, bundle serving,
Client materialization, and the loopback Connection fence. A
live-disable probe withdraws the bootstrap provider and all package rows while
checking that DSH stays available and LoopX's route retires; a fresh process
also boots with the whole package disabled. Separately, a
packed supported-DSH Context, Connection, and WebServer with a live Host Session fixture
cover same-turn binding discovery, lease-time source reconciliation,
status-only updates, pending-watch cancellation, successful actions, and
handler disposal through the real HTTP carrier. The served Client is then
applied in DSH's real ClientModuleSystem with a VM document harness; that layer
covers slot order and coexistence, Session injection, and ordinary-unload/HMR
style cleanup, but it is not a browser-mounted React interaction. These layers
do not replace the owner-reviewed packed-browser gate: that separate manual
layer mounts the served Client at a real DSH URL and exercises Client-to-carrier
Start/Pause. Focused Client tests cover Session-generation replacement and old
request cancellation without duplicating that matrix in the packed smoke.
The Docker smoke packs the current plugin and builds the current LoopX
release-candidate wheel, then starts both in a clean Debian container with the
DSH 0.1.5-rc.2 release candidate. It proves PEP 668-compatible private installation,
the managed launcher, startup readiness, installed `loopx` skill files, launch-
token authentication, and an authenticated GoalBar read through DSH's shared
API carrier. It requires Docker, `uv`, and network access for base images and
never opens a browser or configures a model provider.

## Maintainer release and marketplace handoff

A DSH plugin release needs an immutable prebuilt GitHub asset and a qualified
install channel in each marketplace named in its closeout. The
[`awesome-dsh-plugin`](https://github.com/awesome-dsh-plugin/awesome-dsh-plugin)
directory and [DSH Plugin Hub](https://github.com/dshplugin/dsh-plugin-hub)
have distinct published catalogs. Current Hub releases read
`https://api.dsh-plugin.org/plugins.en.json` and `plugins.zh.json`; updating
the awesome directory does not update those consumers. Marketplace maintainers
retain authority over their own catalogs.

Pinned GitHub release installation does not require publishing LoopX on npm.
Release-URL installed-state matching shipped in
[Hub 1.5.0](https://github.com/dshplugin/dsh-plugin-hub/releases/tag/v1.5.0).
Qualification must read the actual marketplace's catalog back, select the
pinned package, install it, recognize the installed row, update it and remove
it successfully. The optional npm channel retains its separate account and
trusted-publisher requirements.

For every DSH plugin release:

1. Update the package version and this README's pinned install URL. Run the
   typecheck, tests, and the built, packed, runtime, profile, and Docker smokes
   listed above, plus `pnpm smoke:registry --tarball <packed-package.tgz>`.
   The registry smoke serves the real packed bytes on loopback and invokes
   DSH's unversioned package-name installer; it publishes nothing. CI repeats
   this installation and removal on Linux and Windows.
   Qualification uses pnpm 10.33.0; use that version for reproducible source
   and isolated-registry checks.
2. Prepare complete bilingual GitHub release notes. Run
   `examples/release/release-readiness-doc-smoke.py` with one `--surface` for
   every optional capability changed by the release.
3. Merge the exact reviewed commit, pack from that immutable tag target, and
   publish both the version tag and `dsh-loopx-plugin-<version>.tgz` asset.
4. Read the remote release body back and rerun the release-readiness smoke.
   Download the remote asset and verify that its SHA-256 matches the local
   package before advertising it. For the npm channel, publish that **same
   tarball**, including its compiled Host, Client, Driver and initializer:

   ```bash
   npm whoami
   npm publish ./dsh-loopx-plugin-VERSION.tgz --access public --tag latest
   node scripts/verify-distribution.mjs --tarball ./dsh-loopx-plugin-VERSION.tgz
   ```

   `latest` intentionally names the qualified plugin candidate, because the
   marketplace installs its unversioned npm name. Do not substitute a
   beta-only tag or publish the monorepo root. The readback checks metadata,
   tag, downloaded bytes and the repository search used by DSH Hub. A missing
   package, wrong artifact or search-index delay fails verification; publishing
   alone does not complete marketplace recovery. npm account authentication
   or configured trusted publishing belongs to the release operator.

   For token-free CI publication, configure the package's npm Trusted Publisher
   on `https://www.npmjs.com/package/dsh-loopx-plugin/access` with provider
   `GitHub Actions`, organization `loopx-project`, repository `loopx`, workflow
   filename `dsh-plugin-publish.yml`, blank `Environment name`, and **`Allow npm publish`**
   checked (default stage-only mode rejects direct `npm publish`).
   Because npm rejects Trusted Publisher creation before a package exists (`HTTP
   404` catch-22), enable `auth-and-writes` 2FA on the npm account first, run a
   one-time web-auth `npm publish <release-tgz> --access public --tag latest
   --ignore-scripts` against the exact GitHub Release tarball, then immediately
   `npm logout` before binding Trusted Publishing. Dispatch **Publish
   DSH Plugin to npm** on the existing published plugin tag or on `main`, using
   that same tag for the `release_tag` input. Dispatching from `main` still
   checks out `refs/tags/<release_tag>` (while refreshing
   `scripts/verify-distribution.mjs` from `origin/main` when present) so the
   artifact commit and npm provenance stay pinned to the immutable tag.
   The workflow requires a merged tag, consumes its GitHub asset without
   rebuilding, and verifies npm bytes and discovery. It neither creates a
   GitHub release nor replaces npm account ownership or the release guide gate.
5. For the awesome directory, in a clean fork branch of `awesome-dsh-plugin`, update only
   `data/plugins/loopx-project__loopx--packages-dsh-loopx-plugin.yml` to the new
   immutable asset URL. Confirm the URL resolves, then run
   `node scripts/generate-readme.mjs --check` and `git diff --check`.
6. Open the upstream directory pull request and link it from the release
   closeout. Separately verify the installed Hub's catalog source at the
   released Hub revision. Read both language feeds and the website's install
   command; for the LoopX row, check the `ic` and `igc` targets against the
   immutable release URL. Route stale Hub metadata to its existing
   [data-correction issue channel](https://github.com/dshplugin/dsh-plugin-hub/issues).
   Keep that marketplace's adoption open until its actual consumer resolves
   and installs the released package. A merged directory PR, another catalog's
   listing, or an upgraded Hub cannot establish that postcondition.

## Shadow observer (default off)

`src/observer.ts`, exported as `dsh-loopx-plugin/observer`, is the
`dsh-session-events` provider for the LoopX
[Reliability Diagnostics](../../loopx/capabilities/reliability_diagnostics/README.md)
capability: an L1 shadow observer that consumes read-only harness events and
appends compact, public-safe envelopes plus an observer stats record to
`<loopx-runtime-root>/reliability_diagnostics/by-goal/<sha256>.ndjson`, where
`sha256` is the lowercase digest of the exact UTF-8 Goal id. Upgrade the CLI and
plugin together. An existing legacy filename blocks flushes with
`LegacyDiagnosticLedgerError` until the
[offline upgrade](../../loopx/capabilities/reliability_diagnostics/docs/local-retention-v0.md#upgrading-a-legacy-ledger-offline)
preserves its history; readback never silently migrates it. It is a
separate Cordis row and bundle from the Driver, with no Driver or Agent
injection and no shared send path. It never calls `agent.send`, touches the
inbox, invokes the LoopX CLI, schedules, retries, stops, or resumes anything.
Every hook body and every flush is isolated, so an observer failure is counted
into the receipt instead of reaching DSH. This is module and hook isolation,
not an OS-process-isolation claim.

Before its first append, the producer applies the same recursive local-path,
credential-like value, and credential-field guard as the Python contract.
Unsafe event tokens or ids are counted as `public_safety_violation` and never
reach ledger bytes; CLI ingest independently re-validates persisted records.

It is off unless one exact goal, DSH session, and complete run identity are
declared before DSH starts:

```bash
export LOOPX_DSH_SHADOW_OBSERVER_GOAL_ID=<goal-id>
export LOOPX_DSH_SHADOW_OBSERVER_SESSION_ID=<session-id>
export LOOPX_DSH_SHADOW_OBSERVER_RUN_IDENTITY_JSON='{"worker_id":"<worker>","model_id":"<model>","task_id":"<task>","environment_id":"<environment>","tools_id":"<tools>","budget_id":"<budget>","adapter_revision":"<adapter-revision>","observer_revision":"<observer-revision>"}'
# optional: LOOPX_DSH_SHADOW_OBSERVER_LEDGER_DIR, LOOPX_DSH_SHADOW_OBSERVER_BUFFER_BOUND (default 256)
loopx reliability-diagnostics receipt --goal-id <goal-id> --format json
loopx reliability-diagnostics status  --goal-id <goal-id> --format json
```

Unless all required variables are valid, the independent observer row
registers no hook and writes no file. When enabled, it consumes only
`session/created`, `session/event`, and `session/disposed`; it skips the retired
token-level `assistant/chunk` rows older logs still replay, and records tool
names, turn and step numbers, typed end reasons, and ids only, never arguments,
outputs, prompts, or paths. Events for
any session other than the exact configured session are rejected as
`identity_invalid`. The stats record pins worker/model/task/environment/tools/
budget plus adapter and observer revisions, declares source coverage, and
proves count conservation. Sequence gaps, bounded-buffer drops, flush attempts,
declared clock uncertainty, and the empty outbound and influence fields make
the run's admissibility auditable from the receipt.

This is an experimental adapter implementing the RFC's P0 prototype
components. It does not establish the RFC's P0 exit: C0 fidelity, a qualifying
C1 run, and measured observer overhead remain separate evidence gates.

## Optional native operation context (SDK prerequisite)

The independently loaded `dsh-loopx-plugin/native-operation-context` subpath
registers one read-only model tool, `loopx_operation_context`. It is absent from
the default plugin tree and `cordis.patch.yml`; installing the package does not
activate it. An explicit SDK Loader patch can load the built module:

```yaml
- insert:
    - id: loopx-native-operation-context
      name: file:///absolute/path/to/dsh-loopx-plugin/lib/native-operation-context.js
```

The tool accepts `{}` only. It derives the calling live session and open Turn
from DSH's agent and session-projection services; caller-supplied identities,
closed Turns, cancelled calls and disposed or shadowed tool registrations fail.
Only provider, model and reasoning-effort options are returned. Other agent
options, including credentials, are excluded. Profile options are observations,
not HTTP wire attestation; `wire_profile_verified` and `execution_allowed` are
always `false`. This module creates no Core actor, grant, binding, approval or
account access, and consumes no approval.

The initial runtime qualification uses the Python SDK and bundled DSH
`0.1.5rc1`: a real native tool call returned the matching SDK session and open
Turn. This does not qualify other DSH versions or the complete managed operation
journey. From a source checkout, build and verify registration using an
interpreter with the selected `deepseek-harness` SDK installed:

```bash
pnpm --dir packages/dsh-loopx-plugin build
"$SDK_PYTHON" packages/dsh-loopx-plugin/smoke/dsh-native-context-sdk-smoke.py \
  --module packages/dsh-loopx-plugin/lib/native-operation-context.js \
  --provider deepseek-official --model deepseek-flash
```

This smoke initializes the real SDK with an isolated temporary home and dummy
credentials, checks the runtime's schema registration, and makes zero model
requests. It does not execute a Turn or test financial operations. Remove the
explicit Loader row to disable the module, then restart the owning SDK runtime;
the default plugin tree remains unchanged. Existing active sessions must be
closed by their owner rather than treated as revoked by editing a patch file.

The read-only module alone delivers no frontend or Lark operation path.

## Optional owned SDK operation connection

`dsh-loopx-plugin/native-operation` is a separate, explicit Loader module for
the internal `OwnedDshOperationHost`. It registers `loopx_operation` with an
absolute, parent-owned Unix socket supplied by the host; it is absent from the
default exports and patch. Installing the package grants no execution access.

The host retains the original SDK stdio connection across separately admitted
Turns. Kernel peer PID, native session/Turn/call ID, exact native arguments and
the observed provider/model/effort must match before dispatch to the existing
Core operation handler. The existing Turn session file and typed operation
store own profile binding, revocation, approval, first consumption and outcome;
there is no second approval store or public actor/proof/consume endpoint.
Changing the module/package JS, model profile or session requires fresh
admission and approval. Transport loss never permits an automatic effect retry.

The real SDK/bundled runtime `0.1.5rc1` qualifies two Turns on one retained
connection with a scripted loopback provider: prepare, reject before approval,
fixture confirmation, inspect, one permitted consumption, rejected repeat and
canonical `not_executed` outcome. Synthetic confirmation is not human approval;
no venue/account effect or paid model call is involved. The read-only real-model
probe above and this integrated synthetic-provider test prove different stages.

SDK `0.1.5rc1` cannot reload persisted sessions (`session already exists`);
a new host still refuses that version's resume before runtime launch.
An isolated candidate uses Python SDK `0.2.1a3`, built with the official wheel
script from [upstream source `2fbf4359`](https://github.com/deepseek-ai/deepseek-harness/tree/2fbf4359b82fb94c03dcce0b831660d87f12ea5c),
and an explicit `runtime_bin` pointing to npm `@deepseek-ai/dsh@0.2.1-alpha.3`.
The SDK's public `resume_session` restores the same persisted identity without
sending input. The host pins SDK files, the executable/Node and complete npm
closure into the immutable profile; changes require fresh admission/approval.
File/SQLite tests close the first process, restore the original session and
repeat the operation sequence. Missing or unreadable history refuses without
a provider call, replacement binding or reusable failed client. This candidate
does not qualify the default plugin's peer range or a published Python release.

Public CLI/delegation activation, frontend/Lark original-card return and actual
financial execution remain unqualified. The public managed-operation preflight
remains Codex-only until those entry points are integrated. Disable by omitting this explicit
module and closing its owned host; do not interpret patch removal as revoking
an already running process.

## GoalBar authority and privacy boundary

The GoalBar carrier uses Connection's authenticated `/api/loopx.goalbar`
Fetch route. Explicit callers of the deprecated RPC registration can still
register `/loopx`; plugin startup does not select it automatically. Both pass
Connection's Host/Origin trust fence and browser authentication, and this
package adds no second credential of its own. The deployment's reachability
policy — loopback by default, or declared `trustedHosts` — decides which
browsers can reach the host at all; Phase 1 does not support LAN or remote
browsers. The browser supplies only its injected DSH Session id and, for an
action, the last validated Goal/Agent pair. The Host re-derives cwd and thread
identity from the live DSH Agent, freshly resolves the binding, and executes
only fixed LoopX argv.

The wire allowlist contains ids, activation, live Agent status, full-lane
counts, cursors, opaque source revisions, and fixed error codes. It excludes
Todo text, Goal objective, quota, evidence, CLI output, exception messages,
registry paths, credentials, and binding candidates. A source revision is only
a change token, not authorization or a compare-and-swap guard. Installing the
package grants no model tool authority, does not create or repair bindings, and
does not change LoopX core state by itself.

## Personal workspace panel

The web Client registers one global sidebar entry, **LoopX**, and the matching
central panel. The panel embeds the personal workspace served by
`loopx dashboard` at its default loopback address
(`http://127.0.0.1:8767/chat/`) in an iframe. Start the workspace first:

```bash
loopx dashboard          # default loopback address; opens the browser unless --no-open
```

The panel then shows the same workspace in DSH. It is navigation, not a second
control plane: the iframe loads LoopX's own UI and LoopX remains the authority
for Goals, Todos, quotas, and bindings. The iframe shares no state with the DSH
Session, and the plugin adds no LoopX model tool, credential, or registry read
for it.

When the loopback service is absent, the panel keeps the frame mounted, states
the recovery command, and offers **Retry**; starting `loopx dashboard` and
retrying recovers without reloading DSH. Removing or disabling the plugin
removes the sidebar entry and panel without changing LoopX state.

Current limitation: the address is the dashboard's default loopback address.
A workspace started with an explicit other `--port` is not discovered by the
panel; keep the default port, or open that URL in DSH's own browser panel.
Hosts that do not declare the global sidebar or keyed main slots (DSH releases
before the 0.2.1 line) keep the GoalBar and skills but show no panel: the
injection simply waits for a host that declares those slots.

## Automatic initialization and `/loopx-init` repair

When DSH loads the plugin, the init row runs the same typed initialization
routine and publishes the `loopxBootstrap` readiness service only after it
settles. DSH's native Loader wait keeps the printed URL behind initialization;
the service is a dependency only of LoopX's Host and Driver. A safe failure is
logged without raw subprocess output or local paths and leaves `/loopx-init`
registered for an explicit retry. Disabling the package leaves LoopX's
rows unavailable while DSH remains usable. Removing the package's
rows releases its routes without stopping the shared Web server or runtime.
Automatic startup does not create Agent followups or model calls.

Release `0.1.1-beta.7` ships this host-isolation repair. Earlier published
`0.1.1-beta.6` still added the shared Web dependency and could disconnect DSH
during hot uninstall, including with Hub 1.6.4. When removing `0.1.1-beta.6`,
close DSH, remove it with the native plugin CLI, then restart DSH.

The repair command has no arguments. Extra input returns a usage error before any
model work or CLI probe. A valid invocation queues a bounded start followup on
the exact receiving Agent, then probes the current LoopX installation. When the
CLI is missing or lacks the DSH-native skill contract, it runs exactly one
fixed-argv `pip install --upgrade --target <plugin-runtime> 'loopx>=2.4.0'`, writes a
small managed Python launcher beside that target, then uses that same
interpreter and launcher to install and read back the skills. Driver and
GoalBar resolve this same managed runtime, including after an explicit repair.
It never constructs a shell command, mutates the system Python environment,
edits a registry, or retries the install mutation.

Unless the command is cancelled, it queues a second bounded followup for the
typed success or failure result. These are ordinary Agent turns, so a valid,
uncancelled invocation normally adds two model calls; cancellation leaves only
the already queued start turn, while invalid input adds none. The prompts do
not authorize tools, commands, or another installation. Followup delivery is
best effort and is not retried. The native `CommandResult` rendered by the
command UI remains authoritative: a followup failure or model reply cannot
change the installation result or repeat its mutation.

On success, DSH's filesystem skill provider invalidates its catalog and loads
created or updated skills without a restart. Missing or unknown skill status
still fails initialization instead of being guessed as unchanged.

After initialization, invoke the `loopx` skill with the task text. The skill
uses the exact DSH-managed `$DSH_SESSION_ID`, passes
`--host-surface deepseek-harness-native`, and follows the typed commands
returned by LoopX. The historical external connector remains the distinct
`deepseek-harness` / `dsh` surface.

## Driver activation boundary

Activation is per Session, not per plugin, process, Agent, Goal, or project.
The Driver accepts only either of these durable typed Session facts:

- a `user/message` whose source is exactly `skill-invocation`, whose name is
  exactly `loopx`, and whose form is exactly `instructions`;
- a model `tool/call` named exactly `skill`, with JSON object arguments whose
  `name` is exactly `loopx`, paired by call id with a subsequent successful
  `tool/result`.

A skill catalog, ordinary prose, shell text, `/loopx-init`, plugin-authored
init or heartbeat messages, a failed, malformed, unmatched, or superseded
model call, and the presence of a CLI, registry, Goal, binding, or project file
do not activate the Driver. Recovery folds only the current Session's existing
typed event history in memory and performs no external probe. Replacing or
clearing a Session recomputes from the replacement history; activation never
inherits across that boundary and has no plugin-owned durable store.

Existing Sessions upgraded from an older plugin version remain inactive when
their retained history has no recognizable invocation evidence. Invoke the
installed `loopx` skill once in every Session that should continue
automatically. Activation records intent only: it does not create a binding,
select a Goal or Agent, spend quota, or grant tool authority. After activation,
the existing exact binding, fresh quota, scheduler/heartbeat, reservation, and
pre-step revalidation order remains authoritative.

## Driver retry boundary

DSH's LLM retry plugin owns provider-request retries. For CLI calls, this Driver
retries only safe fixed-argv LoopX reads and an idempotent `quota should-run`
receipt, at most twice beyond the first attempt. Every retry uses the same
`--turn-instance-id`. If a saved quota page loses its CLI response, retry
only that page with the same reference, selection and offset. This also
applies during pre-step revalidation. Typed authority denials, incompatible schemas,
cancellation, and human input are never retried.

On macOS and Linux, the plugin cancels commands in the process group it started
and waits for that group and its output pipes before retrying a timed-out read.
If cleanup cannot be confirmed, it stops the attempt. This does not guarantee
cleanup of a process that starts its own session, or of descendants on Windows.

GoalBar never retries a lifecycle write. If no result can be verified, refresh
to read the Goal's current state before trying the action again.

There is no cumulative eight-failure breaker or plugin-owned durable activation
state. The small
process-local activation projection is bound to one exact Session and is
reconstructed only from its typed event history. Exhausting the three attempts
stops that evaluation; it does not create a periodic error-retry loop. Only a
typed LoopX local-scheduler plan can schedule another wakeup. The Driver reads
cadence from `scheduler_hint.cold_path_detail.local_scheduler` with
`--include-detail scheduler`, caps the wait by `recheck_after_seconds` when
present, and enforces `unchanged_poll.limits.local_scheduler`. A changed
`reset_policy.reset_token` resets the unchanged-poll streak.

When Core's recovery allowance is exhausted, the GoalBar for that exact
Session shows **Prior turn needs recovery**. An owner can repair the original
Turn or pause and start the Goal to renew the existing allowance. The label
reflects the Driver's last verified quota decision and updates with the existing
GoalBar watch. In-flight activity and an explicit Pause keep their usual labels.

A normal DSH completion can also leave the original Turn awaiting required
Todo selection. For guarded Turns with that explicit requirement, the Driver
reads the exact receipt before scheduling another automatic Turn. If selection
is still owed, the Driver retries once with the original Turn identity. A second
completed attempt that still owes selection shows the recovery status and waits.
Pause and Start requests another attempt on the same Turn. A committed selection
lets the Driver follow the ordinary scheduling path. Interactive human messages
continue to use the native Session.

If DSH refuses the maintenance slot before admission starts, the Driver waits
for `Agent.whenIdle()` and re-requests evaluation for that same Session. This
wait uses no polling timer and is cancelled by Pause, human input, Session
replacement, or disposal. Failures after the admission callback starts do not
enter this maintenance-slot retry.

For an admitted automatic continuation, that exact turn id is also carried in
the LoopX-owned canonical heartbeat body and the typed DSH continuation source.
The source is attribution for reservation matching, not authority. Before work
enters a model step, the Driver replays the same receipt and the LoopX guard
returns the typed settlement plan for that exact id. Accountable work writes
back and spends through that plan's single deterministic effect identity; it
does not fall back to an unbound generic spend command. Human priority, Pause,
dispose, or a failed pre-step check before work begins does not fabricate a
writeback, spend, or void receipt.

The Driver resolves the current project registry with
`resolve-agent-thread`, requires one exact Goal/Agent match for the live DSH
session, and rechecks binding plus quota before and after downstream pre-step
listeners. A human message removes an unclaimed automatic reservation. A
mixed batch detected before downstream approval returns independent work to
the inbox. When the downstream decision already accepts independent user input,
the current step can enter with that input and its allowed companion messages.
The Driver removes its continuation and leaves already-queued messages in
their original inbox position.
DSH's built-in `runtime-context`, `time-context`, and `skill-catalog` producers
may share the step with that continuation, including after downstream listeners.
The source's `kind` identifies those producers; a plugin's snapshot or catalog
`form` alone does not make its message host-owned context.
If a downstream pre-step listener removes or rewrites the reserved continuation
and leaves no competing input, the Driver holds automatic admission until the
next human message or an explicit GoalBar Pause and Start. A rejected batch's
host context is restored only alongside independent input.
The Driver queues at most one Driver-owned followup per automatic admission.
Initialization messages use the distinct `dsh-loopx-plugin/init-command`
source and never satisfy a Driver reservation.

## Driver replacement boundary

Plugin-tree recomposition is not user disposal. When the host replaces the
plugin inside a live process — a watched module changed and the host evicts
and re-imports it, or a fiber restart reloads its config — a claimed or
admitted continuation Turn keeps its Session-owned execution and its single
settlement identity. The unloading Driver retires its own future work only:
timers, evaluations, and queued-but-unclaimed reservations. It does not
cancel the running Turn and does not block the replacement until idle. The
successor Driver re-attaches to the same live Agents, admits nothing while
the drained Turn still runs, and after the Turn settles and the Agent is idle
it evaluates freshly under new admission authority and a new receipt; the
drained Turn settles through its own already-admitted plan. A Turn that ends
aborted or at max-tokens after the successor attached still latches the
error pause through the same `turn/end` contract.

User disable or uninstall of the plugin, removal of its loader entry, and
host cascade disposal keep the original semantics: a claimed or admitted
running automatic Turn is cancelled and the disposal awaits idle. The two
cases are distinguished from the host's own disposal mechanics, not from a
typed reason: a restart keeps the fiber identity, and a module replacement
deletes the plugin runtime from the registry before disposing its fibers,
while user removal disposes the fiber first. Anything not identifiable as
replacement keeps the cancellation semantics, including older hosts.

The successor retains process-local cancellation ownership for the exact live
Agent and Session, including a second replacement followed by user removal.
An error pause survives replacement and is reconstructed from typed Session
history on reopen; only new human input or explicit Start releases it. A pending host-context message cannot release a rejected
continuation. Verified Core recovery decisions update the GoalBar even if the
subsequent heartbeat body read fails.

Start and Pause carry the fresh Core source fingerprint into the existing
lifecycle mutation. Core checks it again under its source lock. A delayed old
Pause cannot overwrite a newer Start, including when process cleanup was
unconfirmed. Snapshot revisions include the Session's safe admission category,
so a read in one page cannot acknowledge another page's stale watch anchor.

The Linux 0.1.5 regression host freezes the complete published rc.2 SDK
family and its Cordis dependencies. Pinning only the top-level CLI allows
caret ranges to mix rc.2 with rc.3 components, whose boot graph requests a
sandbox provider absent from the old CLI. The qualification keeps the native
sandbox configuration and the PEP 668 guard intact.

## Installation and upgrade recovery

Check `dsh --version` before choosing an artifact. The current source accepts
DSH 0.1.5 release candidates from rc.1, stable 0.1.x from 0.1.5, and the explicitly
qualified 0.1.7-rc.2, 0.2.0-rc.2, 0.2.1-rc.1, 0.2.1-rc.2, 0.2.2-rc.1,
0.2.2-rc.3, and 0.3.0-rc.4 candidates. It excludes earlier 0.2 and 0.3
candidates, stable 0.2.1, 0.2.2, and 0.3.0, and other unqualified prerelease
tuples. A stable-version range alone does not admit every prerelease.
Building this checkout produces the `0.1.1-beta.9` package. It retains the
`loopx>=2.4.0` floor and the qualified DSH versions listed above. A local build
does not publish an immutable asset, change npm tags, or update the Hub.

If a marketplace reports `loopx-repository: entry file missing: index.js`, it
selected the monorepo root instead of this plugin package. Installing
`git+https://github.com/loopx-project/loopx.git` cannot select the nested, built
plugin. The marketplace's npm route requires a published `dsh-loopx-plugin`
whose repository points here and whose keywords include `dsh-plugin`; otherwise
older Hubs fall back to that invalid Git target.
The [marketplace listing](https://dsh-plugin.org/plugins/loopx-project/loopx?ref=hub)
and npm can show an older version. Check which version each channel actually
serves before using it for a beta.9 upgrade.
[DSH Plugin Hub v1.6.0](https://github.com/dshplugin/dsh-plugin-hub/releases/tag/v1.6.0)
or later provides profile-specific install guidance and includes the earlier
fixes for release-package readback, stale npm targets, and desktop-profile
installs. Upgrade the Hub in the profile you use:

```bash
dsh plugin --profile web add dsh-plugin
```

Replace `web` with `desktop` when using the desktop app. For a beta.9 upgrade,
use the pinned beta.9 GitHub command above once its asset is listed, then run
`dsh plugin --profile web` to confirm the version (use the same profile for
both commands). To roll back to beta.8, remove beta.9 from the same profile and
install the historical beta.8 asset. Beta.8 lacks DSH 0.3 host compatibility:

```bash
dsh plugin --profile web remove dsh-loopx-plugin
dsh plugin --profile web add https://github.com/loopx-project/loopx/releases/download/dsh-loopx-plugin-v0.1.1-beta.8/dsh-loopx-plugin-0.1.1-beta.8.tgz
```

To build from source instead, use the package installer with
your supported DSH executable:

```bash
cd packages/dsh-loopx-plugin
DSH_BIN="$(command -v dsh)" ./install.sh
dsh --profile web --dump-config
```
On macOS and Linux, choose a `DSH_HOME` without a literal backslash. Node cannot resolve the installed package exports from such a path.
The installer rejects an incompatible host before changing its profile. A
successful profile contains `loopx-goalbar`, `loopx-init-command`, `loopx-driver`,
and the passive `loopx-shadow-observer` in that order. The installer retains the local
archive under its SHA-256 digest in the profile's `.loopx-archives/` directory
and verifies the installed files against it,
including when you rebuild the same version. Restart DSH after upgrading a running host, then
check the native GoalBar and `/loopx-init` in that same Session. Profile
registration alone does not prove that a Client loaded or that work continued.

A GitHub URL download timeout occurs before plugin loading. Download the exact
compatible release asset on a network that can reach GitHub, verify its SHA256
against the GitHub release asset's digest, then transfer and install that file:

```bash
dsh plugin --profile web add ./dsh-loopx-plugin-VERSION.tgz --ignore-scripts --dir=.
dsh --profile web --dump-config
```

Replace `VERSION` with the verified asset's version. Local-file installation
avoids downloading that asset again; DSH may still need its configured registry
to resolve dependencies. It does not make an incompatible host supported or
establish recovery of the original Windows network failure. Before upgrading,
retain the previous compatible tarball for the rollback below. Marketplace
catalog correction, release publication, browser qualification, and native
Windows verification remain distinct delivery steps.

DSH runs pnpm inside the selected profile. For local tarball installs and
rollbacks, `--dir=.` makes pnpm resolve that directory explicitly, including
when Windows exposes both short and long names for the same profile.

On Windows, the same `dsh plugin ... add` command accepts a local `.tgz` file;
the Bash source installer is optional. Use `--profile web` throughout CLI
installation, readback and removal for the web profile. DSH 0.2.2-rc.3
reserves the `desktop` profile for the Electron application. The old beta.5 asset is not a 0.2 compatibility claim. To build the
current source using native PowerShell, run `pnpm install --frozen-lockfile
--ignore-scripts` and `npm pack` in this package, then add the resulting `.tgz`
with the native DSH command.

For release qualification, run `pnpm smoke:install` with `DSH_BIN` pointing to
each supported host executable. To qualify an upgrade rather than a fresh
installation, run `pnpm smoke:install --previous-tarball /path/to/retained.tgz`.
For a same-version upgrade, the smoke reads the installed Driver before and
after running the source installer and requires its bytes to change to those
in the new build. The default run also exercises this path using two Driver
builds with the same version in an isolated profile. It verifies the installed
files, rejects an incompatible host before profile operations,
and removes the plugin. It makes no model calls and does not qualify a browser
or the user's existing profile.

## Uninstall

There is no separate GoalBar switch in Phase 1. Disable all package faces by
removing the plugin from the web profile, then restart the running DSH process:

```bash
dsh plugin --profile web remove dsh-loopx-plugin
```

This removes the GoalBar Host/Client row, stops the Driver, and removes
`/loopx-init`; it does not remove LoopX, its registry, bindings, skills, or the
plugin-managed runtime. To remove only LoopX-managed skills, run:

```bash
loopx workflow-skills --uninstall \
  --skills-dir "${DSH_AGENTS_HOME:-$HOME/.agents}/skills"
```

After DSH has stopped and the plugin has been removed, the isolated CLI copy
can be removed independently without touching LoopX state:

```bash
DSH_LOOPX_RUNTIME="${DSH_AGENTS_HOME:-$HOME/.agents}/runtime/dsh-loopx-plugin"
test -f "$DSH_LOOPX_RUNTIME/loopx_cli.py" && rm -rf -- "$DSH_LOOPX_RUNTIME"
```

To roll back the web profile, keep the current plugin installed and run the
installer from this source checkout with the retained, compatible package.
Supply the SHA-256 you recorded when verifying the release asset or retaining
the build. Set `DSH_BIN` to the host used for this profile. The installer
checks the digest, package identity, and every public runtime entry point declared
by this source checkout for the target version, plus any additional exports
advertised by the archive. The observer export and profile row are required
from beta.5 onward. Both optional native operation modules are required from beta.7.
It resolves their local JavaScript imports before replacing the current plugin. It retains the
archive in the profile, resolves the installed entry points and compares the
installed files with the archive.
The backup can reside outside the profile, including in a deep directory.

```bash
cd packages/dsh-loopx-plugin
DSH_BIN="$(command -v dsh)" ./install.sh --archive "$RETAINED_PREVIOUS_DSH_LOOPX_TARBALL" \
  --sha256 "$VERIFIED_PREVIOUS_SHA256"
dsh --profile web --dump-config
```
