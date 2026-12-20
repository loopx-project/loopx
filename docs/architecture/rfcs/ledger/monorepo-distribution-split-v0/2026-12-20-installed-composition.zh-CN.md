# 安装组合检查点 — 2026-12-20

本非规范记录支撑[分发 RFC](../../monorepo-distribution-split-v0.zh-CN.md)
与 [TypeScript 迁移 RFC](../../typescript-control-plane-migration-v0.zh-CN.md)。
这里只验收本地候选组合；main 采纳、公开交付与两个 RFC 完成仍需分别判断。

## 固定候选与所有权

基线：`fb630e2b91820b86a717e36ad848a4975fa5278b`。
以下 13 个实现 PR 在本地无冲突组合：

| PR | 构建所用 head |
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

构建组合为 `9cad8daef12007d3864b60bba938723264787381`，tree 为
`a4367de559ff8b530eaeec2ba5f5c9f2e495b49b`。#11666 后续只修正测试夹具的
provider 定位，让它跟随实际加载的 Python 模块；下表 Meta 验收包含此修复。
产品文件仍来自上述构建。夹具修复 head：`585fce8866cab9d4eb39de3a556f205616736a3e`。
最终本地组合为 `1d83c60c51b07aba6d9cdaeb970c76ff0109625f`，与构建相比仅此测试文件改变。
集成分支未发布，未合入 main。

改动继续沿原方向推进：从 Core 入口移除可选 Workspace/执行导入，复用现有
TypeScript 所有者，减少重复传输。Todo 按目标读取仍加载并验证完整 provider
快照，不代表存储已有索引或 Python 完整事务门面已退役；未新增并行规则所有者或默认行为。

## 当前安装证据

在 macOS arm64、Python 3.13.5、Node 24.24.0 上，从当前组合构建九个匹配的
2.4.3 wheel。Chat 使用匹配锁文件依赖重建；OAR bundle 只在生产构建器验证源码
契约后复用。安装文件 hash 与 wheel RECORD 归属已核对。测试辅助来自源码，
产品导入来自选定安装环境。

| 安装 / 入口 | 执行结果 | 验收边界 |
| --- | --- | --- |
| 仅 Core | 22 个选定用例通过，88 个未选；155 次安装 CLI 调用；核对 6,202 个产品文件 | deep Doctor、首个受检任务、进程丢失恢复、已保存 Turn 重试、能力发现、停止/恢复、无 Workspace 的 Goal 来源读取、可选导入隔离及获准 Codex 请求准备。 |
| Core + Workspace | 原七个浏览器场景通过；五个 checkpoint 用例通过；核对 6,350 个文件 | 首 Goal、草稿确认/恢复、运行就绪、建议、返回摘要、通知及完成历史隔离，使用真实 CLI/HTTP/Chrome；checkpoint 使用最小 Core 入口解析。 |
| Core + Standard | 原三个分发用例在完整重跑中通过 | File/SQLite 的任务身份、验证、安装/卸载/重放、Doctor 与损坏包拒绝。 |
| 完整拆分 metapackage | 九个发行包版本一致；干净依赖检查、deep Doctor、package-smoke workflow 断言通过 | 本地 wheel 安装与文件归属；干净安装回执之后才添加测试依赖。 |
| 完整 metapackage 加测试依赖 | 修复夹具并强化子进程来源后，117 个选定用例通过；核对 6,565 个文件 | 真实 File/SQLite 下的 managed handoff、prior closeout、TS 扩展拒绝/生命周期、并发 canonical create、精确目标拒绝、验证绑定及响应丢失/进程退出恢复。 |
| 源码控制面类型 | 严格 typecheck 通过 | 当前组合 TypeScript 边界；不代表全量测试。 |

浏览器验收观察到 879 个安装版父进程 Python 产品文件，保留 22 张截图。
现有隔离 CLI 启动器保证子进程来源；父进程审计不冒充所有后代进程的完整追踪。
完成历史覆盖全部 85 条记录，HTTP 503 后保留行并恢复，scope 与迟到读取相互隔离。
检查的 390px 截图中历史完整、通知可见，无横向溢出。这七个场景不代表所有历史浏览器路径重验。

Meta 先导入并验证安装包，再加载源码测试。Python 子进程继承
`PYTHONSAFEPATH=1`，清除 `PYTHONPATH`/`PYTHONHOME`；每次观察到的 Python
启动均核验，且从源码工作目录启动真实子进程确认 `loopx` 来自安装。
Node 破坏性夹具在已加载安装模块旁定位 provider；测试结束再次核对父模块来源和 wheel 文件未变。

