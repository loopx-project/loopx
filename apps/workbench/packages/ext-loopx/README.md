# LoopX 工作数据源插件

这是可独立安装的 LoopX Workbench 插件，不是 LoopX 本体，也不随 Hub 自动启用。首版验证 LoopX **1.4.2**：Python ≥ 3.11，Node.js ≥ 22.22.3。

## 安装

1. 自行选择 pip、pipx、uv 或源码方式安装 LoopX，并完成项目初始化。插件不更改 agent 资源、配置或项目状态。
2. 在 Hub「配置 → 扩展」找到预置的 **LoopX** 卡片，点击「安装」。卡片默认显示「未安装」，展示不会启动插件。也可通过「安装外部插件」输入 **daemon 所在机器上**本包的绝对目录。
3. 也可以执行 `npm pack -w @calli/ext-loopx --pack-destination /path/to/artifacts` 生成独立 `.tgz`，放到固定版本 HTTPS 地址。在安装界面输入地址及归档 SHA-256。Hub 不运行 npm 脚本或安装依赖。
4. 检查来源、版本、命令和权限后安装。插件和它的命令以 daemon 用户身份运行，权限不是系统沙箱。
5. 打开「配置关联」，默认在 daemon 的 PATH 查找 `loopx`；也可填写用户自己安装的可执行文件绝对路径。点击「保存并检测」。
6. 添加外部目标 ID、该目标所在 registry 文件的绝对路径，并选择一个或多个 Hub 对话。需要在看板显示时，再勾选允许看板读取该目标；看板本身也要安装并确认工作数据权限。

每台机器分别安装、配置。registry 与目标 ID 共同确定数据来源，不从对话目录猜目标，也不把 LoopX agent ID 当作 Hub 实例 ID。

## 使用与边界

会话输入框上方和看板卡片展示同一份工作投影。点击摘要查看来源、同步时间、待办、是否为部分结果；详情中可重新读取。页面可见时每 30 秒更新，相关轮次结束也触发宿主刷新。源数据没有更新时间时不捏造时间，读取失败保留旧值并标记可能过时。

可选的完整界面 URL 必须从用户的设备访问。插件不会开启 dashboard、转发端口或把服务器 localhost 当作手机能打开的地址。

查询只执行清单中的 `--version` 和 `status --format json --goal-id`，显式指定 registry；禁用查询进程的 usage ping，不写投影缓存，不使用会记录 rollout 的 `todo list`。LoopX 自身可能启动它管理的本地 runtime；该服务由 LoopX 管理和空闲退出。插件不承诺任意版本或状态下完全没有 runtime 层副作用。

其他 LoopX 版本显示未验证，不静默套用旧版解析。停用停止插件及在途命令，旧结果不再当作实时数据。卸载删除 Hub 侧安装与关联，保留 LoopX 本体、技能和项目数据。

## 原生执行

Codex 可通过自己的技能发现使用已安装的 LoopX 资源。LoopX 生成的可见 `/goal` 指令由用户提交，Hub 沿用现有原生目标适配器。桌面 App 的 heartbeat automation 不是 Hub 的能力。

插件不自动发消息、不创建目标、不代替人审批，也不实现自动续轮。Claude、pi 等原生循环尚未在本插件中验收；只读投影不依赖 agent 种类。

实测记录和宿主协议见仓库 `docs/loopx-integration.md`。
