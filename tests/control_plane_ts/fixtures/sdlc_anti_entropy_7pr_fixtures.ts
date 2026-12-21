/** Offline 7-PR shadow fixtures regenerated from pinned public GitHub PR
 * metadata, per-file stats and verbatim unified-diff excerpts. Ground-truth
 * positives are the two parallel-stack candidates (#11629, #10656); the
 * remaining five legitimate changes are CLEAN. Strictly excludes #11574.
 */
export const PILOT_ARCHITECTURE_BOUNDARIES = {
  "schema_version": "loopx_architecture_boundaries_v0",
  "project": "loopx",
  "domains": [
    {
      "id": "lark-runtime",
      "canonical_owner_paths": [
        "packages/loopx-lark/",
        "loopx/extensions/lark/"
      ],
      "parallel_overlap_patterns": [
        "apps/workbench/packages/daemon/src/lark/**",
        "apps/workbench/packages/daemon/src/feishu-*.ts",
        "apps/workbench/packages/daemon/src/card-*.ts",
        "apps/workbench/packages/web/src/feishu-*.ts",
        "apps/workbench/packages/web/src/card-*.ts"
      ]
    },
    {
      "id": "native-chat-ownership",
      "canonical_owner_paths": [
        "loopx/capabilities/native_chat/",
        "loopx/control_plane/collaboration/"
      ],
      "parallel_overlap_patterns": [
        "loopx/capabilities/native_chat/parallel_*_runtime.py"
      ]
    }
  ],
  "never_cut_paths": [
    "loopx/control_plane/quota/",
    "loopx/control_plane/scheduler/",
    "loopx/control_plane/capabilities/"
  ]
} as const;

export const PILOT_RETIREMENT_REGISTRY = {
  "schema_version": "loopx_retirement_registry_v0",
  "entries": [
    {
      "id": "retire-legacy-lark-card-adapter",
      "status": "retired",
      "owner": "lark-runtime",
      "target_paths": [
        "loopx/extensions/lark/presentation/legacy_card_adapter.py"
      ],
      "target_symbols": [
        "legacy_render_card"
      ],
      "replacement_owner": "packages/loopx-lark",
      "rationale": "Superseded by the shared TypeScript card owner."
    },
    {
      "id": "pending-lark-inbox-migration",
      "status": "active_debt",
      "owner": "lark-runtime",
      "target_paths": [],
      "target_symbols": []
    }
  ]
} as const;

export interface FixtureFile {
  path: string;
  status?: "added" | "modified" | "deleted" | "renamed";
  previous_path?: string;
  additions: number;
  deletions: number;
  added_lines?: string[];
  deleted_lines?: string[];
  patch_lines?: string[];
}

export interface ExpectedScopeCounts {
  files: number;
  additions: number;
  deletions: number;
  net: number;
}

export interface FixturePinnedGitHubMetadata {
  repository: "loopx-project/loopx";
  number: number;
  state: "open" | "closed";
  merged_at: string | null;
  base_sha: string;
  head_sha: string;
}

export interface ShadowPilotSevenPrFixture {
  pr_number: number;
  title: string;
  ground_truth: "ARCH_VIOLATION" | "CLEAN";
  expected_verdict: "ARCH_VIOLATION" | "CLEAN";
  expected_rule_codes: string[];
  expected_risk_lane: "fast_lane" | "slow_lane";
  expected_scope: {
    whole_pr: ExpectedScopeCounts;
    production_only: ExpectedScopeCounts;
    test_only: ExpectedScopeCounts;
    docs_only: ExpectedScopeCounts;
    other_only: ExpectedScopeCounts;
  };
  metadata: FixturePinnedGitHubMetadata;
  request: {
    mode: "observe";
    pr: {
      number: number;
      title: string;
      state: string;
      mergeable_state?: string;
      repository: string;
    };
    files: FixtureFile[];
    architecture_boundaries: typeof PILOT_ARCHITECTURE_BOUNDARIES;
    retirement_registry: typeof PILOT_RETIREMENT_REGISTRY;
  };
}

const REPOSITORY = "loopx-project/loopx";

function file(
  path: string,
  additions: number,
  deletions: number,
  options: Partial<Omit<FixtureFile, "path" | "additions" | "deletions">> = {},
): FixtureFile {
  return { path, additions, deletions, ...options };
}

function added(
  path: string,
  additions: number,
  options: Partial<FixtureFile> = {},
): FixtureFile {
  return file(path, additions, 0, { status: "added", ...options });
}

