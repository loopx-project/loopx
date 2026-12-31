# Contributing To LoopX

You want to help improve LoopX? Great, and thank you. Contributions come in
many shapes, and not all of them are code:

- filing clear bug reports with reproduction steps;
- triaging and reproducing issues;
- improving documentation, examples, and smoke tests;
- answering questions in issues or discussions;
- reviewing pull requests and helping contributors navigate the review flow;
- following the [Code of Conduct](CODE_OF_CONDUCT.md);
- implementing a public task or fixing a bug.

Every one of these helps. The rest of this guide covers finding work, keeping
public/private boundaries intact, validating changes, and getting a pull
request merged.

The best code contributions are small, reviewable, and tied to a public task
or a clear bug.

## Code Of Conduct

Everyone participating in LoopX community spaces, including maintainers and
contributors, is expected to follow the
[Contributor Covenant](CODE_OF_CONDUCT.md). Reports of unacceptable behavior
can be sent to huangrt01@163.com; maintainers review every report promptly and
keep the reporter's identity confidential to the extent possible.

## Find Work

Start with the [current technical directions](docs/project/technical-directions.md)
to understand the active programs and their maturity, then use
[docs/development/contributor-tasks.md](docs/development/contributor-tasks.md) to find public work that is useful,
claimable, and safe to discuss in the repository.

Every claimable board row carries an anchor, a gap and an exit under the
board's [Task Admission Rule](docs/development/contributor-tasks.md#task-admission-rule):
a roadmap stream/milestone/card, an Accepted RFC section, or a
reproduced adoption defect from a real install. For curated rows, a new catalog entry, a test that
only pins current behavior, another fixture dimension, a rename or a docs
restatement is not a task on its own; it is accepted as part of the anchored
row that consumes it. Review credits the gap closed, not the PR count.

If you do not see a matching board task, a self-contained reproduced defect,
accepted request or concrete maintenance outcome can go directly to a PR.
Describe the gap, affected consumer, observable result and validation; a
pre-existing issue, roadmap card or RFC is optional. Do not create a ceremonial
issue only to qualify an ordinary repair. Open an issue for coordination before
large or behavior-changing work whose outcome is not yet agreed.

| Contribution case | Route | Required basis |
| --- | --- | --- |
| Self-contained reproduced defect, accepted request or maintenance outcome | Direct PR | Concrete gap, consumer, result and validation; external anchor optional |
| Catalog, test or fixture addition without a consumer or gap | Discussion until a useful outcome is established | Adding another entry or pinning current output is not an outcome |
| Curated board row | Board claim or contributor-task issue | Valid canonical anchor, gap, exit and validation |

Small docs typo fixes and obviously safe cleanups can go straight to a PR.

### 5-Minute Neutral Quickstart (Standard Loop Packs)

From the LoopX repository root, use Bash, Git, Python 3.11+, `uv` and Node.js
24 LTS (`>=24.21.0`). The three examples run locally without a chat account or
cloud credentials. Allow five minutes after dependency setup.

```bash
uv sync --extra test
(
  set -e
  source .venv/bin/activate
  loopx domain-pack list
  loopx domain-pack show issue-fix

  # Preview first. Only --execute writes the starter files.
  pack=$(mktemp -d)
  loopx domain-pack init issue-fix --destination "$pack"
  loopx domain-pack init issue-fix --destination "$pack" --execute
  cd "$pack"
  loopx domain-pack validate --manifest manifest.json --format json
  loopx domain-pack qualify --manifest manifest.json --offline-preview --format json
)
```

Look for `manifest.json` and `README.md` in the displayed destination. Check
that validation and qualification return the same `manifest_digest` and that
`byoc_observation_mode` is `synthetic_offline_preview`. To try another pack,
replace `issue-fix` with `exact-head-pr-review` or `long-horizon-ablation`.

The preview checks the manifest without executing a workflow. Run the three
template checks from the repository root. Each should exit with status zero.

```bash
PYTHONOPTIMIZE=0 uv run --extra test python examples/issue-fix-acceptance-loop-smoke.py
PYTHONOPTIMIZE=0 uv run --extra test python examples/pr-review-command-smoke.py
PYTHONOPTIMIZE=0 uv run --extra test python examples/ml-experiment-domain-pack-smoke.py
```

