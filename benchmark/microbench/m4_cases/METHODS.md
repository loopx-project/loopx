# Case design for session retrieval

The [case design worksheet and worked examples](https://github.com/loopx-project/LoopX-SessionBench/blob/main/docs/METHODS.md) live in LoopX-SessionBench. [中文出题与提交指南](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md#中文起步)

For an [M4 provider regression](README.md), keep the query and exit status stable and change one observation. Check both views against the real Workbench provider. For example, a later keyword match must not make an absent span pass. See the [M4 tests](../../tests/test_m4_session_retrieval_microbench.py).

For long-history tasks, [follow the contribution guide](https://github.com/loopx-project/LoopX-SessionBench/blob/main/CONTRIBUTING.md). A retrieval hit alone cannot show whether the successor chose a better action.