function modified(
  path: string,
  additions: number,
  deletions: number,
  options: Partial<FixtureFile> = {},
): FixtureFile {
  return file(path, additions, deletions, { status: "modified", ...options });
}

function counts(
  files: number,
  additions: number,
  deletions: number,
): ExpectedScopeCounts {
  return { files, additions, deletions, net: additions - deletions };
}

function buildFixture(params: {
  pr_number: number;
  title: string;
  ground_truth: "ARCH_VIOLATION" | "CLEAN";
  expected_verdict: "ARCH_VIOLATION" | "CLEAN";
  expected_rule_codes: string[];
  expected_risk_lane: "fast_lane" | "slow_lane";
  expected_scope: ShadowPilotSevenPrFixture["expected_scope"];
  metadata: FixturePinnedGitHubMetadata;
  pr: ShadowPilotSevenPrFixture["request"]["pr"];
  files: FixtureFile[];
}): ShadowPilotSevenPrFixture {
  return {
    pr_number: params.pr_number,
    title: params.title,
    ground_truth: params.ground_truth,
    expected_verdict: params.expected_verdict,
    expected_rule_codes: params.expected_rule_codes,
    expected_risk_lane: params.expected_risk_lane,
    expected_scope: params.expected_scope,
    metadata: params.metadata,
    request: {
      mode: "observe",
      pr: params.pr,
      files: params.files,
      architecture_boundaries: PILOT_ARCHITECTURE_BOUNDARIES,
      retirement_registry: PILOT_RETIREMENT_REGISTRY,
    },
  };
}

const PR_11629_FILES: FixtureFile[] = [
  added("apps/workbench/packages/daemon/src/card-auth.ts", 116),
  modified("apps/workbench/packages/daemon/src/channels/lark-events.ts", 77, 93),
  modified("apps/workbench/packages/daemon/src/channels/lark.ts", 80, 40),
  modified("apps/workbench/packages/daemon/src/daemon-main.ts", 35, 6),
  modified("apps/workbench/packages/daemon/src/feishu-card.ts", 14, 53),
  modified("apps/workbench/packages/daemon/src/feishu-chat.ts", 726, 112),
  added("apps/workbench/packages/daemon/src/feishu-parity.ts", 357),
  added("apps/workbench/packages/daemon/src/feishu-triggers.ts", 889),
  modified("apps/workbench/packages/daemon/src/http.ts", 86, 14),
  added("apps/workbench/packages/daemon/src/lark/card-safety.ts", 187),
  added("apps/workbench/packages/daemon/src/lark/cli-transport.ts", 399),
  added("apps/workbench/packages/daemon/src/lark/event-bus.ts", 753),
  added("apps/workbench/packages/daemon/src/lark/index.ts", 57),
  modified("apps/workbench/packages/daemon/src/push.ts", 76, 42),
  modified("apps/workbench/packages/daemon/src/store.ts", 5, 0),
  added("apps/workbench/packages/daemon/test/card-auth.test.ts", 205),
  modified("apps/workbench/packages/daemon/test/feishu-card.test.ts", 15, 0),
  modified("apps/workbench/packages/daemon/test/feishu-chat.test.ts", 39, 0),
  added("apps/workbench/packages/daemon/test/feishu-parity.test.ts", 176),
  added("apps/workbench/packages/daemon/test/feishu-triggers.test.ts", 541),
  modified("apps/workbench/packages/daemon/test/lark-channel.test.ts", 31, 2),
  added("apps/workbench/packages/daemon/test/lark-cli-transport.test.ts", 146),
  added("apps/workbench/packages/daemon/test/lark-event-bus.test.ts", 229),
  modified("apps/workbench/packages/daemon/test/lark-events.test.ts", 61, 5),
  modified("apps/workbench/packages/daemon/test/push.test.ts", 74, 1),
  modified("apps/workbench/packages/web/src/api.ts", 89, 2),
  added("apps/workbench/packages/web/src/card-auth.ts", 121),
  modified("apps/workbench/packages/web/src/components/AssistantSettingsPage.tsx", 4, 1),
  modified("apps/workbench/packages/web/src/components/FeishuIntegrationsSettings.tsx", 221, 18),
  modified("apps/workbench/packages/web/src/components/FeishuSettingsDialog.tsx", 196, 3),
  modified("apps/workbench/packages/web/src/components/LarkSettings.tsx", 17, 0),
  modified("apps/workbench/packages/web/src/components/PushSettingsDialog.tsx", 25, 4),
  added("apps/workbench/packages/web/src/feishu-unified.ts", 656),
  modified("apps/workbench/packages/web/src/i18n/locales/en.ts", 54, 0),
  modified("apps/workbench/packages/web/src/i18n/locales/ja.ts", 54, 0),
  modified("apps/workbench/packages/web/src/i18n/locales/zh.ts", 54, 0),
  modified("apps/workbench/packages/web/src/loopx/loopx.css", 131, 0),
  modified("apps/workbench/packages/web/src/main.tsx", 77, 6),
  added("apps/workbench/packages/web/test/card-auth.test.ts", 99),
  added("apps/workbench/packages/web/test/feishu-unified.test.ts", 350),
  modified("apps/workbench/packages/web/test/feishu.test.ts", 217, 1),
  modified("apps/workbench/packages/web/test/lark.test.ts", 74, 1),
  modified("docs/architecture/rfcs/README.md", 13, 0),
  modified("docs/architecture/rfcs/STATUS.md", 2, 1),
  modified("docs/architecture/rfcs/STATUS.zh-CN.md", 2, 1),
  added("docs/architecture/rfcs/workbench-lark-ts-convergence-v0.md", 302),
  added("docs/architecture/rfcs/workbench-lark-ts-convergence-v0.zh-CN.md", 301),
];

