# `@loopx/lark` (`packages/loopx-lark`)

Single TypeScript Feishu/Lark transport, Card 2.0, event-bus lease, interactive card, outbound readback, and presentation package shared across LoopX Core (`loopx/extensions/lark/`) and Workbench (`apps/workbench/`).

## Authority Boundary

- `loopx-core` remains the sole writer of `Goal`, `Todo`, `Lease`, `Quota`, `Turn`, and `Gate` state.
- TypeScript checks periodic-report source identities and matches outbound messages against provider readback. The registered hook resolves the active binding and commits acknowledgements through `event_inbox.py`. Only `inbox_reply.py` updates the verified reply ledger under the existing settlement lock.
- `@loopx/lark` carries zero Workbench `Store`/`ThreadManager` dependencies and zero Core loopback HTTP couplings.
- Workbench consumes `@loopx/lark` through build-time transpilation into `packages/daemon/dist/_repo_shared/` (with zero cross-root `node_modules` symlinks), while Python Core invokes `@loopx/lark` over the pooled `loopx.extensions.ts_runtime` Node worker without dual-language Python fallbacks.
