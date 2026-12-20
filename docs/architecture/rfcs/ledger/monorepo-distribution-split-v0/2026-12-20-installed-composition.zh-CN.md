# 安装组合检查点 — 2026-12-20

本非规范记录同时支持[发行拆分 RFC](../../monorepo-distribution-split-v0.zh-CN.md)
和[TypeScript 迁移 RFC](../../typescript-control-plane-migration-v0.zh-CN.md)。
它验证的是本地候选组合，不代表主干已采用、公开交付或任一 RFC 完成。

## 固定候选与职责

基线为 `284e96a43aad294b61703c4fa1439f113074c2a6`，组合以下候选：

| 候选 | 精确 head | 职责边界 |
| --- | --- | --- |
| [#11637](https://github.com/loopx-project/loopx/pull/11637) | `dab065db84f258aedd70800badd614f3530b5e21` | 既有 Python 证据适配器与 TS admission owner 仅在执行器交接已验证时接受中断的选择操作。 |
| [#11643](https://github.com/loopx-project/loopx/pull/11643) | `14ba9c6f4d7b8895002463dcc694e355d880e2d9` | 独立 Core 选择既有公开 cadence CLI 注册器和处理器。 |
| [#11644](https://github.com/loopx-project/loopx/pull/11644) | `a88c82941535e836d0525471cfda2cb57bd45b90` | 既有 TS 扩展 host 遵循探针明确失败的返回值；既有 readiness owner 拒绝安装并撤销就绪状态。 |

本地组合为 `96ad4e5eed84dc67a2f1adbf99118274ef799c24`，tree 为
`1068b7585f45c0b8f7a2363ccd57f8a188049315`。这些修复均未新增平行策略
owner 或状态机。本记录提供集成证据，不代表新增完整事务切换或已测得运行开销下降。

## 安装证据

在 macOS arm64、Python 3.13.5 和 Node 24.24.0 上，使用隔离本地状态与
离线 wheel 安装，验证了源码构建的 2.4.3 发行包。

| 安装组合 | 已执行证据 | 结果 |
| --- | --- | --- |
| 仅 Core | `tests/extensions/test_ts_extension_runtime.py`，包含四个探针出口 × 三种明确拒绝形式、成功生命周期和源码失效 | 15 项通过；6,201 个 wheel 文件、24 个已加载产品模块及两次真实 Node host 启动均已核对来自安装。 |
| 仅 Core：进程丢失恢复 | `tests/test_core_distribution.py` 中 16 项未修改的 File/SQLite 用例：SIGKILL 后恢复已确认结果，租约续期/释放后拒绝，缺失 adapter 或错误产物拒绝，首次 Turn 重试及 Goal 发布中断恢复 | 分批通过全部 16 项，保留原身份、独立验证、单次结算与无副作用重放；6,201 个文件与固定 wheel 一致，观测到的 148 次安装版 Python 子进程均使用隔离模式。 |
| 仅 Core：任务控制与备份 | `tests/test_core_distribution.py` 中 13 项未修改的所选用例：File/SQLite 停止/恢复、外部控制器拒绝、配置/状态备份及包管理器更新职责 | 全部 13 项通过。停止后不派发且保留 Todo/租约；owner 授权恢复后完成一次。过期指纹与缺少权限不能写入。原路径不可用后备份仍可校验，摘要不符拒绝；恢复保持惰性，不注册或授予执行权限。 |
| Core + Workspace | 原 `tests/capabilities/test_managed_executor_handoff.py` 用例，采用公开 cadence CLI 准备步骤与隔离 File/SQLite 状态 | 两轮覆盖全部 14 项并通过，未替换为内部 cadence 准备调用。6,349 个安装文件与 wheel 一致；产品模块及 Effect 启动均使用安装。 |
| Core + Standard | 未修改的 `tests/test_core_standard_distribution.py` | 3 项通过：两个存储后端在能力包安装、移除和重放后保留原任务；doctor、命令发现、指纹及包损坏拒绝一致。 |
| 完整拆分 `loopx` 元包 | `.github/workflows/package-smoke.yml` 的干净拆分发行安装断言 | 九个 LoopX 发行包均为 2.4.3；依赖检查、深度安装 doctor、preset 列表和 CLI-compat 文件归属通过。无法读取的发布清单被拒绝，未调用发布变更。6,564 个安装运行时文件均与 wheel 一致。 |

固定独立 Core 的 62 个已注册命令帮助入口均在无 Node 时通过，探针拒绝进程、
网络和写入操作，并校验加载模块来自安装；独立 Python 扫描器的帮助另行通过。
未修改的安装版上下文回归通过部分交付、确认丢失、来源修订、压缩恢复和损坏快照
拒绝；修订后的停止约束及超过 JavaScript 安全整数范围的值完整读回。本项验证
命令发现和上下文协议，不代表每个命令执行、模型记忆或完整 V3/V5。首次探针
误把 Python 模块入口交给 `loopx` 分派，该失败单独保留。

交接套件首次通过 10 项，另 4 项在准备阶段触发原 2 GiB 磁盘余量门槛。
清理已验证、可重建的旧构建产物后，仅补跑该 4 项：4 passed、10 deselected。
保留首次错误记录；这不是单轮无中断的 14 项通过。
进程丢失组首次通过 10 项，随后在首次 Goal 准备时停止：测试驱动强制指定了
所选项目之外的 registry。未修改的主干 Core 同样拒绝；仅移除测试的
registry/runtime 覆盖，保留隔离 HOME 和项目状态后，剩余六项通过，原失败保留。
实际执行 SIGKILL 和 File/SQLite 存储操作，host 输出为合成数据，文件由独立
校验器检查。本项验证确定性恢复边界，不代表真实模型连续性或 R1 完成。
复用 Chat bundle 的完整源码输入合同与候选一致。本地 CLI、存储、校验器及
Node 运行时均为真实执行，模型响应为合成数据；这些检查未验证渲染后的 App 旅程。

这些检查验证 host 派发前停止及恢复原任务，不代表中断运行中的模型或渲染后的 App/IM 控制。备份检查证明恢复副本可独立读取且未激活，不代表恢复执行。源码辅助部分与固定组合一致，仅未选中的 cadence 测试不同；首次整文件哈希拒绝后，先核对其余所有 AST 节点一致，再执行用例。

按文档使用独立环境切换，另通过四项 File/SQLite 用例。普通 2.4.3 wheel
（`dab065db84f258aedd70800badd614f3530b5e21`）创建任务，再由原环境或固定拆分
组合执行并独立校验。每次切换前停止原执行 owner；拆分包接管、回滚原环境、再次
接管后，均保留同一 done Todo 与 Turn，host 仅执行一次、额度仅结算一次。重放后
registry、journal、产物、调用记录与 run index 字节不变。两套安装均通过深度安装
Doctor；普通包的 6,561 个与拆分包的 6,564 个运行时文件均匹配各自 wheel。
本项只验证同一发行版本的本地安装切换，不代表跨版本 schema、原地替换或公开发行
升级。首项通过后，原 2 GiB 准备门槛阻止继续；经核验归档和清理后，只运行剩余
三项并通过，首次中断保留。Host 为确定性夹具，未调用模型服务或访问用户活跃状态。

## Workspace 请求与结果边界

相同固定 wheel 还通过了 `tests/test_core_workspace_distribution.py` 中的
四项 File/SQLite 安装用例：附加会话 broker 的绑定、认领和完成，以及原任务
读回、移除和重放。用例运行真实 loopback Chat/status 服务，获取打包的 HTML
与 JavaScript，读回原 done Todo 和证据，拒绝缺失或不兼容的 Workspace 文件；
移除 Workspace 并无副作用重放后，Core registry/journal 字节保持不变。
重复 broker 完成复用原结果。原套件剩余六项现也通过：完整 bundle 归属、资源损坏
后的恢复，File/SQLite 下 Core 同伴请求与结果返回，以及无 Workspace 时仅向
授权同伴转发原始上下文；源会话保持不变。此轮首次通过四项，随后触发原 2 GiB
准备门槛（可用 1,965 MiB）；释放已验证、可重建的产物后，仅补跑剩余两项转发
用例并通过。套件十项已分批覆盖，不是单轮无中断通过。

完整拆分元包中的原 `tests/control_plane/test_chat_request_control.py` 三项
用例在 File/SQLite 下均通过，共六项。真实 HTTP handler 和 typed owner 保持
预览、revision fencing、重复操作重放、源会话权限、取消与修正请求的结果返回。
旧阶段结果不会替代新 revision 的结论；最终结果在原对话中只出现一次。
已核对 1,306 个加载产品模块和六次 Effect 启动均来自安装，仅测试辅助代码来自源码。

这些检查验证后端请求修正、取消与结果返回，不验证运行中模型的暂停或恢复。
浏览器连接与发现均未找到可用浏览器，因此渲染交互和视觉验收仍未验证；获取
HTML/JavaScript 不等于渲染证据。未使用真实模型、用户 runtime 或外部投递。

完整拆分安装还通过 `tests/control_plane/test_codex_operation_launch.py` 中
12 项未修改的 File/SQLite 运行中 Goal 检查：owner 停止、终端清单或权限不可读、
撤销 agent、更改工作模式及工作区。确定性 Codex app-server 进程观测中断与所持终端
清理；无法确认停止时保留明确的未确认状态，各项均不扣额度。终端清单是合成输入。
另有 `tests/control_plane/test_host_process.py` 中两项未修改用例，用真实静默进程
分别响应或忽略 SIGINT，保留 drained 与 unattributable 读回。6,564 个文件与固定
组合一致，已加载产品模块及 Effect 启动均来自安装。首轮通过九项后，可用磁盘
2,047 MiB 触发未降低的 2 GiB 门槛；摘要核对后归档缓存，仅补跑余下三项和两项
进程检查，全部通过。14 项结果来自两轮，验证安装版停止与拒绝边界，不代表真实
模型 Session 恢复、真实原生后台终端清单或渲染交互。generic CLI 仍只在派发前
检查 admission，本项未为该 adapter 增加运行中停止保证。

## 安装版同伴恢复与结果采纳

相同完整元包还通过了 24 项未修改的源码测试：
`tests/control_plane/test_peer_lease_handoff.py` 四项，以及
`tests/control_plane/test_peer_source_store.py` 中选中的二十项。File/SQLite
覆盖单一及混合关联任务的租约接手、拒绝旧持有者迟到完成与错误产物、独立校验、
请求方采纳结果、host 启动时恢复原始来源及结论只返回一次。每个后端的九种无效
来源均无法被恢复，包括授权撤销、错误存储与冲突 receipt。已核对 6,564 个安装
文件、1,193 个加载产品模块和 24 次 Effect 启动均来自安装。

仅测试辅助代码来自源码；租约时间、host 授权及投递确认使用受控测试输入，未运行
真实模型或外部渠道。本项验证 V7 的确定性同伴恢复与采纳边界，不代表长程成果
改善或完整 R3 验收。

## 被动能力发现后续

[#11646](https://github.com/loopx-project/loopx/pull/11646)，head 为
`07d3b4d8853437f8e29fa7b7d847b95e7259f277`，独立基于相同基线。CLI 的
admission/history 改为按需导入，并复用能力包既有 lazy export 加载
repository-change-window 的 Git/交互 provider。它不属于上文三 PR 组合。
独立安装的主干、上一版 PR（`73cec64fc1`）和当前 Core wheel 保持
list/show/不存在能力的输出、诊断与退出码一致，LoopX 模块加载数为
256 → 157 → 121。本轮 list wall-time 中位数为 538 → 494 → 410 ms
（p95 为 695 → 541 → 440 ms），show 中位数为 521 → 488 → 406 ms；
list 文件打开数为 650 → 444 → 370。各轮绝对耗时存在波动，本轮数据替代
此前两版本比较。每版本、每入口预热一次后轮转采集 12 个样本，使用新进程、
热文件系统缓存，无字节码、无 Node，环境为 macOS arm64/Python 3.13.5。
单独审计拒绝进程启动、联网与写入；模块归属均与校验后的 wheel 一致。

该 head 分批覆盖 66 个不同源码用例，并通过本地 premerge（6 项直接、5 项
选中检查）。首次运行在继承的 Git 配置下有五项 Git hook 失败；选取其中一项
在上一版实现中复现相同失败，隔离该配置后通过，随后候选的完整 owner 套件通过。
原失败记录保留。新增导入约束在上一版 head 上失败。
18 个公开导出的归属对象与导入行为一致；bind/invoke 和 Goal inspect 保留
源码测试覆盖。另将当前 Core 与 `96ad4e5eed84dc67a2f1adbf99118274ef799c24`
的八个固定 companion wheel 组合安装，21 项未修改的 repository-change-window
用例全部通过，涵盖真实 Git hook 安装、拒绝与卸载、linked worktree 和 ledger。
已验证安装文件与加载模块归属；该混合版本装配不等同于此前三 PR 组合。

本项降低默认入口加载成本；provider 仍按请求加载，CLI、策略、依赖及持久化格式
不变。整体验收限制见末节。

## 冷依赖安装与受支持 Python 入口

独立 [#11657](https://github.com/loopx-project/loopx/pull/11657) 的 head
`0900af8a920eb4ee2ffdde33683de5c6b3990f6e` 提供本次 Core wheel，base 为
`fb630e2b91820b86a717e36ad848a4975fa5278b`，不属于此前三 PR 组合。
在 macOS arm64/Python 3.13.5 上，`uv pip install` 使用初始为空的缓存、
隔离 HOME 并禁用用户配置，从显式指定的公共 PyPI 索引解析本地 wheel 的依赖。
安装后环境仅包含 Core 2.4.3 和 packaging 26.4。依赖安装成功；Core wheel
及 Node runtime 仍为本地输入，并非公开下载。

该环境及使用同一新缓存离线安装的独立 Python 3.11.15、3.15.2 环境，分别通过
两项未修改的安装测试：`test_installed_core_deep_doctor_verifies_distribution_ownership`
和 `test_installed_core_starts_one_checked_task_from_goal_text`。六次执行覆盖
深度安装诊断、拒绝复制的启动器、缺少 Node 时不写入任务、完成并校验首个任务、
重放原 Turn，以及仅一次 host 调用和额度结算。每个环境的 6,201 个 Core 文件
在执行前后均与 wheel 一致，各使用九次隔离的安装版 Python 调用。
这些确定性 CLI 用例未调用模型，仅验证三个 Python 版本上的有限 Core 入口，
不代表全部支持平台、原生 host、同环境升级、冷源码构建或完整 R1/M3 安装。

## 冷源码归档安装补验

在 `main@fb630e2b91820b86a717e36ad848a4975fa5278b` 上，未修改的
`codex-cli-packaged-install-smoke.py` 经 Canary 执行，109.407 秒通过，
沿用每项 120 秒预算、隔离 HOME 和空 npm 缓存。2 GiB 磁盘保护保持不变，
最低可用空间为 2,642,276,352 字节。安装器、Chat 构建器、smoke 及 dashboard
依赖清单这六项输入，与原失败版本 `2f1bd6dc43` 逐字节一致。本次没有修改
产品代码或提高超时预算。

该 smoke 从本地源码归档构建 Chat 并安装，检查 Doctor、发行身份、工作流技能
及可执行入口回读。另一次空缓存 dashboard 依赖准备在 44.859 秒通过，最慢的包
为平台专用 Lightning CSS 二进制。这些是单次观测，不是延迟保证，也不能追认
所有历史超时的原因。归档为本地输入，Desktop 安装关闭，fixture 不包含 Workbench；
公开源码下载、完整桌面构建和跨版本升级仍须单独验收。

## 当前九 PR 组合

第二个本地组合从 `main@fb630e2b91820b86a717e36ad848a4975fa5278b` 出发，
固定以下未合并产品 PR。上文较早组合及其测量继续保留原范围。

| PR | 固定 head |
| --- | --- |
| [#11637](https://github.com/loopx-project/loopx/pull/11637) | `dab065db84f258aedd70800badd614f3530b5e21` |
| [#11643](https://github.com/loopx-project/loopx/pull/11643) | `14ba9c6f4d7b8895002463dcc694e355d880e2d9` |
| [#11644](https://github.com/loopx-project/loopx/pull/11644) | `a88c82941535e836d0525471cfda2cb57bd45b90` |
| [#11646](https://github.com/loopx-project/loopx/pull/11646) | `07d3b4d8853437f8e29fa7b7d847b95e7259f277` |
| [#11653](https://github.com/loopx-project/loopx/pull/11653) | `86180bb3722a45acdf385525f3bfe615fce925c3` |
| [#11654](https://github.com/loopx-project/loopx/pull/11654) | `40d902d0b0c56dd3beb04e28f91c13811f10d8ab` |
| [#11657](https://github.com/loopx-project/loopx/pull/11657) | `0900af8a920eb4ee2ffdde33683de5c6b3990f6e` |
| [#11658](https://github.com/loopx-project/loopx/pull/11658) | `7985e4852dfd02d5ae8a7b7ed4b03ff2e3cc4c7e` |
| [#11660](https://github.com/loopx-project/loopx/pull/11660) | `1933270d8c50965a61bd190d9b529f833dae7eed` |

组合 head 为 `ba4c68489d89f5c15d8573023078ebabe5e27ef1`，tree 为
`e4bf7f97daf6463d0d1d35c331496c79afefc974`。十二次提交均无冲突组合，未追加产品
改动。九个 2.4.3 wheel 现在全部来自同一源码树，包含重新构建并校验的 Chat
bundle；6,564 个唯一运行时文件均与 wheel 及源码/构建输入一致。安装使用本地
wheel 和隔离状态，在 macOS arm64、Python 3.13.5、Node 24.24.0 上保持
2 GiB 磁盘下限。这不代表公开包交付通过验收。

独立 Core 的 18 项未修改安装用例通过，覆盖首个任务执行、被动发现、禁用
context-strategy 的加载边界、File/SQLite 停止与恢复、已保存 Turn 重试，以及
进程丢失后的已确认结果恢复。6,201 个 Core 文件在执行前后保持一致；记录到
131 次隔离的安装版 Python CLI 调用，并检查每个已加载产品模块的来源。
首次语义测试通过，但额外来源计数没有捕获调用，原因是 pytest 用另一模块身份
收集了测试。将观察器绑定到实际收集的模块、拒绝零观测结果后，相同 18 项重新
通过。初次记录保留，不计为来源验收。

六项安装版 File/SQLite 通知用例保留新鲜度与授权拒绝。实际
`effect_runtime_request` 边界记录：没有 Todo 时为零次摘要 RPC，1 个或 4 个
Todo 均为一次批量调用。这保住已选 TS 组合的调用收益，不代表耗时改善。
组合源码另通过 60 项针对性 TS 用例、控制面 typecheck、91 项发行产物测试
和双语/diff 检查。

同源 Core + Standard 安装的三项原始用例全部通过，覆盖能力安装/移除和损坏包
拒绝，记录到 29 次安装版 CLI 调用。独立能力发现加载 121 个 LoopX 模块；
审计拒绝进程、网络和写入副作用，实际未观测到任何此类尝试。

新建的完整 metapackage 环境在依赖检查、深度 Doctor、预设发现和原包工作流
断言执行期间，仅包含九个 LoopX wheel 及其生产依赖 packaging 26.4。全部通过，
包括 CLI-compat 文件归属和不可读发行清单拒绝。较早环境额外包含测试依赖，
其成功记录单独保留，不计为生产依赖验收；新的纯生产检查完成后才添加测试依赖。

完整安装随后通过以下三个原始测试文件的 47 项用例：
`tests/capabilities/test_managed_executor_handoff.py`、
`tests/control_plane/test_prior_closeout_preflight_budget.py` 和
`tests/extensions/test_ts_extension_runtime.py`。覆盖执行者交接的身份与拒绝边界、
File/SQLite 上最多两次请求读取原 Turn 生命周期、默认五秒预检预算，以及扩展
失败诊断。6,564 个运行时文件在执行前后保持一致；1,020 个已加载产品模块和
13 次观测到的 Effect server 启动均来自安装环境，只有测试辅助代码来自源码。
执行器使用模拟传输，本地存储、Python 和 Node 执行为真实路径。47 项在同一轮
连续通过，最低可用空间为 2,365,722,624 字节。

组合保住已选加载量与 RPC 次数收益，同时修复安装和恢复边界，没有追加决策
owner、状态机或兼容路径；尚不代表整任务性能及剩余 TS 事务收益。普通包与
拆分 Core 在同一环境仍互斥，切换使用独立环境。最终回读时九个 open PR 的
head 和 main 均与固定版本一致；没有合入任何产品 PR。

## Research 独立安装

同一九 PR 源码组合进一步验证了更小的 Core + Research 安装。新建离线环境仅含
`loopx-core` 2.4.3、`loopx-capability-research` 2.4.3 和 packaging 26.4。
依赖检查与深度安装 Doctor 通过，6,234 个运行时文件与同源 wheel 一致；
Workspace 和其他可选能力均未安装，无法代为补齐缺失依赖。

`tests/test_core_research_distribution.py` 的五项原始安装用例通过：无 Node 的
被动发现/帮助、可选 Turn 规划、版本与缺文件诊断、Explore 主流程与证据桥接，
以及继续处理既有研究记录。额外记录的 21 次安装版 CLI 调用检查了已加载模块来源。
记录续接 fixture 使用两次源码 CLI 调用创建原记录，后续回读、解决问题与报告
均使用安装版。桥接用例保留 Goal 隔离、来源脱敏、幂等和不反写来源记录的边界。
这些 fixture 使用本地证据，没有调用外部研究或模型服务。

另两项原始 File/SQLite 用例在各自新环境中卸载并重新安装 Research。卸载后，
原上下文引用仍能分页读出全部 confirmed/refuted 结果；过期版本和未注册读者
被拒绝，新写入要求安装能力包。重新安装恢复写入入口，原捕获、registry 和
结果日志逐字节不变，quota 支出为零。记录的 32 次安装版 CLI 调用检查模块来源；
两个恢复环境均在测试清理前完成 6,234 个文件与 wheel 的一致性校验。首次语义
测试通过，但脚本在整个会话结束后才统计环境，此时正常 fixture 清理已删除目录，
因此该次资格验证失败并保留。将校验移到 teardown 之前后，相同两项复验通过。
复验保持 2 GiB 下限，最低可用空间为 2,404,204,544 字节。

## 其他能力的独立安装

当前同源组合 wheel 进一步在各自最小环境中验证。除 Toolkit 的用例自建环境外，
每组环境首先仅含 Core、packaging 26.4 及选定的能力包（如有）；依赖检查、
深度 Doctor 和完整 wheel 文件校验先于原始安装测试。测试辅助代码准备隔离
存储，实际 CLI 操作使用隔离模式的安装版 Python；环境在测试清理前完成校验。

| 安装组合 | 通过用例 | 验证行为 |
| --- | --- | --- |
| 无这些能力包的 Core | 7 | Review/Issue Fix/Recall 缺失有明确诊断；File/SQLite 已绑定 PR 等待仅观测一次并复用结果，已绑定记忆在实现缺失时报告不可用且没有外部写入。 |
| Core + PR Review | 2 | 被动发现与固定 head 队列续接；重放保留候选，不授予写权限。 |
| Core + Issue Fix | 2 | 普通启动保持安静，显式选择后进入工作流；既有本地 Git 分支 fixture 验证修复前复现失败、修复后验证成功，没有外部 remote。 |
| Core + Recall | 4 | File/SQLite 召回与捕获、默认关闭时不调用 provider、基于同意的调用和去重保留原结算；本地 provider fixture 未观测到重复外部调用。 |
| Core + Benchmark Toolkit | 9（8 项安装、1 项 wheel 归属） | File/SQLite 的已检查任务重放和原分析回读在卸载重装后保持一致。缺文件、RECORD 缺项和初始化文件变更在激活前被拒绝；恢复文件后发现与运行身份恢复。Toolkit 损坏不阻止 Core 完成已检查任务。 |

23 项安装用例记录 209 次带模块来源检查的 CLI 调用。Core/Review/Issue Fix/
Recall/Toolkit 的文件数分别为 6,201/6,223/6,243/6,204/6,252。每项 Toolkit
安装用例自建 Core 环境，仅添加匹配的 toolkit，并在 teardown 前校验恢复后的
文件；独立 wheel 归属用例不创建安装环境。所有阶段保留 2 GiB 磁盘下限，
最低可用空间为 2,327,937,024 字节。原测试断言和产品代码均未修改。GitHub、
模型 host 和记忆 provider 响应来自本地 fixture，没有执行真实评审、外部研究、
模型调用或远端修改。

连同 Research，五个已拆包能力均具备选定路径的同源独立安装证据；
更广范围的验收统一见末节。

## 安装后的 Todo 修改准备

在上述九 PR 候选上加入 [#11666](https://github.com/loopx-project/loopx/pull/11666)
的 `2c76687b474be6e1b29daa41cfabb201be9d786a`，并采用
[#11653](https://github.com/loopx-project/loopx/pull/11653) 的命名修复
`af956c96d4fc6486e2bcd5e960d234f1669e3154`。其他产品 PR 和 main 仍为上文
固定版本。最终本地组合为 `bb6824afc3840cb5cf9661b83df7fa1d30a286e7`，
tree 为 `14bf1440dc88296c9039340a7f4a522e01829814`。

默认 premerge 最初发现 #11653 的 schema 名称冲突：Python 原生 read 请求
仍沿用独立 reducer 的常量名称。修复将名称及引用统一为 TS 已有的 read 请求
常量，不改传输值、RPC、公共响应和持久状态，没有增加别名、决策 owner 或预算
例外。所属 PR 的 19 项 Python 回归与默认 premerge 通过；修正组合也通过
严格 TS typecheck 和全部 19 项选定 premerge 检查。原冲突失败保留。

最终组合重新构建独立 Core 2.4.3 wheel，并在仅含 Core 与 packaging 26.4 的
全新环境离线安装。加入测试依赖之前，依赖检查、深度安装 Doctor 和全部
6,201 个运行文件的 wheel 一致性校验通过。

最终 wheel 一次通过全部 **58** 项 File/SQLite 修改用例：首次绑定与修订验证
声明，更新/创建重放/完成/替代时仅读取目标，大目标传输，provider 离线拒绝，
精确创建回执、发布丢失、内容损坏及进程退出恢复。原断言未修改；安装适配仅选择
公开 Core 入口、隔离 Python、安装版 TS provider 和临时 fixture 工作目录。
全部 291 个已加载产品模块与 46 次观测到的 Effect 服务启动均来自安装环境；
运行前后 wheel 文件校验一致。

另外九项未修改的 Core 安装用例通过：首个受检查任务执行、File/SQLite 确认
结果后的进程丢失恢复（含租约已续约/释放时拒绝）、保存首个 Turn 后重试。
71 次安装版 CLI 调用检查已加载模块来源，保留原任务身份、独立产物验证、
单次 host 调用、单次 quota 结算及无副作用重放；全部 6,201 个文件仍与 wheel 一致。

这些验证保留了修改准备只传输目标记录的边界：含大量无关记录时仍满足 16 KiB
响应上限断言；目标本身超过普通 8 MiB 响应上限时仍通过私有 snapshot 完整传输。
它们不证明 provider 索引读取或端到端时延改善。Markdown 交付与归档 revision
读取继续保留其全量来源需求；Python 仍作为既有 TS authority 的传输与 I/O 适配层。

历史失败单独保留：隔离 HOME 最初隐藏了已有离线构建缓存；构建也曾触发不变的
2 GiB 磁盘下限并停止。核验并回收可重建旧测试产物后，只补跑未完成构建阶段。
初始组合的 56 项修改测试通过，另两项进程退出用例被新增进程观察器误拦；首次
修正观察器后业务断言通过，但未满足非零启动观测要求，最终定向补跑两项通过。
这些观察器失败不属于产品失败，也不计为一次连续的 58 项通过。最终重建 wheel 的 58 项修改用例和九项恢复用例均连续通过；成功的构建、
安装与测试阶段可用空间始终不低于 2,414,030,848 字节。文档 premerge 的并行
安装烟测也曾触发磁盘下限；中断 fixture 归档后，使用相同检查串行重试。
该聚合重试在十项 catalog 和五项风险检查通过后达到 240 秒外层时限；其余三项
风险检查定向补跑通过。最终交付文档另行检查双语、diff 与公开内容边界。
这些是跨运行完成的检查，不是一次通过的聚合 premerge 回执。

Python、Node、File/SQLite、进程终止及验证器为真实执行，host 输出与故障为合成。
本节不提供 App/IM 渲染证据；此前可选包与普通安装结果保留各自范围。

## Core 运行时与最小依赖边界

同一最终组合与 Core wheel 在另一个全新离线环境中验证，整个测试过程只安装
`loopx-core==2.4.3` 与 `packaging==26.4`。依赖检查、深度 Doctor 与全部
6,201 个运行时文件哈希检查通过。外部测试进程驱动未修改的安装测试，Core
环境不安装 pytest 及其依赖。**11 项用例全部通过**；26 次安装版 CLI 调用
检查已加载模块来源，测试后全部文件哈希仍一致。

- 缺少 Node 时，已配置与未配置的空状态均保留只读发现能力，并报告
  `node_unavailable`；projection cache 写入被拒绝。可执行但不是 Node
  的程序仍报告 `node_probe_invalid_version`。
- Connect 在创建 registry 前拒绝；已有 Goal 的 status 与 quota 在缺少
  Node 时同样拒绝执行。
- Generic CLI 与 fake Codex 首任务 fixture 均覆盖冷、热后台运行时。
  调用方缺少 Node 或版本过旧时，在创建 Goal、调用 host 前拒绝。
  恢复 Node 后独立验证通过；重放保留原 Turn、一次 host 调用和一次 quota 结算。
- 未安装五个可选能力 wheel 时，选定的保留接口仍可导入。缺少 tiktoken
  时默认计数不返回测量结果、不启动运行时；显式启用 fold fallback 后使用
  打包 tokenizer，将 `hello world` 计为两个 token，并拒绝超过 1 MiB 的输入。

同样的 11 项用例先在含测试依赖的既有 Core 环境通过，该结果单独保留。
新的纯生产依赖安装支持更严格的依赖边界结论；其安装与测试阶段可用空间始终
不低于 2,813,321,216 字节，继续遵守 2 GiB 下限。没有修改产品源码或测试断言。

## Core 首次使用与生成命令连续性

同一纯生产依赖 Core 环境进一步通过 **15 项未修改的安装测试**，覆盖引导启动、
生成命令、配置、onboarding 与首任务恢复。Shell 与 Trae CLI fixture 保留
含引号和 Unicode 的目标文本、新 Agent 重名拒绝以及原线程绑定。完整生成的
激活命令与 Doctor 命令在 `PYTHONPATH` 含外部同名包时仍使用原安装；调用方
显式指定 CLI 路由时，继续尊重该覆盖选择。

配置预览不写入，应用后核对回读，过期计划不能更改已存配置。Agent onboarding
保持预览。缺少 Node 时仍能安装 workflow skills、无变化重复安装及卸载，
不创建 Goal。缺少校验、无效适配器及外层控制器持有权限时均在创建 Goal 前拒绝。
任务或校验程序缺失后可修正重试；独立验证通过后，删除项目内程序仍可无副作用
重放原 Turn。

File 与 SQLite 角色任务 fixture 拒绝无界超时及位于 Worker 可写目录内的
校验器。随后 fake Codex Controller 与 Worker 生成由独立校验器检查的文件；
journal 寻址保留原 Controller，拒绝匹配 Worker Session，重放后仍只结算一次。
修改原启动请求也被拒绝。这些是合成角色 Session，不是真实模型连续性证据。

测试前后全部 6,201 个安装文件哈希一致，61 次安装版 CLI 调用检查已加载模块
来源；环境仍只包含 Core 与 packaging，
测试辅助依赖由外部 pytest 提供。运行期间可用空间不低于 3,098,402,816 字节，
遵守 2 GiB 下限。没有修改产品源码或原测试断言。本次扩展选定 V2/V3 首次使用
与恢复证据，完整 Host 采用、V4/V6 及 RFC 验收仍须分别完成。

## 安装版 OAR 桥接与归档恢复

同一纯生产依赖 Core 进一步通过 13 项桥接生命周期与 SQLite 归档用例。
驱动将 11 个原测试函数复制到隔离 harness，函数体与装饰器的 AST 保持一致；
外部 pytest 只提供测试依赖。11 个已加载产品模块及观测到的 14 次 daemon
启动均来自安装目录，桥接不依赖源码运行时或可选伴随包。

用例覆盖流式返回、并发启动只创建一个 daemon、私有 locator 拒绝、deadline/
abort fencing，以及过期读取者超时后不打断其他客户端的新 Turn。Workbench
owner socket 丢失只释放自己的 Session；普通 Session 在启动它的进程退出后
仍可继续。只读状态查询不会启动替代宿主。真实进程终止与 SQLite trigger
故障验证：已知归档缺失信息在 writer 丢失后仍保留，冷读关闭已丢失的 Session，
同时保持存活同伴可用。

原 fake Codex fixture 与安装版 Session 断言另行通过打包 OAR adapter 的
health/open/prompt/close/shutdown 往返。首次尝试在桥接启动前停于路径包含
断言：本地驱动使用了环境路径的符号链接写法。改用同一环境的规范可执行路径后
通过，没有修改原断言；两次结果均保留。本次不包含该原测试中的 wheel 源码构建
及离线重建部分。

两组运行后全部 6,201 个文件哈希一致，环境仍只包含 Core 与 packaging，保留
fixture locator 未指向存活桥接进程。成功阶段可用空间不低于 3,029,508,096
字节，遵守 2 GiB 下限。Host 使用 scripted 或 fake Codex；Python、打包 Node
桥接、进程终止和 SQLite 为真实执行。这验证安装版传输与归档边界，不证明真实
模型 Session 连续性、受控任务结算、渲染 Workbench 采用或完整 V4/V6。

## 安装版浏览器来源与首次 Goal 渲染

六个 live 浏览器入口此前虽然选择了安装解释器，却通过 PYTHONPATH 强制导入
checkout；其辅助 Todo CLI 也存在同样缺口。[PR #11671](https://github.com/loopx-project/loopx/pull/11671)
候选 `0388911a5c` 让脚本与 CLI
统一复用现有隔离 Python 命令 owner。负例在修复前复现借用源码；修复后通过
18 项来源/HTTP 测试，其中包括每个入口的源码模式和安装缺包模式，另有五项
Python 解释器发现检查通过。两项无关的研究历史测试未纳入本次运行。

新建的纯生产 Core + Workspace 环境只包含这两个分发包和 packaging。
深度安装/依赖检查及全部 6,349 个 payload 哈希通过。Core 来自最终组合
`bb6824afc384`；Workspace 来自 `ba4c68489d89`，其 payload 与构建输入在
最终组合中未变。保留两者各自的制品来源。

在该安装环境上，本机真实 Chrome 执行原有场景断言。首次创建 Goal、Goal
草稿确认/恢复两个场景通过，覆盖桌面/窄屏渲染、单一 Goal、丢响应读回、
原操作重试，以及 Agent 不可用时不写 Goal。stub 首次 Turn 失败仍明确显示。
已检查的截图和原始结果保留在本地。模型及对话响应为合成夹具；这是浏览器
证据，不是原生 WebView 或真实模型连续性证据。

同一次运行有 **两项通过、四项失败**。运行时就绪、建议、离开后变化与通知
场景在共用 Chat action 夹具导入 `loopx.control_plane.testing` 时停止；该
测试包按设计未进入拆分安装。这些是夹具启动失败，不能标记为安装版旅程通过。
去除源码借用后暴露了下一处缺口；后续应在测试 owner 修复夹具，不能把测试
机制加入 Core。四个旅程的辅助 CLI 修改尚无安装版端到端验收。渲染阶段在
2 GiB 下限之上至少保留 2,627,067,904 字节。未改变产品 wheel，未运行真实
模型，也未合并或发布。

## 安装版浏览器夹具修复

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) 后续版本
`942d5ed371` 修复了上文记录的四项夹具启动失败。Chat action smoke 显式加载
现有源码 canary helper，不再改变所选包的搜索路径。四处绝对导入让 helper
调用安装版产品；备份、prepare-import、apply-import 和 canonical Todo
读回断言保持不变。Core 仍不包含测试机制，未改变产品 wheel 或依赖。

新增负例复现了原来的搜索路径改写。最终聚焦运行通过 25 项：19 项来源/HTTP
检查，以及六项 canary 夹具传输/环境检查，包含 File 和 SQLite。原有源码
Chat action smoke、严格 control-plane TypeScript 类型检查、Ruff 和 quick
canary premerge 门禁均通过。这不是 standard/deep premerge 通过结果。
两项无关研究历史测试及其他无关传输测试未纳入本次聚焦运行。

独立安装夹具执行了真实 saved-plan 导入与读回。全部 736 个已加载产品模块
均来自安装目录；执行审计拒绝 checkout 产品代码，仅允许显式加载的源码
canary helper。夹具保持调用方包搜索路径不变。浏览器运行后，全部 6,349 个
已安装 Core/Workspace payload 哈希仍未变化。

同一真实 Chrome 驱动仅重放先前失败的四个场景，原有断言全部通过：运行时
就绪/重检、可选用户操作与决策建议的区分、离开后的变化、通知去重及打开。
已在本地检查桌面与窄屏运行时就绪截图。上文首次 Goal/Goal 草稿两项成功仍
保留各自较早的验收版本；本次后续修改未改变这两个场景或它们的后端。最初
四项失败保留为历史证据。

渲染重放在 2 GiB 下限之上至少保留 2,310,217,728 字节。模型宿主与对话响应
仍为合成夹具，安装版后端、CLI、Node 和 Chrome 为真实执行；默认依赖闭包未变。

## 其他安装版入口与可选 Research

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) 版本
`554d11c8fa` 移除了另外六个现有入口强制借用 checkout 的路径，覆盖内联
Python 与辅助 CLI。任务创建负例在修复前失败；最终来源/HTTP 运行通过
23 项。standard 本地 premerge 的七项目录检查、八项风险检查、直接检查和
公共边界全部通过。16 文件修改超过建议的快速审阅范围，按普通审阅处理；
未新增产品 owner 或模块。其他直接 Python 启动入口不在本次资格范围内。

在未改变的 Core + Workspace 安装上，五个原有 Chrome 场景通过：任务创建
在 apply 被拒后保留草稿、重用原预览，并通过安装版 CLI 读到恰好一个默认
优先级任务；绑定用户操作拒绝错误 actor 并支持完成/取消恢复；Agent 缺失或
远程工作区未映射时不能创建 Goal；PR-review 设置保留 revision/继承语义；
图片发送在桌面/窄屏保留字节、旧操作卡顺序及被拒草稿。原场景断言未改变，
已检查截图留在本地。

可选 Research 缺失时，外部证据读回明确失败。独立 Core + Workspace +
Research 安装随后通过原有桌面/窄屏/重载断言。Core 仍来自 `bb6824afc384`，
Research 与 Workspace 来自 `ba4c68489d89`，companion payload/构建输入
在最终组合中未变。全部 6,382 个 payload 哈希一致。仅移除 Research 后其
runtime 再次不可用；依赖/深度 doctor、Workspace 导入和剩余 6,349 个
payload 哈希均通过。原 Core + Workspace 环境未被补入 Research。

成功渲染阶段至少保留 2,445,414,400 字节，Research 移除阶段至少保留
2,412,056,576 字节，继续遵守 2 GiB 下限。宿主、对话响应与外部来源 receipt
为合成夹具；后端、CLI、Node、文件系统和 Chrome 为真实执行，既有场景保留原版本。

## 安装版 Goal 恢复与阻塞原因读回

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) 版本
`1b753c91a5` 将同一包来源边界延伸至 Goal 验收恢复和阻塞原因读回。仅取消
强制 `PYTHONPATH` 不够：普通 `-c`/`-m` 子进程仍可能通过工作目录导入
checkout。阻塞夹具现在向子进程传递现有隔离 CLI 启动计划；Goal 初始化显式
加载现有 canary 与 canonical-authority 测试 helper，复用进程内 CLI 入口
helper。辅助读回与清理也显式选择包来源。未把测试包、可选能力、新产品 owner
或新依赖移入 Core。

来源/HTTP 测试通过 27 项，包含九个真实脚本入口的源码/缺安装包启动检查，
以及阻塞读回父子进程包来源一致性。仍排除两项无关研究历史测试。在未改变的
Core + Workspace wheel 上，原 Goal 恢复断言通过真实 SQLite/HTTP/CLI 和
打包页面的 Chrome 渲染：提交后丢响应、协调读回失败、沿用原操作重放且不重复
添加要求、并发原生修订与显式 rebase、旧依据拒绝、导入检查配置、lifetime
重置及远程同 ID 隔离。390px 与键盘断言通过。本地驱动仅调整启动器/路径来
使用已安装 Chrome，保留原场景断言。执行审计观察到 802 个安装版产品 Python
文件，拒绝执行 checkout 产品代码，仅允许显式加载的源码 canary helper。

原阻塞原因场景在真实 File authority 上通过中英文、桌面和手机验证：原因变更、
可选原因缺失、循环依赖修复、blocked 转 open、完成/归档历史及零 UI 写入。
已检查窄屏截图，恢复草稿仍保留，阻塞原因可见。全部 6,349 个 Core/Workspace
payload 哈希未变。成功浏览器阶段至少保留 2,389,676,032 字节，继续遵守
2 GiB 下限。首次本地审计驱动语法错误导致未能启动，保留为驱动失败；修正后
通过，随后测试 helper 导入清理后的重放也通过。Ruff 及最终 head 的 standard
premerge 均通过：七项目录检查、八项风险检查、直接检查和公开边界扫描。累计
19 文件修改按普通审阅处理。

以上传输故障及来源/lifetime 投影为合成输入。

## 安装版任务编辑与受管 Session 连续性

[PR #11671](https://github.com/loopx-project/loopx/pull/11671) 版本
`f549329a84` 修复另外两个现有启动入口。任务编辑改用共用隔离脚本/CLI 命令；
受管 Session 夹具显式加载 canonical 测试 helper。复用的 Chat runtime
smoke 仅在直接、非隔离的源码入口添加 checkout 搜索路径，作为夹具加载时
不再添加。负例在修复前复现路径改写。未改变运行时策略、产品依赖或场景断言。

最终来源/HTTP 测试通过 30 项，覆盖十个实际脚本入口及两个 Chat 夹具的搜索
路径检查；仍排除两项无关研究历史测试。原独立源码 Chat runtime smoke 通过，
包含合成宿主上的持久恢复、幂等和中断。Ruff 与变更 JavaScript 语法检查通过。
代码累计 23 文件，按普通审阅处理。最终 head 的 standard premerge 通过直接
检查、编译和两项目录检查后，被未改变的 2 GiB 下限中止。核对并回收本任务
可重建的临时环境后，仅补跑剩余五项目录检查、八项风险检查和公开边界扫描。
14 项跨定向运行全部通过；公开边界在本地补验驱动参数错误后单独执行通过。
保留这些失败，不将跨运行结果称为一次完整 premerge 通过。

未改变的 Core + Workspace 安装通过两个原有 Chrome 旅程：

- 任务检查在桌面/390px 导航和焦点返回中保留完整原始要求、证据与说明，旧依据、
  失败和迟到读回保持明确。编辑到达真实 File/HTTP/类型化 writer：Unicode
  归一化长度限制、并发冲突草稿、成功响应丢失及 journal 不可用后的恢复均保留
  原操作。读回不会再次 apply 或启动模型任务。导航/status 为合成夹具，写入
  和独立 CLI 读回为真实执行。
- 受管 Session 使用真实 SQLite/Core/Chat 和本地合成协议端。精确 Session
  发现、原线程继续、每个 Session 的独立草稿、迟到快照隔离、注册撤销、队列输入
  编辑、单个活动观察器、外部 Turn 恢复和精确中断均通过。浏览不创建模型 Turn；
  脚本继续执行沿用原 native thread。这验证合成宿主协议连续性，不代表真实
  模型连续性。

执行审计观察到 901 个安装版产品 Python 文件，拒绝 checkout 产品代码，
仅允许显式加载的源码 canary 测试 helper。全部 6,349 个 Core/Workspace
payload 哈希未变。任务和 Session 窄屏截图已在本地检查。浏览器阶段至少保留
2,303,815,680 字节，继续遵守 2 GiB 下限。首次任务运行因本地审计包装丢失
`execFile` 的 Promise 结果格式而失败；保留该格式后仅重跑失败的任务旅程，
结果通过。受管 Session 成功保留原运行记录，首次驱动失败也保留。

## 安装版配置恢复与确认操作读回

以下 #11671 检查点复用未改变的 Core + Workspace：6,349 个 payload 哈希匹配，
没有执行 checkout 产品代码，产品依赖、权限和限制未变；每行保留自己的测试版本。

| 版本 | 来源/HTTP 测试 | 观察到的安装版 Python 文件 | 修改 |
| --- | --- | --- | --- |
| `25c7f23fd3` | 34 项通过；排除两项无关研究历史测试 | 766 | 备份与确认入口复用来源 owner。 |
| `36ac9004c4` | 既有调用测试保留原版本 | 738 | 修正可选历史验收。 |
| `7afdcba021` | 36 项通过 | 733 | Goal 设置复用来源 owner，恢复最终手机视口。 |

`25c7f23fd3` 修复裸源码备份被误当安装包，以及确认通过 `PYTHONPATH` 借用
checkout；两个负例修复前均复现。34 项覆盖十一个脚本及内联备份；JS/Ruff 与
完整 standard premerge 通过：七项 catalog、八项 risk、直接和边界检查，无
hold/膨胀。累计 25 文件按普通审阅，场景断言未变；门禁最低余量 2,430,996,480 字节。
原 File/SQLite 配置旅程通过真实 HTTP/类型化比较、390px 完整摘要、旧候选失效、
损坏输入拒绝和隔离恢复。原路径消失后仍读到一个 Todo、原 provider revision/cursor；
重载保留原测量值，不重新验证、不注册 Goal、不改当前配置。渐进上下文默认开启、
保存关闭/重载、apply 拒绝和显式开启恢复通过。确认覆盖准备、投递、确认、消费、
未知结果核对和过期；确认/消费不等于执行成功，检查零写入。均覆盖桌面/窄屏及中英文。
渠道/provider 结果为合成，无外部卡片/执行器；截图按 provider 保留并检查。首次页面
服务在旅程前触发既定 20 秒超时；来源测试结束后原命令重试通过三条旅程，原因未知。
浏览器最低余量 2,318,987,264 字节。该版本未跑 20,001 历史分支，后由下节验证。

## 安装版超过 20,000 条提交的历史

`36ac9004c4` 的真实 SQLite 20,000/20,001 条历史均通过普通备份及独立隔离 CLI
校验，保留完整历史/精确游标。单事务夹具沿用 owner 编码并完整审计；20,000 归档
成员上限是另一限制。旧浏览器断言等待拒绝而超时；修正后通过 HTTP/浏览器历史、
游标、Goal 未激活、无执行权限/注册、既有历史读回及 390px 布局。损坏输入/设置
断言保留，输入为 `LOOPX_RECOVERY_HISTORY_ARCHIVE` / `LOOPX_RECOVERY_HISTORY_MANIFEST`。
首次符号链接目标拒绝、磁盘下限中止均保留；使用真实路径及清理本任务临时副本后通过。
所有阶段保持 2 GiB 下限。可读副本仍保留捕获一致性/其他状态未知，均不证明可激活或安全执行。

## 安装版存储迁移与设置作用域

`7afdcba021` 裸源码入口修复前失败。原 File/SQLite 导入通过未结算 lease 拒绝、
outbox 未知提示及原字节保留、原 Markdown 保留、确认、丢失响应后原回执恢复、不重复导入、新上下文恢复及
持久放弃预览。作用域九次读/零写，覆盖明确目标、重载、缺失/零值、错误目标和迟到投影。
发现/异常响应为合成，存储 HTTP/类型化 owner 为真实。新上下文曾把最终手机截图
重置为桌面，恢复 390px/溢出检查后两种 provider 通过；原误标截图保留。

## 安装版间隔、验收、历史与报告旅程

以下 #11671 切片复用隔离来源及既有类型化 owner；Core/Workspace 的 6,349 个
payload 未变。测试 helper 显式加载，不把 testing 分发进 Core。真实 Chrome、
HTTP、SQLite/File 旅程保留原断言；模型传输、发现、未来监控数据及注入故障为
脚本输入。场景截图保留并检查。

| 版本 | 来源回归 | 安装版产品 Python 文件 | 成功浏览器阶段 / 最低余量 |
| --- | --- | --- | --- |
| `8f775b26fa` | 42 项通过，排除两项研究历史；父子来源一致；修复前两个安装缺包探针借到源码 | 752；零 checkout 产品执行 | 45.274 秒 / 2,296,127,488 字节 |
| `92b4f84da0` | 两项定向用例通过；修复前复现安装缺包借源码、testing 导入缺失 | 763；单列允许的源码 canary helper | 40.906 秒 / 2,286,755,840 字节 |
| `2a14b33150` | 两项定向用例通过；修复前裸源码导入失败 | 724；零 checkout 产品执行 | 28.727 秒 / 2,236,796,928 字节 |
| `3c70f354dc` | 两项定向用例通过；修复前裸源码导入失败 | 观察到 722；零 checkout 产品执行 | 36.585 秒 / 2,260,512,768 字节 |

间隔重复提交只写一次；明确降低、继承/同级隔离、旧 CAS 拒绝、未核实读回后刷新、
owner 等待时间均通过，App 定时器未改。监控 CLI→HTTP→卡片准确读回责任人、
间隔/UTC/到期及缺失字段未知，中英文/双视口零调度写入；未执行采集器或调度器。

独立验收保留准备不执行、一次采用并检查、精确来源/输入/输出证据导出、产物变化
使旧绿失效且不执行、checker 失败恢复、非法配置拒绝及移除。桌面/390px、键盘及
reduced motion 通过。测试补上展开既有折叠证据区，并共同等待点击/响应失败。
首次启动超时、隐藏按钮失败、诊断端口冲突保留；启动专项诊断在 50 秒边界停止。
checker 真实读取文件。

完成历史可搜索/分页到全部 85 条 SQLite 记录，迟到查询不覆盖新结果，503 恢复
保留记录/查询；另一 Goal 慢读不阻塞缓存翻页。远程已保存查询/负责人变化仅筛选
已加载快照：零本地历史请求、状态修改、apply 或模型 Turn。桌面/390px 截图已检查。
首次公共服务触发既定 20 秒启动期限，随后原旅程带诊断追踪通过。独立启动为
7.173 秒，5 秒栈采样位于安装版 runtime fingerprint 路径解析；这只定位当时工作，
不确定此前超时原因。后续安装版测量确认 6,349 次哈希各对应不同文件，没有重复；
三次非 profile 调用为 4.006–6.041 秒，指纹一致。主要耗时在哈希/打开文件；
路径解析仅占 6.914 秒 profile 中的 0.610 秒，没有据此改动完整性校验或缓存。
各阶段均保留 2 GiB 下限。

报告下载复用同一隔离启动器。原 SQLite/HTTP/浏览器断言通过精确字节/哈希/文件名、
先目录后正文、键盘/重复/390px 下载、Blob 失败恢复、来源撤回/恢复及 Goal 隔离；
权限状态未变，POST/apply/模型 Turn 均为零。输入为合成，安装版 CLI 完成与独立检查
为真实执行。首次来源测试在 2 GiB 下限中止；有限重试保留修复前失败。

## 剩余验收

R1/R2/M3、原 V1–V10 范围、完整 D2/D5 闭合、整任务成本及 TypeScript
事务迁移收益仍须分别验证；真实研究质量、provider 行为和公开包解析也未验证。真实模型 Session 连续性、完整 App/IM 纠正、暂停、
恢复与结果返回，以及公开拆分预发行安装仍未完成。此前冷源码安装超时仍保留为
历史失败；后续源码归档补验仅验证明确列出的安装路径。有限 Core 依赖安装与此前
离线安装保留各自范围。未验证活动 Goal、真实模型、原生 WebView、合并、发布、
新默认值或规范性验收变更；历史 head 保留各自范围。
