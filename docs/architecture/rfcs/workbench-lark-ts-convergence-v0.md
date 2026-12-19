# RFC: `loopx-lark` TypeScript Convergence and Workbench × Lark Fusion (v0)

- **RFC status:** Accepted
- **Supersedes / closes:** none
- **Delivery maturity:** Proposal
- **Authors / owners:** LoopX maintainers, Workbench & Lark integration owners
- **Created:** 2026-12-19
- **Last normative revision:** 2026-12-19
- **Implementation baseline:** `d64a0fff6c`
- **Related contracts:** [TypeScript Control-Plane Migration v0](typescript-control-plane-migration-v0.md), [Goal Channel Collaboration v0](goal-channel-collaboration-v0.md), [Steward Unified Entry v0](steward-unified-entry-v0.md), [App Conversations and Reusable Async Inbox v0](app-conversation-and-async-inbox-v0.md), [Human-Confirmed Domain Operations v0](human-confirmed-domain-operations-v0.md), [Digital-Worker Workbench and Feishu Paths](../../product/roadmaps/digital-worker-workbench-feishu-paths.md)
- **Language mirror:** [中文版](workbench-lark-ts-convergence-v0.zh-CN.md)

## Document map and maintenance contract

Sections 1–11 are normative; Section 12 records unresolved decisions. Appendices A–C are non-normative. The English and Simplified Chinese documents are semantic mirrors and change together.

---

## 1. Decision summary

1. **Converge all Lark transport, event consumption, App-lease arbitration, and Card 2.0 safety logic onto one TypeScript `loopx-lark` owner.** Seed the shared core inside `apps/workbench/packages/daemon/src/lark/` in Phase 0 and promote it to a standalone TypeScript package (`@loopx/lark`) in Phase 1, aligned with [TypeScript Control-Plane Migration v0](typescript-control-plane-migration-v0.md).
2. **Preserve `loopx-core` as the sole task and control-plane authority.** `Goal`, `Todo`, `claim`, domain `lease`, `quota`, `Turn`, and `Gate` state remain exclusively owned by `loopx-core`. Lark surfaces act as interaction entry points, authenticated action relays, and projection sinks; they never introduce a second task ledger.
3. **Separate Lark Channel (`--as bot`) from Lark Connector (`--as user`) strictly.** Channel owns bidirectional human–agent conversation, Steward/Goal topic multiplexing, interactive approval/question/plan cards, and push fallback. Connector owns read-only personal signals (calendar, tasks, post-meeting notes/minutes, watched chats/people) and removes `im.message.receive_v1 --as bot` from its default subscription set.
4. **Eliminate implicit `--profile` drift and single-App WebSocket bus contention.** Every bot call and migrated Connector call binds an explicit profile; temporary legacy default use is typed and visible. Every App-scoped WebSocket consumer passes a cross-stack `LarkAppLeaseRegistry` preflight sharing Core's OS-backed App-ID lock before starting.
5. **Unify Workbench × Lark user journeys and `F5` settings without breaking existing defaults.** Add App ↔ Lark Steward parity, single-use bidirectional Web ↔ Lark approval/question/result settlement, default-off owner-only opt-in topic groups, default-off configurable quick-trigger new conversations, and a conflict-aware `FeishuIntegrationsSettings` hierarchy.
6. **Not approved here:** moving `Goal`/`Todo`/`Gate` write authority into Lark or Workbench, auto-approving permission or plan prompts, opening topic groups to non-owners without an explicit group authorization contract, or changing default enablement of any new interactive feature before real-path qualification.

## 2. Problem and motivation

On baseline `d64a0fff6c`, LoopX operates two independent Lark stacks across Python (`loopx/extensions/lark/`, `loopx/chat/lark_api.py`, `loopx/cli_commands/*lark*.py`) and TypeScript (`apps/workbench/packages/daemon/src/` and `apps/workbench/packages/web/`). Each stack evolved around a different user path: Core built governed Goal Channels, Steward private conversations, and optional extension providers, while Workbench built a local private chat bot (`FeishuChat`), coalescing push delivery (`PushService`), and personal signal capture (`LarkChannel` / `LarkEvents`).

That split produces concrete operator failures that neither stack can solve in isolation:

| User / operator failure | Audited cause on `d64a0fff6c` | Architectural root cause |
| --- | --- | --- |
| Enabling Personal Signals breaks Core `lark-bridge` or triggers `busy-elsewhere` loops | `LarkChannel.settings()` defaults `events: ['im.message.receive_v1']` (`channels/lark.ts`), `LarkEvents.launch()` runs `lark-cli event consume im.message.receive_v1 --as bot` without `--profile` (`channels/lark-events.ts`), and neither shares Core's `try_exclusive_file_lock` lease (`goal_topic_runtime_service.py`) | Implicit default `--profile` drift and missing cross-stack App-ID consumer-lock arbitration (a local process fence, not a domain lease) |
| Push notifications fire from the wrong Bot or fail silently after a user switches `lark-cli` profiles | `PushService.run()` omits `--profile` (`push.ts`) while `FeishuChat.run()` hardcodes `--profile loopx-workbench` (`feishu-chat.ts`) | Divergent CLI wrappers without explicit profile binding |
| Approvals answered in one surface can leave stale cards or split sessions across surfaces | W2 already patches tracked approval/input cards after Web resolution, but only for Workbench `ThreadManager` state and cards still tracked by that process; Core `lark-bridge` Steward/Goal sessions and plan flows use separate Python card and callback pipelines (`team_plan_confirmation.py`, `goal_channel_operation.py`, `private_steward_triage.py`) without a shared settlement contract | Two parallel private-chat runtimes and three card implementations; W2 parity is partial and Core parity is separate |
| Long answers or technical messages fail Feishu `230028` audit or break Markdown rendering inconsistently | `feishu-chat-cards.ts` uses linear-time lookbehind email redaction, quote-aware fence closure, secret masking, and a 200-component cap; `feishu-card.ts` omits lookbehind, quote-aware fences, component counting, and secret masking; Python `message_card.py` / `card_templates.py` uses a third Card 1.0/2.0 mix | Three unshared Card 2.0 budget and redaction implementations |
| Users see three disconnected Feishu sections in Settings with no visibility into shared App IDs | `FeishuIntegrationsSettings.tsx` stacks `LoopxLarkBridgeSettings`, `FeishuSettingsDialog`, and a link to `assistant/lark` without cross-surface App/profile conflict inspection | Fragmented UI reflecting fragmented backend ownership |

