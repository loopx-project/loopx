# RFC：可组合状态机与恢复验证（v0）

- **RFC 状态：** 已接受
- **替代 / 关闭：** 无
- **Verify Tree 扩展：** 提案，见[验证与验收](#用-verify-tree-验收语义状态转换)
- **交付成熟度：** 部分实现；已有有界 Turn 恢复验证，完整 M2 仍开放
- **作者 / 负责人：** 控制面领域维护者与测试维护者
- **创建：** 2026-10-01
- **最近规范修订：** 2026-10-08
- **实现基线：** `98acf52e7e41c193959bd45db622c65298273714`
- **相关契约：** [Effect Interpreter](agent-loop-effect-interpreter-v0.zh-CN.md)、[TS 迁移](typescript-control-plane-migration-v0.zh-CN.md)、[共享权威](shared-goal-authority-state-provider-v0.zh-CN.md)、[质量分层](../../development/testing-and-quality.md)、[总路线](loopx-overall-roadmap-v0.zh-CN.md)
- **语言镜像：** [English](composable-state-machines-recovery-verification-v0.md)

## 文档地图与维护契约

第 1–10 节定义设计与验收合同，第 11 节定义交付，第 12 节记录未决事项。
接受设计不等于实现合格、改变默认值或授权晋升。两种语言互为语义镜像，同步维护。切片交付后的
日期证据写入现有领域 RFC ledger，不创建第二份任务账本。

## 1. 决策摘要

沿已有领域 owner 验收一条完整恢复旅程。纯 TypeScript 决策、typed effect 与持久
receipt 是实现接缝；有界可执行模型提供独立预期。模型只用于测试，不成为第二个
生产 scheduler 或状态 writer。

从一个工作项的 ownership、执行、writeback 与 settlement 开始；有真实 caller 后，
再扩展 successor 调度和结果投递。Verify Tree 扩展提案描述如何在这些工作中保留
并演化规则和证据，并把方法用于其他领域。复用 conformance fixture、quality catalog 与
PR 证据。本 RFC 不增加产品 capability、provider、wire schema、运行开关或审批流程。

## 2. 问题与动机

一个合法 Todo 转换可能留下未结算的 Turn；writeback 提交后丢失响应可能诱发重复
effect；gate 解除后 successor 可能一直 quiet。逐个 owner 的局部测试不能证明这些
边界之间的因果关系。

合法 Host result 也可能携带错误产物。失败证据须在更多工作依赖它之前到达所属
准入和恢复路径。进程恢复、journal 阶段推进或接管成功，都不能单独证明业务错误
已被修正。

### 不变量

- 每个领域转换只有一个 owner；projection 和 receipt 不能铸造新权限。
- Todo 完成、Turn 结算、Goal 完成和结果投递含义独立。In-flight writeback 可以
  结算 Turn 而不完成 Todo；Monitor closeout 可以不扣 quota。
- 重试保留逻辑 operation 与 payload 绑定；新 intent 不继承历史 receipt 的权限。
- 过期或已转移的 executor 不能提交新的受保护工作；历史回读与当前执行权限分开。
- 提交不确定性保持显式，直到所属 readback 能够解决。
- 投影失败不撤销已提交事实，也不授权重复执行其外部 effect。

## 3. 范围与非目标

范围包括领域组合合同、有界序列探索、故障注入、独立 oracle 和生产入口一致性
验证。它归属总路线 S2/S3/S10 与既有 R1 恢复工作。

不包含全局状态枚举、通用 workflow DSL、通用 effect monad、完整模型推理验证、
全局 event sourcing、新 authority store、活跃 Goal 迁移、自动启用 provider 或
无条件活性保证。

## 4. 当前系统契约

`effect_program.ts` 拥有 settlement identity、有序 reduction 与 receipt；
`turn_driver/settlement.ts` 拥有 Turn settlement interpretation。Coordination 拥有
Todo/lease 事务；quota、scheduler 与 delivery 保留各自账本。共享权威 RFC 已明确
这些账本的组合不等于一张 coordination aggregate。

现有 `tests/control_plane_ts` conformance 测试族与质量指南已覆盖有价值的失败、
重放和真实后端。它们可被复用，但不能证明全部交错执行或端到端活性。语义词表
注册表检查有界源码性质，声明不变量不等于执行时序证明。

## 5. 提议架构

### 归属与权威

每个选中领域在现有合同与验证矩阵中指明状态／决策 owner、接受的命令或观察、
前置条件、effect、提交点、receipt 和下一消费者。不得把生产转换实现复制进模型
作为预期真相。

实现分三种责任：

1. 将外部和历史数据解码为合法领域值。
2. 从不可变 snapshot、command 与显式的 authority 事实进行决策，返回 typed
   decision 或 effect 描述，不执行 IO。
3. 在既有权威边界执行，重验相关前置条件，持久提交，再把 receipt 交给下一决策。

Schema 合法和纯决策都不能证明 snapshot 当前有效。锁、CAS、source witness 和
provider acceptance 继续由各自执行边界负责。

### 状态模型与 schema

使用[状态分类](../../product/core-control-plane/state-definitions.md)：持久领域状态、
派生决策、执行／结算阶段及读取投影。独立维度用积类型，受约束的互斥分支用和
类型。不得为了测试方便而持久化可推导 flag。

测试模型只抽象所选不变量需要的身份、状态与依赖，声明有限 actor／resource 数量、
轨迹上限、故障和省略的行为。模型动作绑定公开命令或生产事务入口，转换后独立
回读。本 RFC 不要求增加生产记录或持久字段。

### 命令与恢复生命周期

在所选旅程支持的范围内，至少覆盖：dispatch 前拒绝、commit 前中断、提交后丢
响应、精确重试、冲突重试、lease 转移／过期、effect 执行中取消、重启与展示延迟。

取消按领域合同阻止后续获准 dispatch，不抹掉可能已提交的外部结果。恢复沿用
同一 operation identity。Unknown 必须 reconcile，不能换身份或盲目重试。
纯决策回放、receipt 恢复和假设模拟遵循
[Effect Interpreter](agent-loop-effect-interpreter-v0.zh-CN.md) 的独立合同。

### 检测、控制与恢复证据

下表是组合情形，不是新的共享错误枚举或生产事件账本。可选评估遵循
[有界检测合同](optional-semantic-assistance-jev-v0.zh-CN.md#检测结果与所属规则的衔接)，
受影响证据的当前使用遵循[对齐 §3.8](shared-goal-alignment-and-governed-amendment-v0.zh-CN.md#38-失效证据与受影响消费者)。

| 观察与所属证据 | 可采取的控制 | 恢复需要的证据 |
| --- | --- | --- |
| 身份、权限或 lease 检查失败 | 拒绝新的受保护执行/提交；仅按已资格化 Host 合同停止所拥有进程 | 当前合法 owner 与有效前提；旧输出不授予新权限 |
| 类型化瞬时 Host 故障 | 既有有限重试政策、同一逻辑 intent 与已检查次数预算 | 当前准入与已解决的效果不确定性；退避不证明修复 |
| 独立 task/acceptance 检查发现具名 criterion 失败 | 阻断该范围的成功验收/结算；保留失败 candidate 与原身份 | 实际修复或合法重规划，再按当前依据检查 criterion 及声明输入 |
| Validator 不可用、无定论或必要输入不可读 | 保留证据缺失与既有 fail-closed gate | 取得可用证据；无法检查不等于内容为假 |
| Observer/模型怀疑偏离 | Advisory，或显式启用的既有 replan 路径 | 领域调查/当前验证；信心或未触发信号不解除已确认失败 |
| 显式消费依据失效/不可用 | 在所属依赖/验收边界拒绝新的当前使用；保留历史与无关工作 | 当前获准来源与 consumer eligibility；语义失败已确认时另需 criterion 重验 |
| Provider 效果未知 | 保留 intent，阻断后续效果 | 同 operation 的权威读回；不能生成替代身份 |

每条恢复轨迹保留：被质疑的 criterion/前提、source 与 validator basis、受影响
Goal/Todo/Turn/artifact/effect 身份、已提交或未知效果、获准下一步及解除限制所需
检查。复用已有记录与字段，不设计通用 wire packet；必要扩展归真实 producer 和
consumer 所有。

JSON 与 hash 正确的错误计算结果，仍不满足计算正确的 criterion；文件存在不能
验收更强的主张。声明 verifier 须绑定版本、范围与当前来源，悄悄放宽检查不算修复。
不可执行的 criterion 应指明获授权评审与决定性证据，不能把另一个模型的信心当
证明。在会产生后果的验收/使用前及相关依据变化后检查，并明确成本和覆盖限制；
不要求验证每个隐藏推理步骤。发现较晚时，区分被阻止、已经提交和仍未知的效果。
本地恢复不能隐式补偿其他 provider 的效果。

```text
观察 + 声明的 criterion/source basis
  → 所属检查：失败、证据不足或有界疑虑
  → 原身份下的有范围准入/验收决定
  → 获授权修复、重规划、接管或同 operation 对账
  → 当前验证 + 未解决效果读回
  → 继续合格工作，或保留可见的有范围限制
```

箭头组合既有 owner，不创建全局状态机。接管尚未完成的修复任务，不要求先通过
完成 validator；要求当前归属、如实传递失败/未知事实和既有执行准入。声明恢复
之前，接收者须独立满足受影响的完成/使用条件。

最近可信恢复点是**具名且经过验证的依据**：身份、声明产物/来源版本、适用验证与
效果 receipt。若只保存阶段 journal，就只能声明阶段恢复；产物、版本或验证范围
缺失时，应明确限制，在既有权限内重建和重验。这不等于自动回滚 workspace 或
任意外部状态。Replan 接受、context 送达、流程继续和业务恢复保持独立。

### 安全性与有条件推进

每个被探索前缀都必须满足安全性。推进断言显式写明适用前提：provider 最终可用、
当前合法 owner、足够预算、最终送达、公平获得运行机会等。用户 gate 或永久不可用
provider 会使相应前提不成立；必须暴露这个事实，不能判定为成功运行。

有界探索可以在声明的调度内验证完成或找到反例，不证明无界最终推进。形式活性
结论需要带公平性前提的模型与证明，以及明确的实现一致性论证。

### Provider 合同

相同语义场景在每个受影响且声称支持的 backend 上通过真实 durability boundary
执行。各 provider 的 crash／ambiguous 注入方式可以不同。遵循真实后端门禁；
内存 store 不资格化 PostgreSQL、SQLite 或 File。外部效果保证仍由
[provider acceptance](provider-effect-acceptance-v0.zh-CN.md) 拥有。

## 6. 备选与选择

保留案例回归，在已证实缺口附近增加序列探索。通用模型扩大状态空间并模糊 owner；
只有局部测试则会漏掉跨域义务。小模型与生产 adapter 形成可审阅的中间边界。
只有在能降低所选切片验证成本时，才引入模型测试库或形式检查器。

## 7. 安全、隐私与兼容

使用合成隔离 Goal、可丢弃 store 与受控 provider；不需修改活跃 Goal、实际对外
通知或付费模型调用。公开反例只包含有界合成事实，不含用户 transcript。保留 wire
版本、omitted/null/clear 区别、receipt identity 与 feature-off 行为。改变这些
语义仍需既有 owner review，测试模型不能授权。

## 8. 迁移与回滚

先定义独立不变量，再用同一真实入口比较 pinned base/head，切换一个完整 owner
并删除重复规则，只保留必要兼容 reader。通过切片原有协议回滚；本 RFC 不授权
数据迁移。

## 9. 验证与验收

| 主张 | 证据 | 必须结果 | 边界 |
| --- | --- | --- | --- |
| 内部状态合法 | 编译期负例与 decoder 测试 | 拒绝非法组合，保留支持的 wire 输入 | 类型不等于权限 |
| 决策确定 | 同一可信 facts/command，加输入隔离检查 | 决策相同，可观察输入不变 | 所选纯内核不 IO、不读时钟 |
| 组合安全 | 独立模型上的有界动作／故障序列 | 无 stale commit、重复扣记或虚构 receipt | 声明探索值域及省略项 |
| 恢复推进 | 依赖可用且公平的具名调度 | 原工作恢复或进入合同定义的可见 gate | 不声称无界活性 |
| 实现一致 | pinned base/head 生产入口轨迹及独立持久回读 | 保留预期语义，有意变化独立论证 | 必须真实受影响 backend |
| 测试敏感 | 历史缺陷或刻意语义 mutation | 修复前／注入后失败，修复后通过 | 不从候选输出生成预期 |
| 用户接续 | 受影响 CLI 与打包 App/Lark 旅程 | 状态、下一动作和原上下文结果真实 | 未覆盖入口明确未资格化 |
| 业务错误控制 | 身份/hash 合法，但内容违反声明 criterion | 独立失败阻断该范围新的成功验收/使用 | 仅发现报文格式非法不够 |
| 恢复依据 | 检查与恢复之间产物、verifier、criterion 或 source 改变 | 旧成功不验收新依据；未知效果仍须读回 | 不声称任意文件/外部效果回滚 |

在既有 PR 证据中记录 seed 或确定性枚举、轨迹上限、归一化观察、失败／跳过数和
最小反例。缩减不得丢掉触发故障的因果前提。只长期保留保护持久行为的反例；
一次性 base/head 比较设施在兼容价值结束后退出。

### 用 Verify Tree 验收语义状态转换

Verify Tree 记录用户成果为何可验收、哪些行为保护这一结果，以及什么证据可以判定
这些行为。目标、约束、洞见和反例可以随实现演化而保留下来。树引用各自权威维护的
合同、测试、证明和测量。多条分支可以引用同一版本的共用规则。每个分支要能指出
由谁负责，以及哪份证据作出判定。

- **目标**：记录用户真正要的结果，以及项目希望保留的取舍。
- **约束**：说明所属 owner、作用域、触发事件、预期状态或效果，标明必需检查、
  条件性适用和性能预算。规则理由应让维护者能够直接评审。
- **洞见与反例**：保存观察、成立条件、反证及可复跑的小样本。洞见须经所属合同
  评审才升级为必需规则。正常对照也要保留。
- **证据**：引用原来源，固定相关条款、代码或产物、verifier、工作范围和运行条件。
  规则变化时保留版本，过去的结果仍可作为历史读回。依据变化时复核受影响的消费者。

合并结论成立，需要每个适用的必需子项都有合格证据，绑定同一当前候选或来源世代，
以及同一验收依据，并符合各自声明的 verifier 和范围。只有 owner 明确允许等价
替代的检查，才可任选其一。即使其他子项失败或不可用，已验证的子项结论仍可在
自己的范围内使用。唯一、没有其他结果、覆盖完整等判断需要正面的
完整性证据。分别记录明确失败、证据不可用和已说明不适用。可选诊断和性能改善
无法抵消必须守住的行为。

### 形式化在 Verify Tree 中的位置

形式化让选定的规则精确到机器可以检查。先从用户目标与可读反例出发。若高影响规则
涉及事件交错、身份、时间或复杂状态组合，且单靠样例覆盖不够，就把它形式化。
需要定性判断的条款保留判断者和声明的依据。模型取能表达反例的最小范围，写清
状态、合法事件、准入条件、效果以及假设。评估模型结果时也要看它与实现的映射覆盖。

| 要回答的问题 | 方法与证据边界 |
| --- | --- |
| 数据能否表示非法状态？ | 用类型和解码测试拒绝非法状态及不兼容的报文形式。当前权限仍由实际效果边界复核。 |
| 各自合法的事件组合后会不会出错，或让工作永久等待？ | 用有限枚举或 TLA+/TLC 探索关键顺序，对每段已探索轨迹检查安全性质。检查推进时明确可用性、公平调度等前提。有界结果只支持其模型和假设。 |
| 稳定的纯规则是否对整个输入域成立？ | 谓词和输入明确时，可用小型 Lean 证明，例如租约截止时间的计算。证明覆盖模型命题。提供时间、身份等事实的适配层仍需实现证据。 |
| 候选是否实现了规则？ | 把模型事件和观测对应到真实命令和持久状态 owner。用状态序列生成、确定性回放和故障注入，按独立预期判定。在声称覆盖的各后端或宿主读回实际效果与保留状态。 |
| 开放式成果能否验收，或优化是否有用？ | 用领域独立 verifier 或已声明的人工判断验收。用配对测量判断可观察范围内的成本和效果。 |

不可逆提交、观察到回执、发布后继只要可能交错，就要分开。把动作看成原子的模型
可以用于说明规则本身。若要验证崩溃或并发，模型需要展开实际存在的间隙，再把故障
注入对应实现边界。保留最短失败序列和正常对照。也可用有针对性的变异检查，确认
缺少护栏时回归测试确实会失败。
[Resonate 规格](https://github.com/resonatehq/resonate-specification/blob/6b120adc47a45f5b2e796fede1ae6b245e1a6d66/README.md#layout)
展示了抽象模型、展开事件交错的模型和实现轨迹检查各自提供的证据。

例如，可以为受树约束的折叠写下一条形式化不变量：每次实际折叠时，所有适用的必需
叶子都有绑定同一当前依据的通过回执。只改变一张回执的候选或验收版本，其余叶子
保持不变，参考模型应保留原始上下文。再通过真实宿主回放核对实际交换决定、保留
字节和读回。模型、映射和运行证据分别引用。

受影响的改动先跑廉价检查。把更深的探索与真实宿主回放集中在有后果的转换及已声明
的故障边界。复用已有 runner，并记录工具版本、模型到代码的映射和覆盖边界。
推广新 verifier 前考虑获取、评审、维护及重复执行成本。这是开发与验收设计。
运行时调用仍由现有能力和验收权威决定。

### LoopX 自举分支与迁移

**PR 评审依据可信。** 用户要能据可信证据决定当前 PR 版本的下一步。
[已合入的精确版本评审改动](https://github.com/loopx-project/loopx/pull/9546)中，
[排序证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardExactHeadReviewOrder.lean#L39)
检查记录保留、UTC 排序与平局，以及影响裁决的时间不可读时如何回退。
[链接归属证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkCorrelation.lean#L35)
区分唯一节点 ID 直接匹配和须证实读取完整、匹配唯一的后备方案。
[分页证明](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/regression/StewardReviewLinkPagination.lean#L50)
与[实现测试](https://github.com/loopx-project/loopx/blob/efe95e61d70a2f8e5cc6cb60d5eca409eee49013/tests/test_steward_pr_merge_and_review_signal.py#L470)
分别支持有界读取规则及其在实际评审记录上的映射。全量结果不可用时，精确匹配
仍可在自己的范围内使用。

[分页候选](https://github.com/loopx-project/loopx/pull/9548)提供了一个
[反例](https://github.com/loopx-project/loopx/blob/973f8178c2a3309071880d7c8c9f16ae8c8973ee/regression/StewardPrSignalPagination.lean#L1496)：
各页总数相同、ID 互不重复，仍可能混入两代数据。读回无法确认一致时保留上一次
可信观测。经确认的完整空列表是不同的结论。在 owner 验收前，按候选证据保留。
GitHub 分页与评审语义由 Steward 分支负责。

**安全折叠上下文。** 复用组合规则，再为这个领域配自己的证据。给消费者一组
表面上全部通过的必需回执，其中一张绑定旧候选或旧验收版本。
按 [VerifiedClose](verifier-hook-co-design-v0.zh-CN.md#3-verifiedclose) 核对当前候选、
验收依据、verifier 版本、Goal/Todo、父纪元和子作用域中适用的各项。证据部分缺失、
陈旧、失败或不可读时须 `KeepRaw`，并给出作用域内的原因或可读反例。普通完成回执
无法建立独立验收。当前验证通过后仍须满足没有未结义务及后续对原材料低依赖的条件。
[Stage-then-Swap](history-working-set-context-policy-v0.zh-CN.md)
再核验有界预取和安全且有收益的替换。验收通过、具备折叠资格、宿主实际交换上下文
分别观察。真实宿主回放要有当前版本的正常对照、父前缀逐字节一致和私有证据隔离。
模型可建议采用何种上下文策略，由宿主和所属合同准入并执行。

**Turn 恢复与后继准入。** 分别保留原操作和租约世代、持久提交、回执读回、后继
发布与准入、结果送达。按各自证据边界验证下列情形。

| 检查 | 事件顺序与预期观察 |
| --- | --- |
| 原效果恢复 | Provider 已提交、响应丢失、进程重启。先读回同一 operation。已提交则返回原回执且不重复扣额。确认未提交且当前有权才可沿原身份重试。结果未知则保留待核对状态。 |
| 陈旧租约世代 | 旧执行者的首次写回送达前，新租约世代已生效。拒绝旧世代新的受保护效果。历史回执仍按自身的权限规则读回。 |
| 陈旧的后继证据 | 后继已记录，但迟到的 ACK 被使用前，后继已转交或延期。对于依赖后继证据关闭原 Turn 的重规划，拒绝用这条证据作当前判定，保留原恢复身份，后继 Turn 独立准入。 |
| 有条件推进 | 持久状态可读、适用门禁解除、当前权限与额度可用、调度有公平机会时，检查恢复后符合条件的后继能否运行。保留前提和实测结果。 |

现有[有界 Turn 模型](../../../tests/models/turn_recovery/README.md)将结算抽象为一步。
[恢复状态机测试](../../../tests/control_plane/test_turn_recovery_state_machine.py)
覆盖生成序列和持久读回，[租约截止时间模型](../../../tests/models/host_lease/README.md)
证明部分纯规则。以上是组合验证的起点。联合行为还要用同一批反例在受影响的生产入口
和后端回放。
相邻的 Quiet-Turn 与重规划边界复用共享工作契约。用受管 Turn 与原生 quota 两个
入口对照三种情况：状态未变且允许等待、状态未变但必须重规划、写回已持久化。
对照分别读回宿主启动次数、原 Turn 绑定与扣额次数。

### 以通过行为约束为前提比较效率

[行为约束与效率微基准候选](https://github.com/loopx-project/loopx/blob/5b72966c4d42631a605a9bfd95f144df22aff977/benchmark/microbench/README.md)
有三个有界子目标：能恢复决策需要的上下文，改变工作集时保留失败事实和未结义务，
以及保护执行权限与重放安全的结算。确定性检查和模型消费探针各自支持不同结论。
真实宿主的联合运行需单独验收。任一实验臂未通过必需行为时，保留数字用于诊断，
暂停效率结论。

以窗口容量为目标时，报告峰值占用，并在有效窗口已知时报告最小余量。注明逐请求
输入代理值。观测不到的窗口分母或不完整的全程遥测保留为未知。累计输入、缓存与
未缓存输入、输出、墙钟时间、工具与模型往返、恢复及验证成本分别报告。首包更小
可能增加补读，窗口峰值更低也可能延长耗时。对照应有相同的验收成果、起点、宿主、
模型与预算。开关效果用同版本 A/B，版本效果固定开关做 base/head，同条件重复 A/A
估计噪声。历史读数和失败保留当时的运行条件。

### 三个循环如何演化

1. **任务内提升。** 验收对照固定树版本和作出判定的 verifier。用廉价检查及反例
   选择下一步修复。在更强的证据能改变准入、验收或后续行动时再调用它。
2. **改进验收树。** 将反复出现的边界情况或洞见补成有旧失败、预期判定和留出对照
   的规则。对同一批轨迹回放新旧规则，记录漏检、误拒和新增成本，由所属 owner 评审。
   缺少合适 verifier 的领域可先构建诊断或便宜的代理检查，再用独立的强检查与留出
   样本校准。强检查和证据应在求解者写权限之外。对应关系变弱时，代理只作建议，
   直到重新验证。
3. **基于同一棵树重写。** 冻结树、样本与测量设定。候选按可回退的切片替换，从
   真实入口与原实现对照。先通过必需行为与恢复检查，再比较独立验收的成果和完整成本。
   评估控制面或 verifier 的改进时，使用有同等可用独立检查的强 Stop-Hook 对照，
   说明验证能力上的任何差异。构建 verifier 的成本与重复执行的开销分别记录。

LoopX 是首个领域。新领域可以复用目标、版本、组合和证据规则。领域 owner 提供
具体状态、verifier 和获准使用的样本。跨领域只携带获准的回执与引用。首轮接入两条
评审证据，并在一个真实折叠入口回放旧版本回执。映射能够产出可评审的证据后，再扩大
宿主与任务覆盖。

## 10. 运维契约

不增加服务或操作步骤。现有状态／投影合同暴露 pending work、unknown effect
和投递失败。资格报告绑定精确实现与 backend；模型通过不改变 runtime profile
的晋升状态。

## 11. 规范性交付计划

| 里程碑 | 交付 | 前置 | 出口 | 回滚 |
| --- | --- | --- | --- | --- |
| M1 | 一条 typed decision／settlement 边界拒绝非法状态 | 真实 caller 与独立不变量 | 类型、decoder 兼容及公开路径证据；不声称完整组合 | 撤销有界替换 |
| M2 | ownership → writeback → settlement 恢复序列 | M1、具名真实 backend 与故障接缝 | 有界轨迹、敏感性、重放／转移／崩溃回读 | 保留持久回归，撤销规则变更 |
| M3 | successor 调度与原上下文送达 | 真实 scheduler／delivery caller 与 M2 合同 | 有条件推进及受影响打包 UI/CLI/Lark 证据 | 既有 delivery 回滚 |

执行沿用领域任务与总路线 checkpoint，不要求无关迁移先于有界修复完成。

[Monitor 静默到到期 checkpoint](ledger/typescript-control-plane-migration-v0/2026-10-02-monitor-quiet-due-recovery.zh-CN.md)
记录有界 CLI 重放／successor 证据，并明确 M2／M3 尚未覆盖的部分。

### Turn 结算资格范围

Turn owner 现在先由 TypeScript 判断 provider 返回值和回读，再允许 Python
checkpoint、撤销被拒绝的尝试或重试已确认 absent 的 effect。
`settlement_provider.ts` 在既有 Turn 领域内持有纯规则；Python 保留 callback
调用和 journal IO。原先的提交／回读分类分支和 completion 结果包装器随迁移删除，不新增 capability、
provider 或通用 effect executor。

有界探索覆盖三个顺序 effect（writeback、quota spend、terminal closeout），
在 effect 提交或 checkpoint 前后中断一次，经历一次 unresolved 回读等待，
再显式重试 failed turn、解析结果并精确重放。
`tests/test_loopx_turn_settlement_recovery.py` 使用生产 Turn 入口、真实 File
journal 和持久化的**合成** provider ledger。独立预期要求每个逻辑 effect
只提交一次、阶段有序、未知期间保留 prepared、不重复运行 host，并在回读明确后
有条件推进。四个非法 completion／identity 用例在改动前的固定版本上复现了
先 checkpoint 后校验的问题。

`tests/test_loopx_turn_driver.py` 还在隔离 File 状态中使用真实 CLI writeback
和 quota provider，注入 journal checkpoint 丢失，并独立回读 run index。
TypeScript 测试按步骤枚举合法／非法证据。异常模拟进程中断，不证明断电持久性。
这些检查限定于 Turn／provider／journal；lease 转移、过期 owner 竞争、
PostgreSQL authority、successor 调度和 App/Lark 送达尚未覆盖。因此 M2 仍开放；
后续沿用现有 ownership-to-settlement 验收，在真实 lease／GoalRef fence 下
补齐，再进入 M3 的实际送达 caller。

### 基于源码的实现顺序

以下表格记录既有 M2/M3 与路线图 R2/R3/R4 的独立组合边界；候选 checkpoint 不表示已安装能力或完整 M2 验收。源码基线为 `233cc76fd22760947d73e1501032b8b77e28148b`。

| 有界结果 | 既有入口与 owner | 当前 checkpoint 与决定性出口 |
| --- | --- | --- |
| 声明来源链失效阻断当前使用 | `Delegations.read/start`、`delegation_results.py`、`delegation_result_use.ts` | `current_use` 区分历史完成和当前资格。新派发、采用与结算共用来源链检查；原 operation 重放只读回。File/SQLite 三层来源反例和打包团队证据页验证撤回、原因、输入引用与修复后重读。 |
| 独立检查失败可复核原任务 | `executor`、`task_validation_failure.ts`、canonical controller JSON、`Delegations.revalidate` | 已资格化 task-postcondition 失败保留 repair/replan；旧记录仍 generic repair。CLI/MCP/App 显式复核原 Turn 的缓存结果，未修复继续失败，修复产物后沿原效果结算；持久化复核意图及原提交回执支持响应丢失后的同一执行恢复，不重复 Host 或扣额度。 |
| shadow 说明条款及观察范围 | progress-review receipt/context、`progress_review_evidence.ts`、canonical acceptance inspect | 可选择任务当前规范 criterion；精确 GoalRef 保持实例身份，任务变化或实例重建撤回旧判断。独立旧核心只保留手工研究的旧格式；规范 scope 不降级。显示独立维度、净文件变化覆盖、缺失及存储未知。默认 off 和 assist 既有触发规则保持不变。 |

`validation_failed` 的 controller 扩展来自 canonical JSON、生成器和既有词汇定义；
未手改 generated code。独立细节须来自原 validation 边界，矛盾状态不被接纳；
Host 格式错误不会冒充后置条件失败。`revalidate` 是显式有副作用的恢复操作，
不是只读检查：通过后会继续原有结算。实际代码修复仍须当前执行权限；本次复核
不会编辑代码、自动重跑模型或换 Agent。未解决的 unknown effect 仍由原 journal
恢复规则对账，替代 validator 不能清除它。

`validation_stage=task_postcondition` 的 failed-Turn retry 已会复用缓存 Host
result，只重跑 validation，不再次调用 Host。**实际修复工作**需要自己的当前有界
执行准入，然后复验。Acceptance owner 已提供 criterion/verifier pins 时复用它们；
未保留验证依据的 generic command 不能仅因退出码为零就成为持久业务 checkpoint。
替代检查不能抹掉旧的 unknown effect。

先在既有 fixture 中建立独立反例，再用真实 validator 命令与一次性受支持 backend
验证生产入口。覆盖证据缺失、verifier/source 过期、同 operation 重放、修复再失败、
停止/接管与 effect 响应丢失。Todo/Turn 视图须显示失败检查和范围，支持获授权
修复/复验，并在打包 App 读回成功或继续失败；CLI 与受影响 Lark 入口共用 owner。
复制命令按钮或后端 receipt 不能独自完成旅程。用实际测量限制重复验证和来源链遍历
成本；经既有 owner 回退代码，同时保留 receipt、已提交效果和未解决恢复义务。

来源链每次准入最多读取 64 个 operation、16 层，按 operation 合并重复来源读取。
15 秒经过时间预算停止发起后续检查；已启动的 validator 仍受其配置超时约束，
这不是 15 秒 HTTP 响应承诺。预算耗尽返回不可用，不以缓存成功回退。该路径只
覆盖明确声明的本地委派输入；跨来源不是原子快照，未声明的记忆或任意推理仍不在范围内。

规范审查 basis 的 `acceptance_scope` 只引用选定 workspace 内的 registry/runtime，
条款内容从当前 owner 读取，原命令及私有路径不进入模型问题。criterion hash、
版本和覆盖是来源观察，不证明模型答案正确、完整业务 checkpoint 或全部任务完成。
前端沿既有团队证据和能力设置入口读回；受影响 CLI/MCP 共用 owner，未新增
Lark 专有协议。真实模型纠错、远端 exactly-once、接管、observer 质量与受控干预
仍由原 RFC 验收所有者负责。

## 12. 未决事项

首个 M2 实现由测试与领域维护者选择足够小的探索方法及边界。优先复用 fixture
和确定性枚举；引入依赖要有可重放反例和成本测量支持。这里不预选通用工具，也
不要求全仓执行统一的状态空间预算。