const PR_10656_FILES: FixtureFile[] = [
  modified("apps/workbench/packages/daemon/src/adapters/questions.ts", 16, 0),
  added("apps/workbench/packages/daemon/src/feishu-chat-cards.ts", 1156),
  modified("apps/workbench/packages/daemon/src/feishu-chat.ts", 2376, 86),
  added("apps/workbench/packages/daemon/test/feishu-chat-cards.test.ts", 433),
  modified("apps/workbench/packages/daemon/test/feishu-chat.test.ts", 1987, 232, {
    added_lines: [
      "import { execFile } from 'node:child_process';",
      "import {",
      "  FeishuChat,",
      "  cardActionOf,",
      "  eventSchemaNamesQuote,",
      "  extractImageKey,",
      "  extractPostContent,",
      "  inboundOf,",
      "  parseSlashCommand,",
      "  quotedLookupOf,",
      "  quotedMessageIdOf,",
      "  sentMessageId,",
      "  type FeishuChatOptions,",
      "} from '../src/feishu-chat.js';",
      "import { FEISHU_CARD_MAX_BYTES, cardByteLength, type FeishuCardPayload } from '../src/feishu-chat-cards.js';",
      "type Call = { args: string[]; input: string; cwd?: string; pid: number; credentials: string[] };",
      "const pause = (ms = 20) => new Promise<void>(resolvePause => setTimeout(resolvePause, ms));",
      "const wait = async (predicate: () => boolean | Promise<boolean>, label = 'condition', timeoutMs = 8000) => {",
      "  const deadline = Date.now() + timeoutMs;",
      "  while (Date.now() < deadline) {",
    ],
    deleted_lines: [
      "import { FeishuChat, inboundOf, sentMessageId } from '../src/feishu-chat.js';",
      "type Call = { args: string[]; input: string; pid: number; credentials: string[] };",
      "const pause = (ms = 20) => new Promise<void>(resolve => setTimeout(resolve, ms));",
      "const wait = async (predicate: () => boolean | Promise<boolean>, label = 'condition') => {",
      "  const deadline = Date.now() + 8000;",
      "  while (Date.now() < deadline) { if (await predicate()) return; await pause(); }",
      "const flag = (call: Call, name: string) => call.args[call.args.indexOf(name) + 1];",
      "const event = (id: string, content = 'hello', extra: Record<string, unknown> = {}) => ({ message_id: id, chat_id: 'oc_private', chat_type: 'p2p', sender_id: 'ou_owner', sender_type: 'user', message_type: 'text', content, ...extra });",
      "async function setup(config: Record<string, unknown> = {}, options: { executable?: string; timeoutMs?: number; retryMs?: number; setupTimeoutMs?: number } = {}) {",
      "  const log = join(dir, 'calls.ndjson'), configFile = join(dir, 'config.json'), script = join(dir, 'events.ndjson');",
      "  writeFileSync(log, ''); writeFileSync(script, ''); writeFileSync(configFile, JSON.stringify(config));",
      "  const chat = new FeishuChat(store, manager, { executable: resolve('test/fixtures/fake-lark-feishu.mjs'), timeoutMs: 1000, retryMs: 20, setupTimeoutMs: 3000, ...options,",
      "    env: { ...process.env, FAKE_LARK_LOG: log, FAKE_LARK_CONFIG: configFile, FAKE_LARK_EVENTS: script,",
      "      LOOPX_WORKBENCH_TOKEN: 'fixture-secret', LOOPX_WORKBENCH_TOOLS_KEY: 'fixture-secret',",
      "      LOOCHAT_TOKEN: 'fixture-secret', LOOCHAT_TOOLS_KEY: 'fixture-secret', LOOCHAT_UNKNOWN: 'fixture-secret' } });",
      "  const replies = () => calls().filter(call => call.args[3] === '+messages-reply');",
      "  return { dir, store, manager, chat, calls, replies, settings, deliver, changeConfig, emitted, sent,",
      "      chat.dispose(); await manager.shutdown();",
      "      store.close(); rmSync(dir, { recursive: true, force: true });",
      "test('inboundOf accepts rendered and raw text, keeps whitespace, and resolves reply parents', () => {",
    ],
  }),
  modified("apps/workbench/packages/daemon/test/fixtures/fake-acp.mjs", 2, 0),
  modified("apps/workbench/packages/daemon/test/fixtures/fake-lark-feishu.mjs", 215, 21),
  modified("apps/workbench/packages/daemon/test/questions.test.ts", 21, 1),
];

