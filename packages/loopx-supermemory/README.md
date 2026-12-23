# loopx-supermemory (Phase 1, recall-only)

Optional, default-off extension implementing LoopX's `turn_memory_provider_v1` protocol for
[Issue #10850](https://github.com/loopx-project/loopx/issues/10850).

## Design boundaries

- **Strict Goal/Agent namespace isolation**: derives a deterministic SHA-256 container tag (`lx-sm-<32hex>`) from `(goal_id, goal_instance_id, agent_id)`. Two Goals sharing one repository (e.g., Chinese release notes vs. English docs) never read each other's memories, and recreated Goals receive distinct namespaces.
- **Recall-only Phase 1**: declares `permissions = ["turn_memory.recall"]` in `extension.toml`. `capture` requests return `status = "recall_only_mode"` with `external_writes_performed = False`. LoopX's `AuthorityStore` remains independent.
- **Stale-advice suppression & budget caps**: drops `retired=True` and `superseded_by != None` records immediately and enforces `max_items` and conservative `max_tokens` limits to prevent prompt bloat.
- **Fail-closed remote response contract**: `POST <endpoint>/v3/search` sends `{q, containerTag, limit}` and requires each returned row in `results` to echo a matching `containerTag` (top-level or under `metadata.containerTag`). Rows with a mismatched tag are dropped as cross-scope. If a non-empty `results` array contains only untagged rows (such as an upstream gateway that omits per-row `containerTag`), the provider fails closed with `{"ok":false}` (non-zero exit) instead of silently reporting a genuine empty recall. Text is read from `content`, `text`, or `chunks[].content`, and row IDs from `id` or `documentId`.
- **Private extension config (no widened host env)**: credentials are loaded from `LOOPX_EXTENSION_DATA/supermemory.json` (`api_key` or single-filename `api_key_file`) or `LOOPX_EXTENSION_DATA/supermemory.key` (symlinks refused); unconfigured profiles safely degrade to `empty`.
- **Read-only `--doctor`**: zero network calls, zero secret output.

## Local verification (no network / API key required)

```bash
python -m pytest packages/loopx-supermemory/tests/test_loopx_supermemory.py -v
PYTHONPATH=packages/loopx-supermemory/src python -m loopx_supermemory.provider --doctor
```

See [中文说明](README.zh-CN.md).
