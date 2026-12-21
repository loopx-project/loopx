# loopx-supermemory (Phase 1, recall-only)

Optional, default-off extension implementing LoopX's `turn_memory_provider_v1` protocol for
[Issue #10850](https://github.com/loopx-project/loopx/issues/10850).

## Design boundaries

- **Strict Goal/Agent namespace isolation**: derives a deterministic SHA-256 container tag (`lx-sm-<32hex>`) from `(goal_id, goal_instance_id, agent_id)`. Two Goals sharing one repository (e.g., Chinese release notes vs. English docs) never read each other's memories, and recreated Goals receive distinct namespaces.
- **Recall-only Phase 1**: declares `permissions = ["turn_memory.recall"]` in `extension.toml`. `capture` requests return `status = "recall_only_mode"` with `external_writes_performed = False`. LoopX's `AuthorityStore` remains independent.
- **Stale-advice suppression & budget caps**: drops `retired=True` and `superseded_by != None` records immediately and enforces `max_items` and conservative `max_tokens` limits to prevent prompt bloat.
- **Fail-closed remote response checks**: `SupermemoryClient` ignores any backend result whose `containerTag` is missing or does not match the bound namespace.
- **Read-only `--doctor`**: zero network calls, zero secret output.

## Local verification (no network / API key required)

```bash
python -m pytest packages/loopx-supermemory/tests/test_loopx_supermemory.py -v
PYTHONPATH=packages/loopx-supermemory/src python -m loopx_supermemory.provider --doctor
```

See [中文说明](README.zh-CN.md).
