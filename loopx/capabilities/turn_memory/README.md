# Turn memory

[简体中文](README.zh-CN.md)

Opt in to relevant observations from earlier work by **one Agent in one Goal
instance**. The default is off. Choose recall and each capture source separately.
An installed extension executes as a local process and may send the selected
text to its own service. Install only a trusted extension.

| Source | When it runs | Data sent |
| --- | --- | --- |
| Recall | Selected Quota work or an executing managed Turn | A bounded [turn situation](../agent_turn_recall/README.md) query with the selected task, recent outcomes and next intent |
| `managed_turn` | After successful writeback and quota settlement | The bound action and result summary |
| `quota` | Committed, delivery-authorized `refresh-state` | Work ID, classification, outcome, summary and recommended action |
| `direct_chat` | Completed managed web conversation | The single displayed user and Agent text pair |
| `lark_mention` | Verified reply to an authorized bound mention | Text of that mention and reply, excluding Lark image references |

Quota spend never initiates delivery. Suppressed refreshes require the existing
resume acknowledgement. Chat attachments, other messages, transcripts, local
paths from the runtime and preference journal records are outside the capture
contract. Selected text itself can contain confidential material. An oversized
exchange (more than 32 KiB combined UTF-8) is skipped.

## Try the OpenViking extension

Standard LoopX includes the recall implementation. With standalone Core,
install the matching [Agent Turn Recall wheel](../../../packages/loopx-capability-agent-turn-recall/README.md)
first. `loopx capability show turn-memory --format json` reports availability.
If the companion is missing, enabled observations report `runtime_unavailable`
and the base task continues. Installing the companion grants no external access.

Install the [standalone extension](../../../packages/loopx-openviking-turn-memory/README.md)
from a reviewed checkout in the active CLI environment. Keep its executable
on `PATH` and use one isolated runtime directory as `ROOT` throughout.

```sh
uv pip install ./packages/loopx-openviking-turn-memory
loopx --runtime-root "$ROOT" extension install --manifest packages/loopx-openviking-turn-memory/extension.toml --execute
loopx --runtime-root "$ROOT" extension enable openviking-turn-memory --execute
loopx --runtime-root "$ROOT" extension doctor openviking-turn-memory --execute --format json
```

Look for `"verified": true` and `"status": "ready"` in the doctor result.
A successful command can still report an unavailable provider. Check the
executable and run doctor again after fixing it. This probe verifies the local
executable only. Create an owner-only file (mode
`0600` on POSIX) at `$ROOT/extensions/data/openviking-turn-memory/configuration.json`.
For a local OpenViking 0.5.8 development service, use e.g.

```json
{"service_url":"http://127.0.0.1:1933","space":"sample"}
```

Use a distinct `space` per independent installation. A remote origin requires
HTTPS and an `api_key` in that private file. The provider sends `account_id`
(default `default`) and a user derived from space, Goal, instance and Agent.
Check that the deployment supports this user selection. A different resolved
identity prevents use. Key rotation within the same account preserves receipts.
Changing a namespace creates a separate corpus and requires separate migration.

Start with synthetic data. Save this local binding as `turn-memory.json`. Use
the registered IDs. Include `goal_instance_id` for a versioned Goal. An omitted
or null instance binds only a legacy Goal. Each update replaces the entire
bindings list, so retain any other intended bindings.

```json
{
  "schema_version": "turn_memory_defaults_v1",
  "bindings": [{
    "goal_id": "sample", "agent_id": "worker",
    "extension_id": "openviking-turn-memory",
    "recall": true, "capture": []
  }]
}
```

```sh
loopx --runtime-root "$ROOT" machine-config preview --namespace turn_memory --config-json turn-memory.json --format json
loopx --runtime-root "$ROOT" machine-config apply --namespace turn_memory --config-json turn-memory.json --expected-plan-revision "$REV" --execute
loopx --runtime-root "$ROOT" machine-config inspect --format json
```

Set `REV` to the preview's `plan_revision` before applying. Inspect shows the
binding count. Check the `turn_memory` readback during normal work. To enable
capture, name the desired sources in `capture`, e.g. `["managed_turn","quota"]`,
then preview and apply again. Inspect `turn-memory.settlement` for managed work
and `turn_memory_sync` for refresh. To stop all access, replace `bindings` with
`[]` or use `loopx --runtime-root "$ROOT" extension disable openviking-turn-memory --execute`. Disabling leaves provider data and delivery receipts
intact. Keep the receipts when restoring an installation.

