# LoopX 社区常见问题

[English](faq.md) · [在助手里试做一个任务](README.zh-CN.md)

## 状态存在哪里

一台电脑可以先用本地 SQLite。[SQLite 开发者练习](manual-cli.zh-CN.md)在未配置过的独立运行目录中新建
Goal，LoopX 会为它创建一个 SQLite 权威数据库，保存 Todo、租约和操作回执等
工作状态。数据库打开期间可能有 WAL 和共享内存附属文件。Git 文件、项目注册表
及宿主的会话材料各有自己的位置。

在 Goal 所属项目运行 `loopx --format json todo list --goal-id <goal-id>`，SQLite 路径会
在 `authority_read.source_authority` 返回 `sqlite_v0`。已有 Goal 继续使用原来记录的
存储；要切换时先看[存储选择与迁移](../../../reference/local-authority-provider-selection.md#new-goal-authority-machine-setting)。
模型和工具由 Agent 宿主运行。宿主退出后，LoopX 保留工作状态，下一次运行据此
判断哪些工作可以接续。

## 什么时候用强模型探索，再用便宜模型重放

遇到路径未定、证据冲突，或者失败已经动摇原方案时，用强模型先把问题查明。
请它在契约里写清输入版本、动作和限制、验收检查，以及何时把问题交回来。
同类任务符合这些条件时，可以交给便宜模型按契约执行。确定性检查能直接完成的，
就直接运行检查。

例如先查清哪条测试能区分代码回归和夹具过期，再把测试、夹具版本与预期结果交给
执行者。执行者重跑并附上证据。夹具换了、结果解释不通、或需要新权限时，把问题
交回决策者。遇到一次写入结果不明，先按原操作读回回执，再决定是否重试。

用相同任务和预算比较验收结果。成本同时看缓存命中与未命中的输入 Token、输出、
额外工具调用、重试与恢复、实际耗时和人工复核。未知项保留为未知。
[测量指南](../../../guides/context-delivery.zh-CN.md)给出了固定条件下的比较方法。

## Context Delivery 省在哪里

当前决策先交付首读入口和目录，完整上下文保存在不可变的 capture（一次决定的
记录）中。先读当前动作要求的事实；需要细节时用该 capture 返回的读取命令，并
按页读完所选范围。兼容的续跑可以从已核验的文件版本复用未变内容。上下文基线
丢失时可能需要重新完整读取。决定前先核对来源的时效和覆盖范围。
[读取与恢复指南](../../../guides/context-delivery.zh-CN.md)。

| 状态看着新，但实际有问题 | 看哪项 |
| --- | --- |
| 底层来源早已过期 | 来源上次读取时间，以及允许的时效窗口。 |
| 必需来源从未读取 | 缺失或未绑定的读取状态。 |
| 采集组件一直失败 | 分别看上次成功时间和上次检查时间。 |
| 读回中有部分记录无法打开 | 不可读条目数及对应来源。 |
| 读的是错误注册表，或只覆盖部分范围 | 预期范围、实际覆盖、按原因列出的遗漏。 |

[五个时效事件的复盘](https://loopx-project.github.io/loopx/blog/zh/five-freshness-incidents/)
展示了这些检查。新鲜的时间戳可以与不完整的覆盖同时出现，两项都要看。

公开的八题四臂 Context ON 审计中，**112 次同周期续跑**的首读正文合计
374,449 字节，含 CLI JSON 封装为 630,550 字节，相对约 12.53 MB 的原包
分别为 **3.0%** 和 **5.0%**。全部 213 次唤醒还包含 101 次新会话或压缩后
的基线读取。整轮模型 Token、成本和任务结果各有自己的测量口径。
[公开聚合与来源版本](https://github.com/loopx-project/loopx/blob/b9f2e2a516b58e62cbb0da6978625388322b5a90/apps/presentation/site/public/blog/data/long-horizon-audit.json)。

**2026 年 11 月 12 日 22:40（北京时间）**的 EdgeBench 快照里，Context ON
在 **十题中的七题**领先或微弱领先。Rust 原生分数为 27.1801 对 27.1757，
显示到两位小数时打平。Portfolio、Codec 和 OpenTTD 由 OFF 领先。只有四组
报告的用时接近 18 小时且相差不超过 15 分钟，其余六组涉及历史运行、早停或
核验不完整。七比三描述这份快照；要单独识别上下文交付的影响，需要两臂
完整的版本、配置、评估器和预算记录。ANN OFF 的 3,746 QPS 和两臂实际时长也尚未核实。
[修订后的分数表与来源](https://github.com/loopx-project/loopx/blob/b9f2e2a516b58e62cbb0da6978625388322b5a90/apps/presentation/site/public/blog/zh/context-delivery/index.html#L114-L186)。

原生入口的适用条件可查 [2.3.0 发布说明](https://github.com/loopx-project/loopx/releases/tag/v2.3.0)
并核对自己安装的宿主。`main` 上的后续改动和研究测量分别有各自的版本。

## 多人能否共用 PostgreSQL、异步等待审批

出站 HTTPS [`RemoteAuthority` 协议契约与客户端](../../../../loopx/control_plane/coordination/remote_authority_contract.ts)
在 `loopx` 中保持 Apache-2.0 开源，服务端 PostgreSQL 权威、分布式协调与多租户治理承载于
`loopx-project/loopx-cloud`（`v2.4.0` 历史候选文档保留于 [`v2.4.0` 远程任务服务说明](https://github.com/loopx-project/loopx/blob/v2.4.0/docs/reference/remote-authority-task-service-v0.md)）。
客户端经已校验证书的 HTTPS 提交认领、进度、续租和读取意图，服务端保存事务与回执并用 CAS
比较当前版本，已有更新便拒绝过期写入；若在提交后丢失响应，先用原操作身份查回执再决定是否重试。
跨机器部署仍需该宿主与服务组合的实际验收。[历史限定读取候选](https://github.com/loopx-project/loopx/blob/c3e3ac56586fbbc686e3e2d01b979fe59a62dd19/docs/reference/remote-authority-task-service-v0.md#scoped-todo-reads)
校验明确获准的 Todo 与访问者，并拒绝写入。

[PR #8747](https://github.com/loopx-project/loopx/pull/8747) 已将跨人资源访问设计合入
[共享权威状态 RFC](https://github.com/loopx-project/loopx/blob/1b18ece5906611eb6dd71941d1e2475443c19009/docs/architecture/rfcs/shared-goal-authority-state-provider-v0.zh-CN.md#cross-person-delivery-under-r6)。
当前候选按租户、Goal、执行者和允许的操作授予粗粒度范围，同时绑定存储实例。
设计要求同时满足主体授权、凭据范围、资源 ACL、适用的委派与来源许可。授权
缺失或无法核验时拒绝访问；资源权限、执行租约和预算仍分别核验。

审批可以只卡一道动作，例如是否发布已经核过的说明。把发布 Todo 留在等待状态，
给审批人看具体目标和所需决定；独立的核验 Todo 可以按自己的准入继续。审批只
解除所指的 Gate，发布步骤仍需适用的执行授权。
[工作图与 Gate 范围](https://github.com/loopx-project/loopx/blob/c3e3ac56586fbbc686e3e2d01b979fe59a62dd19/docs/book/chapters/work-graph-and-authority.md#L31-L43)。

## 为什么 Todo 做完或在对话里说“完成了”不会直接关停 Goal？为什么启动 Workbench 要加 `--with-core`？

Todo 完成、Goal 验收满足和停止自动推进是三次独立的状态变化：

- 完成一条 Todo 只记录该任务项的交付，不会单独关闭整个 Goal。
- `loopx goal-acceptance inspect --goal-id <goal-id>` 用于核对跨轮次的累计成果
  要求与已配置的验收检查。
- `loopx --format json goal-lifecycle --goal-id <goal-id> --operation stop`
  默认只做预览。
  停止自动推进会保留历史、Todo 和证据。单靠对话回复无法停止 Goal。
  实际执行时，有权限的所有者或控制方必须加上 `--execute`，并明确指定
  `--actor-kind owner` 或 `--actor-kind controller`。状态指纹可选。
  若要防止误用过期预览，可将 JSON 预览中的 `observed_state_fingerprint`
  作为 `--expected-state-fingerprint <value>` 的值传入。指纹不匹配时，
  LoopX 会拒绝停止操作，请重新预览后再试。
  如需同时暂停宿主续跑驱动，请按[暂停与恢复说明](../../../guides/first-bugfix-loop.zh-CN.md#5-改成持续查-bug-的工作方式)分别操作并读回状态。

从命令行启动 Workbench 时，裸运行 `loopx workbench start` 默认采用“只连接、不接管”，
避免抢占或中断本机已在长跑的 Core 服务（其上可能挂着进行中的轮次、定时监控或渠道
连接）。本机尚未运行 Core 时，应执行 `loopx workbench start --with-core` 按需拉起或
复用本地 Core，再用 `loopx workbench status` 核对连通状态（详见[快速上手](../../../guides/getting-started.md#open-workbench)）。

## 会话挂起后会自动续跑吗？怎样避免重复写入？

会话挂起时，先确认上一步的结果，再看谁会唤醒助手。
假设助手在提交修复时断线。先在原项目核对分支、提交记录和实际差异。
如果提交已经存在，让助手从验证继续。若推送超时，先核对远端分支的提交，
结果不明时不要重复推送。

用 `loopx todo list --goal-id <goal-id> --todo-id <todo-id>` 查看任务和证据，
用 `loopx task-lease inspect --goal-id <goal-id> --todo-id <todo-id>`
查看谁持有执行权。租约到期不能证明写入失败。
[`quota receipt`](../../../quota-allocation.md#cli-surface) 能核对原轮次的准入记录。
要确认外部写入，还要用原操作标识核对目标系统的回执。

在原项目中恢复同一 Agent，确认[宿主续跑方式](../../../guides/newcomer-command-path.md#choose-the-loop-driver)。
Codex App 需要已启用的自动化，Codex CLI 需要保持可用且已激活原生
`/goal` 的会话。仅看到设置预览时，不能假定助手会自动回来。

## SQLite 练习通过，代表 Core 验证包也通过了吗？

[SQLite 练习](manual-cli.zh-CN.md)无需调用模型。按文末可选步骤，在首次尝试完成任务时省略
`--claim-operation-id "$claim"`，应看到请求被拒、任务仍为 `open`。
带回原领取凭据再完成，检查 `done`、记录的证据和租约释放。

这只验证了本地任务流转。要看 Core 的覆盖范围，先用
`loopx goal-acceptance inspect --goal-id <goal-id>` 核对验收配置，
再核对验收树里每项检查对应的提交和结果。
[VerifyTree](../../../architecture/rfcs/verify-tree-v0.zh-CN.md) 将公开的
L0/L1 检查和可选的外部验证包分开。

用 `loopx machine-config inspect --namespace verify_tree_packs` 查看本机配置。
普通练习无需挂载。若确需外部包，由有权限的维护者在本机预览并应用
[验证包配置](../../../../loopx/capabilities/machine_configuration/verify_tree_config.py)，
核对仓库绑定的版本和清单摘要。即使挂载已核验，也要另查测试结果。
检查可能执行本机命令，
[只运行已审阅、可信且获授权的检查](../../releases/v2.4.3.md)。
未运行的验证包应记为未验证。

## 六项测试都过了，怎样报告一个仍能复现的问题？

在[购物车练习](../../../guides/first-bugfix-loop.zh-CN.md)中，修正免运费门槛后，
如果用小计为零来判断空购物车，六项测试都能通过。再比较 `[]` 和 `[0]`。
前者为空，后者有一件赠品，仍应收运费。若两者都返回零，就有了可复现的反例。

先搜索已有 issue 和 PR，找到同一问题就把复现补在那里。
报告中写清版本、运行入口、最小输入、预期值 `0 500` 和实测值 `0 0`。
只提供可公开的合成示例。提交修复时，先用这个反例补回归测试，再验证修复，
按[贡献指南](../../../../CONTRIBUTING.md)用 `git commit -s` 签署提交。

[社区助手验收题](golden-queries.md)用这些资料核对上手和边界（CQ01–03、CQ05、CQ08）、
机制与实验（CQ11、CQ14）、协作与 FAQ 更新（CQ15、CQ20）。引用答案前，先核对
提问者使用的版本。