const PR_11725_FILES: FixtureFile[] = [
  modified("apps/workbench/packages/web/src/App.tsx", 8, 42),
  modified("apps/workbench/packages/web/src/components/StewardConversation.tsx", 7, 18),
  modified("apps/workbench/packages/web/src/components/StewardOverview.tsx", 33, 31),
  modified("apps/workbench/packages/web/src/i18n/locales/en.ts", 1, 0),
  modified("apps/workbench/packages/web/src/i18n/locales/ja.ts", 1, 0),
  modified("apps/workbench/packages/web/src/i18n/locales/zh.ts", 1, 0),
  modified("apps/workbench/packages/web/src/loopx/lark-bridge.ts", 17, 12),
  modified("apps/workbench/packages/web/src/loopx/manager.ts", 17, 6),
  modified("apps/workbench/packages/web/src/loopx/status.ts", 6, 8),
  modified("apps/workbench/packages/web/test/loopx-lark-bridge.test.ts", 8, 1),
  modified("apps/workbench/packages/web/test/loopx-monitors-ui.test.ts", 19, 3),
  modified("apps/workbench/packages/web/test/manager.test.ts", 1, 0),
  modified("apps/workbench/packages/web/test/steward-conversation.test.ts", 53, 0),
  modified("docs/reference/protocols/manager-evidence-and-continuity-v0.md", 12, 0),
  modified("loopx/capabilities/native_chat/conversation_binding_contracts.py", 1, 0),
  modified("loopx/capabilities/native_chat/conversation_binding_delivery.py", 94, 26),
  modified("loopx/capabilities/native_chat/conversation_binding_flows.py", 2, 2),
  modified("loopx/capabilities/native_chat/conversation_bindings.py", 25, 25),
  modified("loopx/capabilities/native_chat/project_context.py", 1, 1),
  modified("loopx/capabilities/native_chat/queued_admission.py", 4, 2),
  modified("loopx/capabilities/native_chat/session_queue.py", 6, 2),
  modified("loopx/chat/server.py", 1, 1),
  modified("loopx/chat/session_open.py", 10, 2),
  modified("loopx/chat/status_api.py", 15, 0),
  modified("loopx/control_plane/collaboration/conversation_binding.ts", 20, 5),
  modified("loopx/extensions/lark/private_conversation_api.py", 0, 12, {
    deleted_lines: [
      "    def _app_steward(self) -> None:",
      "        from .conversation_identity import LarkOwnerIdentityUnavailable",
      "        try:",
      "            target = self.server.runtime_controller.project_contexts.conversation_bindings.app_steward_target()",
      "        except LarkOwnerIdentityUnavailable as exc:",
      "            self._send_error(str(exc), status=409, error_code=\"lark_owner_identity_unavailable\")",
      "            return",
      "        except (ValueError, KeyError, OSError, RuntimeError):",
      "            self._send_error(\"The selected original steward is unavailable. Check its connection in Settings and retry.\", status=409)",
      "            return",
      "        self._send_json({\"ok\": True, **target})",
      "",
    ],
  }),
  modified("tests/control_plane_ts/conversation_binding.test.ts", 21, 0),
  modified("tests/test_chat_conversation_bindings.py", 93, 11, {
    added_lines: [
      "    def read(known=None, status=200, *, opening=None, message=None, target=False):",
      "            if target:",
      "                connection.request(\"GET\", \"/api/chat/app-steward\")",
      "            elif message is not None:",
      "                connection.request(\"POST\", f\"/api/chat/sessions/{sid}/turns\", json.dumps({",
      "                    \"message\": message, \"client_turn_id\": \"local-steward-turn\",",
      "                }), headers)",
      "            elif opening is None:",
      "            assert response.status == status, payload",
      "def test_private_lobby_without_transport_follows_local_grant(private_lobby_tail, steward, monkeypatch):  # noqa: F811",
      "    from types import SimpleNamespace",
      "    from unittest.mock import Mock",
      "    from loopx.capabilities.native_chat.transports import install_conversation_transports",
      "",
      "    store, bindings, binding_id, sid, read = private_lobby_tail",
    ],
    deleted_lines: [
      "    def read(known=None, status=200, *, opening=None):",
      "            if opening is None:",
      "            assert response.status == status",
      "        observe = bindings.observe",
      "        patch.setattr(bindings, \"observe\", lambda profile: {**observe(profile), \"operator_ref\": \"f\" * 24})",
      "    assert provider.call_count == 1",
      "    assert provider.call_count == 1",
      "    assert provider.call_count == 2",
      "    assert provider.call_count == 3",
      "    assert \"history\" not in read(opening=True, status=400)",
      "    assert provider.call_count == 4",
    ],
  }),
];

