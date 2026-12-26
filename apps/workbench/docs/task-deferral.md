# 延后需要我处理的任务

在 Goal 的「任务」中，人工任务（`user_action`）的「延后」可以选择日期和时间，
也可以从「详情」执行同一操作。时间使用当前浏览器显示的时区，提交时带明确时区；
这不是任务截止日期、通知或新建排程。到时条件满足后如何推进仍由 Core 决定。

1. 打开「延后」，选择「指定时间」，填写恢复日期、时间。
2. 核对显示的时区；「确认执行」才沿现有 Core preview/apply 路径提交。
3. 重开同一个 Goal 的任务详情，查看状态与恢复时间；协议详情保留准确的保存条件。

原有 `todo_done:` 等条件在「其他恢复条件」保留。打开、取消或在两种输入方式之间
切换不会向 Core 写入；尚未编辑的原始时间精度也不会改变。不完整日期、不存在的日期、
夏令时跳过或重复的本地时刻不能通过时间输入提交；重复时刻须用「其他恢复条件」明确偏移。
原有只读会话不显示编辑入口。Agent 工作任务的外部等待还涉及独立后续工作，本改动不替用户
构造后续任务，保留该入口及 Core 原有约束。

## 范围与权威

对应 Workbench roadmap 的 F1 完整 Todo 治理：现有 `todo.update` 和
`control_plane/todos/resume_condition.ts` 继续拥有写入和条件判断。新组件只在
两个现有人工任务入口共享表单编码，不新增 API、调度器或能力合同。

## 验证入口

```bash
npm --prefix apps/workbench run build
apps/workbench/node_modules/.bin/tsx --test apps/workbench/packages/web/test/todo-resume-condition.test.tsx
uv run --extra test python -m pytest -q apps/workbench/packages/e2e/test/task-deferral.py
```

浏览器用例使用打包 Web、真实隔离 daemon、真实 SQLite Core 和合成绑定。
包含 1280px 亮色、390px 深色，本机与隔离 relay；两种入口均覆盖原条件保留、取消零提交、
不完整时间不提交、显式键盘确认只 apply 一次，以及重新打开的精确读回。
底层等待判定复用 `control_plane/todos/resume_condition.ts`；没有调用模型、访问真实远端或飞书。
这不证明未来定时唤醒，也没有运行生产排程。

可使用 `LOOPX_DEFER_BASELINE` 指向同一基线的独立 Web 构建，验证旧入口没有日期控件，
但手填同一 RFC3339 条件可以由 Core 保存。`LOOPX_DEFER_SHOTS` 可将合成界面截图保存在
本地临时目录，供维护下列使用指南截图；不要提交日志、运行目录或每次测试的截图副本。

## 使用界面

旧入口需要手写恢复条件；新入口只需选择恢复日期和时间。

![原有恢复条件输入](assets/task-deferral-before.png)
![人工任务的恢复时间输入](assets/task-deferral-desktop.png)
![窄屏恢复时间输入](assets/task-deferral-phone.png)

交互参考：沿用 [Vikunja 的显式日期选择](https://vikunja.io/help/dates-and-reminders/)，
并遵循 [Nextcloud Tasks 对开始、计划和截止时间的区分](https://github.com/nextcloud/tasks/issues/2941)。
此处只编码 Core 已有的恢复条件，不增加另一种调度或提醒语义。
