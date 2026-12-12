# 调整已有战报的排程

在 Goal 概况中打开「战报审阅」，再展开「战报排程」。面板展开时才读取当前 Goal 的 Core 配置，打开和重新读取都不会写入。

对已绑定工作会话、已有 `weekly-progress` 战报及受支持的每日／每周排程，可以修改频率、星期、当地时间和可选首次汇报日期。时区、报告用途、去向、启用状态、审阅要求和日历标识保持原值。暂停中的报告保存后仍暂停。

1. 调整排程，点击「预览更改」。此时尚未保存。
2. 检查摘要中的星期、时间、时区和日期，点击「确认保存排程」。也可以返回继续编辑。
3. Core 核对预览版本后写入，并验证读回。重新打开该 Goal 可查看保存后的排程。配置保存不等于未来报告已经送达，仍需查看实际回执。

以下是合成 Goal 的打包界面示例；桌面和手机使用同一操作流程。操作截图已随当前 Goal 详情面板刷新，来自集成版本 `6ab7e9ea9265c9e954606b617a85c71b48d6e3cf` 的真实 Core 打包验证。文末旧版入口图仅用于识别尚未提供排程编辑器的版本。

![桌面排程确认](images/report-schedule-desktop.png)

<img src="images/report-schedule-phone.png" alt="手机上可见的排程摘要和确认按钮" width="390" />

## 所选机器

编辑器与相邻战报跟随侧栏选择的机器。读取、预览、确认和读回固定使用同一个机器目标及既有认证代理；切换机器会关闭旧编辑器，必须重新读取。目标离线或状态未确认时不能编辑，不会回退本机。关闭界面或切换机器不等于取消已经发出的写入；返回原机器后先重新读取，再决定下一步。

## 无法编辑或保存时

继承配置、未设置报告、未设置日历排程分别提示原因，不会自动创建 Goal 覆盖。任务日历、复杂 RRULE 和编辑器不能完整保留的配置只读。没有绑定工作会话的 Goal 也保持只读；线程定时任务仍在原来的入口管理。

未完成的冻结报告、预览过期和写入错误不会显示成功。发生错误后先「重新读取」，再依据当前配置编辑；界面不会自动重试写入。若提示「已在本地写入」，表示源配置可能已经改变，读回或同步尚未完成，不能重放旧预览。

<img src="images/report-schedule-partial-phone.png" alt="部分写入后保留原因，只允许重新读取" width="390" />

## 验证入口

准备仓库 Python test 环境、Workbench 依赖和可用 Chromium 后，在 Workbench 目录运行 `npm run build`。然后从仓库根目录执行：

```sh
LOOPX_USAGE_PING=0 uv run --extra test python -m pytest -q apps/workbench/packages/e2e/test/report-schedule.py
```

测试同时覆盖本机和临时双 daemon 通过既有 relay 连接的合成远端；经真实机器选择器验证切换后旧确认失效、目标离线关闭编辑器且不访问本机配置。没有连接生产远端或改变权限。

浏览器测试使用真实 Core 配置 API、SQLite managed-report 和 managed-calendar-task 合成 fixture；daemon 的线程绑定显示投影为合成数据。覆盖预览无写入、确认保存、重新打开、版本冲突、拒绝后重新读取、实际源写入后的读回故障、其他 Goal 和独立线程 cron 不变。未完成交付拒绝在现有 guard 边界注入；它不模拟自然时间到期、真实模型或外部渠道投递。读回故障仅替换公开读回结果，实际写入仍经过 Core。

交互参考了 [Windmill 的简化排程和保存预览](https://www.windmill.dev/docs/core_concepts/scheduling)与 [n8n 的工作流时区设置](https://github.com/n8n-io/n8n-docs/blob/main/docs/build/manage-workflows/configure-workflow-settings.md)：采用明确的时区与确认摘要，复用 LoopX 的版本守卫，不引入另一套调度器。

## 识别旧版入口

较早版本的「战报审阅」仅能阅读和处理报告，没有「战报排程」。若页面仍像以下对照，不能在该面板调整报告时间；也不要改用线程 cron 来代替 Goal 的报告日历。升级后的入口与确认画面见上文。

![旧版桌面战报面板](images/report-schedule-before-desktop.png)

<img src="images/report-schedule-before-phone.png" alt="旧版手机战报面板没有排程编辑入口" width="390" />
