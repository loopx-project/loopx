# 设置 Goal 的自动执行最小间隔

在 Workbench 选择机器和 Goal，打开「详情 → 目标治理 → 自动执行间隔」。
例如，希望某个 Goal 的各个 Agent 最多每小时自动启动一次时，输入 `60`，
先预览，再选择「确认保存间隔」。打开、预览和继续编辑都不会写入规则；
只有明确确认才提交，成功后会从同一机器重新读取配置。

这个入口对应 Workbench 路线图 F5 的 automation cadence。它只编辑已有 Core
`quota.automation_cadence.manage` 所拥有的 Goal 级规则，不创建新的调度器、权限或记账来源。
从 Goal 链接打开时先只读展示。选择「在〈会话名称〉中编辑间隔」后，才会导航到
同一机器、同一 Goal 已存在的活跃可写会话。列表顺序不会选择编辑权限。
从某个工作会话打开详情时，保留该会话上下文；只读会话不会因为另有可写会话而变成可编辑。
归档、其他 Goal、不可用或无法核验的会话不提供编辑；不会创建会话或改变权限。
预览与确认前重新读取选定绑定，读取失败时先重新核对，不发送预览或写入。

## 如何理解间隔

- Goal 规则分别约束每个 Agent，不是所有 Agent 共用一个运行名额。
- 受管 Turn 在启动前进行间隔准入检查；其他宿主只得到排程建议，不保证阻止模型唤醒。
- `0` 明确取消此级别的间隔限制；「尚未设置」表示没有该规则，两者分别显示。
- 更严格的 Agent 或自动化规则保持有效。这里不编辑它们，也不改变报告、巡检和线程 cron。
- 这不是下次执行时间，不会启动运行，也不限制手动执行。

缩短或设为 `0` 时，需要勾选允许更频繁自动执行，再预览与确认。
键盘可在预览后向前 Tab 到确认；「继续编辑」返回输入框并保留数值。

<!-- Current user guide images show the location and the explicit confirmation journey, not a capture index. -->
![桌面：保留只读上下文，明确选择已有可写会话](assets/goal-interval-desktop.png)

![窄屏：同一确认流程无需横向滚动](assets/goal-interval-mobile.png)

## 冲突或结果未核验

预览绑定所选机器、Goal 和当前配置版本。其他操作改变版本时，旧确认会被 Core 拒绝。
切换机器、关闭详情或更换 Goal 后，旧预览和迟到结果不能重新建立确认。

如果保存后连接中断或读回不匹配，页面不会报成功，也不会自动重放写入。
先选择「重新读取」核对同一机器的实际状态，再决定是否重新编辑。
中断浏览器请求不代表 Core 已经取消写入。

如果选择会话时响应较慢，收起后重新展开会等待该请求结束，再允许「重新读取」。
旧结果不会导航到已取消选择的会话，也不会自动重放预览或写入。
保存请求尚未完成时，同样要等它结束再读取；收起内层编辑器或外层「目标治理」、
使编辑器卸载，都不会释放正在进行的写入。重开同一授权身份、机器、Goal 和会话时，
等待原操作结束，再明确选择「重新读取」；不会把旧实例的成功或内容转移到新实例。
这只是当前页面内的在途占用，不是跨窗口、刷新或进程重启的锁，也不持久化配置或身份。
传输失败后只能先核对实际状态，不能把请求结束当成服务器取消或保存成功。

## 可复现验证

只用合成 Goal、真实隔离 Core、现有 TypeScript quota owner 和本地隔离 relay；
不连接实际远程节点、飞书或模型服务。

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
  tests/test_chat_automation_cadence_api.py tests/test_automation_cadence.py \
  tests/control_plane/test_automation_cadence_readback.py \
  apps/workbench/packages/e2e/test/automation-cadence.py
```

打包场景在 1280 和 390 px 验证惰性读取、键盘预览与确认、缩短授权、明确零值、
版本冲突、已落盘但响应丢失后的 GET 恢复、关闭后的迟到预览，以及所选 relay 的正常读写。
用请求屏障在 POST 抵达 Core 前卸载外层编辑器，验证重新展开不能再次确认；
成功或丢响应后必须重新读取，同一机器的实际值才重新显示。内层收起仍由原请求释放占用。
额外用 daemon 持久化的合成绑定验证只读/可写两种排列、显式会话导航、只读上下文、
归档与其他 Goal 排除、绑定读取失败与恢复；不依赖浏览器伪造这些绑定。
报告配置、其他 Goal 和更严格的 Agent 规则在测试后独立读回保持不变。
`LOOPX_CADENCE_SHOTS` 可将本次截图存到忽略的目录；图片使用合成数据，不能作为真实宿主启动或费用保证。
