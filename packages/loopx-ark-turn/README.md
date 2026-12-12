# Ark governed Turn adapter

An optional host for one LoopX-governed work unit using Ark Managed Agents.
The cloud Agent chooses its model/tool steps. LoopX's existing Turn executor
owns admission, independent validation, canonical writeback and quota settlement.
This adapter does not activate a native Goal or add a second scheduler.

## Install and select

Install both packages from the same integrated LoopX checkout containing
`loopx.extensions.turn_host.extract_turn_work_identity` and
`assert_turn_host_request_version`. The shared decoder accepts complete-source
Host request v1 and historical v0; identity and provider permissions still use
their existing owners. The package version alone
does not establish that an older wheel contains this shared contract:

```bash
uv pip install -e . -e packages/loopx-ark-turn
loopx-ark-turn --model "$ARK_MODEL_ID" --environment-id "$ARK_ENVIRONMENT_ID" \
  --state-dir "$ARK_TURN_STATE" --doctor
```

Use an existing owner-selected Ark Environment. `ARK_API_KEY` authenticates
requests; it never selects the model or grants a tool permission. Set
`ARK_BASE_URL` only for an explicitly chosen compatible endpoint. Keep
`ARK_TURN_STATE` private and outside the task workspace.

Select this command through the existing
`loopx turn run-once --host generic-cli --iteration-context fresh` interface,
with `--host-adapter-request-schema loopx_turn_host_request_v1` and
`--host-command-json` containing the adapter argv above without `--doctor`.
Supply the normal Goal, Agent, project, Todo and independent validation command.
The caller must use a registered LoopX Agent and current work admission. The
adapter's cloud Agent definition and session are execution resources, not new
LoopX identities.

The envelope action signature is an integrity/coherence hash, not standalone
cryptographic authentication. Invoke the adapter behind the trusted local Turn
executor; it is not a public remote authority endpoint.

The default managed host and existing `ark-managed-agent` native Goal profile
are unchanged. A fresh cloud session is required for each admitted iteration;
continuation comes from the existing LoopX driver, not an automation prompt.

For complete-source requests, the shared renderer sends the model a
`loopx_turn_model_context_v0` presentation with `task_context`, retaining task
requirements and original-reader provenance while the outer executor keeps
scheduler and effect instructions. Adapter stdin and the private receipt's
binding still use the complete original Host request; the model presentation
cannot replace it. Historical envelope-only input keeps its existing rendering.
See the [Turn protocol](../../docs/reference/protocols/loopx-turn-v0.md) for the
presentation and source boundaries.

## File execution profiles

For larger tool configurations, use `loopx-ark-turn --config "$ARK_PROFILE"`.
The JSON object uses `Config` fields: `model`, `environment_id`, absolute
`workspace` and `state_dir`, optional `mcp_command` / `tool_names` / `mcp_env`
arrays, and execution/tool timeout and call limits. Keep it outside member
workspaces. Credentials remain environment variables. File profiles and inline
configuration cannot be combined; `--doctor`, `--inspect-turn-key` and
`--cleanup-turn-key` work with either form. File and inline forms resolve to
the same receipt identity; profile changes cannot retarget an existing attempt.

This compacts the generic CLI invocation without raising its argv limit or the
eight-tool selection limit. The [local delegation interface](../../docs/reference/local-delegation.md)
uses these profiles for both main and nested coordinators.

## Local tools

Supply an operator-owned stdio MCP server with `--mcp-command-json` and an exact
`--tool` selection for each exposed tool. Discovery reads every page, rejects
duplicate names, and allows at most eight selected tools. One MCP process is
bound to one Turn; models cannot change its command, selected tools or identity.

