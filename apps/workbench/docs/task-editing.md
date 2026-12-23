# 修改已有任务的描述和优先级

在 Workbench 选择机器和 Goal，从已有可写工作会话打开「任务 → 详情 → 编辑任务」。
这是 F1（Todo 全生命周期）的修改入口：需求表述变化或优先级需要调整时，保留原 Task，
不需要删除重建，也不会因此领取、启动、完成或重新调度任务。

## 阅读原任务，再预览修改

详情里的完整原文仍可读取。编辑器读取同一机器的当前任务，保留完整描述，
不使用列表上可能缩短的标题。优先级独立选择 P0–P4；「不指定」明确清除优先级。
描述正文中的普通 P0/P1 字样不是优先级设置。从任务列表粘贴带 `[P0]`–`[P4]` 开头的文本时，编辑器保留原文并提示先移除该标记，再使用独立优先级选项。修正前不能预览；正文中间的标记可以保留。

旧构建可能只有状态操作而没有编辑入口。下面的详情视图用于定位原文与依赖；
没有编辑入口不表示需求已保存，也不必为了改文字重新创建任务。

![原任务详情：完整原文、依赖和状态操作](assets/task-detail-reading.png)

1. 在已有可写上下文选择「编辑任务」，修改完整描述和优先级。
2. 选择「预览修改」。Core 创建带当前版本的提案，任务记录保持不变。
3. 检查仍显示的描述、优先级和确认提示，再选「确认保存任务」。
   「继续编辑」保留字段并把焦点还给描述；取消不提交任务修改。
4. 只有 Core 确认应用且同一机器读回匹配时，才显示已保存。关闭后任务详情和列表刷新。

![桌面：预览后显式确认](assets/task-edit-confirm.png)

![窄屏：同一描述与优先级确认](assets/task-edit-phone.png)

这些图片服务于本指南的阅读、预览和确认步骤，均来自隔离 Core 与合成任务。
不是实际用户数据，也不代表已安装版本。编辑器采用已有 DialogSurface 的键盘约束，
优先级选项有标签，支持 Tab、方向键和 Enter。

## 范围与失败恢复

仅开放当前已验证可写绑定中的普通、未完成且未归档的 Agent 推进任务。
只读或无绑定的入口不提供编辑；Monitor、审批与已完成任务保留各自的既有操作。
不会自动选择另一会话或机器。切换目标或机器后旧预览失效，离线不回退本机。

Core 仍决定合法 actor、claim/lease 和写入权限。此入口只提交描述、优先级和既有 Task ID，
不提交状态、依赖、归属或执行参数。预览过期、Core 拒绝、传输失败或读回不匹配时，
先「重新读取任务」，核对当前值后才能再次编辑；不会自动重试确认或覆盖更新。

确认后的请求可能已经抵达 Core。关闭页面不等于取消写入。当前页面内的同一机器、
Goal、Task、绑定及认证上下文会等待尚未结束的提交，重开后重新读取，绝不重放 POST。
此临时占用不保存任务正文，也不提供跨标签页、刷新、进程重启的锁；最终以 Core 的版本守卫为准。

## Owner 与复现

读取沿用 `GET /api/chat/todo/detail`；预览和确认沿用 Core `todo.update` 的 `operation=edit`，
通过 `/api/actions/preview` 与提案 `/apply`。优先级 owner 仍是
`loopx/control_plane/todos/priority.ts`，没有新增 Core 合同或代理路由。

```bash
uv sync --extra test
cd apps/workbench
scripts/init.sh --check
npm run typecheck
npm test
npm run build
cd ../..
LOOPX_USAGE_PING=0 uv run --extra test python -m pytest -q \
  tests/test_chat_todo_priority.py tests/test_chat_todo_detail.py \
  apps/workbench/packages/e2e/test/task-edit.py
```

打包测试使用真实 Core/SQLite 和 daemon；会话绑定投影是合成夹具，远端通过隔离 relay。
覆盖桌面/390px、亮色/深色、完整原文、预览不写、显式保存、优先级清除、版本冲突、
丢响应的 GET 恢复、提交期间卸载重开、切换机器后迟到预览和只读入口。
独立检查 Task 身份、状态、依赖条件和其他任务不变。不连接真实远端、模型或飞书。
