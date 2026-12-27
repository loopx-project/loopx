# loopx-supermemory (Phase 1, recall-only)

Optional, default-off extension implementing LoopX's `turn_memory_provider_v1` protocol for
[Issue #10850](https://github.com/loopx-project/loopx/issues/10850).

## Design boundaries

- **Strict Goal/Agent namespace isolation**: derives a deterministic SHA-256 Supermemory v5 namespace (`lx-sm-<32hex>`, validated against `^[a-zA-Z0-9_:-]{1,100}$`) from `(goal_id, goal_instance_id, agent_id)`. Two Goals sharing one repository (e.g., Chinese release notes vs. English docs) never read each other's memories, and recreated Goals receive distinct namespaces.
- **Recall-only Phase 1**: declares `permissions = ["turn_memory.recall"]` in `extension.toml`. `capture` requests return `status = "recall_only_mode"` with `external_writes_performed = False`. LoopX's `AuthorityStore` remains independent.
- **Stale-advice suppression & budget caps**: drops forgotten/non-latest v5 memories (`isLatest = False`), `metadata.retired = True`, and `metadata.superseded_by != None` records immediately, and enforces `max_items` and conservative UTF-8 byte `max_tokens` limits to prevent prompt bloat.
- **Fail-closed Supermemory v5 response contract**: calls `POST <endpoint>/ns/{namespace}/search` with `{query, searchMode: "hybrid", limit}` (replacing the deprecated `/v3/search` + `containerTag` route ahead of its Dec 31, 2026 shutdown). Requires a finite non-negative `searchTime` (`>= 0`, preserving `0`) on the v5 response envelope before inspecting rows, and requires each row in `results` to conform to the v5 schema (`id`, `metadata`, `similarity` in `[0, 1]`, `isLatest`, `isInference`, `system.updatedAt`, and `memory` or `chunk` string); missing/null/negative `searchTime`, legacy v3/v4 rows, or malformed payloads fail closed with `{"ok":false}` (non-zero exit) instead of silently masquerading as a successful or empty recall. Any row carrying explicit mismatched `namespace`/`containerTag` metadata is dropped as cross-scope.
- **Private extension config (no widened host env)**: credentials are loaded from `LOOPX_EXTENSION_DATA/supermemory.json` (`api_key` or single-filename `api_key_file`) or `LOOPX_EXTENSION_DATA/supermemory.key` (symlinks refused); unconfigured profiles safely degrade to `empty`.
- **Read-only `--doctor`**: zero network calls, zero secret output.

## Local verification (no network / API key required)

```bash
python -m pytest packages/loopx-supermemory/tests/test_loopx_supermemory.py -v
PYTHONPATH=packages/loopx-supermemory/src python -m loopx_supermemory.provider --doctor
```

See [中文说明](README.zh-CN.md).
