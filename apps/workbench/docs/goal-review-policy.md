# 设置一个 Goal 的 PR 评审策略

在 Workbench 选择机器和 Goal，打开「详情 → 目标治理 → PR 评审策略」。
这里对应 Workbench 路线图 **F5：Governance Settings & Channel Unification** 的
Goal policy controls：查看 Core 当前采用的 CI 等待和评审方向，并为该 Goal 设置覆盖。
例如，一个已有本地确定性验证流程的 Goal 可以选择「仅用本地验证」；保存不会运行评审、
调用模型或合并 PR，也不会改变仓库门禁、维护者授权或其他 Goal 的规则。

## 查看、编辑与确认

打开前不读取策略详情。展开后，页面从当前机器的 Core 读取有效值，区分「继承机器或能力默认值」
和「Goal 覆盖」。读取失败或旧 Core 不支持时先显示错误，不把未知值显示成默认配置。

从 Goal 链接进入时保持只读。需要编辑时，明确选择「在〈会话名称〉中编辑策略」，
导航到同一机器、同一 Goal 已存在的活跃可写工作会话；页面会重新核验该会话。
从工作会话打开详情则保留原上下文。只读、归档或其他 Goal 的会话不会自动获得编辑能力。

1. 选择「为此 Goal 覆盖」，设置是否等待 CI，以及正向或反向评审。
2. 选择「预览更改」。预览只产生 Core 的当前版本计划，不写入配置。
3. 检查确认步骤，再选择「确认保存策略」。键盘预览后可向前 Tab 到确认。
   「继续编辑」保留字段并返回可用控件，不会提交。
4. 保存后必须从同一机器重新读回，才显示成功。

正向和反向控制 Core 已有评审队列方向；这里不指定具体 PR，不改变 Agent 专属顺序。
CI 等待与全局方向是 Core 中**成对继承或覆盖**的设置，不能独立选择其中一个继承。
已有 `agent_orders`、仓库、owner 和优先级等其他配置保持原样。

![桌面：在已选机器和工作会话中编辑 Goal 覆盖](assets/goal-review-policy-desktop.png)

![窄屏：预览后的明确确认，键盘焦点可到达保存](assets/goal-review-policy-mobile.png)

这两张图用于说明本指南中的编辑与确认入口，使用合成 Goal 和隔离 relay；不代表真实机器配置。

## 恢复继承的范围

当 Goal 覆盖只包含 CI 等待和全局方向时，「恢复继承」通过既有 Core 契约原子清除这对覆盖。
若同一配置还含 Agent 顺序、仓库或其他设置，该按钮不可用，并说明原因：当前 Core 只能
清除整份配置，不能单独删除这两个字段。Workbench 不会清掉其他设置，也不会拆成两次写入。
仍可修改这对覆盖，或在未提交的新草稿中取消覆盖；本入口不提供选择性删除其他字段。

## 冲突、离线与未核验结果

预览绑定实际机器、Goal 与配置版本；确认前再次核验会话，Core 用计划版本守卫拒绝过期确认。
切换机器或 Goal 后，旧预览和迟到响应不能回到当前视图；离线不回退本机。

保存响应丢失、部分写入或读回失败时，不会报成功、自动重试或再发一次 POST。
等原操作结束后选择「重新读取」，先核对同一机器上的实际状态，再重新编辑。
浏览器请求结束不代表 Core 取消了已发出的写入。

确认提交及其读回的占用跨越内层收起和外层「目标治理」卸载；重开同一授权上下文时不能再次提交。
这只是当前页面内的临时占用，不缓存或传播读回内容，不提供跨窗口、刷新或进程重启的锁。

## Core owner 与复现

复用 `GET /api/chat/goal-configuration` 和其 `preview`、`apply` 操作，
`capability_id=pull_request_review`，提交携带 `expected_plan_revision`。
策略 owner 仍是 `loopx/control_plane/capabilities/pr_review_order.ts`，Python HTTP 层仍是现有适配器；
Workbench 不增加配置权威、权限或代理路由。

```bash
uv sync --extra test
npm ci --ignore-scripts
cd apps/workbench
scripts/init.sh --check
npm run typecheck
npm run test -w @loopx/workbench-web
npm run build
cd ../..
LOOPX_USAGE_PING=0 uv run --extra test python -m pytest -q \
  tests/test_chat_goal_configuration_api.py \
  tests/capabilities/test_pr_review_configuration.py \
  tests/capabilities/test_pr_review_agent_order.py \
  apps/workbench/packages/e2e/test/review-policy.py
```

打包场景使用真实隔离 Core/SQLite 和 daemon，合成只读、可写、归档和其他 Goal 绑定。
1280 px 亮色与 390 px 深色覆盖显式会话选择、键盘预览/继续编辑/确认、继承、保留其他配置、
版本冲突、部分写入、POST 抵达 Core 前卸载重开、丢响应后的只读恢复，以及 relay 离线。
relay 的真实选机入口还验证挂起预览在切机后失效，不建立旧确认或回退到本机请求。
测试后独立核对报告配置和其他 Goal 不变；宿主记录不增加模型 Turn 或 Goal 激活。
切机途经现有管家首页时允许其初始化合成宿主，初始化不等于调用模型。
`LOOPX_REVIEW_SHOTS` 可把截图写入忽略目录；`LOOPX_REVIEW_BASELINE=1` 用于对照未改的打包基线，
确认同一 Core 已有策略，但 Workbench 没有该编辑入口。测试不接真实远程节点、飞书或模型服务。