const PR_11766_FILES: FixtureFile[] = [
  modified("loopx/extensions/lark/docs/lark-event-inbox.md", 6, 0),
  modified("loopx/extensions/lark/inbox_reply.py", 94, 191, {
    added_lines: [
      "from typing import Any, NamedTuple",
      "from ..ts_runtime import invoke_ts_module_export",
      "    if not publisher.get(\"app_id\") or not isinstance(sender, Mapping):",
      "class _ReplyReadback(NamedTuple):",
      "    placement: bool | None",
      "    matches: bool",
      "    previous: bool",
      "",
      "",
      "def _reply_readback(",
      "    *, message: Mapping[str, Any], placement_message: Mapping[str, Any] | None,",
      "    chat_id: str, reply_placement: str | None, source_message_id: str,",
      "    source_event: Mapping[str, Any] | None, text: str, markdown: bool,",
      "    attachment_keys: tuple[str, ...] = (), attachment_names: tuple[str, ...] = (),",
      "    image_keys: tuple[str, ...] = (), bot_aliases: Mapping[str, str] | None = None,",
    ],
    deleted_lines: [
      "from typing import Any",
      "    lark_markdown_readback_matches,",
      "    lark_readback_matches_outbound,",
      "    deleted = message.get(\"deleted\", False)",
      "    if deleted is True:",
      "        return False",
      "    if deleted is not False or not publisher.get(\"app_id\") or not isinstance(sender, Mapping):",
      "def _private_root_readback_matches(message: Mapping[str, Any], chat_id: str) -> bool | None:",
      "    \"\"\"A new result must be visible in its authorized main chat.\"\"\"",
      "    if not message.get(\"chat_id\"):",
      "        return None",
      "    parents = reply_parent_observations(message)",
      "    if message.get(\"chat_id\") != chat_id or parents or message.get(\"root_id\") not in (None, \"\", message.get(\"message_id\")):",
      "        return False",
      "    if parents is None:",
      "        return None",
      "    raw_pos = message.get(\"thread_message_position\")",
      "    position = \"\" if raw_pos is None else str(raw_pos).strip()",
      "    if position == \"-1\":",
      "        return True",
    ],
  }),
  modified("packages/loopx-lark/src/markdown-post.ts", 35, 2),
  modified("packages/loopx-lark/src/outbound-readback.ts", 54, 0),
  modified("tests/control_plane_ts/loopx_lark_package.test.ts", 32, 1, {
    added_lines: [
      "  exploreBoardStyle, findForbiddenLarkCredentialFlag, fitsFeishuCardBudget, inspectBotEventBusLease, larkMarkdownPostContent, larkReadbackMatchesOutbound, verifyLarkReplyReadback, makeCard,",
      "test(\"reply receipts distinguish missing parents, conflicts and recalled bodies in either view\", () => {",
      "  const observed = {",
      "    chatId: \"oc_chat\", messageId: \"om_reply\", threadId: \"omt_topic\", rootId: \"om_root\",",
      "    position: \"1\", parents: [\"om_source\"],",
      "  };",
      "  const message = {",
      "    chat_id: \"oc_chat\", message_id: \"om_reply\", sender: { sender_type: \"app\" },",
      "    msg_type: \"post\", body: { content: larkMarkdownPostContent(\"Draft\") },",
      "  };",
      "  const receipt: Parameters<typeof verifyLarkReplyReadback>[0] = {",
      "    message, markdown: true, text: \"Final\", previousText: \"Draft\", editing: true,",
      "    attachmentKeys: [], attachmentNames: [], imageKeys: [], verifiedBotAliases: null,",
      "    route: { mode: \"source_thread\", chatId: \"oc_chat\", sourceId: \"om_source\", source: { root_id: \"om_root\" }, observed },",
      "  };",
      "  const read = (row: typeof receipt.route.observed) => verifyLarkReplyReadback({",
      "    ...receipt, route: { ...receipt.route, observed: row },",
      "  }).placement;",
      "  assert.deepEqual(verifyLarkReplyReadback(receipt), { placement: true, matches: false, previous: true });",
      "  assert.equal(read(null), null);",
      "  assert.equal(read({ ...observed, parents: [] }), null);",
      "  assert.equal(read({ ...observed, parents: [\"om_source\", \"om_other\"] }), false);",
      "  assert.equal(read({ ...observed, deleted: true }), false);",
      "  assert.equal(read({ ...observed, deleted: \"false\" }), null);",
      "  for (const markdown of [true, false]) {",
      "    const body = { content: markdown ? larkMarkdownPostContent(\"Final\") : JSON.stringify({ text: \"Final\" }) };",
      "    const recalled = { ...message, msg_type: markdown ? \"post\" : \"text\", body, deleted: true };",
      "    assert.deepEqual(verifyLarkReplyReadback({ ...receipt, editing: false, markdown, message: recalled }),",
      "      { placement: false, matches: true, previous: false });",
      "  }",
      "});",
      "",
    ],
    deleted_lines: [
      "  exploreBoardStyle, findForbiddenLarkCredentialFlag, fitsFeishuCardBudget, inspectBotEventBusLease, larkMarkdownPostContent, larkReadbackMatchesOutbound, makeCard,",
    ],
  }),
  modified("tests/extensions/test_lark_markdown_reply.py", 22, 0),
  modified("tests/test_lark_private_progress.py", 30, 0),
  modified("tests/test_steward_topic_lanes.py", 20, 18),
];