The templates grant no Goal or merge authority. Private VerifyTree packs
are optional for contributors.

### Check New Semantic Vocabulary While Developing

If a change adds or extends an Enum, `Literal`, named closed set, TypeScript
`as const` array, or another state/protocol vocabulary, run the diff-scoped
advisory before the full-tree semantic check:

```bash
uv run python scripts/generate_semantic_inventory.py --changed-from HEAD
```

The command compares the named Git baseline with committed, staged, and working
tree source changes, and reads the Git index and the working tree as separate
snapshots so a staged addition survives a restored working file. It does not
discover untracked files; include each intended
new source explicitly, for example
`--include-untracked loopx/control_plane/new_contract.ts`. It reports supported
candidate carriers, registered-vocabulary reuse hints, and the disposition
question to answer in review. Findings exit successfully because this is an
advisory prompt, while invalid revisions, unreadable inputs, and tool failures
exit non-zero. An empty report is not evidence that dynamic or unsupported
semantic forms were analyzed.


## Public And Private Boundaries

LoopX coordinates local agent state, so some files are runtime data and
must stay out of public contributions:

- do not commit `.loopx/`, legacy `.codex/goals/`, or live
  `ACTIVE_GOAL_STATE.md` files;
- do not publish private benchmark traces, verifier output, raw agent sessions,
  credentials, internal document links, or local machine paths;
- do not run or duplicate maintainer-owned benchmark cases unless a maintainer
  has split out a public issue for that work.

Safe contribution surfaces include docs, examples, smoke tests, CLI diagnostics,
schema docs, dashboard UI code, and sanitized fixtures.

Run the public/private scan before sending docs or examples:

```bash
loopx check \
  --scan-path README.md \
  --scan-path CONTRIBUTING.md \
  --scan-path docs/development/contributor-tasks.md \
  --scan-path docs/ \
  --scan-path examples/
```

The credential rule also rejects unlabeled provider token shapes (GitHub, Slack,
AWS, Google, Stripe, npm, PyPI, JWT) anywhere in a file. A fixture or example
that must demonstrate a redaction keeps the value split, for example
`"ghp_" + "<suffix>"` in Python or a `\u` escape in JSON, so the test still
exercises the scan without a raw token entering the repository or the PR diff.

## Local Development

Use the [developer guide](docs/development/README.md) as the stable entry point.
Before changing scheduler, quota, todo/gate, onboarding, agent-facing output,
or release behavior, read the bilingual
[testing and quality guide](docs/development/testing-and-quality.md).
Before adding or consolidating a public smoke, use the bilingual
[good smoke guide](docs/development/good-smokes.md) to define its durable
invariant, independent oracle, cadence, and public-safe fixture boundary.

### Prerequisites and one-time setup

LoopX needs two runtimes:

- **Python 3.11+.** `uv` installs a compatible one for you.
- **Node.js 24.21.0 or newer** (Node.js 24 LTS). `pyproject.toml`
  declares no cross-platform Python dependencies (only `tzdata; sys_platform == 'win32'`),
  but the TypeScript control plane, OAR, and Workbench run on the
  system Node.js, both for `loopx` itself and for the test suite. `pip` and `uv`
  cannot install Node.js for you.