Before each provider call, including each item in a batch, LoopX checks the
original Agent, Goal instance, source and extension against the current grant.
A missing, changed or unreadable grant skips the pending observation. Changing
the provider never reroutes it. Revocation cannot recall data already sent.

## Revert to a Core without turn memory

Stopping access and downgrading are separate operations. Older catalogs still
read disabled declarations, and older configuration readers cannot interpret
this namespace. Before replacing the CLI, save the approved manifests and
configuration privately. Use the same runtime root throughout.

```sh
loopx --runtime-root "$ROOT" extension disable openviking-turn-memory --execute
loopx --runtime-root "$ROOT" machine-config remove --namespace turn_memory --format json
# Use plan_revision from that preview. Omit removal if the namespace is absent.
loopx --runtime-root "$ROOT" machine-config remove --namespace turn_memory \
  --expected-plan-revision "$REVISION" --execute
loopx --runtime-root "$ROOT" extension uninstall openviking-turn-memory
loopx --runtime-root "$ROOT" extension uninstall openviking-turn-memory --execute
```

Namespace removal applies to **all** turn memory bindings in this runtime.
Repeat the extension steps for any other provider of this capability. The
[registration operation](../../../docs/reference/extensions.md#runtime-lifecycle)
preserves provider data and receipts. Switch Core and its companion together,
then check `machine-config inspect` and `capability show agent-turn-recall`.
To return, register the provider again and preview the intended grants before
reapplying them.

## Extension contract

Use the existing [extension lifecycle](../../../docs/reference/extensions.md).
Declare capability `turn-memory`, runtime and implementation protocol
`turn_memory_provider_v1` and the corresponding `turn_memory.recall` or
`turn_memory.capture` permission in both the manifest and runtime requirements.
The child receives `LOOPX_EXTENSION_DATA` pointing to its own local data directory.
Each call reads one JSON object from stdin and writes one JSON object to stdout.

* The request carries `schema_version` (protocol), `operation`, exact `scope`
  (`goal_id`, `goal_instance_id`, `agent_id`), `session_key`, `event_id`,
  `request_id` and `content`. The three IDs are opaque hex digests. Deduplicate
  capture by scope and event, and reject conflicting request bytes.
* `recall` receives `{query}`. Return `ok: true`, the same `schema_version`,
  `operation` and `request_id` plus `items`. Each item contains only `text` and
  `source_ref` (`sha256:` and 64 lowercase hex digits). Up to five items and
  4 KiB of serialized items may reach the model as untrusted context. The
  status receipt omits the text. The extension process call is capped at
  `min(manifest timeout_seconds, 5)` seconds (deployments requiring a tighter
  bound, such as two seconds, can lower `timeout_seconds` in the extension
  manifest).
* `capture` receives `{source, inbound, outbound, compacted}`. Return the same
  envelope plus `status` and `external_writes_performed` (boolean or null when
  unknown). Status is `captured`, `already_captured`, `provider_unavailable` or
  `uncertain`. The extension process call is capped at
  `min(manifest timeout_seconds, 5)` seconds. Missing or malformed responses
  leave the underlying Turn and settlement intact.

OpenViking appends a pair in one batch, archives every third autonomous
exchange retaining two messages, and archives interactive or explicitly
compacted exchanges with zero retained. Acceptance confirms a write or archive
request. Extraction and index readiness are separate. A private SQLite ledger
keeps step and identity receipts without message bodies. Lost acknowledgements
stay uncertain pending reconciliation. Search uses a user-scoped `find` and
checks the returned URI before reading event or entity text; the OpenViking
reference provider sets an internal 4.2-second network deadline for `recall`
(and 4.5 seconds for `capture`), which applies only to OpenViking within the
host's five-second process ceiling.

Only the [explicit preference lifecycle](../semantic_preference/README.md#explicit-agent-preferences)
can establish, correct or retire an Agent preference. A question, suggestion
or recalled passage cannot publish a team rule, authorize action or satisfy
verification. Read-only `semantic_preference_provider_v0` integrations remain
separate. Cross-session inspection follows [worker session retrieval](../../../docs/architecture/rfcs/worker-session-retrieval-v0.md).
Evaluate changes with [matched runs](../../../docs/architecture/rfcs/session-retrieval-benchmark-study-v0.md),
including stale advice, repeated mistakes, latency, peak context and total tokens.