**Concrete failure sequence.** A developer connects a Feishu App to Core `lark-bridge`, leaving that App as `lark-cli`'s default profile, then turns on Workbench Personal Signals to watch calendar and meeting minutes. `LarkEvents` immediately spawns `lark-cli event consume im.message.receive_v1 --as bot` against the implicit default profile. Because Lark permits one active WebSocket event bus per App ID, the two processes fight over the same App, producing `another event bus is already connected` (`busy-elsewhere`) while Core Steward drops into retry loops.

### Invariants

1. **Single control-plane authority:** `loopx-core` remains the sole authoritative writer for `Goal`, `Todo`, `claim`, domain `lease`, `quota`, `Turn`, and `Gate` transitions; Lark callbacks and projections never mutate state outside typed Core or host action APIs.
2. **Explicit profile identity:** Every bot-scoped `lark-cli` invocation passes an explicit `--profile <name>`; user-scoped Connector calls must bind an explicit profile after migration. Any temporary unmigrated default-profile use is a typed, visible `legacyDefault` state and must be resolved to an explicit profile or disabled before Phase 3.
3. **Single WebSocket owner per App ID:** At most one local App-scoped event consumer/multiplexer across Python Core and TypeScript Workbench owns `im.message.receive_v1` and `card.action.trigger` subscriptions for a resolved `app_id`; all event keys in that process share one lease.
4. **Strict Channel vs. Connector isolation:** Read-only personal signal capture (`--as user`) never subscribes to bot IM events implicitly and never opens interactive chat write paths.
5. **Single-use, bidirectional settlement:** Resolving an approval, question, or plan on either Web or Lark atomically settles the request and patches the remote card to a non-interactive state; replayed clicks or late replies fail closed as already settled.
6. **Deterministic, linear-time card safety:** Every outbound Card 2.0 passes one shared pure budget and redaction engine enforcing `<= 28 KiB`, `<= 200` components, linear-time email redaction, secret masking, and quote-aware code-fence closure.
7. **Default-off behavioral parity:** Every newly added behavioral capability starts disabled until explicitly configured by the owner.

## 3. Scope and non-goals

### In scope

- Auditing and replacing five duplication/drift clusters across Python and TypeScript.
- Defining the three-layer `loopx-lark` TypeScript target architecture: Layer 1 transport/lease/card core, Layer 2 Channel vs. Connector separation, Layer 3 unified conflict-aware `FeishuIntegrationsSettings` (`F5`).
- Defining App ↔ Lark Steward parity, bidirectional Web ↔ Lark approval/question/result parity, owner-only opt-in topic groups, and configurable quick-trigger new conversations.
- Ordering the four-phase migration (Phase 0–Phase 3) from zero-breaking-change TS core seeding through Core `lark-bridge` convergence, optional extension provider migration, and legacy Python retirement.

### Non-goals

- Replacing `loopx-core` state stores, schedulers, or `Goal`/`Todo`/`Gate` contracts.
- Rewriting non-Lark Workbench adapters (`codex`, `claude`, `dsh`, `antigravity`, `pi`) or Core `Turn` execution semantics.
- Supporting multi-tenant public bots or unauthenticated group participants executing workspace actions.
- Replacing `lark-cli` with raw HTTP OAuth/WebSocket client code in v0; `lark-cli` remains the credential-isolated execution boundary.

## 4. Current-system contract

Audited against `origin/main` baseline `d64a0fff6c`.

### 4.1 Cross-stack inventory

