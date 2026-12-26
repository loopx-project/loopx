# 查看与比较单个 Goal 的捕获用量

在管家中打开 Goal 详情，进入「研究对比」。主区先显示原有多臂实验对比，使用「结论与历程」查看研究结论和阻塞。要诊断某次捕获，点击研究工具栏中的次级操作「逐 Turn 用量」，打开独立详情。这是已保存捕获的只读分析，不是当前会话的实时账单；打开详情前不会读取捕获或计数。关闭详情后回到原比较位置和入口焦点，查询、所选视图与比较内容保持原状。需要已有通过 Core 登记的、属于这个 Goal 的研究捕获和用量源。普通 Explore 记录没有这些数据时，界面会明确显示未捕获，而不会把未知当作零。

![默认研究主区：多组实验比较，工具栏提供次级用量入口](images/research-turn-usage-overview.png)

## 找到值得查看的 Turn

1. 在捕获选择器中选定一份记录。不同捕获不会相加。
2. 选择「输入最多」或「耗时最长」。这两种排序回答不同问题；合成示例中输入最多的是 Turn 3，耗时最长的是 Turn 7。
3. 点击该行「计数证据」，查看 Core 校验过的原始限域计数、行号、时间戳和源摘要。关闭后焦点回到该行入口。长记录按每页 8 个 Turn 浏览；「原始顺序」可恢复轨迹顺序。

![桌面：按耗时找到未完成的 Turn 7 并展开计数证据](images/research-turn-usage-desktop.png)

「其中缓存」属于输入子集，不要再加到输入上。「未缓存」沿用 Core 的已有投影。真实的 0 显示为 0，未观测值显示「未知」；未完成或中断的 Turn 标记「未完成 · 仅已观测」。观测秒数可能包括等待，不代表费用、推理时间或可避免成本。这里不计算价格，不比较不同 Goal，也不显示原始 prompt 或工具正文。

手机上的排序、捕获选择和证据入口与桌面相同，详情内独立滚动。右上角关闭按钮或 Escape 关闭详情；在计数证据内部按 Escape 只先关闭该证据。详情关闭后仍能继续原来的比较，不需要重新找位置：

![手机：同一 Turn 的计数与证据](images/research-turn-usage-phone.png)

## 重新读取与状态保留

捕获和计数证据跟随侧栏所选机器，与相邻 Explore 使用同一既有认证代理。切换机器后旧详情关闭；目标不可用时没有本机回退。重新进入研究区并显式打开详情才读取新目标。

切换 Goal 或捕获会丢弃仍在返回的旧响应，关闭详情也会取消未完成读取。Core 判断源已改变、登记不可读或证据失效时，显示错误而不展示旧详情；用「重新读取」重取同一捕获。若该捕获仍不可读，需要先在已有研究流程修复登记或源文件，不能通过这个界面跳过检查。这里没有写入、重新登记、模型调用或自动重试。

旧版把展开的用量列表插在 Explore 前面，会把比较内容下推；当前入口是工具栏按钮与独立详情。未打开详情时，捕获数据不参与研究主区布局。新版本中的「尚未捕获用量」只表示所选捕获没有这些计数，不是确认用量为零。

本指南图例均使用构建后的 Workbench、真实 Core 及临时 SQLite 登记的合成 Goal。默认入口图随当前研究工具栏更新；逐 Turn 桌面和手机示例保留两组实验、两条结论、一条阻塞和十一条完整或部分 Turn。它们用于解释入口和操作，不代表生产实例或费用测量。额外主题截图与运行日志不入库。

## 比较两份已保存捕获

要解释同一研究范围的用量差异，使用研究工具栏的「捕获用量对比」。打开前不读取捕获；先选当前捕获，再显式选择另一份参考捕获，不自动将实验臂配对。重名记录可以用选择器中的捕获 ID 区分。关闭后回到原有 Explore 的位置和入口焦点。

![桌面：原生输入、缓存和命令请求用量的描述性对照](images/research-usage-comparison-desktop.png)

界面直接显示 Core 的 `trajectory_usage_comparison_v1`：差值为当前减参考，比例差为百分点（pp）。全部输入包含缓存；已归因控制文本和 LoopX 命令请求是重叠视角，不能相加。命令请求包括该请求的整份原生计数，不是仅命令字符串的 token 数。没有观测或无法比较时显示「未知」，真正的零仍显示 0；部分归因会提示覆盖不完整，并保留 Core 对差值的限制。展开「覆盖与来源」可查看捕获 ID、请求覆盖、范围和观测窗口。

同一 Goal、case、revision、window 以及登记、来源和请求覆盖检查均由现有 Core 决定。不满足时显示不可比原因，不拿旧值或总量替代。源被改动时需先在原研究流程处理登记；「重新读取」清除旧选择并重读目录，不重新登记、不调用模型。

![手机：四列和关闭入口保持在面板内，详情独立滚动](images/research-usage-comparison-phone.png)

以上两图来自打包 Workbench、真实隔离 Core/SQLite 的合成捕获。两份记录的全部输入都是 160，其中缓存 90；命令请求输入分别是 100 和 40。它们只说明已观测计数的差异，不证明因果收益、可省成本、费用或某个实验臂获胜。这里不汇总跨 Goal 数据，也不创建新的记账系统。

比较与逐 Turn 详情使用同一所选机器和既有只读代理。关闭、切换捕获、Goal 或机器会隔离迟到结果；目标离线时不会回退本机。此读取不授予任何新的访问权限。

