# `@loopx/lark` (`packages/loopx-lark`)

Unified TypeScript Feishu/Lark capability and provider foundation shared across
LoopX Core (`loopx/extensions/lark/`) and Workbench (`apps/workbench/`).

LoopX Core remains the single-writer control-plane authority for Goals, Todos,
Leases, Turns, and Gates. `@loopx/lark` owns pure TypeScript transport, safety,
card budgeting, outbound readback, event-bus lease coordination, and capability
hook/presentation adapters so both stacks converge on one auditable TypeScript
implementation instead of maintaining parallel Lark stacks.

## Package Layout

- `src/identities.ts`: Canonical Lark platform identifier patterns (`cli_*`,
  `om_*`, `oc_*`, `ou_*`, `on_*`), safe `--profile` token validation,
  content-free `externalEventRef`, and deterministic canonical JSON SHA-256
  digests.
- `src/cli_transport.ts`: Safe `lark-cli` process runner (`execFile`, zero shell
  interpolation) that rejects all 11 inline credential flags and enforces an
  explicit `--profile <safe-profile>` on operational commands so ambient user
  profiles are never selected implicitly.
- `src/event_bus_lease.ts`: File-backed atomic (`0600`) `bot_app_id` WebSocket
  event-bus lease guard (`lark_bot_event_bus_lease_v0`) with live-PID probe and
  TTL reclamation to prevent cross-stack `busy-elsewhere` collisions between
  LoopX Core collectors and Workbench native bot daemons.
- `src/card_v2.ts`: Shared Feishu Interactive Card 2.0 (`schema: "2.0"`)
  builder, `28 KB` / `200`-element budget validator, code-fence-safe markdown
  splitter, linear-time `O(n)` email redactor, non-forwardable card config, and
  SHA-256 card content digest.
- `src/outbound_readback.ts`: Outbound text validator, lossless `(i/N)` part
  splitter, safe presentation fallback, 150 KB request guard, dry-run preview
  matcher, bijective structured `<at ...>` mention readback matcher, and
  `lark_event_inbox_reply_receipt_ledger_v0`-compatible idempotent reply receipt
  persistence and readback.
- `src/periodic_report_source.ts`: TypeScript `periodic-report` request source
  binder, settlement drift classifier, manifest-loadable TypeScript hook adapter
  factory (`buildLarkPeriodicReportHookAdapter`), and TypeScript presentation
  view validator (`validateLarkPeriodicReportSurfaceView`).
- `src/provider.ts`: TypeScript `--doctor` self-check and standalone provider
  entrypoint executed over LoopX's persistent Node TypeScript extension host.

## Strangler-Fig Migration & Python Subtraction Inventory (`loopx/extensions/lark/`)

The bundled `loopx-lark` manifest (`loopx/extensions/lark/extension.toml`) stays
anchored in `loopx-core` so standalone wheel installations remain backward
compatible while Python modules strangle over to `@loopx/lark` via the pooled
long-lived `loopx/extensions/ts_runtime.py` stdio IPC worker:

| Slice | `loopx/extensions/lark/` Python surface | `@loopx/lark` TypeScript owner | Status |
| --- | --- | --- | --- |
| Slice 1 (shipped) | `outbound.py` (`normalize_lark_outbound_text`, `split_lark_outbound_text`, `safe_lark_plain_text_fallback`, preview & readback verification) | `src/outbound_readback.ts` | Delegated over persistent TS IPC (wheel-only `without_node` fallback retained until wheel bundles TS package) |
| Slice 1 (shipped) | `periodic_report_request.py` (`_observed_at`, `_addressing_source`, `_source_receipt`, settlement drift precheck) + native `ts:` hook & view validator contract | `src/periodic_report_source.ts` | Delegated over persistent TS IPC; native `ts:` manifest hook/view contract active |
| Slice 1 (shipped) | `provider.py` (`--doctor` readiness probe) | `src/provider.ts` | Verified in `doctor_lark_provider()` over persistent TS IPC |
| Slice 2 (next) | `cli_transport.py`, `cli_resolution.py`, `event_collector_runtime.py` WebSocket lease coordination | `src/cli_transport.ts`, `src/event_bus_lease.ts` | TS foundation shipped & tested; cut over collector & Kanban callers next |
| Slice 3 (planned) | `presentation/markdown_post.py`, `presentation/periodic_report.py`, `goal_channel_operation.py` Card 2.0 builders | `src/card_v2.ts` | TS Card 2.0 builder & 28 KB / 200-element budget validator shipped; retire Python card assembly next |
| Slice 4 (planned) | `inbox_reply.py`, `event_inbox.py`, `inbox_reactions.py`, `reviewer_notification.py` | `src/outbound_readback.ts` + new `src/inbox_pipeline.ts` | Ledger schema parity (`lark_event_inbox_reply_receipt_ledger_v0`) established; migrate command orchestration & retire Python duplicates |
| Slice 5 (planned) | `goal_channel*.py`, `presentation/kanban.py`, `presentation/explore_results.py`, `miaoda_report.py` | Future `src/goal_channel.ts` & `src/projections.ts` | Migrate after Slices 2-4 and switch `loopx/extensions/lark/extension.toml` to pure `ts_module` once split-wheel packaging ships `@loopx/lark` |
