# Feishu bridge to native LoopX conversations

Use `loopx lark-bridge` to connect an explicit Lark/Feishu App and authorized
workspace to the running LoopX Chat service. This is a CLI companion to
**Settings → Connections**: both use the same connection API and durable owner.
It does not import another bridge's conversation database or start a second
Codex runner.

## Start and connect

Prerequisites: Node.js, LoopX, an available Codex executor, and a `lark-cli`
version supporting message events and message readback. Use the existing App
setup and user authorization journey in Settings to establish a verified App
and its private owner. Keep credentials in provider-private storage. See the
[ownership and install guide](../../loopx/extensions/lark/docs/owner-controlled-bots.md)
for event subscription, publication and permissions.

Only one service may consume events for an App. Start with a separate test App
if an existing bridge owns the production App. To migrate an App, stop its old
consumer before connecting it here; retain its configuration for rollback.
The CLI does not stop an existing bridge or change its identity environment.

Start the native service in one terminal, granting only the intended workspace:

```bash
loopx chat --scan-path "$PWD" --no-open
```

Open the displayed local UI to use Settings. In another terminal:

```bash
loopx lark-bridge list --format json
loopx lark-bridge connect --app-ref APP_PROFILE --project-ref PROJECT_REF
loopx lark-bridge connect --app-ref APP_PROFILE --project-ref PROJECT_REF --execute
loopx lark-bridge status --format json
```

Choose the explicit profile and project reference returned by `list`. The
default executor is `codex`; `--executor` selects an available native endpoint.
The default grant is `workspace_read`. An intentional writable connection uses
`--project-grant workspace_write`, within the server's workspace grant. The
server independently verifies App, owner, workspace and executor on apply.
Preview shows the proposed request and current settings; it does not perform
that identity verification or start a model request.

The default service address is `http://127.0.0.1:8767`. Pass `--endpoint` on
each command when using another port. Only loopback HTTP origins are accepted;
the client uses no HTTP proxy, credentials or redirects. This command is a
local operator surface, not a remote administration API.

`connect` reads back the exact project, executor, owner audience and grant.
An existing shared App listener may retain a different canonical profile alias;
if the exact requested alias is not returned, the CLI reports unconfirmed
readback. Inspect Settings and the canonical alias before retrying.
`status` reads settings and diagnostics pinned to that settings revision.
`unknown` listener status means unconfirmed, not healthy. For owner-private
`steward` bindings, `diagnostics.connections[].steward_voice` also reports
secret-free Doubao Flash ASR readiness (`enabled`, `provider`, `profile_matched`,
`credential_configured`, `ready`) without making network calls: voice
transcription stays off by default until the running Chat service is configured
with `LOOPX_LARK_STEWARD_VOICE_PROVIDER=doubao`,
`LOOPX_LARK_STEWARD_VOICE_PROFILE=<app_ref>`, and a Volcengine Speech
`volc.bigasr.auc_turbo` credential (`LOOPX_LARK_STEWARD_DOUBAO_ASR_KEY` for
`X-Api-Key`, or `LOOPX_LARK_STEWARD_DOUBAO_APP_KEY` +
`LOOPX_LARK_STEWARD_DOUBAO_ACCESS_KEY` for `X-Api-App-Key` /
`X-Api-Access-Key`; general Volcengine Ark LLM keys are separate and not
interchangeable). A concurrent settings change may require a new status read.
Configuration success alone does not prove event delivery or model execution.

## Follow a message through the existing owners

Send a synthetic private message as the verified owner, then a follow-up.
Confirm the original conversation and answer in both Feishu and LoopX Chat.
The existing native Lark listener admits the source into durable input, the
native session executes through its selected endpoint, and the delivery
worker reads back the reply at the original source. Duplicate source events
reuse the original request. Listener reconnects and reply recovery retain the
original session and request rather than creating another model turn.

This CLI slice connects **project conversations**. Ordinary project chat is a
native Chat Session/Turn; it is not an implicit Goal, a delegated task, or an
invocation of `loopx turn run-once`. For governed long-running work, use the
existing steward connection and explicit delegation/confirmation journey in
Settings and the original steward conversation (`/delegate`, `/confirm`). That
path uses the existing native task, Turn host, independent validation and
settlement owners. Connecting a project does not enable delegation authority
over a portfolio. `/stop` targets the original conversation's execution;
disconnecting revokes its external grant without deleting history.

