# RFC 草案：用 SQLite 存储多 Agent 协作的 inbox 和 outbox

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **交付成熟度：** `main` 已落地：Core peer mailbox SQLite 存储（[#9880](https://github.com/loopx-project/loopx/pull/9880)）、同机 peer 回程路由原子提交（[#9911](https://github.com/loopx-project/loopx/pull/9911)）、单次请求目录快照缓存与 SQLite prepared statement 复用（[#10666](https://github.com/loopx-project/loopx/pull/10666)）、会话目录瘦身（[#10255](https://github.com/loopx-project/loopx/pull/10255)）与不完整观测后的绑定 Turn 收件箱恢复（[#10643](https://github.com/loopx-project/loopx/pull/10643)）。待评审候选切片（尚未合入 `main`）：开放中的 [#10807](https://github.com/loopx-project/loopx/pull/10807)（替代已关闭的 [#9924](https://github.com/loopx-project/loopx/pull/9924)）提供零 schema 2 ms 时间片让步与 Goal 作用域安全 `SQLITE_BUSY`/`io_busy` 有界重试。**禁止**在 Python 侧继续扩写 `v1..v3` schema 迁移与 `CREATE TRIGGER` 状态机；若真实负载后续确实需要未结事项派生索引，读写两侧必须统一收归 TypeScript Effect 运行时单一 owner。
- **语言镜像：** 本文与 [English](sqlite-collaboration-mailbox-v0.md) 互为语义镜像。

文档开头记录设计决策与合入约束；下文定义与当前 `main` 对齐的持久契约、故障/迁移不变量与验收边界。

## 要解决的问题

发送方交给另一个 Agent 一项工作后，即使双方重启，接收方仍需找回请求，发送方仍需找到原请求结果并确认其是否已消费。随着历史累积，读取一页待办或发现一批到期回传的开销，应主要取决于当前积压与页大小，而非全量历史。

Core 已在请求锁内顺序写入操作记录、冻结回程路由、收件条目与读取/采纳/结果/消费回执。但在存在数千个历史小文件的真实本机环境上，热路径延迟主要来自重复目录枚举、无效文件 `stat`/哈希及共享 Effect worker 饥饿，而非单机 SQLite 表扫描。本设计收敛本地 peer 通信至 SQLite，同时杜绝跨语言 Python/SQLite 触发器状态裂脑。[请求发布](../../../loopx/control_plane/collaboration/peers.py) · [收件与分页](../../../loopx/control_plane/collaboration/inbox_read.ts) · [回传泵](../../../loopx/capabilities/manager_context/roundtrip.py)

Workbench、Goal 权威状态、原生子任务结果和渠道私有 outbox 继续由各自原 owner 管理。[读恢复](../../../tests/control_plane/test_inbox_read_recovery.py) · [回执恢复](../../../tests/test_inbox_receipt_recovery.py) · [Workbench 存储](../../../apps/workbench/packages/daemon/src/store.ts)

## 多 Agent 协作验收

以两个已注册 Agent 的收发交互作为验收单位：A 发起独立审查；B 接手并指出修订项；A 重启进程后按原请求身份读回回复、修改并发起第二轮；B 回传通过结论；A 消费一次并向原会话交付。核对两轮 `request_id` 独立、同操作重试幂等、重复确认后不再重复出现，且跨越进程重启、离线重连、多接收方并发和跨轮次竞争确认时仅最终交付一次。[两轮审查场景](../../../tests/test_peer_collaboration.py)

Inbox、watchdog 与 MCP 读路径的共同不变量：

- 议程有界扫描保证排在已采纳工作之后的待评估请求仍可被发现；当扫描不完整或已提交结果不可读时保留既有唤醒回执，仅在完整且全部可读的扫描确认无唤醒信号后清除。
- 损坏的已发 peer 历史或单个损坏回执按不可用隔离，不阻塞其余经核验的收件与独立请求回传；只有通过核验的结果才会签发绑定轮次的读取令牌。
- 重连后重新核验已采纳 peer 请求的输入摘要（超过 4 MiB 预检上限时保留明确的未核验可见性）；若输入过期或越界则切换至证据恢复提示，同时保持原领取与验收权限不变。[重启回归](../../../tests/test_collaboration_mcp.py)

## Core 首个实现范围

[Core 实现与验证，PR #9880](https://github.com/loopx-project/loopx/pull/9880)

A 的 outbox 与 B 的 inbox 共享同一条请求，B 的 outbox 与 A 的 inbox 共享同一条结果，覆盖 CLI（`request`、`read`、`acknowledge`、`report`、`acknowledge-return`）和 MCP（`request_peer`、`read_context`、`return_result`、`read_peer_returns`、`consume_peer_result`）。

Core 新发起的 peer 消息默认写入同机 runtime 私有目录 `peer-mailbox-v1` 的 SQLite（独立于 Goal provider，默认回滚日志与 `FULL` 同步）。单事务提交请求正文、发送方、接收方及时间戳；以 `(request_id, result_key)` 去重结果，并将终态确认与未消费状态更新原子提交。已有文件授权路由与轮次读取凭证对存量流量保持可读。`main` 已通过 [#10666](https://github.com/loopx-project/loopx/pull/10666)、[#10255](https://github.com/loopx-project/loopx/pull/10255) 与 [#10643](https://github.com/loopx-project/loopx/pull/10643) 解决目录缓存、语句复用与不完整观测恢复，待评审候选 [#10807](https://github.com/loopx-project/loopx/pull/10807) 在其基础上补充 2 ms 时间片让步与忙锁有界重试，而不引入 Python 侧 SQLite 触发器或多代兼容矩阵。

### 同机 peer 回程路由

SQLite 不可变请求内直接携带原发送者、接收者和作用域，同机本地回程路由在同一提交内同步可见，无需额外写入独立路由文件（[#9911](https://github.com/loopx-project/loopx/pull/9911)）。冷反向导出负责重建旧版路由并在路由快照冲突时中止；同机结果回传校验本地 peer 路由并拒绝路由类型、渠道或会话接收人冲突。

## 默认行为和长期演进

- **单机团队：** 新发起的 Core peer 消息默认进入 runtime 专用 SQLite，发件、写结果和终态消费采用由 Goal 生命周期围栏保护的短事务；Agent 执行、渠道调用与重试退避位于事务之外。投递回执、工作租约和验收决定保持各自独立事实。
- **更大的本地团队：** 若真实负载证实存在邮箱积压瓶颈，应在 TypeScript Effect 单一读写 owner 内通过到期查询索引、有界协作时间片与活跃接收方公平调度优化，并在确认必要且读写归一至 TS 后再考虑派生未结索引或全版本验证通过的 WAL，禁止在 Python 侧叠写跨语言触发器状态机。
- **跨主机团队：** 进程重启与短暂存储不可用按本地恢复；多主机拓扑与百 Agent 规模演进应转向带持久化复制、写者代际与可重放中继回执的显式共享远端存储，而不应继续堆叠单机 SQLite/File 双写复杂度。

## 建议的事务边界

每个本地 runtime 的私有 `manager-context` 目录维护一个专用 SQLite 数据库，启用外键、回滚日志、`FULL` 同步与既有目录权限；Goal 的 File、SQLite 与 PostgreSQL 后端继续保留 Goal 作用域与权限。

| 持久事实 | 主键、索引与写入时机 |
|---|---|
| 发起操作、请求和回程路由 | 沿用 `operation` 地址与 `request_id` 唯一约束，冻结规范化指纹与原路由，在一个事务内同步完成发送登记与接收可见性。 |
| 收件与处理 | 存储目标作用域、请求实体与不可变读取/决定回执；按作用域、接收者与游标键维持分页，不重复存储正文。 |
| 结果与待投递记录 | 以 `(request_id, result_key)` 唯一标识结果，原子提交结果与原目的地待投递记录，由既有适配器执行跨存储或渠道投递。 |
| 投递、读回与消费 | 分离保存冻结意图、尝试标识、渠道定位符、回读证据与绑定原轮次的消费决定；保留 deferred 可见性与读 token/作用域校验。 |

外部网络调用严禁放入数据库事务：短写事务先以递增代际领取到期工作再派发渠道，超时/歧义通过回读核验（`verification_required` / `explicit_unverified`），仅在渠道明确证明外部写入前即已拒绝时才可安全重试同一投递。[投递契约](../../../loopx/control_plane/collaboration/return_delivery.ts) · [渠道回读行为](../../../loopx/capabilities/manager_context/README.md)

### Peer 租约接管

关联 Todo 更换租约持有者后，已采纳请求仍保留原接收方与 Todo 引用。读回可在不暴露后继者身份或私有 Todo 正文的前提下区分已确认交接上的未结/完成工作；Todo owner 仅在租约到期后允许接管，拒绝旧租约的迟到完成，并要求新接手者先通过独立制品校验。[File 与 SQLite Goal 回归](../../../tests/control_plane/test_peer_lease_handoff.py)

## 团队运行时的长期演进

| 顺序 | 要交付的默认行为 | 验收证据 |
|---|---|---|
| R3 · 双 Agent 收发可续读 | 普通 Inbox 游标绑定 runtime、精确 Goal（若存在）、发起者与已知当前轮次，无需先确认前页即可续读。 | 积压超过 20 条时，CLI/MCP 可不消费首页而读到尾页；MCP 重启后同轮次继续使用原游标，异源或新轮次不可复用。 |
| R2/R3 · 真实工作可接手、接续和回传 | 邮箱交付、Todo 租约与独立验收保持分立；仅唤醒有权限且有预算的绑定接收方并合并重复唤醒。 | 双 Agent 在重启、纠正、争抢租约、过期结果、Stop 与延后回传下完成依赖交付，且无需人工重述上下文。 |
| R7 · 单 runtime 规模验收 | 有界时间片扫描并保持 TS 为未来索引唯一 owner，缩减热路径兼容 I/O，并将 Goal 锁仅收窄至提交时权限校验。 | 在固定与增长积压下对照 2–100 活跃 Agent 的排队/验收尾延迟、写等待、重复副作用与人工介入次数。 |
| R5/R7 · 多主机验收 | 每个独立团队或 Goal 权威域对应唯一权威 runtime，触及容量/可用性边界时迁至带围栏与故障切换恢复的共享远端存储。 | 在发件与回传期间注入主机丢失/分区，证明旧领取者被围栏拦截且不产生重复受保护副作用。 |

接收方已知原请求 ID 时可直接通过 `read_context(request_id=<id>)` 或 `manager-inbox read --request-id <id>` 精准读取并沿用原权限校验，无需线性翻页。[Core 路线图及验收](loopx-overall-roadmap-v0.zh-CN.md)

## 故障验收

已启用的 Antigravity watchdog 复用 CLI 的 registry 与 runtime 解析规则（含 `@host-global`、`source_session_v1`），在空闲检查绑定会话后向 Core 请求调度准入，每会话最多维持一条带作用域去重键的在途唤醒保留记录，并在发送响应歧义时按页回溯宿主轨迹找回精确回执。[Antigravity watchdog](../../../loopx/hosts/agy/host_runtime.py)

| 注入点 | 重启后必须观察到 |
|---|---|
| 提交前终止；提交后响应丢失 | 提交前无可见请求；提交后用原操作键重试只返回单一 ID 与单一条目。 |
| 读半页退出；多消费者竞争决定 | 重放原游标保留已提交回执；冲突决定不能覆盖原决定。 |
| 写结果后退出；渠道已收但本地确认丢失 | 未派发义务保持可发现；歧义外发在核验前阻塞后续更新越序。 |
| 原对话落盘后 App 重启且 peer SQLite 不可用 | 仅在匹配原会话消息与轮次时按冻结路由核验并结算 File 归属结果，只向原会话交付一次。 |
| peer SQLite 锁占或缺失时的 File 请求操作 | 匹配获授权 Goal/Agent 的 File 归属请求可按既有围栏读取、采纳与回传；混合/peer 条目清晰报告不可用。 |
| 渠道延迟超租约伴随接手者并发；或写前明确拒绝 | 旧持有者迟到本地提交被围栏拦截；歧义外发等待回读核验；写前明确拒绝才允许单次安全重试。 |
| 库文件丢失、已初始化目录丢失、页损坏或未提交溢出 | 保留损坏现场，由同级初始化标记拦截静默重建，未提交事务由 SQLite 回滚恢复至上一次已提交态。 |
| 写锁竞争、磁盘满、读取回执损坏或原路由撤销 | 有界重试/显式失败且不虚假成功或跨会话改投；隔离损坏条目同时返回健康条目，修复字节后恢复原令牌。 |

## 迁移和回滚

- 初始化标记记录 SQLite 存储启用状态并随冷备份保存；正向导入与反向导出均先在私有暂存副本校验表结构、完整性与外键，再执行原子切换。
- 切换前盘点全部活跃写者（App、CLI、MCP、后台泵），通过版本围栏封禁旧写者，核对条目数、摘要与本地回程路由同发件操作一致，任何时刻禁止双写端并行。
- 首次 SQLite 写入前可直接撤回存储选择器；之后须先封禁写者、完整反向导出增量（含未核验派发记录）并验证旧读端接续，禁止用过期备份覆盖切换后新消息。

## 性能验收与评审决定

在相同硬件、同等级持久保证（`FULL` 同步）、载荷分布与真实 File/SQLite 混合目录下对照冷启动、热缓存与并发写者；晋升门槛要求在不引发写回退的前提下可测量降低热读首页与回传泵 p95，零漏件与重复消费，且任何后续热路径缓存或未结索引优化必须收敛在 TypeScript Effect 单一 owner 内。

*（为保持架构规范简练并与 `main` 对齐，早先版本的合成压测表格与本机分阶段演练流水已从正文裁减，完整历史测量记录保留于 Git 历史；重型多进程崩溃重放与万级压测应独立归入黑盒契约/集成验收层，而非常驻主仓 Python 单元单测。）*