Run commands from the repository or dedicated worktree root with `uv`. It
installs the current checkout in the project environment, which keeps your
checks separate from any globally installed LoopX release. See the
[local validation commands](docs/development/testing-and-quality.md#local-validation-environment--本地验证环境)
for environment, lockfile, and CI boundaries.

```bash
uv sync --extra test
npm ci --ignore-scripts   # TypeScript compiler and test dependencies
```

Run `npm ci` once per checkout or worktree. The Python architecture tests parse
TypeScript with the repository's `typescript` package, so without it they fail.
In that case pytest prints a single `loopx setup` line that names this command.

### Fast loop and full check

While iterating, run only what your change touches:

```bash
uv run --extra test python -m pytest -q <the test files for your change>
npm run -s typecheck:control-plane && npm run -s test:control-plane   # when you changed *.ts
uv run --extra test loopx canary premerge --from-git-diff             # selects smokes for your diff
```

Before pushing, run the full local equivalent of CI:

```bash
uv run --extra test python -m ruff check --ignore-noqa --config scripts/ci/external-request-lint.toml loopx packages scripts apps
uv run --extra test python -m ruff check --ignore-noqa --config scripts/ci/external-transport-lint.toml loopx packages/*/src
uv run --extra test python -m ruff check tests loopx scripts packages
uv run --extra test python -m mypy
uv run --extra test python -m mypy --no-incremental --follow-imports=silent loopx/cli_commands/todo_event.py loopx/control_plane/todos/markdown.py
uv run --extra test python examples/control_plane/cli-output-budget-regression-smoke.py
uv run --extra test python -m pytest -q
uv run --extra test loopx canary premerge --from-git-diff
uv run --extra test loopx check --scan-path loopx/ --scan-path tests/ --scan-path examples/ --scan-path docs/
git diff --check
```

Choose focused smokes and broader canaries by change risk; do not run every
public smoke or a live model call for every patch. The quality guide explains
the CI, local/manual, and release-only boundaries.

Distinguish PR-scoped verification from permanent regression tests before adding
new test files: one-off profiling, equivalence checks, and cold-import counts
belong in PR evidence, and a well-evidenced PR does not require a new permanent
unit test. When permanent coverage is warranted—especially for permissions,
privacy, money/quota spend, persistence, concurrency, idempotency, irreversible
operations, data corruption, or necessary cold-start isolation—extend an
existing suite or shared harness rather than copy-pasting per-PR boilerplate.
Multi-PR performance series must demonstrate real user/CLI entrypoint gains and
marginal-value stop conditions; see
[test retention and batch performance discipline](docs/development/testing-and-quality.md#test-retention--batch-performance-discipline--测试保留依据与批量性能优化纪律).

### What CI runs on a pull request

Only two checks block a merge:

- `Sign-off`, the DCO check;
- `merge-gate`, which aggregates the Python Tests workflow under a two-tier
  lightweight-PR / heavy-nightly plan (agents and subagents do not wait on or
  poll remote CI once local deterministic verification and `wait_for_ci=false`
  exact-head review pass; see
  [testing and quality](docs/development/testing-and-quality.md#local-first-premerge-gate-vs-asynchronous-ci--本地优先门禁与异步-ci)).

`merge-gate` stays green only when these Python Tests jobs succeed or were
correctly skipped for your tier/paths: `checks`, `pytest`,
`node-minimum-compatibility`, `stage2c-correctness-e2e`, `windows-powershell`,
and `presentation`. Normal backend PRs run fast static, contract, and TypeScript
checks while deferring unrelated browser suites and heavy matrices (6-shard
`pytest`, `node-minimum-compatibility`, `stage2c-correctness-e2e`,
`windows-powershell`) to Nightly `schedule`, `main` pushes, `merge_group`,
`ci:full` PRs, and CI-policy/manifest changes. The other workflows are
narrowly path-filtered, scheduled nightly, advisory, or manual. If an advisory
workflow fails on a path you did not touch, mention it in the PR instead of
fixing it there.

| Workflow file | Runs on a PR | Blocks merge | What it checks |
| --- | --- | --- | --- |
| `python-tests.yml` | every PR (tiered: lightweight PR vs full nightly/`main`/`merge_group`/`ci:full`) | yes (`merge-gate`) | fast lint, mypy, kernel contracts, TypeScript core/coverage on PRs; browser lanes on UI changes; full 6-shard pytest, minimum Node.js, Windows PowerShell, Stage 2C on full runs |
| `kernel-parity.yml` | selected kernel, regression, test, workflow and npm lockfile paths | no | Lean recovery and settlement checks, runtime parity and interrupted Turn recovery |
| `dco.yml` | every PR | yes (`Sign-off`) | `Signed-off-by` on contribution commits; verified GitHub-generated two-parent merges are exempt |
| `ci-maintenance.yml` | opened, reopened, edited, updated or closed PR (`pull_request`, no code checkout) | no | inspects potential stale PR comparisons on same-repository and fork PRs without mutating the head or target; cancels obsolete same-repository Python qualification runs after rechecking the PR and source branch (fork PR lanes retire via `Python Tests` concurrency and read-only PR freshness checks) |
| `dependency-review.yml` | every PR | no | dependency changes introduced by the PR |
| `package-smoke.yml` | `packages/**`, distribution tests, extension entrypoints, and `pyproject.toml` (plus `main` push and nightly schedule) | no | `loopx-core` and extension packages install, entrypoints, and example schemas |
| `release-artifacts.yml` | release, installer, packaging metadata, and browser recovery paths (plus `release` and read-only nightly schedule) | no | release identity and a release build from this source |
| `split-release-candidate.yml` | no (manual, existing Python prerelease tag) | no | same-version split wheels and sdists, checksum manifest, and offline install. [Migration and rollback checks](packages/loopx-meta/README.md#switch-from-a-monolithic-installation) |
| `native-node-runtime.yml` | Core packaging, Node companion, sidecar builder and related workflow or smoke paths | no | native wheel installation, deep runtime checks and removal on Linux, macOS and Windows for x64 and arm64 |
| `runtime-snapshots.yml` | runtime artifact, installer, and updater paths | no | qualified, revision-addressed runtime archives and the main channel pointer |
| `memt-turn.yml` | optional MemT package, Turn driver, lock, and packaging paths | no | explicit optional dependency installation, complete adapter workflow, stdio MCP, and driver binding |
| `dsh-plugin.yml` | DSH plugin and distribution workflow paths | no | Linux/Windows package install and uninstall, typed host contracts, and Linux real LoopX/web runtime admission |
| `dsh-plugin-publish.yml` | no (manual, published plugin tag) | no | merged release identity, immutable npm package publication, and distribution readback |
| `frontstage-pages.yml` | README, dashboard, and chat bundle paths | no | public Pages build |
| `desktop-release-artifacts.yml` | desktop app and dashboard paths | no | macOS and Windows desktop builds |
| `desktop-updater.yml` | desktop app paths | no | desktop app build and updater feed |
| `full-public-smokes.yml` | no (manual, schedule) | no | every public smoke, in shards |
| `sonarcloud.yml` | no (called by Python Tests) | no | SonarCloud analysis of that run's coverage |
| `stale.yml` | no (schedule) | no | stale-issue reminders (never closes issues) |
| `update-notes.yml` | no (schedule) | no | biweekly update notes |

### Design notes and RFCs

Most changes do not need an RFC. For example, adding a backward-compatible
field to an existing projection or packet needs no RFC: update the owning
reference contract or capability README, and put the design note in the PR
description. See
[when a change needs an RFC](docs/architecture/rfcs/README.md#when-a-change-needs-an-rfc).
Before extending a capability, read the **Code map** in its README, where one
exists, instead of reading the whole package.

## License And DCO Sign-Off

LoopX's unified open source core is licensed under the
[Apache License 2.0](LICENSE). Unless you explicitly state otherwise before
submission, contributions accepted into this repository are submitted under
Apache-2.0 without additional terms or conditions. LoopX does not require a
copyright assignment or contributor license agreement.

Every pull-request commit must certify the
[Developer Certificate of Origin 1.1](DCO) by including a sign-off trailer:

```text
Signed-off-by: Your Name <your.email@example.com>
```

Create that trailer with Git's `-s` option:

```bash
git commit -s -m "feat: describe the change"
```

The name and email must identify the person making the certification and must
be information you are permitted to publish in the permanent Git history. If a
commit is missing the trailer, amend it with `git commit --amend -s` or use an
interactive rebase to sign the affected commits, then update the pull-request
branch. The `DCO` pull-request check rejects unsigned commits.
This includes manual merge commits and web edits. The check exempts only
two-parent integration commits whose exact SHA, parents and `web-flow` identity
have a valid signature verification in GitHub's commit record; it still checks
the underlying contribution commits. A GitHub-looking name or email is not
enough. If the provenance API is unavailable, the check fails with retry guidance.

Releases through `v0.4.7` remain under their original MIT terms. See the
[licensing and v0.4.8 transition policy](docs/project/licensing.md) for the
historical notice, patent-grant boundary, and open-core scope.

## Experimental Features

Use `loopx/experiments/<experiment-id>/` for an opt-in prototype that does not
yet have a stable caller contract or participate in LoopX's default lifecycle.
Keep its tests, examples, and scripts under matching `experiments/` paths so
the prototype can be evaluated or removed as one unit. Core modules must not
import experimental packages. See the
[experiment placement and promotion policy](loopx/experiments/README.md).

## Host Loops And LoopX Turn

Treat LoopX Turn and a long-running host loop as separate layers:

- `loopx turn run-once` is one atomic governed transaction. It may decide,
  invoke one bounded host segment, validate independently, write back, spend
  once, and project the latest scheduler phase.
- A Turn Loop Controller is an outer runtime owner. It decides when to wake,
  invokes `run-once`, consumes the typed result, applies the shared
  `scheduler_hint`, and either waits, routes a user action, repairs, replans,
  continues, or stops.
- A host adapter translates one typed request and result. It owns the opaque
  host session and tools, but it does not own LoopX state, quota, completion,
  validation, scheduler policy, or replan policy.

Do not add a sleep loop, cron implementation, recurring daemon, operator
notification path, or multi-Turn replan loop inside `run-once`. Do not copy
Codex App heartbeat prompt rules into a second scheduler. Reuse the existing
interaction, scheduler, autonomous-replan, todo, and TurnEnvelope contracts;
only the runtime-specific act of applying a wakeup belongs in a scheduler
adapter.

A `replan_required` result is not permission to invoke the same todo again. A
controller must first record a bounded todo or vision delta, obtain a fresh
TurnEnvelope, and preserve the causal `(goal_id, agent_id, todo_id)` frontier.
An opaque resumable host session is recovery metadata, not authority to bypass
that decision.

Stage host-loop contributions in reviewable slices:

1. characterize current Codex App and Turn behavior with independently derived
   fixtures;
2. add a pure next-disposition decision table with no host or state effects;
3. add one scheduler-owner adapter with a fake clock and fake host;
4. add runtime-specific wakeup, notification, or presentation only after the
   shared transition contract is stable.

For every controller or host-loop change, prove:

- scheduler owner, host surface, and execution mode are explicit and valid;
- `wait`, user action, monitor-only, and cadence-only paths make no model call
  and spend no quota;
- material progress requires independent postcondition validation before
  durable writeback and spend;
- replay and interrupted-phase recovery are idempotent;
- repair and replan remain distinct, and replan produces a fresh frontier
  before another Turn; and
- fixtures contain no raw prompts, transcripts, credentials, private state, or
  host-local paths.

See the [LoopX Turn protocol](docs/reference/protocols/loopx-turn-v0.md) and the
[Contributor Task Board](docs/development/contributor-tasks.md) for the staged controller plan.

## Governance And Attribution

Repository roles and decision authority are defined in
[Governance](.github/GOVERNANCE.md). Creator and contributor attribution is
recorded in [docs/project/authors.md](docs/project/authors.md), while path-scoped maintenance and
preferred review assignments are recorded in the same governance document.
Its [Maintainer And Review Roster](.github/GOVERNANCE.md#maintainer-and-review-roster)
lists who can approve which paths, and
[Review Service Levels](.github/GOVERNANCE.md#review-service-levels) states how
quickly a pull request should get a first response and a decision.
The public Git history records individual contributions. Contribution does not
automatically grant merge or release authority, and an agent or automation
identity is not a human maintainer.

When naming or packaging a fork, integration, or hosted service, follow the
project's [name and marks guidance](docs/project/trademarks.md).

For dashboard changes:

```bash
cd deprecated/dashboard
npm install
npm run build
npm run smoke:demo-readiness
```

## Claiming A Task

- Comment on the issue before starting non-trivial work.
- If a maintainer marks it `claimed` or assigns it to you, keep the scope close
  to the issue.
- If you get stuck, comment with the blocker and what you already tried.
- If you need to change the scope, ask first.
- If there is no update for 14 days, maintainers may release the task so
  someone else can pick it up.

## Pull Request Checklist

Before opening a pull request:

- link the issue or task ID when one exists;
- state the requested outcome, current gap and observable before/after result;
- distinguish completion of the scoped task from a justified increment; for an
  increment, name the remaining gap, next owner/dependency and why the boundary
  is independently testable and reversible;
- link decisive validation to that outcome, including relevant user-entrypoint
  readback and failure/recovery cases;
- keep unrelated formatting or refactors out of the PR;
- include docs or tests when changing user-visible behavior;
- confirm that no private/local runtime state was committed.

Name the anchor the change closes: a card in the
[overall roadmap](docs/architecture/rfcs/loopx-overall-roadmap-v0.md), an RFC
section, or a reproduced public issue. Do not invent roadmap ids for ordinary
fixes; an ordinary fix cites the issue it fixes. Existing
issues and canonical Todos own execution; update them instead of duplicating
follow-up work. A completed task needs no invented successor. Prerequisites,
research, docs and maintenance can be useful delivered outcomes. A schema,
message, mock or passing suite alone does not complete a promised user journey.

Maintainers may request consolidation when a useful outcome was unnecessarily
split, or a smaller PR when unrelated concerns were mixed. Review evaluates the
verified goal delta and evidence, not minimum size, model identity or PR count.

### Verify the published diff

After opening or updating a PR, fetch its actual target branch and source head,
then compare GitHub's changed-file inventory and line totals with
`git diff --stat TARGET...HEAD` and `git diff --name-status TARGET...HEAD` at those
exact revisions. Use the actual PR target, including a non-main target; a
two-dot comparison with an advancing target also includes target-only changes.

GitHub's [PR and compare views can use different merge bases](https://docs.github.com/en/pull-requests/reference/pull-requests#differences-between-commits-on-compare-and-pull-request-pages).
The PR can retain an older base snapshot after the source branch incorporates
target commits, inflating both files and line totals. CI Maintenance reports the pinned base and current target on PR lifecycle
events, using trusted read-only inline code without checking out the contributor's
branch. This is an advisory to compare inventories, not proof of an incorrect diff.
It never updates the base: GitHub's REST base update has no conditional target
write, so another GET cannot prevent overwriting a concurrent retarget.
It does not repair unrelated code that is genuinely present in the Git diff.

If published totals still disagree, inspect the PR's exact repository, head and
base, and compare the pinned base with the current target. A maintainer can
refresh the same base with the native API only while coordinating exclusive
ownership of target edits for that operation:

```bash
gh api --method PATCH repos/OWNER/REPO/pulls/NUMBER -f base=VERIFIED_BASE_BRANCH
```

Do not use this unconditional PATCH in unattended automation. If target-edit
ownership cannot be coordinated, leave the comparison unchanged and report the
verified discrepancy. Read back the unchanged head, unchanged target branch and corrected file/line
inventory before declaring the repair complete. Recheck moved revisions rather
than reusing stale evidence. A refresh needs no empty commit, history rewrite,
temporary retarget or close/reopen cycle. Ordinary target advancement alone is
not evidence of an incorrect diff. If the Git diff itself contains unrelated
work, isolate the intended changes on the verified target before publishing.

### Validation disclosure

Use the [PR template](.github/PULL_REQUEST_TEMPLATE.md) to report facts, not a
self-assessed quality grade. The enum values are author declarations, not an
automated proof or merge gate. `finished` means execution ended, not that all
checks passed or that coverage is sufficient. Record the tested commit; after
changes, rerun affected checks or identify the stale evidence and remaining gap.

Use one row per relevant check, including failures, skips (`not_run`), blocked
checks and work still running. Static checks do not prove runtime behavior;
unit/mocked tests do not prove the public entrypoint or a real backend. State
the behavior checked and why the set covers the changed paths. Refactors need
the real-path and parity evidence required by the
[testing guide](docs/development/testing-and-quality.md#refactor-real-path-gate--重构真实路径门).
Small documentation changes can report a link/render/static check and explain
why runtime testing is not applicable; do not launch unrelated suites to fill rows.

Keep evidence public-safe at the point of entry, including hidden HTML comments
and attachments. Report repository-relative test commands, public fixture names,
aggregate outcomes, backend product/version and isolation mode, or public CI links.
Do not copy commands containing private arguments, raw logs, snapshots, prompts,
private screenshots, infrastructure addresses, connection strings, local paths or
credentials. `authorized_private_read_only` discloses only a data category: it
neither grants permission to access live state nor requires publishing its content,
identifiers or fingerprints. When evidence cannot be shared, describe the tested
behavior and verification limitation; public reproducibility remains an explicit
gap until a safe reproducer or authorized review is available. Never upload private
evidence to make a checkbox green.
