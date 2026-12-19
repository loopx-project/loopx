# `@loopx/lark` (`packages/loopx-lark`)

Single TypeScript Feishu/Lark transport, Card 2.0, event-bus lease, interactive card, outbound readback, and capability hook/presentation package shared across LoopX Core (`loopx/extensions/lark/`) and Workbench (`apps/workbench/`).

## Authority Boundary

- `loopx-core` remains the sole writer of `Goal`, `Todo`, `Lease`, `Quota`, `Turn`, and `Gate` state.
- `@loopx/lark` carries zero Workbench `Store`/`ThreadManager` dependencies and zero Core loopback HTTP couplings.
- Workbench consumes `@loopx/lark` through build-time transpilation into `packages/daemon/dist/_repo_shared/` (with zero cross-root `node_modules` symlinks), while Python Core invokes `@loopx/lark` over the pooled `loopx.extensions.ts_runtime` Node worker without dual-language Python fallbacks.