| Surface / Layer | Runtime | Primary source files (`d64a0fff6c`) | Current role & profile behavior |
| --- | --- | --- | --- |
| **Layer A: Optional `loopx-lark` extension** | Python | `loopx/extensions/lark/extension.toml` (`v1.7.0`), `event_inbox.py`, `event_collector.py`, `event_collector_runtime.py`, `goal_channel.py`, `goal_channel_operation.py`, `reviewer_notification.py`, `periodic_report_delivery.py`, `periodic_report_request.py`, `document_comment_provider.py`, `presentation/{kanban,explore_results,periodic_report,card_templates}.py`, `loopx/cli_commands/{lark_inbox,lark_kanban,explore_feishu_commands}.py` | 8 README-listed capabilities (`lark-event-inbox`, `lark-reviewer-notification`, `lark-kanban-projection`, `lark-goal-channel`, `lark-explore-projection`, `lark-periodic-report-announcement`, `lark-periodic-report-source`, `lark-miaoda-html-report`); the manifest contains 7 `[[provides]]` entries plus the `lark-periodic-report-source` hook adapter, and document comments are also supported. Configured profiles pass through shared `lark_args`, which omits `--profile` when unset |
| **Layer B: Core Chat external transport** | Python | `loopx/chat/lark_api.py` (`LarkChatRequestMixin`), `loopx/cli_commands/lark_bridge.py`, `loopx/extensions/lark/{private_conversation_api,private_conversations,private_progress,private_topic_lanes,private_mention_topics,goal_topic_runtime,goal_topic_runtime_service,app_setup,team_plan_confirmation,card_callback}.py` | `loopx lark-bridge`, private Steward/project chats, multi-Goal topic groups, `team.plan` & `operation.execute` cards; listener commands pass `--profile`, while other calls use optional `lark_args`; Python-only `try_exclusive_file_lock` lease (`sha256(app_id)[:32]`) |
| **W1: Core Bridge & Notify Web UI** | TypeScript (Web) | `apps/workbench/packages/web/src/loopx/lark-bridge.ts`, `LoopxLarkBridgeSettings.tsx`, `StewardLarkNotifyControls.tsx` | Pure typed loopback proxy over `/api/loopx/api/chat/lark/*`; zero transport duplication |
| **W2: Workbench Private Chat Bot (`FeishuChat`)** | TypeScript (Daemon + Web) | `apps/workbench/packages/daemon/src/feishu-chat.ts`, `feishu-chat-cards.ts`, `FeishuSettingsDialog.tsx` | Parallel p2p chat bot over `ThreadManager` with host-level approval/input/plan cards, live progress cards, `echoWeb`, slash commands, QR setup; hardcodes `FEISHU_PROFILE = 'loopx-workbench'` |
| **W3: Push Notification Service (`PushService`)** | TypeScript (Daemon) | `apps/workbench/packages/daemon/src/push.ts`, `feishu-card.ts`, `push-coalescer.ts`, wired in `daemon-main.ts` | Quiet-hours holding, coalesced digests, `HOURLY_LIMIT = 30`, `coveringRecipient`/`coverFailed` coordination with `FeishuChat`; **omits `--profile`** |
| **W4: Personal Signal Channel (`LarkChannel` / `LarkEvents`)** | TypeScript (Daemon + Web) | `apps/workbench/packages/daemon/src/channels/{lark,lark-events,lark-material}.ts`, `LarkSettings.tsx` | Polls calendar/tasks/watched chats `--as user` and reads post-meeting notes/minutes; **omits `--profile`** and defaults `events: ['im.message.receive_v1']` with `--as bot` |

### 4.2 Duplication and drift matrix (five clusters)

| Cluster | Count | Audited owners on `d64a0fff6c` | Observed divergence & defect |
| --- | --- | --- | --- |
| **`lark-cli` process wrappers** | 4 | Python `cli_transport.py` (`run_command`) + `goal_channel_transport.py`; TS `FeishuChat.run`/`api` (`feishu-chat.ts`); TS `PushService.run` (`push.ts`); TS `executeLark`/`materialCommand` (`channels/lark.ts`) | Different process, timeout, output, and error handling; W2/W4 share `larkProcess`, but Push duplicates its environment setup; `PushService` and `LarkChannel` omit `--profile`; no shared auth/profile status cache |
| **QR App setup & login managers** | 2 | Python `LarkAppSetupManager` (`app_setup.py`, `config init --new --brand`) vs. TS `FeishuChat.runSetup` (`feishu-chat.ts`, hardcoded `loopx-workbench` + `auth login --domain im`) | Separate state machines, URL extractors, brand handling, and cancel flows |
| **`event consume` WebSocket loops** | 3 | Python `LarkGoalTopicRuntimeService` + `goal_topic_runtime.py` + `event_collector_runtime.py` + `team_plan_confirmation.py`; TS `FeishuChat.launch`/`launchCardConsumer`; TS `LarkEvents.launch` | Separate preflight/backoff/NDJSON parsers; Python file lock (`lark_event_consumer_owned_elsewhere`) is invisible to TS consumers |
| **Card 2.0 budget & redaction engines** | 3 | Python `presentation/{message_card,card_templates,team_plan,triage_card}.py` + `goal_channel_operation.py`; TS `feishu-chat-cards.ts`; TS `feishu-card.ts` | `feishu-chat-cards.ts` has 28 KB + 200-component cap, linear lookbehind `EMAIL_RE`, quote-aware `FENCE_LINE_RE`, and `maskFeishuSecrets`; `feishu-card.ts` lacks lookbehind, quote-aware fences, component counting, and secret masking; Python mixes Card 1.0 and 2.0 without shared 28 KB degradation |
| **Implicit `--profile` drift & WebSocket bus contention** | Cross-cutting hazard | `push.ts`, `channels/lark.ts`, `channels/lark-events.ts`, `feishu-chat.ts`, `goal_topic_runtime_service.py` | `LarkEvents` defaults `im.message.receive_v1 --as bot` on the implicit default profile while `PushService` also uses the implicit default profile, causing silent identity drift and `another event bus is already connected` failures across Core and Workbench |

## 5. Proposed architecture

