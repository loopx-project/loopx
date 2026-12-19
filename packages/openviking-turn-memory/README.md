# OpenViking turn memory extension

Install this optional provider in an environment visible to the LoopX
extension runner. It speaks `turn_memory_provider_v1` over stdin and stdout
and uses the Python standard library. The OpenViking service runs separately.
The wheel includes its manifest under
`share/loopx/extensions/openviking-turn-memory/extension.toml`.

Follow the [turn memory guide](../../loopx/capabilities/turn_memory/README.md)
([中文](../../loopx/capabilities/turn_memory/README.zh-CN.md)) to configure
credentials, grant per-Agent access, inspect results and disable it.
`loopx-openviking-turn-memory --doctor` checks the executable and protocol
without contacting the service or opening private state.

The provider appends a user and assistant pair to a scoped session. It
asks the service to archive interactive exchanges, compaction boundaries and
every third autonomous exchange. Archive acceptance does not guarantee
immediate extraction. Search reads only the scoped events and entities.
Keep the private delivery receipts when upgrading or restoring the provider.
If a write acknowledgement is missing, reconcile it with service history
before considering a replay.
