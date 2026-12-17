# Worker Session Retrieval

`worker-session-retrieval` is a caller-agnostic, provider-neutral, read-only,
default-off capability contract (`v0`, Milestone M0) for bounded diagnostic
inspection of delegated worker sessions without workspace forking.

See [RFC: Provider-Neutral Worker Session Retrieval (v0)](../../../docs/architecture/rfcs/worker-session-retrieval-v0.md)
for the normative architecture, safety model, and staged delivery plan.

## Invariants

- **Default-off and preview-first:** Every CLI subcommand defaults to preview
  (`status=preview`, `reason_code=preview_only`, `provider_call_count=0`) unless
  `--execute` is explicitly supplied. When unconfigured, `--execute` degrades
  fail-open (`status=provider_unavailable`, `reason_code=provider_not_configured`).
- **Fail-closed scope and handle validation:** Missing scope roots, cross-goal
  or cross-generation selectors, continuation-cursor mismatches, and path-, URL-,
  traversal-, or secret-shaped handles return `status=scope_rejected` with zero
  provider calls.
- **Locate before reading with explicit uncertainty:** `locate` reports
  `multiple_bindings`, `target_not_found`, and `target_unreadable` without
  timestamp guessing, and pins `(session_ref, session_generation, request_revision,
  turn_id, attempt_id)` via an opaque `binding_ref`.
- **Bounded output and structured redaction:** Output caps (`<= 420` chars/item,
  `<= 3400` chars/search, `read-slice` default `2000` / max `8000` chars),
  consecutive `tool_error` retry-storm collapsing, and structured redaction
  (`credential_secret`, `absolute_path`, `raw_env_value`, `oversized_payload`)
  are enforced before returning data.
- **Strictly advisory and transient:** Retrieved snippets are transient
  (`advisory_only=true`, `grants_new_action_authority=false`,
  `replaces_independent_validator=false`, `writes_loopx_state=false`,
  `spends_quota=false`) and never satisfy independent Turn validation or Todo
  settlement.

## Preview-First CLI

```bash
loopx capability show worker-session-retrieval --format json

# 1. Default preview (validates scope; provider_call_count=0)
loopx --format json worker-session-retrieval locate \
  --goal-id example-goal \
  --caller-agent-id peer-coordinator \
  --target-agent-id worker-alpha

# 2. Execute locate against a deterministic fixture snapshot
loopx --format json worker-session-retrieval locate \
  --goal-id example-goal \
  --caller-agent-id peer-coordinator \
  --target-agent-id worker-alpha \
  --fixture-json snapshot.json \
  --execute

# 3. Read timeline, search hits, and paged slices pinned to --binding-ref
loopx --format json worker-session-retrieval timeline \
  --goal-id example-goal \
  --caller-agent-id peer-coordinator \
  --binding-ref <opaque-binding-ref> \
  --fixture-json snapshot.json \
  --limit 20 \
  --execute

loopx --format json worker-session-retrieval search \
  --goal-id example-goal \
  --caller-agent-id peer-coordinator \
  --binding-ref <opaque-binding-ref> \
  --fixture-json snapshot.json \
  --query "exit code" \
  --limit 10 \
  --execute

loopx --format json worker-session-retrieval read-slice \
  --goal-id example-goal \
  --caller-agent-id peer-coordinator \
  --binding-ref <opaque-binding-ref> \
  --fixture-json snapshot.json \
  --event-ref <event-ref> \
  --offset 0 \
  --max-chars 2000 \
  --execute
```

## Code Map

| Module | Owns |
| --- | --- |
| `contract.py` | Closed `StrEnum` vocabularies, `worker_session_scope_v0` model, budget constants, and dual-surface `context` / `receipt` packets. |
| `handles.py` | Standardized opaque `session_ref` / `binding_ref` / `event_ref` handle validation, binding-fenced continuation cursors, and pre-provider scope membership guards. |
| `redaction.py` | Credential, raw-env, and local-path scrubbing, consecutive `tool_error` retry-storm collapsing, and character budget enforcement. |
| `provider.py` | Read-only `SessionRetrievalProvider` SPI, single-provider-per-source-class router, deterministic `FixtureSessionRetrievalProvider`, and M0 execution engine. |
| `cli.py` | Preview-first `loopx worker-session-retrieval` (`locate`, `timeline`, `search`, `read-slice`) CLI parser and handler. |
| `catalog_entry.py` | Built-in `worker-session-retrieval` capability catalog metadata, commands, protocols, smokes, and boundaries. |