```text
+-----------------------------------------------------------------------------+
| Layer 3: Unified Conflict-Aware Web Settings (FeishuIntegrationsSettings)   |
|  - Live App/Profile Conflict Strip (Core Bridge / Channel / Push / Signals) |
|  - Primary & Secondary Role Map  |  Topic Groups & Quick-Trigger Controls   |
+--------------------------------------+--------------------------------------+
                                       |
           +---------------------------+---------------------------+
           v                                                       v
+--------------------------------------+  +-----------------------------------+
| Layer 2A: Lark Channel (--as bot)    |  | Layer 2B: Lark Connector (--as    |
|  - App <-> Lark Steward Parity       |  |           user, read-only)        |
|  - Bidirectional Approval / Input /  |  |  - Calendar & Tasks               |
|    Plan Cards (single-use tokens)    |  |  - Post-Meeting Notes & Minutes   |
|  - Opt-In Topic Groups (owner-only)  |  |  - Watched Chats & People         |
|  - Quick-Trigger New Conversations   |  |  - No default bot IM events       |
|  - Push / Coalescing Deduplication   |  +-----------------+-----------------+
+------------------+-------------------+                    |
                   |                                        |
                   +-------------------+--------------------+
                                       v
+-----------------------------------------------------------------------------+
| Layer 1: Shared TS Transport & Card Core (@loopx/lark)                      |
|  - LarkCliTransport (explicit --profile, scrub, 30s status cache, errors)   |
|  - LarkEventConsumer + LarkAppLeaseRegistry (cross-stack App-ID preflight)  |
|  - card-safety (28 KiB, 200 components, linear 230028 redaction, fences)    |
+--------------------------------------+--------------------------------------+
                                       | typed loopback HTTP / RPC APIs
                                       v
+-----------------------------------------------------------------------------+
| loopx-core (Single Authority: Goal, Todo, Claim, Lease, Quota, Turn, Gate)  |
+-----------------------------------------------------------------------------+
```

### 5.1 Ownership and authority

- **`loopx-core`** owns durable `Goal`, `Todo`, `claim`, domain `lease`, `quota`, `Turn`, `Gate`, conversation bindings, and canonical action proposals (`operation.execute`, `team.plan`).
- **`@loopx/lark` (Layer 1)** owns `lark-cli` process execution, explicit profile resolution, status caching, QR setup orchestration, supervised `event consume` subprocesses, cross-stack App-ID consumer-lock arbitration (a local process fence, not a domain lease), and pure Card 2.0 safety/degradation. In Phase 0 it lives under `apps/workbench/packages/daemon/src/lark/`; in Phase 1 it extracts to a standalone workspace TypeScript package consumed by both Workbench and Core.
- **Lark Channel (Layer 2A)** owns interactive bot ingress/egress, Steward/Goal topic multiplexing, bidirectional approval/input/plan card settlement, opt-in topic-group routing, quick-trigger conversation creation, and `PushService` deduplication.
- **Lark Connector (Layer 2B)** owns read-only `--as user` signal ingestion (calendar, tasks, post-meeting artifacts, watched people/chats). It never holds interactive chat write authority.

### 5.2 Layer 1 — Shared TS Transport, Lease Registry, and Card Core

#### `LarkCliTransport`

- **Explicit profile enforcement:** Every bot-scoped command requires a validated non-empty `profile` matching `^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$` and passes `['--profile', profile, ...]`. Connector `--as user` calls also pass an explicit profile once configured, permitting a typed `legacyDefault` marker only for unmigrated existing Connector settings while surfacing a migration banner in Settings.
- **Credential and environment isolation:** Strips `LOOPX_WORKBENCH_*` and `LOOCHAT_*` env vars, sets `LARKSUITE_CLI_NO_UPDATE_NOTIFIER=1` and `LARKSUITE_CLI_NO_SKILLS_NOTIFIER=1`, rejects inline secret CLI flags (`--app-secret`, `--client-secret`, `--access-token`, `--tenant-access-token`, `--user-access-token`, `--authorization`, `--bearer-token`), and never returns raw `stdout`/`stderr` in thrown errors.
- **Bounded 30s status cache with invalidation:** Caches `auth status --json` and `profile list` observations per profile for `30_000 ms` to eliminate redundant process spawns across `FeishuChat`, `PushService`, `LarkChannel`, and conflict checks; immediately invalidates on setup completion, login, profile switch, or auth failure.
- **Typed error classification:** Normalizes process and API failures into one closed taxonomy: `cli_missing`, `timeout`, `sensitive_rejected` (`230028` / `EMAIL_ADDRESS`), `card_rejected` (`200621`, `230001`, `230025`, `230099`, unsupported interactive flags), `bus_busy` (`another event bus is already connected`), `console_off`, `auth_unavailable`, and `cli_failed`.
- **Single QR setup controller:** Consolidates `LarkAppSetupManager` (`app_setup.py`) and `FeishuChat.runSetup` (`feishu-chat.ts`) onto one setup state machine supporting explicit `profile`, `brand` (`feishu` | `lark`), and both App creation (`config init --new`) and user identity login (`auth login --domain ...`), restricting extracted verification links to official Feishu/Lark domains.

#### `LarkEventConsumer` and `LarkAppLeaseRegistry`