## 维护者验证

在仓库根目录准备 `uv sync --extra test`，然后在 `apps/workbench` 执行：

```sh
npm ci
npm run build
node scripts/research-turn-costs-smoke.mjs
LOOPX_RESEARCH_REMOTE=1 node scripts/research-turn-costs-smoke.mjs
```

浏览器沿真实 Goal 入口，使用 `research-turn-costs-fixture.py` 生成并通过现有 Core 机制登记两份捕获、两个 Goal。它检查 1280px/390px、亮色/深色、默认有内容的 Explore 主区、打开前零用量请求、关闭后滚动及触发焦点恢复、不同排序胜者、0/未知、部分观测、捕获和 Goal 切换前挂起响应、源变更后拒绝、无 POST、原记录不变。需要可用的 Playwright Chromium；脚本只消费构建产物，不隐式构建。设置 `LOOPX_RESEARCH_SHOTS` 可把当次截图写到忽略目录。

单元与状态回归在 `packages/web/test/research-turn-costs*.test.ts`。真实 Core 读回合同沿用 `tests/presentation/test_research_analysis_api.py` 中的 usage-turn 测试。远端模式只启动隔离的临时 hub 与 relay daemon，通过真实机器选择器读同一合成 Core，检查切换和离线状态。未覆盖远程 SSH 部署、生产身份或跨浏览器兼容；没有新增代理路由或权限合同。

捕获比较的维护者命令（同样只消费构建产物）：

```sh
node scripts/research-usage-comparison-smoke.mjs
LOOPX_RESEARCH_REMOTE=1 node scripts/research-usage-comparison-smoke.mjs
```

它复用原研究夹具和 Core 登记，在相同 Goal 的多组 Explore 结果旁检查显式选择、原生差值、缓存子集、零/未知、部分归因、不可比范围与请求覆盖、源变更、挂起响应后的捕获/Goal/机器切换、离线无本机回退，以及零 POST 和源未改变。1280/390px、亮/暗主题均经真实打包入口；relay 是云内隔离模拟节点，不是生产或 SSH。客户端及显示回归在 `packages/web/test/research-usage-comparison.test.ts`，Core HTTP 合同复用 `tests/presentation/test_research_analysis_api.py -k usage_comparison`。此 smoke 是本流程的本地聚焦验证，不默认加入所有 PR 的快速 CI。

## 选择同组实验的比较参照

想知道新方案比原方案改善多少时，在某个指标表的「比较参照」中选择原方案的具体测量记录。这个选择仅改变差值列，不修改实验、评分、排名或验收状态。它只适用于同一个 Goal 内已经记录、具有相同指标、单位、优劣方向、比较范围、输入版本和评估方法的实验组；不把不同组或不同 Goal 拼成总分。

下面的前后对照是本指南用于说明差值语义的固定设计示例（合成数据）。原来的「与最佳差值」回答离最优还有多远：质量最优值是 9，control 的 5 显示为 −4。默认选择「最佳」仍然保留这个含义。

![原有最佳值比较：control 为 5，距最佳 9 差 4](images/research-reference-best.png)

选择 `control · Measurement-0` 后，9 对比 5 显示 +4，参照本身是 0；另一次同名 control 测量为 3，显示 −2。排名不变。正值始终表示优于参照，负值表示差于参照，因此对「越低越好」的延迟指标，8 秒对比 12 秒也是 +4 秒。它是描述性数值差，不是百分比、置信度或因果收益。

![选定具体 control 测量后的桌面对照，最优排名保持不变](images/research-reference-desktop.png)

选择器同时列出候选名、数值、结论标题和记录时间；同名实验的多条记录不会互相替代。历史记录仍显示「已被后续结果替代」，不会因为被选为参照而重新成为当前最优。未测量记录不能作为参照；真的 0 可以选择，未测量的差值仍显示「—」。若检索或日期筛选隐藏了所选参照，界面提示参照不在当前结果中，差值暂不可用；清除筛选或重新选择，不自动换成另一条。整个组消失、刷新或重新打开时回到默认比较；切换 Goal 或机器也不会沿用旧选择。

![窄屏深色：比较入口与差值仍可读，原表格可横向滚动](images/research-reference-phone.png)

键盘聚焦「比较参照」后按 Enter 展开，通过方向键或 Tab 到达记录，再按 Enter 选择；选择或 Escape 关闭后焦点回到入口。此操作不新增请求或写入，原有记录检索与所选机器读取继续由现有 Core/代理负责。离线时不回退本机。

维护者在 Workbench 构建后运行：

```sh
node scripts/research-reference-smoke.mjs
LOOPX_REFERENCE_RELAY=1 node scripts/research-reference-smoke.mjs
```

脚本使用真实 Core 的 Explore history 路径、临时 SQLite 和两个合成 Goal，覆盖 1280/390px 亮暗主题、双方向差值、零/未知、同名记录、筛选、原排名、键盘焦点、换 Goal 时挂起并释放旧响应、机器切换及离线。读回确认原数据未改变且没有 POST。relay 是同一云端内两个隔离 daemon，不代表真实 SSH 或生产远端。`LOOPX_REFERENCE_BASELINE=1` 用于在旧构建上确认原最佳差值和缺少参照入口；`LOOPX_REFERENCE_SHOTS` 将额外截图写入忽略目录。定向状态回归在 `packages/web/test/goal-research.test.ts`，不依赖真实模型或外部研究数据。
