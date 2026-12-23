# Core Goal 来源读取器 — 2026-12-20

对应[最小内核 RFC](../../monorepo-distribution-split-v0.zh-CN.md)与 [TypeScript 归属约束](../../typescript-control-plane-migration-v0.zh-CN.md)的边界检查点；[English](2026-12-20-core-goal-source-pages.md)。

| 边界 | 变更与决定性证据 | 剩余限制 |
| --- | --- | --- |
| 独立只读客户端 | `python -m loopx.control_plane.status.goal_source` 原来导入了未安装的 Workspace Chat 模块。原样迁移的 `CompletedTodoPages` 缓存现在归属 `control_plane/status/history_pages.py`，Goal 读取器和 Chat 共同使用该唯一实现。已安装客户端完整读取 91 条历史，并拒绝其他 Goal、变化的来源身份及另一个来源的游标。 | 这是 Python 读取传输的临时存储，不是新增决策或持久状态 owner。Workspace handlers 与结果完整性验证仍属于可选包。 |
| 语义保持与回归 | 固定 main `fb630e2b91820b86a717e36ad848a4975fa5278b` 上，普通 CLI 成功，屏蔽 Chat 与独立 Core 客户端均失败。候选通过 61 项源码测试与两项已安装 Core 检查。原有容量、过期、快照一致性、并发读取和结果完整性断言保持不变。 | 仅迁移内部 import；公开 CLI/HTTP 结构和缓存规则不变。不新增兼容 shim、依赖、激活或状态迁移。 |
| 验证范围 | Core 经正常构建并安装在源码树外，6,202 个运行时文件均匹配构建输入。匹配的 Workspace wheel 通过已安装 HTTP 历史与 App 入口检查；组合的 6,350 个文件全部匹配 wheel 哈希和安装 RECORD。卸载 Workspace 后 Core 读取仍可用。真实 Python 进程和 loopback HTTP 使用受控 Goal fixture。 | 未使用真实模型，不声明性能或完整成本收益；R1/M3、完整分发验收和默认切换保持开放。回滚无需迁移状态，但会恢复 Core 导入失败。 |