The standalone bridge and the native integration have different transports:
the standalone bridge receives SDK events and wraps Codex directly, while this
path uses native Lark event consumption and native Chat execution. `lark-cli`
supplies provider IO and verified identity; it is not the Turn controller.
No Botmux trigger facade or parallel session/approval/task store is involved.

## Failure, recovery and disconnect

After an unavailable owner identity, missing executor or stale disconnect
revision, correct the existing Settings state and read it back before retrying.
A failed mutation response can occur **after** the binding was committed, for
example when listener refresh fails. The CLI reports that the change may have
applied and never retries a mutation automatically. A lost response or failed
readback has the same rule: inspect `status` and Settings first.

Provider reply readback can recover after restart without rerunning the host.
If a send may have succeeded but no provider locator survived, the native
delivery journal retains a recovery hold; it does not blindly send again.
Inspect the original conversation's recovery state. Do not delete journals or
replay the user request to simulate recovery.

Use the exact binding and revision from a fresh status read to revoke:

```bash
loopx lark-bridge disconnect --binding-id BINDING_ID --revision REVISION
loopx lark-bridge disconnect --binding-id BINDING_ID --revision REVISION --execute
loopx lark-bridge status --format json
```

Verify that the connection is absent and further external input is refused.
To roll back to the old bridge, revoke the native connection, stop the native
consumer and only then restart the old service. This does not migrate native
conversation history back into the old bridge.

## Periodic work needs a running wake owner

A `continuous_monitor` Todo stores what to observe, when it becomes eligible,
and what changed. It does not create an operating-system timer, keep Codex
alive, or independently wake a terminated service. `loopx turn run-once` runs
one governed turn; Codex does not schedule its next invocation itself.

LoopX already supplies wake owners: the running native Chat service's steward
monitor/report pump, and the external scheduler worker for separately managed
Goal automation. Their authorization, cadence, quota and stop rules remain
authoritative. A three-hour report therefore needs an enabled report schedule
and a running service/worker. Each due window is admitted and delivered through
the original owner; a due timestamp alone is insufficient. This CLI does not
enable a monitor, install a daemon or promise delivery while the service is off.
See [managed monitoring and periodic reports](../product/periodic-reports.md)
and the [Codex automation driver](../product/runtimes/codex-cli/codex-cli-automation-driver.md).
Skill extraction likewise needs explicit work and a wake owner; it is not an
automatic effect of creating a monitor Todo.

## Validation boundary

`tests/test_lark_bridge_cli.py` exercises the public CLI and real HTTP/native
binding backend with a synthetic provider and a real subprocess speaking the
Codex app-server protocol. It covers preview without execution, settings
readback, original-route reply, duplicate admission, worker restart, unavailable
identity/executor, post-commit response failure, delivery recovery and revoke.
Existing native steward tests separately qualify governed execution.
These are source-checkout integration checks. They do not certify a live App's
permissions, installed package, model quality, natural scheduled wake or a
production switch from another bridge. Qualify those with the selected test
App before migration.

## Group collaboration, digital-worker turns and Workbench convergence

`loopx lark-bridge` is the CLI onboarding entry for the broader single-workbench
and Feishu digital-worker path tracked under
[Issue #9852](https://github.com/loopx-project/loopx/issues/9852) (`P0-1`) and
detailed in the
[digital-worker Workbench, Feishu collaboration, and session migration roadmap](../product/roadmaps/digital-worker-workbench-feishu-paths.md)
([中文版](../product/roadmaps/digital-worker-workbench-feishu-paths.zh-CN.md)):

- **Dual-surface connection ownership:** CLI `lark-bridge` mutations and UI
  connection management share the same loopback Core `/api/chat/lark/*` settings
  and revision-pinned readback rules without starting a second event consumer.
- **Group collaboration vs. topic threads:** Ordinary Feishu group routing,
  three-point quiet progress discipline, co-addressed `@Steward + @Worker`
  deduplication, and subscribed Worker replay reconciliation are tracked and
  qualified as separate integration slices rather than implied by `connect`
  alone.
- **Shared-context chat and governed Turns:** Everyday conversation and governed
  `native_turn` / `continuous_monitor` execution share one `(Goal, Agent)`
  authority in `loopx-core` while keeping explicit `/stop` and lease boundaries.
