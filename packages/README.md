# Co-located Packages

This directory contains independently installable distributions developed next
to LoopX. Each child owns its packaging metadata, dependencies, and release
lifecycle; it is not included in the LoopX wheel merely because it is tracked
in this repository.

LoopX-owned source remains under `loopx/`:

- `loopx/capabilities/` owns caller-facing capability contracts and built-in
  implementations;
- `loopx/extensions/` owns extension lifecycle machinery and providers bundled
  in the LoopX wheel.

Create a standalone extension package with:

```bash
loopx extension init <extension-id> --execute
```

Current co-located distributions, in directory order:

- [`dsh-loopx-plugin`](dsh-loopx-plugin/README.md): the DeepSeek Harness
  plugin, an independently versioned npm package that drives `loopx` through
  its CLI without importing LoopX Python;
- [`loopx-capability-agent-turn-recall`](loopx-capability-agent-turn-recall/README.md):
  optional wheel supplying the built-in Agent Turn Recall command and
  implementation for a matching standalone `loopx-core` installation;
- [`loopx-capability-benchmark-toolkit`](loopx-capability-benchmark-toolkit/README.md)
  adds benchmark commands and registered analysis packs to the matching Core.
- [`loopx-capability-content-ops`](loopx-capability-content-ops/README.md):
  optional wheel adding `loopx content-ops` and `loopx value-connectors`
  workflows to a matching standalone `loopx-core` installation;
- [`loopx-capability-issue-fix`](loopx-capability-issue-fix/README.md):
  optional wheel adding the `loopx issue-fix` workflow commands to a matching
  standalone `loopx-core` installation;
- [`loopx-capability-material-lifecycle`](loopx-capability-material-lifecycle/README.md):
  optional wheel adding the `loopx material-lifecycle` inventory, migration,
  ranked-entry rebuild, and bounded rerank workflows to a matching standalone
  `loopx-core` installation;
- [`loopx-capability-pull-request-review`](loopx-capability-pull-request-review/README.md):
  optional wheel adding the `loopx pr-review` queue observation, exact-head
  review packets, and readiness checks to a matching standalone `loopx-core`
  installation;
- [`loopx-capability-research`](loopx-capability-research/README.md):
  optional wheel adding Explore, deepresearch evidence ledgers, and
  external-evidence workflows to a matching standalone `loopx-core`
  installation;
- [`loopx-cli-compat`](loopx-cli-compat/README.md):
  compatibility distribution installed by the split `loopx` metapackage to
  supply the full CLI parser and canary implementation alongside Core;
- [`loopx-codex-provider-routing`](loopx-codex-provider-routing/README.md):
  native Codex account slots, allowance observation and automatic handoff at
  safe boundaries, with legacy CPA qualification and rollback compatibility;
- [`loopx-community-discussion`](loopx-community-discussion/README.md):
  public-safe community discussion scanner producing compact
  `discussion_fact_v0` facts;
- [`loopx-core`](loopx-core/README.md): standalone local task execution and
  recovery with the existing CLI and typed runtime;
- [`loopx-domain-pack-reference`](loopx-domain-pack-reference/README.md):
  two offline Domain Pack samples for the managed extension CLI;
- [`loopx-finance-execution`](loopx-finance-execution/README.md): optional
  simulator for the human-confirmed finance operation envelope;
- [`loopx-finance-value-discovery`](loopx-finance-value-discovery/README.md):
  optional finance value-discovery sample that replaced the retired core
  finance connector;
- [`loopx-jev`](loopx-jev/DESIGN_DECISIONS.md): optional scoped
  progress-shadow observations (distribution `loopx-jev-pilot`, no
  `extension.toml`);
- [`loopx-lark`](loopx-lark/README.md): unified TypeScript Feishu/Lark
  foundation (`@loopx/lark`) supplying explicit-profile `lark-cli` transport,
  bounded identity caching, cross-stack `bot_app_id` event-bus lease and
  consume supervision, Card 2.0 budgeting and interactive approval/question
  protocols, outbound readback, and capability hook/presentation adapters
  shared across Core and Workbench;
- [`loopx-media`](loopx-media/README.md): optional content-ops media provider
  that renders admitted compositions and executes bounded cloud video or image
  intents while keeping shared admission and transitions in Core;
- [`loopx-memt-turn`](loopx-memt-turn/README.md): optional experimental host
  letting a LoopX-governed Turn run on MemT-1.0-Nano with native memory
  restoration;
- [`loopx-meta`](loopx-meta/README.md): split `loopx` metapackage installing
  matching versions of Core, Workspace, and companion distributions staged by
  the Core preparer;
- [`loopx-obelisk`](loopx-obelisk/README.md): optional advisory context
  provider for `decision-context`;
- [`loopx-repo-health`](loopx-repo-health/README.md): public-safe GitHub
  repository health snapshots;
- [`loopx-text-stats`](loopx-text-stats/README.md): the Developer Book's
  zero-permission text-statistics companion, with a complete installable
  package and contract tests. It is a teaching distribution, not a default
  capability or catalog entry;
- [`loopx-workspace`](loopx-workspace/README.md) adds local Chat and Dashboard
  to the matching Core environment;
- [`openviking-turn-memory`](openviking-turn-memory/README.md) provides optional
  turn recall and capture through the `loopx-openviking-turn-memory` distribution.

Not every distribution is an extension: a package without `extension.toml`
installs through its own Python or npm lifecycle and never enters
`loopx extension install`.

The default destination is `packages/<extension-id>/`.
