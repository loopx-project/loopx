# 查看单个 Goal 的逐 Turn 用量

在管家中打开 Goal 详情，展开「研究对比」，再展开「逐 Turn 用量」。这是已保存捕获的只读分析，不是当前会话的实时账单；展开前不会读取捕获详情。需要已有通过 Core 登记的、属于这个 Goal 的研究捕获和用量源。普通 Explore 记录没有这些数据时，界面会明确显示未捕获，而不会把未知当作零。

## 找到值得查看的 Turn

1. 在捕获选择器中选定一份记录。不同捕获不会相加。
2. 选择「输入最多」或「耗时最长」。这两种排序回答不同问题；合成示例中输入最多的是 Turn 3，耗时最长的是 Turn 7。
3. 点击该行「计数证据」，查看 Core 校验过的原始限域计数、行号、时间戳和源摘要。关闭后焦点回到该行入口。长记录按每页 8 个 Turn 浏览；「原始顺序」可恢复轨迹顺序。

![桌面：按耗时找到未完成的 Turn 7 并展开计数证据](images/research-turn-usage-desktop.png)

「其中缓存」属于输入子集，不要再加到输入上。「未缓存」沿用 Core 的已有投影。真实的 0 显示为 0，未观测值显示「未知」；未完成或中断的 Turn 标记「未完成 · 仅已观测」。观测秒数可能包括等待，不代表费用、推理时间或可避免成本。这里不计算价格，不比较不同 Goal，也不显示原始 prompt 或工具正文。

手机上的排序、捕获选择和证据入口与桌面相同，长计数证据在行内滚动，不会撑宽 Goal 面板：

![手机：同一 Turn 的计数与证据](images/research-turn-usage-phone.png)

## 重新读取与旧版界面

切换 Goal 或捕获会丢弃仍在返回的旧响应。Core 判断源已改变、登记不可读或证据失效时，显示错误而不展示旧详情；用「重新读取」重取同一捕获。若该捕获仍不可读，需要先在已有研究流程修复登记或源文件，不能通过这个界面跳过检查。这里没有写入、重新登记、模型调用或自动重试。

如果「研究对比」只有 Explore 搜索、研究结论和探索节点，没有「逐 Turn 用量」，应先确认 Workbench 是否包含此功能；这与新版本中的「尚未捕获用量」不同。下面是引入前的实际界面，供辨认入口版本，不能用它判断某个 Goal 没有登记轨迹：

![引入前：只有 Explore 研究对比入口](images/research-turn-usage-legacy.png)

以上都是构建后的 Workbench、真实 Core 及临时 SQLite 登记的合成数据。旧版图来自基线 `5c957406599f2af6dbbaecb84baa835c0b5ecb4c`；当前两图来自本功能的同一产品实现。图只解释操作和版本差异，不代表生产实例、未来交付或费用测量。三张图片由本指南实际使用；额外主题截图与运行日志不入库。

## 维护者验证

在仓库根目录准备 `uv sync --extra test`，然后在 `apps/workbench` 执行：

```sh
npm ci
npm run build
node scripts/research-turn-costs-smoke.mjs
```

浏览器沿真实 Goal 入口，使用 `research-turn-costs-fixture.py` 生成并通过现有 Core 机制登记两份捕获、两个 Goal。它检查 1280px/390px、亮色/深色、不同排序胜者、0/未知、部分观测、捕获和 Goal 切换前挂起响应、源变更后拒绝、无 POST、原记录不变。需要可用的 Playwright Chromium；脚本只消费构建产物，不隐式构建。设置 `LOOPX_RESEARCH_SHOTS` 可把当次截图写到忽略目录。

单元与状态回归在 `packages/web/test/research-turn-costs*.test.ts`。真实 Core 读回合同沿用 `tests/presentation/test_research_analysis_api.py` 中的 usage-turn 测试。未覆盖远程 SSH 部署、生产身份或跨浏览器兼容；没有新增代理路由或权限合同。
