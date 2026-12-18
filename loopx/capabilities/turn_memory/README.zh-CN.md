# 回合记忆

[English and extension contract](README.md)

默认关闭。按 Goal 实例和 Agent 分别授权，每个组合只能绑定一个已安装的扩展。
扩展是本机运行的独立程序，可以把授权范围内的文本发给自己的服务。请先确认扩展可信，
再用合成数据试跑。安装扩展不会自动接入任何 Agent，也不会读取管家的凭据。

| 能力 | 发送时机和内容 |
| --- | --- |
| 召回 | Quota 完成选项绑定或托管 Turn 准备执行时，用当前任务、近期结果和下一步意图构造有长度限制的查询 |
| `managed_turn` | 写回和扣额成功后，发送实际执行任务和结果摘要 |
| `quota` | `refresh-state` 提交且允许对外投递后，发送工作标识、分类、结果、摘要和建议的下一步 |
| `direct_chat` | 托管网页会话完成后，只发送这一次用户和 Agent 在界面看到的文字 |
| `lark_mention` | 已授权的飞书 @ 消息收到可核实的回复后，只发送该消息和回复的文字，去掉飞书图片引用 |

扣额不会触发第二次投递。暂停后沿用原来的确认恢复流程。附件、群聊历史和本地偏好日志
不随回合发送。选中的正文仍可能包含敏感信息。问答合计超过 32 KiB 时跳过该次归档。

## 试用与停用

标准安装包含召回实现。单独使用 Core 时，先安装同版本的[可选召回包](../../../packages/loopx-capability-agent-turn-recall/README.md)。
用 `loopx capability show turn-memory --format json` 检查组件。缺少组件时，已有授权的回合返回
`runtime_unavailable`，基础任务照常进行。装好组件仍需单独授权。

将 `ROOT` 设为隔离的运行目录。在已激活的 CLI 环境中，从审核过的源码目录安装
[独立扩展](../../../packages/loopx-openviking-turn-memory/README.md)，确保入口位于 `PATH` 中。

```sh
uv pip install ./packages/loopx-openviking-turn-memory
loopx --runtime-root "$ROOT" extension install --manifest packages/loopx-openviking-turn-memory/extension.toml --execute
loopx --runtime-root "$ROOT" extension enable openviking-turn-memory --execute
loopx --runtime-root "$ROOT" extension doctor openviking-turn-memory --execute --format json
```

确认检查结果包含 `"verified": true` 和 `"status": "ready"`。命令执行成功时，扩展仍可能不可用。
请检查扩展程序，修复后重新运行检查。Doctor 只检查本机程序。
在 `$ROOT/extensions/data/openviking-turn-memory/configuration.json`
创建仅本人可读写的配置文件（POSIX 权限 `0600`）。本机 OpenViking 0.5.8 开发服务示例如下。

```json
{"service_url":"http://127.0.0.1:1933","space":"sample"}
```

每套独立部署使用独立的 `space`。远端服务需要 HTTPS 和保存在该私有文件里的 `api_key`。
`account_id` 默认是 `default`。服务必须能匹配按空间、Goal、实例和 Agent 派生的用户。
身份不匹配时停止使用该服务。更换命名空间前需另行迁移数据。

将下面的只读示例保存为 `turn-memory.json`，替换为已登记的标识。带实例的 Goal 还要填写
`goal_instance_id`。省略或设置为 null 只匹配没有实例的旧 Goal。更新会替换整份绑定列表。

```json
{"schema_version":"turn_memory_defaults_v1","bindings":[
  {"goal_id":"sample","agent_id":"worker","extension_id":"openviking-turn-memory","recall":true,"capture":[]}
]}
```

```sh
loopx --runtime-root "$ROOT" machine-config preview --namespace turn_memory --config-json turn-memory.json --format json
loopx --runtime-root "$ROOT" machine-config apply --namespace turn_memory --config-json turn-memory.json --expected-plan-revision "$REV" --execute
loopx --runtime-root "$ROOT" machine-config inspect --format json
```

把预览返回的 `plan_revision` 赋给 `REV` 再应用。核对绑定数量和回合的 `turn_memory`
召回状态。需要归档时在 `capture` 中选择上述来源，例如 `["managed_turn","quota"]`，
再预览并应用。托管 Turn 查看 `turn-memory.settlement`，Quota 查看 `turn_memory_sync`。
将 `bindings` 改为 `[]` 或运行 `extension disable openviking-turn-memory --execute`
即可停用。既有服务端记忆和本地投递回执会保留，恢复时请一并保留回执。

每次调用扩展前，LoopX 都会按原 Agent、Goal 实例、来源和扩展复核当前授权。
同批消息逐条复核。授权已撤销、改绑或无法读取时，跳过待发内容，改绑也不会把
它转发给新服务。已发出的数据无法通过撤权收回。

## 回退到不支持会话记忆的 Core

日常停用只需撤权。回退到旧版时，旧目录还会读取已禁用的扩展声明，旧配置读取器
也不认识 `turn_memory`。先私下保存已审核的清单和配置，再用当前版本按
[回退步骤](README.md#revert-to-a-core-without-turn-memory)操作，全程指定同一个运行目录。

1. 停用该能力的扩展。预览并执行 `machine-config remove --namespace turn_memory`，
   执行时提供预览返回的版本。此操作会移除该运行目录下**所有**会话记忆绑定。
   没有配置时跳过此步。
2. 对每个相关扩展预览 `extension uninstall <id>`，确认后加 `--execute` 移除登记。
   安装包、私有数据和投递回执会保留。
3. 同时回退 Core 和配套召回包，复核 `machine-config inspect` 和
   `capability show agent-turn-recall`。再次升级后重新登记扩展，预览并应用所需授权。

## 权限和验证

扩展沿用 `turn_memory_provider_v1` 进程外 JSON 协议。召回的宿主进程上限为清单
`timeout_seconds` 与 5 秒的较小值（需要 2 秒等更紧上限的部署可直接在扩展清单中下调
`timeout_seconds`），最多返回 5 条、4 KiB，只向模型提供带来源摘要的历史观察；归档的
宿主进程上限同样为清单与 5 秒的较小值。OpenViking 参考扩展在进程内单独使用 4.2 秒召回
网络预算（归档 4.5 秒），该内部预算仅属于 OpenViking。OpenViking 一次追加一对消息，每三个
自主回合归档并保留最近两条。交互回合或明确观察到压缩时全部归档。服务端收到写入、
完成提炼和建立可检索索引是三个不同的结果。丢失响应时保留不确定状态，禁止盲目重发。

搜索限定用户目录，仅接纳事件和实体。历史文本不能变成团队规则或授权。
[显式偏好](../semantic_preference/README.md#explicit-agent-preferences)仍由原有流程管理，
`semantic_preference_provider_v0` 保持只读。跨会话查证沿用
[工作会话检索](../../../docs/architecture/rfcs/worker-session-retrieval-v0.zh-CN.md)。
[配对评测](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.zh-CN.md)
需分别观察过时建议、重复失败、延迟、上下文峰值和总 token。
