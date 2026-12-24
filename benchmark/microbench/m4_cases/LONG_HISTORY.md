# Long histories for M4 · LoopX-SessionBench

The [long-history design and diagnostic procedure](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/LONG_HISTORY.md) moved to [LoopX-SessionBench](https://github.com/loopx-project/LoopX-SessionBench). Each task directory includes the handoff, authorized synthetic history, query and separate judgment. [Submit a proposal](https://github.com/loopx-project/LoopX-SessionBench/issues/new?template=task.yml) or [review a task](https://github.com/loopx-project/LoopX-SessionBench/blob/main/REVIEWING.md).

**中文**　长轨迹题已迁到 [LoopX-SessionBench](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md#中文起步)。在新仓库提交选题、构造合成历史、跑基线和独立挑战。真实轨迹与盲测题保留在本机。

## What counts as a long-history case?

Report the distance to the most recent sufficient observation and test whether a reader can solve the task from the recent tail. The [short regression pairs](README.md) in this checkout test the Workbench provider and stay offline. They do not load the standalone dataset.

## Diagnose a miss before calling it a memory failure

Compare the entire prefix, the recent tail, the original evidence event and the minimal excerpt. Use the [study RFC](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md) for paired model trials, budget accounting and promotion criteria.