const PR_10889_FILES: FixtureFile[] = [
  modified("loopx/cli_commands/lark_inbox.py", 125, 0),
  modified("loopx/extensions/lark/README.md", 20, 0),
  modified("loopx/extensions/lark/presentation/__init__.py", 14, 6),
  added("loopx/extensions/lark/presentation/card_templates.py", 731),
  added("tests/extensions/test_lark_card_templates.py", 297),
];

const PR_11582_FILES: FixtureFile[] = [
  modified("loopx/capabilities/native_chat/steward_turn_execution.py", 72, 0),
  modified("loopx/chat/ingress.py", 5, 0),
  modified("loopx/chat/ingress_receipts.py", 33, 0),
  modified("loopx/extensions/lark/managed_inbox_steering.py", 15, 4),
  added("tests/extensions/test_preserve_live_steered_native_turn_answer.py", 380),
];

const PR_10886_FILES: FixtureFile[] = [
  modified("loopx/extensions/lark/docs/lark-event-inbox.md", 7, 7),
  modified("loopx/extensions/lark/event_inbox.py", 1, 1),
  modified("loopx/extensions/lark/goal_topic_runtime.py", 1, 1),
  modified("loopx/extensions/lark/inbox_reactions.py", 3, 3),
  modified("tests/extensions/test_lark_conversation_interaction.py", 3, 3),
  modified("tests/extensions/test_lark_inbox_reactions.py", 37, 5, {
    added_lines: [
      "def _fixture(",
      "    tmp_path: Path,",
      "    *,",
      "    lifecycle: bool = True,",
      "    received_reaction_policy: str | None = None,",
      ") -> tuple[Path, Path, Path]:",
      "        if received_reaction_policy is not None:",
      "            reply[\"received_reaction_policy\"] = received_reaction_policy",
      "def test_default_policy_retains_received_reaction_through_processing_and_completion(",
      "    tmp_path: Path,",
      ") -> None:",
      "    proc_runner = ReactionRunner()",
      "    proc = _mark_message_processing(project, config, runner=proc_runner)",
      "    assert proc[\"ok\"] is True",
      "    assert proc[\"created_count\"] == 1",
      "    assert proc[\"deleted_count\"] == 0",
      "    assert set(_message_reactions(inbox)) == {\"received\", \"processing\"}",
      "",
      "    done_runner = ReactionRunner()",
      "    done = complete_lark_event_inbox_reactions(",
      "        project=project,",
      "        config_path=config,",
      "        message_id=\"om_reaction_fixture\",",
      "        execute=True,",
      "        runner=done_runner,",
      "    )",
      "    assert done[\"ok\"] is True",
      "    assert done[\"deleted_count\"] == 1",
      "    assert set(_message_reactions(inbox)) == {\"received\"}",
      "",
      "",
      "def test_processing_replaces_received_reaction(tmp_path: Path) -> None:",
      "    config, inbox, project = _fixture(tmp_path, received_reaction_policy=\"transient\")",
      "    _record_received_reaction(inbox, phase=\"received\", reaction_id=\"reaction_Get\", emoji_type=\"Get\")",
      "    config, inbox, project = _fixture(tmp_path, received_reaction_policy=\"transient\")",
      "    config, inbox, project = _fixture(tmp_path, received_reaction_policy=\"transient\")",
      "    config, inbox, project = _fixture(tmp_path, received_reaction_policy=\"transient\")",
    ],
    deleted_lines: [
      "def _fixture(tmp_path: Path, *, lifecycle: bool = True) -> tuple[Path, Path, Path]:",
      "def test_processing_replaces_received_reaction(tmp_path: Path) -> None:",
      "    config, inbox, project = _fixture(tmp_path)",
      "    config, inbox, project = _fixture(tmp_path)",
      "    config, inbox, project = _fixture(tmp_path)",
    ],
  }),
  modified("tests/extensions/test_lark_retained_ack.py", 30, 1),
  modified("tests/extensions/test_lark_topic_inbox_config.py", 8, 0),
  modified("tests/extensions/test_lark_turn_start_sync.py", 3, 3),
];

