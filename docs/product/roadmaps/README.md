# Product Roadmaps

Start with the [overall roadmap](../../architecture/rfcs/loopx-overall-roadmap-v0.md#one-workbench-two-execution-modes)
([中文](../../architecture/rfcs/loopx-overall-roadmap-v0.zh-CN.md#一个工作台两种执行方式)).
Workbench brings conversations, approvals and results together. **Attached**
keeps the existing host in control through LoopX Quota. **Managed** lets
LoopX supervise execution through LoopX Turn. [Try either path](../../guides/getting-started.md#choose-how-work-continues).

## Which journey should we improve next?

Start with [one Loop, a reliable steward and a small team](digital-worker-workbench-feishu-paths.md#journeys-in-test-order)
([按用户任务打磨体验](digital-worker-workbench-feishu-paths.zh-CN.md#按用户任务打磨体验)).
Pick one of eight user tasks, follow the matching [verification paths](digital-worker-workbench-feishu-paths.md#five-end-to-end-verification-paths)
and test the relevant [interaction scenarios](digital-worker-workbench-feishu-paths.md#six-interaction-scenarios).
[Repeat each task](digital-worker-workbench-feishu-paths.md#reproduce-each-task)
([逐项复验](digital-worker-workbench-feishu-paths.zh-CN.md#八项任务怎么复验)) with the same two input revisions.
Use the [steward cases](../use-cases/steward/golden-queries.md) to compare a specific task before and after a change.

[Workbench migration exit criteria](digital-worker-workbench-feishu-paths.md#workbench-migration-exit-criteria)
cover the six modules and the legacy surfaces to retire.

## Other proposals and migration history

These documents describe staged proposals, not current runtime guarantees.

- [Frontstage channel and lease roadmap](frontstage-channel-lease-roadmap.md)
- Historical design · [Dashboard frontend selection](dashboard-frontend-selection.md)
- [Dreaming exploration lane](dreaming-exploration-lane.md)
- [Experiment controller milestone](experiment-controller-milestone.md)
- [SaaS opportunity assessment](saas-opportunity-assessment.md)（[中文版](saas-opportunity-assessment.zh-CN.md)）
