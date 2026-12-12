# 在飞书集成中准备已有管家

已有启用的 owner-private Steward 连接、且 Core 能唯一确认原始私聊时，打开
**配置 → 飞书集成 → 管家与工作区桥接 → 准备管家**。这补齐 Workbench
[F5 管理设置与渠道统一](../../../docs/product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)
中已有连接的身份准备步骤；首次接入、绑定创建和身份授权仍由原流程负责。

## 核对与确认

Core 自动选择已有原始会话。核对连接、原始会话，以及计划中的 Goal 和 Agent，再点击
**确认准备管家**。无需输入或猜测 Session ID。关闭预览不写入；键盘可用 Tab 到达确认，
Escape 关闭后返回入口。手机使用相同流程：

![手机上的原始会话核对与明确确认](assets/steward-preparation-mobile.png)

此步骤只创建受管身份，不调用模型、不发消息，也不启用通知、巡检或战报排程。
确认发出后，关闭页面不会取消已经发出的写入。应用会从同一机器、同一连接读回，
只有 Goal、Agent、Session 与计划一致才显示 **Core 已确认原始会话与管家身份**。

![桌面上的已核验身份](assets/steward-preparation-verified.png)

重开 **查看管家身份** 读取已持久化的身份，不重复准备。原连接列表及 **管理通知**
入口继续保留；需要通知或排程时，应另走其现有明确确认流程。

## 不能准备或结果未确认

- 无原始私聊、会话不唯一、Core 不支持或拒绝计划时，不会猜测其他会话或机器。
  保留 Core 的失败信息，使用 **重新核对** 获取当前状态。
- 预览后改变连接或机器，会使旧确认不可用。Core 也会拒绝失效计划；重新打开核对。
- 请求失败或超时可能发生在持久化之后。应用先读回原身份，不自动重试写入。
  尚未核实时，**重新核对** 只读取该次计划的身份；不能把未验证当作失败后可安全重放。
- 本地或所选 relay 不可用时，不会回退到另一台机器。

较早版本的桥接页只展示“管家身份尚未准备”与通知入口，没有准备按钮。
以下旧界面来自 `048f21ab1c2332a8f8ba2aed55c3ebfee2dee62a`，供识别入口尚未交付的版本；
这种情况应更新 Workbench，而不是重复创建连接：

![旧版缺少准备入口的桥接页](assets/steward-preparation-before.png)

## 可重复验证

三张图均使用合成数据。新界面由打包 Workbench、隔离 daemon/relay 和真实 Core 的 SQLite
持久化生成；旧图是上述基线的同一合成夹具。它们用于本指南解释旧版入口、确认与读回，
不代表真实飞书、实体手机、生产远端节点或模型交付已经验证。其他运行截图与日志不入库。

在仓库根目录准备 Python test 环境、Node 24.21+、Workbench 依赖与 Playwright Chromium 后：

```bash
npm --prefix apps/workbench run build
uv run --extra test python -m pytest -q apps/workbench/packages/e2e/test/steward-preparation.py
uv run --extra test python -m pytest -q tests/test_native_steward_managed_mode.py
```

打包用例覆盖 1280/390px、键盘、取消、旧计划拒绝、迟到预览、机器切换、丢失或超时的
已提交响应、同一 actor 读回与重开；最终验证原会话/消息和合成模型/消息提供方调用不变，
SQLite 仅有一个受管 Goal、零 Todo、未配置报告。`LOOPX_PREPARE_SHOTS` 可将额外截图写入
忽略目录。`LOOPX_PREPARE_BASELINE=1` 仅用于未改动基线的入口缺失与零写入对照，不等于新功能验收。