模型、对话输入与注入故障均为 synthetic；Python、Node、File/SQLite、HTTP、
Chrome 和独立验证器为真实执行。没有调用真实模型、修改用户活动状态、外部发送、发布或合并。

## 保留的失败与范围修正

| 尝试 | 观察 | 处理 / 剩余限制 |
| --- | --- | --- |
| Standard 首轮 | 触发原有 2 GiB 磁盘下限停止，不算通过 | 回收可重建的本任务环境/checkout，保留产物与回执，完整重跑三个用例通过。 |
| Meta 首轮 | 113 通过 / 四项失败：Node 夹具借用了源码 provider | 改为跟随已加载模块，四个原拒绝用例通过；最初 113 项不能证明 Python 子进程安装来源。 |
| 强化 Meta 首次尝试 | 两个 worktree 的 conftest 重复注册选项，执行测试前即被 pytest 拒绝 | 将相同夹具补丁应用到集成测试树，从单一树完整重跑 117 项；未移除断言或来源检查。 |
| 历史尝试 | 磁盘停止、源码安装超时、夹具错误、观察器错误及旧浏览器失败分别保留原 head | 下方固定历史保存失败与后续有限重跑；当前通过不改写旧结果。 |

各阶段保持 2 GiB 磁盘下限。只回收本任务可重建产物，wheel、hash、原回执与截图保留。

## 固定提交中的历史证据

[完整旧记录](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.zh-CN.md)保存此前三/九/十 PR 组合、各 head 测量、失败和后续调用者验收；
[英文镜像](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md)冻结在同一提交。当前树用固定链接替代重复历史段落，
RFC 入口链接保持不变，不修改规范附录。

| 既有证据 | 英文固定章节（中文见同版本镜像） |
| --- | --- |
| Core 恢复、任务控制、备份、同版本环境切换 | [安装证据](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-evidence) |
| Workspace 请求/结果、运行中停止边界、peer 恢复/采纳 | [Workspace](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#workspace-request-and-result-boundary)、[peer](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-peer-recovery-and-result-adoption) |
| 被动发现模块与耗时对照 | [发现](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#passive-discovery-follow-up) |
| 依赖解析、Python 版本、源码归档重试 | [依赖安装](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#cold-dependency-install-and-supported-python-entry)、[源码重试](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#cold-source-archive-installation-retry) |
| 旧组合与 Research/Review/Issue Fix/Recall/Benchmark 独立安装 | [九 PR 组合](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#current-nine-pr-composition)、[Research](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#independent-research-installation)、[其他能力](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#other-independent-capability-installations) |
| Todo 准备与完整 CLI 成本对照 | [修改准备](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-todo-mutation-preparation)及 #11666 双语迁移 RFC |
| Core 入口、首次使用命令、OAR 归档恢复 | [运行边界](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#core-runtime-and-minimal-dependency-boundary)、[首次使用](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#core-first-use-and-generated-command-continuity)、[OAR](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-oar-bridge-and-archive-recovery) |
| 浏览器来源修复与其他调用者旅程 | [浏览器修复](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#installed-browser-fixture-repair)、[其他调用者](https://github.com/loopx-project/loopx/blob/2b793d02bc440f0a894cdd9c8801b92b9fcb236f/docs/architecture/rfcs/ledger/monorepo-distribution-split-v0/2026-12-20-installed-composition.md#additional-installed-callers-and-optional-research)，以及后续 cadence/history/report 章节 |

历史证据保持原输入范围，不能提升为新 13 PR 构建的验收。减少导入或传输不等于完整任务
成本下降。#11666 完整 CLI 对照支持传输/内存收益，但中位延迟变化小于 2.5%，不宣称明显提速。

## 剩余验收

| 验收 | 仍需完成 |
| --- | --- |
| R1/R2/M3 与原 V1–V10 | 在要求的安装/运行边界完成原始用户结果；选定用例不等于全部验收。 |
| D2/D5 与 TS 事务收益 | 完整所有者事务切换/退役，以及包含保留 provider 工作量的完整任务成本。 |
| 真实模型 Session 连续性 | 真实中断、原 Session 恢复、独立验收；按用户选择暂不执行。 |
| App/IM 生命周期 | 完整修正、暂停/恢复、结果返回，包括外部通道与原生 WebView。 |
| 公开分发 | 公开拆分 prerelease 解析/安装/升级；本地匹配 wheel 不代表此结果。 |
| Research/provider 结果 | 真实 provider 行为与研究质量；确定性夹具不证明长程收益。 |

两个 RFC 继续保持开放。本检查点不改变默认行为、发布权限或规范验收要求。