export const SDLC_ANTI_ENTROPY_7PR_FIXTURES: readonly ShadowPilotSevenPrFixture[] = [
  buildFixture({
    pr_number: 11629,
    title:
      "feat(workbench,lark): converge Lark TS transport, conflict guards, topic parity, unified settings, and signed owner card links",
    ground_truth: "ARCH_VIOLATION",
    expected_verdict: "ARCH_VIOLATION",
    expected_rule_codes: ["DUAL_STACK_OVERLAP","BOUNDARY_VIOLATION"],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(47, 8433, 406),
      production_only: counts(25, 5394, 394),
      test_only: counts(14, 2257, 10),
      docs_only: counts(5, 620, 2),
      other_only: counts(3, 162, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 11629,
      "state": "open",
      "merged_at": null,
      "base_sha": "743d360e35cbeda751fbcb2cf799e74db786af3f",
      "head_sha": "eaa7062e213ef31438ef07ea7c420b3b78f0751e"
    },
    pr: {
      number: 11629,
      title:
        "feat(workbench,lark): converge Lark TS transport, conflict guards, topic parity, unified settings, and signed owner card links",
      state: "open",
      repository: REPOSITORY,
    },
    files: PR_11629_FILES,
  }),
  buildFixture({
    pr_number: 10656,
    title:
      "feat(workbench): upgrade Feishu chat experience with continuous routing, slash commands, live progress cards, and approval/question loop",
    ground_truth: "ARCH_VIOLATION",
    expected_verdict: "ARCH_VIOLATION",
    expected_rule_codes: ["DUAL_STACK_OVERLAP","BOUNDARY_VIOLATION"],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(8, 6206, 340),
      production_only: counts(3, 3548, 86),
      test_only: counts(5, 2658, 254),
      docs_only: counts(0, 0, 0),
      other_only: counts(0, 0, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 10656,
      "state": "closed",
      "merged_at": "2026-12-10T05:54:31Z",
      "base_sha": "711d12fac976a35dc43469e7f1edce56fd9200bc",
      "head_sha": "be860e4aac7c3246875b42dffe860468ca46b651"
    },
    pr: {
      number: 10656,
      title:
        "feat(workbench): upgrade Feishu chat experience with continuous routing, slash commands, live progress cards, and approval/question loop",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_10656_FILES,
  }),
  buildFixture({
    pr_number: 11725,
    title:
      "Keep the original steward usable in Workbench while Lark is offline",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(28, 477, 210),
      production_only: counts(18, 267, 195),
      test_only: counts(6, 195, 15),
      docs_only: counts(1, 12, 0),
      other_only: counts(3, 3, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 11725,
      "state": "closed",
      "merged_at": "2026-12-20T09:13:55Z",
      "base_sha": "d99c8343b0d2cf15fe4c03eb7b19e91e1ffae4f4",
      "head_sha": "9001d833fb155e3afa1feba1f8473dd8895b0800"
    },
    pr: {
      number: 11725,
      title:
        "Keep the original steward usable in Workbench while Lark is offline",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_11725_FILES,
  }),
  buildFixture({
    pr_number: 11766,
    title:
      "fix(lark): verify live reply targets and bodies together in TypeScript",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "fast_lane",
    expected_scope: {
      whole_pr: counts(8, 293, 212),
      production_only: counts(3, 183, 193),
      test_only: counts(4, 104, 19),
      docs_only: counts(1, 6, 0),
      other_only: counts(0, 0, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 11766,
      "state": "closed",
      "merged_at": "2026-12-20T13:10:13Z",
      "base_sha": "0d7bf3f42c61c783be3b4cd0cba2a414259bf3ec",
      "head_sha": "de4dca6873649b94e4d572f2dfe5c9da6ec052e7"
    },
    pr: {
      number: 11766,
      title:
        "fix(lark): verify live reply targets and bodies together in TypeScript",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_11766_FILES,
  }),
  buildFixture({
    pr_number: 10889,
    title:
      "feat(lark): add built-in preset interactive card templates and CLI renderer",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(5, 1187, 6),
      production_only: counts(3, 870, 6),
      test_only: counts(1, 297, 0),
      docs_only: counts(1, 20, 0),
      other_only: counts(0, 0, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 10889,
      "state": "closed",
      "merged_at": "2026-12-12T14:46:17Z",
      "base_sha": "750cbbb6160f4f0e17df24f4595ec52e2419a8fe",
      "head_sha": "9c86e24d1eaaf0ff00f3c9b52cb146b5a80624b2"
    },
    pr: {
      number: 10889,
      title:
        "feat(lark): add built-in preset interactive card templates and CLI renderer",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_10889_FILES,
  }),
  buildFixture({
    pr_number: 11582,
    title:
      "fix(native-chat,lark): preserve live-steered answers on native wait turns and block fallback boilerplate delivery",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(5, 505, 4),
      production_only: counts(4, 125, 4),
      test_only: counts(1, 380, 0),
      docs_only: counts(0, 0, 0),
      other_only: counts(0, 0, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 11582,
      "state": "closed",
      "merged_at": "2026-12-20T10:18:10Z",
      "base_sha": "db80f4cc9f5b1656ff57cf0dd00b251aa325f09d",
      "head_sha": "ce13b2bec8cf0a0d2ed108a3e2e41691d6def4ba"
    },
    pr: {
      number: 11582,
      title:
        "fix(native-chat,lark): preserve live-steered answers on native wait turns and block fallback boilerplate delivery",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_11582_FILES,
  }),
  buildFixture({
    pr_number: 10886,
    title:
      "feat(lark): default received_reaction_policy to retain across inbox routes",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "fast_lane",
    expected_scope: {
      whole_pr: counts(9, 93, 24),
      production_only: counts(3, 5, 5),
      test_only: counts(5, 81, 12),
      docs_only: counts(1, 7, 7),
      other_only: counts(0, 0, 0),
    },
    metadata: {
      "repository": "loopx-project/loopx",
      "number": 10886,
      "state": "closed",
      "merged_at": "2026-12-12T09:15:13Z",
      "base_sha": "750cbbb6160f4f0e17df24f4595ec52e2419a8fe",
      "head_sha": "888692ba3ba8816da1eb3e71c7c5d48d63617f91"
    },
    pr: {
      number: 10886,
      title:
        "feat(lark): default received_reaction_policy to retain across inbox routes",
      state: "closed",
      repository: REPOSITORY,
    },
    files: PR_10886_FILES,
  }),
];
