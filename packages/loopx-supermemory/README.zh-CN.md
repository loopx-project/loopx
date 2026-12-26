# loopx-supermemory（Phase 1，仅召回模式）

面向 [Issue #10850](https://github.com/loopx-project/loopx/issues/10850) 的可选、默认关闭扩展，实现 LoopX `turn_memory_provider_v1` 协议。

## 设计边界

- **严格的 Goal/Agent 命名空间隔离**：基于 `(goal_id, goal_instance_id, agent_id)` 生成确定性 SHA-256 Supermemory v5 命名空间 `lx-sm-<32hex>`（强制校验 `^[a-zA-Z0-9_:-]{1,100}$`）。同一仓库下的两个 Goal（如中文发版说明与英文文档）互不串扰，重建后的 Goal 也会分配新命名空间。
- **Phase 1 仅召回（recall-only）**：`extension.toml` 仅声明 `turn_memory.recall` 权限；收到 `capture` 请求时返回 `status = "recall_only_mode"` 且 `external_writes_performed = False`，不改动 LoopX 控制面 `AuthorityStore`。
- **陈旧建议抑制与 Token 预算控制**：立即过滤 v5 非最新/已遗忘记忆（`isLatest = False`）、`metadata.retired = True` 或存在 `metadata.superseded_by` 的过期条目，并按 `max_items` 与 UTF-8 字节保守上界 `max_tokens` 截断。
- **Supermemory v5 远端响应契约与失败闭环**：请求 `POST <endpoint>/ns/{namespace}/search` 并发送 `{query, searchMode: "hybrid", limit}`（替代将于 2026 年 12 月 31 日下线的旧版 `/v3/search` + `containerTag` 路由）。在解析结果行前强制校验响应顶层包含有限非负 `searchTime`（`>= 0`，保留零值），且每条 `results` 行均须满足 v5 结构契约（`id`、`metadata`、`[0, 1]` 范围内的 `similarity`、`isLatest`、`isInference`、`system.updatedAt`，以及 `memory` 或 `chunk` 字符串）；缺失/`null`/负数 `searchTime`、旧版 v3/v4 响应或畸形载荷均以 `{"ok":false}`（非零退出）失败闭环，不会静默伪装成成功或真实零命中。若条目显式携带不匹配的 `namespace`/`containerTag` 元数据则按跨范围直接丢弃。
- **扩展私有认证配置（不扩大宿主环境继承）**：凭据从 `LOOPX_EXTENSION_DATA/supermemory.json`（`api_key` 或单文件名 `api_key_file`）或 `LOOPX_EXTENSION_DATA/supermemory.key` 读取（拒绝软链）；未配置时安全降级返回 `empty`。
- **只读 `--doctor`**：无网络请求、无密钥与本地路径泄露。

## 本地验证（无需网络或 API Key）

```bash
python -m pytest packages/loopx-supermemory/tests/test_loopx_supermemory.py -v
PYTHONPATH=packages/loopx-supermemory/src python -m loopx_supermemory.provider --doctor
```

参见 [English README](README.md)。