- **Single consumer runtime:** Replaces separate spawn/preflight/backoff/NDJSON loops in `FeishuChat` and `LarkEvents` (and in Phase 1, Python's `goal_topic_runtime.py`). Executes `--dry-run` precondition checks before live launch, gates readiness on stderr ready markers or valid NDJSON payloads, isolates generation tokens across restarts, and classifies `reason: signal` exits as unexpected disconnects.
- **Cross-stack `LarkAppLeaseRegistry`:** Resolves every configured profile to its canonical `app_id` (`cli_...`) via `LarkCliTransport` and arbitrates exclusive WebSocket ownership before spawning any consumer:
  1. Uses Python's machine-scoped `~/.loopx/lark-consumers/` directory and `sha256(app_id)[:32]` key, then acquires the **same OS-backed exclusive file lock** on that exact path as `try_exclusive_file_lock`. Lock-file existence and PID liveness alone are insufficient. Additive holder metadata is mode `0600` and contains only `{ ownerSurface, profile, pid, acquiredAt }`, never credentials or chat IDs.
  2. Performs a preflight inventory across Core bridge endpoints (`/api/chat/lark/private-conversations`, `/api/chat/lark/connections`), Workbench Channel, Push, and Personal Signals so conflicts are detected deterministically before `lark-cli` opens a competing WebSocket.
  3. On conflict, fails closed with typed status `bus_conflict` naming the conflicting owner surface and profile rather than thrashing in a reconnect loop.

#### Pure `card-safety` Engine

Extracts a pure, zero-IO module unifying `feishu-chat-cards.ts` and `feishu-card.ts`:

- Enforces both `FEISHU_CARD_MAX_BYTES = 28 * 1024` UTF-8 bytes and `FEISHU_CARD_MAX_COMPONENTS = 200` recursively across `elements`, `columns`, `collapsible_panel`, and `form` containers.
- Uses linear-time lookbehind `EMAIL_RE` (`(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@...`) to prevent quadratic backtracking on the Node event thread while eliminating `230028` rejections.
- Uses CommonMark quote-aware fence tracking (`^( {0,3}> ?)? {0,3}(\`{3,}|~{3,})(.*)$`) for `splitMarkdownSafe` and `clipMarkdownSafe`.
- Applies `maskSecrets` and sensitive-key redaction before clipping so secrets are never partially exposed; preserves explicit `<at ...>` tags while escaping raw XML-like tags in `lark_md`.
- Provides deterministic 4-tier size degradation (`tier 0` full → `tier 1` shrunk folded panel → `tier 2` summary + link → `tier 3` minimal guaranteed-fit card) plus bounded Markdown fallback.

### 5.3 Layer 2 — Channel vs. Connector Contract

#### Layer 2A: Lark Channel (Chat & Interaction Entry Point)

1. **App ↔ Lark Steward Parity:**
   - Global Steward and Goal Steward share one session/topic capability model across Web and Lark: one Steward coordinates multiple registered LoopX Agents per Goal while preserving audience-separated transcripts (`audience: owner | group`).
   - Lark topic threads map 1:1 to isolated session lanes keyed by `(binding_id, source_ref, topic_ref)` (matching `private_topic_lanes.py` and `steward-unified-entry-v0`), so concurrent discussions in separate topics never block or cross-contaminate one another.
2. **Bidirectional Web ↔ Lark Approval, Question, and Result Parity:**
   - Every pending approval, question, or plan card embeds an opaque single-use resolution token bound to `(interaction_id, target_revision, audience_id)` alongside the canonical card digest.
   - Resolving the interaction on Web emits a canonical settlement event that immediately patches the Lark card in place via `PATCH /open-apis/im/v1/messages/<id>` into a non-interactive resolved state (`已批准` / `已拒绝` / `已回答` / `已在网页端处理`).
   - Resolving the interaction from Lark (via `card.action.trigger` callback token or verified quoted text command) atomically claims and resolves the underlying host or Core action, patches the card in place, and updates the Web UI immediately; duplicate or stale actions return an idempotent already-settled notice without re-executing.
   - Optional Web-turn result mirroring (`echoWeb`, default `false`) mirrors settled Web turns back to Lark threads that originated in Lark while `PushService` coordinates via `coveringRecipient` / `coverFailed` so the owner receives at most one notification per waiting, failure, or completion event.
3. **Opt-In Topic Groups (default-off, owner-only):**
   - Controlled by `topicGroups.enabled` (default `false`) and an explicit owner-managed `allowedChatIds` allowlist.
   - Inside a group where the bot is a member, the authenticated owner enables or disables topic routing explicitly with `/topics` and `/topics off` (or via Settings). Messages from any non-owner sender in enrolled groups are silently dropped without emitting replies or creating threads.
   - Each topic (`root_id`) inside an enrolled topic group binds strictly 1:1 to a dedicated Workbench/Core thread (`(chat_id, root_id) -> thread_id`), never overwriting the owner's p2p active thread pointer.
4. **Quick-Trigger New Conversations (default-off):**
   - Controlled by `quickTriggers: QuickTriggerRule[]` (default `[]`), supporting exact phrases or prefixes configured by the owner (for example `"我看看"` or `"炼化一下"` with optional prompt template or target agent).
   - When an owner message matches a configured quick trigger, Channel spawns a fresh isolated thread seeded with the quoted message or thread context (fetched via verified message lookup when present), reacts with `OnIt` on admission and `DONE` on completion, and replies to the triggering message without changing the active conversation pointer.

#### Layer 2B: Lark Connector (Read-only Personal Signals, `--as user`)

- Retains calendar, task, post-meeting note/minute, and watched chat/person ingestion using `--as user`.
- **Default subscription change:** New `LarkChannelSettings` defaults `events` to user-scoped events only (`[]`, with one-click toggle for post-meeting events `vc.meeting.participant_meeting_ended_v1`, `vc.note.generated_v1`, `minutes.minute.generated_v1`, and `task.task.update_user_access_v2`), explicitly excluding `im.message.receive_v1 --as bot`.
- Subscribing to any bot-scoped `im.*` event in Connector requires an explicit bot profile selection AND a passing `LarkAppLeaseRegistry` preflight confirming no Channel or Core bridge owns that `app_id`.

### 5.4 Layer 3 — Unified Conflict-Aware Web Settings Surface (`F5` Convergence)

`FeishuIntegrationsSettings.tsx` converges onto one structured hierarchy:

1. **Live App/Profile Conflict Strip (top of page):** Queries a single daemon endpoint summarizing every configured Lark surface (Core private bridge, Core Goal Channels, Workbench Channel, Push, Personal Signals) with resolved `profile`, `appId`, `identityMode` (`bot` | `user`), and `leaseState` (`live` | `standby` | `conflict` | `unconfigured`). When two surfaces resolve to the same `appId` for bot event consumption, the strip names both surfaces and offers a direct fix action (unbind duplicate or select a separate profile).
2. **Clear Primary and Secondary Surface Roles:**
   - **Primary — Workspace & Goal Bridge / Channel:** Core Steward & Goal Channel bindings (`LoopxLarkBridgeSettings`) paired with interactive Channel capabilities (converging into one surface in Phase 1).
   - **Secondary — Local Push & Quiet Hours:** Notification fallback, coalescing, quiet hours, and explicit profile selection. New setups inherit the Channel profile; existing Push configs preserve their currently resolved App through a one-time explicit migration or owner selection, never a silent rebinding to `loopx-workbench`.
   - **Secondary — Personal Signals Connector (`--as user`):** Calendar, tasks, meeting notes/minutes, and watched scopes with explicit profile binding and bot-IM conflict guard.
3. **Channel Policy Controls:** Inline toggles and editors for `echoWeb`, owner-only opt-in topic groups (`allowedChatIds`), and configurable quick-trigger phrases.

## 6. Alternatives and design choices

| Decision | Chosen design | Rejected alternative | Trade-off |
| --- | --- | --- | --- |
| Target language for `loopx-lark` | TypeScript (`daemon/src/lark/` → `@loopx/lark`) | Keep Python `loopx/extensions/lark/` as long-term owner and mirror in TS | Requires staged Python-to-TS cutover, but eliminates two parallel stacks and aligns with Workbench daemon and TS control-plane migration |
| Transport substrate in v0 | Wrap `lark-cli` through one `LarkCliTransport` | Embed direct Feishu OAuth/WebSocket SDK in Node | Retains subprocess boundary overhead, but preserves `lark-cli` credential isolation and zero secret storage in LoopX |
| Cross-stack WebSocket arbitration | Shared machine-scoped `sha256(app_id)` OS-backed file lease + HTTP preflight | Rely on `lark-cli` runtime error retries (`busy-elsewhere`) | Adds small lease metadata management, but prevents silent WebSocket stealing and reconnect storms across Python and TS |
| Personal Signals bot IM default | Exclude `im.message.receive_v1 --as bot` from defaults; require explicit profile + preflight | Keep `im.message.receive_v1` enabled by default in `LarkChannel` | Existing users wanting bot-event IM signals must opt in with a dedicated profile, eliminating the #1 cross-stack conflict |

## 7. Safety, privacy, and compatibility

- **Default-off parity:** `topicGroups.enabled` defaults `false`; `quickTriggers` defaults `[]`; `echoWeb` defaults `false`; Connector `im.message.receive_v1` defaults excluded. Existing enabled settings continue functioning without silent mutation, while surfacing actionable conflict diagnostics when an implicit default profile collides with another surface.
- **Authorization and tenancy:** Channel private and topic-group commands enforce exact `owner` `open_id` verification; non-owners in opt-in topic groups are silently dropped. Core `operation.execute` and `team.plan` cards retain operator allowlist, tenant membership, expiry, and immutable card-digest verification.
- **Credential and public/private boundaries:** App secrets, tokens, `chat_id`s, `open_id`s, local paths, and raw `lark-cli` stderr never enter public logs, error strings, or repository fixtures. Lease files and cursor state are written atomically with mode `0600` in owner-local directories.
- **Legacy readers/writers and mixed versions:** During Phases 0–2, Core Python listeners and TS consumers coexist safely by sharing the same `sha256(app_id)[:32]` lease directory and Core loopback HTTP contracts. Older saved `LarkChannelSettings` containing `im.message.receive_v1` remain readable and trigger a non-destructive conflict check rather than crashing startup.
- **Fail-closed semantics:** Unknown quote-reply targets never execute `/stop` or approval decisions against the active thread; ambiguous send outcomes are recorded as unconfirmed and never blindly re-executed without matching idempotency keys; missing profile bindings on bot commands fail closed before spawning `lark-cli`.

## 8. Migration and rollback

### 8.1 Admission and cutover rules

- **Phase 0 → Phase 1:** Requires zero-regression TS unit/integration pass on `FeishuChat`, `PushService`, `LarkChannel`, `LarkEvents`, and cross-stack lease conflict tests against a running Python Core mock/SQLite instance.
- **Phase 1 → Phase 2:** Requires Core `lark-bridge` conversation parity (private Steward, project chat, multi-Goal topic groups, outbox restart recovery, audience isolation, interactive approval/input cards) verified on real SQLite Core before disabling Python conversation listeners.
- **Phase 2 → Phase 3:** Requires every `extension.toml` capability to pass shared golden fixture and real-path readback tests on its TS provider before deleting its Python implementation.

### 8.2 Rollback guarantees

- **Phase 0:** Purely additive internal TS consolidation + default-off feature switches; reverting flags or commits restores prior behavior; additive profile/settings fields need no down-migration.
- **Phase 1:** Core conversation transport cutover stays gated behind a runtime selector (`LOOPX_LARK_RUNTIME=python|ts`, defaulting to `python` until Phase 1 exit gates pass). Switching back to `python` resumes the existing Core delivery journals and bindings without export or migration.
- **Phase 2:** Each optional extension capability switches provider entrypoints independently inside `extension.toml` while preserving on-disk inbox, cursor, and receipt formats; `loopx extension rollback loopx-lark --execute` restores the previous provider cleanly.
- **Phase 3:** Compatibility-breaking deletion of duplicate Python transport modules happens only after `SP1`–`SP4` and `F5` real-path qualification passes and an explicit maintainer merge gate approves retirement.

## 9. Validation and acceptance

| Phase / Claim | Test or evidence | Required result | Boundary / exclusions |
| --- | --- | --- | --- |
| **P0-A: Explicit `--profile` & transport unification** | TS daemon unit tests (`lark-transport.test.ts`, updated `feishu-chat.test.ts`, `push.test.ts`, `lark-channel.test.ts`) | 100% of bot CLI calls include `--profile`; inline secret flags rejected; 30s status cache invalidates on setup/login/error | Does not verify live Feishu cloud OAuth |
| **P0-B: Cross-stack App lease & conflict guard** | Bidirectional negative integration: Python holds the lease while TS starts, then TS holds it while Python `try_exclusive_file_lock` attempts acquisition on the same `app_id` | The second implementation fails closed before spawning `lark-cli`; releasing either lock allows clean acquisition | Local single-host OS lock; does not detect remote machines sharing the same App ID |
| **P0-C: Pure `card-safety` parity** | Property & edge-case tests (`card-safety.test.ts`) covering `>28 KiB`, `>200` components, quadratic-bait email strings (`100 KB` `@` run in `<50 ms`), nested quoted code fences, and secret keys | All 4 degradation tiers fit budget; zero unclosed fences; zero raw emails/secrets leaked | Does not replace live Feishu client visual inspection |
| **P0-D: Bidirectional parity, opt-in topic groups & quick triggers** | Daemon integration tests (`feishu-chat.test.ts`, `push.test.ts`) with negative cases: Web resolve patches Lark card; stale Lark click returns settled; non-owner group message silently dropped; quick trigger spawns isolated thread without mutating active thread; `PushService` skips covered waiting/failure events | Every positive & negative case passes; all new features remain inert when default-off | Synthetic fake `lark-cli` fixture; live Feishu callback delivery requires authorized test App |
| **P0-E: Conflict-aware Web UI (`F5`)** | Web unit tests + Playwright E2E at `1440×900` and `390×844` against packaged daemon + isolated SQLite Core | Conflict strip displays exact colliding surfaces & profiles; topic group and quick-trigger controls persist and read back cleanly | Requires browser harness in packaged build |
| **P1: Core `lark-bridge` TS runtime unification** | Cross-stack parity suite comparing Python vs. TS conversation transport (`tests/test_lark_bridge_cli.py`, `tests/test_lark_private_conversations.py`, `tests/extensions/test_lark_goal_topic_runtime.py`, `tests/extensions/test_lark_private_conversations_equivalence.py`, or their TS equivalents) + real SQLite restart recovery + authorized test App smoke | Byte-equivalent Core receipts, zero duplicate turns on restart, host-level approval/input cards work on Core Steward & Goal sessions | Does not migrate optional Base/Kanban/Explore/Miaoda sinks |
| **P2: Optional extension TS providers** | Per-capability golden parity suite (`lark-event-inbox`, `lark-reviewer-notification`, `lark-goal-channel`, `lark-kanban-projection`, `lark-explore-projection`, `lark-periodic-report-*`, `lark-miaoda-html-report`, document comments) + `loopx extension doctor` | Exact `<at>` mention readback, idempotency, cursor binding, and `0600` private storage preserved | Live Miaoda/Base publication requires authorized test targets |
| **P3: Legacy retirement gate** | Full `SP1`–`SP4` + `F5` real-path acceptance suite after Python transport deletion | Zero regressions across CLI, Workbench daemon, Web UI, and authorized test App | Only executed after explicit maintainer retirement approval |

## 10. Operational contract

- **Observability:** Expose a unified read-only diagnostic snapshot (`GET /api/lark/diagnostics`) reporting per-surface `profile`, redacted `app_id` fingerprint, `identity_mode`, `lease_state`, `realtime_status`, last error code, and dropped/conflict counts without exposing credentials, tokens, or message bodies.
- **Typed failure codes:** Surface exact operator-actionable codes (`bus_conflict`, `profile_required`, `console_off`, `auth_unavailable`, `sensitive_rejected`, `card_rejected`, `callback_already_settled`, `quote_target_unknown`) in both Web Settings and `loopx lark-bridge status`.
- **Capacity & backoff:** Retain `HOURLY_LIMIT = 30` for non-urgent push digests, bounded in-memory caches (`MAX_BOUNDED_CACHE = 500`), exponential reconnect backoff capped at `300s` (`600s` for `console_off` / `bus_conflict`), and zero retry loops on detected local lease conflicts until the conflicting owner releases the App.
- **Upgrade & downgrade:** The lease directory, key digest, and OS lock semantics are the mixed-version contract. Holder metadata is additive and advisory (`v1`); older Python versions may rewrite or discard unknown fields, so exclusion must never depend on those fields.

## 11. Normative delivery plan

| Phase | Shipped behavior | Entry gate | Exit evidence | Rollback |
| --- | --- | --- | --- | --- |
| **Phase 0: Shared TS Core, Conflict Guard & Workbench Fusion Slices** | Seed `daemon/src/lark/` (`LarkCliTransport`, `LarkEventConsumer`, `LarkAppLeaseRegistry`, `card-safety`); route `FeishuChat`, `PushService`, `LarkChannel`, `LarkEvents` through explicit profile binding (typed `legacyDefault` only for unmigrated Connector settings) and conflict preflight; remove `im.message.receive_v1` from new Connector defaults; add default-off opt-in topic groups, quick-trigger new conversations, and complete Workbench-thread approval/input/plan settlement with optional result mirroring; add unified conflict-aware `FeishuIntegrationsSettings` | Baseline `d64a0fff6c` clean | P0-A through P0-E acceptance rows green | Disable default-off switches or revert Phase 0 PRs; additive settings only; no destructive migration |
| **Phase 1: Core `lark-bridge` Conversation Transport Unification** | Extract `@loopx/lark` standalone TS package; run Core `lark-bridge` private Steward/project conversations and multi-Goal topic transports through the TS runtime over Core typed APIs, replacing the `private_conversations.py` and `goal_topic_runtime.py` transport paths behind `LOOPX_LARK_RUNTIME`; port Workbench interactive approval/question/plan cards to Core Steward & Goal sessions | Phase 0 exit evidence green + Core typed conversation/action APIs stable | P1 parity, restart recovery, and authorized test App smoke green | Flip `LOOPX_LARK_RUNTIME=python` to resume Python Core listeners on identical journals |
| **Phase 2: Optional Extension Capabilities Migration** | Migrate `loopx-lark` extension capabilities (`lark-event-inbox`, `lark-reviewer-notification`, `lark-goal-channel`, `lark-kanban-projection`, `lark-explore-projection`, `lark-periodic-report-*`, `lark-miaoda-html-report`, document comments) incrementally onto TS providers sharing `@loopx/lark` | Phase 1 exit evidence green + TS extension host lifecycle ready | P2 per-capability golden parity & `extension doctor` green | `loopx extension rollback loopx-lark --execute` per capability slice |
| **Phase 3: Legacy Transport Retirement** | Delete duplicate Python transport, QR setup, event-consumer, and card-rendering modules plus legacy standalone fallback paths once all callers migrate | Phase 2 exit evidence green + `SP1`–`SP4` and `F5` real-path gates green + explicit maintainer merge approval | P3 full real-path suite green with duplicate modules removed | Revert retirement PR before release cut |

## 12. Open decisions

1. **Package hosting boundary for Phase 1 `@loopx/lark`:**
   - **Owner:** LoopX control-plane & Workbench maintainers.
   - **Options:** (A) Workspace package at `packages/loopx-lark/` bundled into both `apps/workbench` and the Core TS runtime; (B) keep inside `apps/workbench/packages/lark/` and import via monorepo reference.
   - **Recommendation:** Option A (`packages/loopx-lark/`), aligning with `monorepo-distribution-split-v0.md` so Core can consume `@loopx/lark` without depending on Workbench Web/daemon internals.
   - **Needed before:** Phase 1 start.
2. **Process supervision model when Core runs headless without Workbench:**
   - **Owner:** Single-owner local daemon & Core maintainers.
   - **Options:** (A) Core spawns the `@loopx/lark` Node runtime directly when Workbench daemon is absent; (B) unify under `loopxd` (`single-owner-local-daemon-v0.md`).
   - **Recommendation:** Option A as the Phase 1 bridge so headless `loopx lark-bridge` remains self-contained, transitioning cleanly into Option B once `loopxd` ships.
   - **Needed before:** Phase 1 cutover.
3. **Multi-user authorization scope for opt-in topic groups beyond owner-only:**
   - **Owner:** Collaboration & security maintainers.
   - **Options:** (A) Keep Workbench opt-in topic groups strictly owner-only until merged with Core's audited group audience model in Phase 1; (B) add per-group member allowlists in Phase 0.
   - **Recommendation:** Option A, preventing a second group-authorization system from diverging before Phase 1 convergence.
   - **Needed before:** Phase 1 group unification.

---

## Appendix A: Execution ledger (non-normative)

No implementation slices have landed. Future dated records belong in `ledger/workbench-lark-ts-convergence-v0/`, following the [ledger convention](ledger/README.md).

## Appendix B: Decision log

| Date | Decision | Owner / approval | Alternatives | Normative sections changed |
| --- | --- | --- | --- | --- |
| — | No post-baseline normative amendments recorded yet | — | — | — |

## Appendix C: Evidence registry

| Evidence id | Claim | Baseline / environment | Artifact or command | Result | Privacy / validity boundary |
| --- | --- | --- | --- | --- | --- |
| E1 | Python `loopx-lark` `v1.7.0` README lists 8 capabilities (7 `[[provides]]` + 1 report-source hook), and Core Chat hosts private/topic transports with Python-only `sha256(app_id)` file locks | `d64a0fff6c` static source audit | `loopx/extensions/lark/extension.toml`, `loopx/chat/lark_api.py`, `loopx/extensions/lark/goal_topic_runtime_service.py` | pass | Public-safe source inspection; no live runtime trace |
| E2 | Workbench W2 (`FeishuChat`) hardcodes `FEISHU_PROFILE = 'loopx-workbench'`; W3 (`PushService`) and W4 (`LarkChannel` / `LarkEvents`) omit `--profile` | `d64a0fff6c` static source audit | `apps/workbench/packages/daemon/src/feishu-chat.ts`, `push.ts`, `channels/lark.ts`, `channels/lark-events.ts` | pass | Public-safe source inspection |
| E3 | `LarkChannel.settings()` defaults `events: ['im.message.receive_v1']` and `LarkEvents.launch()` runs `im.*` consumers `--as bot` | `d64a0fff6c` static source audit | `apps/workbench/packages/daemon/src/channels/lark.ts`, `channels/lark-events.ts` | pass | Public-safe source inspection |
| E4 | Three distinct Card 2.0 / redaction engines exist across `feishu-chat-cards.ts`, `feishu-card.ts`, and `loopx/extensions/lark/presentation/` | `d64a0fff6c` static source audit | `feishu-chat-cards.ts`, `feishu-card.ts`, `loopx/extensions/lark/presentation/{message_card,card_templates,team_plan}.py` | pass | Public-safe source inspection |
| E5 | `FeishuIntegrationsSettings.tsx` renders 3 uncoordinated groups without cross-surface App/profile conflict detection | `d64a0fff6c` static source audit | `apps/workbench/packages/web/src/components/{FeishuIntegrationsSettings,LoopxLarkBridgeSettings,FeishuSettingsDialog,LarkSettings}.tsx` | pass | Public-safe source inspection |
