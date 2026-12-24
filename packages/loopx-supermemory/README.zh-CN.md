# loopx-supermemory（Phase 1，仅召回模式）

面向 [Issue #10850](https://github.com/loopx-project/loopx/issues/10850) 的可选、默认关闭扩展，实现 LoopX `turn_memory_provider_v1` 协议。

## 设计边界

- **严格的 Goal/Agent 命名空间隔离**：基于 `(goal_id, goal_instance_id, agent_id)` 生成确定性 SHA-256 容器标签 `lx-sm-<32hex>`。同一仓库下的两个 Goal（如中文发版说明与英文文档）互不串扰，重建后的 Goal 也会分配新命名空间。
- **Phase 1 仅召回（recall-only）**：`extension.toml` 仅声明 `turn_memory.recall` 权限；收到 `capture` 请求时返回 `status = "recall_only_mode"` 且 `external_writes_performed = False`，不改动 LoopX 控制面 `AuthorityStore`。
- **陈旧建议抑制与 Token 预算控制**：立即过滤 `retired=True` 或存在 `superseded_by` 的过期记忆，并按 `max_items` 与 `max_tokens` 上限截断。
- **远端响应契约与失败闭环**：`POST <endpoint>/v3/search` 发送 `{q, containerTag, limit}`，并要求返回的每条 `results` 行回显匹配的 `containerTag`（顶层字段或 `metadata.containerTag`）。标签不匹配的跨范围行直接丢弃；若非空 `results` 中所有行都缺少 `containerTag`（例如不回显逐行标签的网关），扩展会以 `{"ok":false}`（非零退出）失败闭环，不会静默伪装成真实零命中。文本支持读取 `content`、`text` 或 `chunks[].content`，条目 ID 支持 `id` 或 `documentId`。
- **扩展私有认证配置（不扩大宿主环境继承）**：凭据从 `LOOPX_EXTENSION_DATA/supermemory.json`（`api_key` 或单文件名 `api_key_file`）或 `LOOPX_EXTENSION_DATA/supermemory.key` 读取（拒绝软链）；未配置时安全降级返回 `empty`。
- **只读 `--doctor`**：无网络请求、无密钥与本地路径泄露。

## 本地验证（无需网络或 API Key）

```bash
python -m pytest packages/loopx-supermemory/tests/test_loopx_supermemory.py -v
PYTHONPATH=packages/loopx-supermemory/src python -m loopx_supermemory.provider --doctor
```

参见 [English README](README.md)。