The server receives host-bound `LOOPX_TURN_KEY`, `LOOPX_TURN_GOAL_ID`,
`LOOPX_TURN_AGENT_ID`, `LOOPX_TURN_TODO_ID` and `LOOPX_TURN_WORKSPACE`. Use these
facts to bind the existing collaboration/work services. Tool implementations
must enforce resource scope and authorization; a schema or a coordination role
does not grant authority. MCP servers run with their local OS permissions, not
inside the cloud sandbox. Only connect trusted, appropriately isolated servers.

The existing `python -m loopx.collaboration_mcp` server can be selected with its
operator-bound registry, runtime, Goal, Agent and workspace argv. Select only
the needed `read_context`, `assess_request`, `request_peer`, `return_result`,
and `consume_peer_result` tools. The collaboration server validates the
host-bound `LOOPX_TURN_*` scope. `read_context` records peer-result delivery
under that invocation's `LOOPX_TURN_KEY`. `consume_peer_result` accepts a
disposition for a result supplied under the same key. Those tools own semantic requests,
adoption and return; they do not launch workers. This adapter transports their
calls without creating another Inbox or adding manager-specific authority.

The MCP SDK supplies its platform default environment; additional variables are
opt-in by name using `--mcp-env`. `ARK_API_KEY` is never forwarded. This profile
qualifies text and structured-JSON results only. Unsupported content, oversized
results, unknown tools and exhausted tool-call limits fail explicitly.

Receiving an external tool request does not complete the work. The adapter
waits through `requires_action`, supplies the correctly correlated result, and
requires `end_turn` plus a typed candidate. Only the independent LoopX validator
can accept the resulting artifact.

## Lifecycle and readback

Each attempt creates its own cloud Agent definition and session using the
selected model and exact tool declarations, then deletes both with readback.
The frozen session snapshot must match the model/tool selection and contain no
unexpected skills, remote MCP servers or provider multiagent topology before
input is sent. Historical events are paginated through the public API and
processed only after the input ACK; pre-input idle events cannot finish work.
It never changes or deletes the configured Environment. Private host receipts
retain resource identities, tool-effect status, bounded candidate and provider
usage for reconciliation. Raw model thinking/events and credentials are not
stored. Provider usage is separate from LoopX quota; unavailable usage stays
unknown, and rejected work can still cost tokens.

Mutating provider requests are not automatically retried. A duplicate exact
request may reuse a completed candidate after resource cleanup; a conflicting
request or incomplete prior attempt cannot silently start another model run.
An interrupted running attempt with a confirmed original input and no uncertain
local effect can resume observation of that exact cloud session. It does not
send the input again, repeat acknowledged tool effects, or reset the execution
deadline. Terminal text is persisted before candidate conversion. While the
host is absent, cloud computation can continue until it needs a local tool;
that call waits for reconnection. An interrupted executing/sending tool, lost
creation/input response or changed tool schema cannot be treated as a safe
restart. Preserve those receipts for reconciliation. This does not install
fleet supervision or provide distributed authority.

With the same model, environment, workspace, state directory and tool options
as the original invocation, append one of:

```bash
loopx-ark-turn <same-options> --inspect-turn-key "$TURN_KEY"
loopx-ark-turn <same-options> --cleanup-turn-key "$TURN_KEY"
```

Inspection is local and credential-free. Cleanup retries deletion of known
attempt-owned resources without launching a model or repeating a local tool.
It returns success only after absence is confirmed. A lost create response
leaves `unknown_creation=reconcile_required`: use the private receipt's exact
resource label to inspect the provider account and resolve ownership manually.
The adapter cannot safely adopt an unknown resource or declare it absent.
Keep that attempt blocked; do not delete arbitrary matching resources or edit
the receipt to make replay look successful. A completed candidate remains
subject to the outer Turn's independent validator on replay.

### Read a finished result without contacting Ark

`loopx-ark-turn <same-options> --read-result-turn-key "$TURN_KEY"` reads
the original Host request as a UTF-8 JSON object on stdin. Execution and lookup
share a 256,000-character limit and bound stdin to at most four UTF-8 bytes per
character. Lookup refuses duplicate keys and non-finite numbers. Supply the
exact request from the dispatch record, using the same profile and private
receipt store.
The Python entry point is `loopx_ark_turn.receipt_lookup.lookup_result(config,
turn_key, request)`. This is a private result read for a trusted caller.
`--inspect-turn-key` continues to return a summary without the candidate.

