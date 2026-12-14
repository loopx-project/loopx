# Automatic Turn Memory (`turn-memory`)

`turn-memory` is LoopX's provider-neutral Domain Capability for automatic
pre-turn advisory recall and post-turn memory capture, archival, and background
distillation across **both** LoopX execution modes:

- **`loopx quota` (plugin / external host mode)**: recalls prior preferences
  and relevant episodic context during `quota should-run` via
  `attach_turn_context()`, and captures outcomes automatically during
  `refresh-state` and `quota spend-slot`.
- **`loopx turn` (managed execution mode)**: recalls prior preferences and
  context during `turn run-once` via `attach_turn_context()`, and captures
  outcomes automatically across `post_settlement`, managed channel steering
  (e.g. Lark group `@Bot` conversations), and direct managed chat turns.
- **Explicit preference mirroring**: `loopx semantic-preference agent remember`
  and `retire` continue to own canonical local preference state and mirror
  immediately into the active `turn-memory` provider.

## Architecture & Boundaries

- **Provider-neutral contract (`turn_memory_provider_v1`)**: `capabilities/`
  and `cli_commands/` depend only on `TurnMemoryProvider` and the capability
  registry, never on a concrete memory backend. Built-in extensions (such as
  OpenViking) register themselves as pluggable providers.
- **Automatic commit & distillation policy**:
  - Interactive channel turns (`lark_steering`, `direct_chat`,
    `explicit_preference`) and turns carrying detected user/peer preference or
    correction signals trigger immediate session archival and background
    memory extraction.
  - Autonomous turns (`managed_turn`, `quota_refresh`, `quota_spend`) commit
    immediately on context compaction or detected preference signals, and
    periodically on a bounded turn cadence otherwise.
- **Layered tenant & Goal-shared scope**: every agent retains an isolated
  private memory tenant, while opt-in Goal-shared convention recall lets
  registered peer agents within the exact same `goal_id` inherit shared team
  and owner communication rules without cross-goal leakage.
- **Advisory-only & fail-open**: recalled memory is strictly advisory and never
  overrides LoopX Goal authority, Todo leases, write scope, or approval gates.
  Provider timeouts or unavailability fail open within bounded monotonic
  deadlines without blocking Turn completion.