A successful lookup exits 0 and returns `{"ok":true,"candidate":{...}}`.
The receipt must be finished, with acknowledged tool results and confirmed
absence of both attempt-owned resources. A receipt with recorded tool calls
requires an execution profile that configured tools. The lookup checks the
exact binding and bounded candidate envelope against the adapter's normal
result builder. Turn Core owns semantic result validation, task validation,
writeback and settlement. It takes no writer lock, creates no files, and does
not read an Ark credential, call the provider, or start an MCP server.

A refused lookup exits 1 and returns `{"ok":false,"reason":"..."}`:

| Reason | Meaning |
| --- | --- |
| `host_receipt_invalid_request` | The original Host request is missing, malformed, or outside the request limits. |
| `host_receipt_missing` | No receipt exists for the requested Turn. |
| `host_receipt_binding_mismatch` | The Turn key, request digest, or execution profile does not match. |
| `host_receipt_not_finished` | The receipt did not reach a successful finished stage. |
| `host_receipt_tool_effect_unknown` | A local tool effect or provider acknowledgement is still uncertain. |
| `host_receipt_cleanup_unconfirmed` | Attempt-owned resource absence has not been confirmed. |
| `host_receipt_invalid` | The receipt cannot be read as a bounded regular-file snapshot or its state or candidate is invalid. |

Keep this output private. Use the existing inspection summary for operator
diagnostics and continue to validate the candidate before any Turn settlement.

To disable, remove the explicit host-command selection and stop any running
adapter before restoring the previous profile. Retain private receipts until
owned cloud resources are confirmed absent. Uninstall with
`uv pip uninstall loopx-ark-turn`; this does not uninstall LoopX or alter work
history. Do not run native Goal and outer Turn drivers for the same binding.

## Public provider references

- [Ark SDK 0.8.0](https://github.com/volcengine/ark-runtime-python/blob/5c0c78acd8570f20b9be615906cf556d45e9ada5/README.md)
- [Agent / Environment / Session example](https://github.com/volcengine/ark-runtime-python/blob/5c0c78acd8570f20b9be615906cf556d45e9ada5/examples/volc/sessions_loop.py)
- [Custom tool and MCP boundaries](https://github.com/volcengine/ark-runtime-python/blob/5c0c78acd8570f20b9be615906cf556d45e9ada5/examples/self_hosted_mcp_worker/README.md)

Only these public contracts and LoopX source define the integration. Native
Goal evaluation, live steering, cross-host leases and provider promotion are
outside this profile's qualification.

For a runnable multi-Agent example with actual dependent artifacts, see the
[synthetic research team](../../examples/managed-research-team/README.md).

### Recover an original Turn through Core

On platforms with private capture support, configure a complete-source generic CLI
Turn with `--host-recovery-command-json`. Use the original Ark command and its profile
options, followed by `--read-result-turn-key` as the last array item. LoopX
supplies the Turn key, so omit it from the array. Also configure an independent
`--validation-command-json`.

Before dispatch, Core saves the exact stdin request in an owner-only capture
next to the private Turn journal. The journal pins the capture's SHA-256 for
that attempt and contains no stdin content. Keep the capture, the original Ark
profile and the receipt store when restarting. The command argv, execution directory
and original request are bound to the captured attempt. To recover, use
`--resume-turn-key <original-key>` with `--execute`, the same recovery argv and
the independent validator. Core does not require the execution argv on this
resume. The lookup runs only for an unknown original Host outcome. A missing
or mismatched capture or receipt leaves the Turn blocked. A matching candidate
still goes through Core's result and task validation and the original
settlement path, with no replacement Host invocation.
