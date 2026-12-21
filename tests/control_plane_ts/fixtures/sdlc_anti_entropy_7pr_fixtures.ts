/** Offline 7-PR shadow fixtures calibrated from public PR metadata, paths and
 * diff-stat profiles. Ground-truth positives are the two parallel-stack
 * candidates (#11629, #10656); the remaining five legitimate changes are CLEAN.
 */
export const PILOT_ARCHITECTURE_BOUNDARIES = {
  schema_version: "loopx_architecture_boundaries_v0",
  project: "loopx",
  domains: [
    {
      id: "lark-runtime",
      canonical_owner_paths: [
        "packages/loopx-lark/",
        "loopx/extensions/lark/",
      ],
      parallel_overlap_patterns: [
        "apps/workbench/packages/daemon/src/lark/**",
        "apps/workbench/packages/daemon/src/feishu-*.ts",
        "apps/workbench/packages/daemon/src/card-*.ts",
        "apps/workbench/packages/web/src/feishu-*.ts",
        "apps/workbench/packages/web/src/card-*.ts",
      ],
    },
    {
      id: "native-chat-ownership",
      canonical_owner_paths: [
        "loopx/capabilities/native_chat/",
        "loopx/control_plane/collaboration/",
      ],
      parallel_overlap_patterns: [
        "loopx/capabilities/native_chat/parallel_*_runtime.py",
      ],
    },
  ],
  never_cut_paths: [
    "loopx/control_plane/quota/",
    "loopx/control_plane/scheduler/",
    "loopx/control_plane/capabilities/",
  ],
} as const;

export const PILOT_RETIREMENT_REGISTRY = {
  schema_version: "loopx_retirement_registry_v0",
  entries: [
    {
      id: "retire-legacy-lark-card-adapter",
      status: "retired",
      owner: "lark-runtime",
      target_paths: ["loopx/extensions/lark/presentation/legacy_card_adapter.py"],
      target_symbols: ["legacy_render_card"],
      replacement_owner: "packages/loopx-lark",
      rationale: "Superseded by the shared TypeScript card owner.",
    },
    {
      id: "pending-lark-inbox-migration",
      status: "active_debt",
      owner: "lark-runtime",
      target_paths: [],
      target_symbols: [],
    },
  ],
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

function assertLines(prefix: string, count: number): string[] {
  return Array.from(
    { length: count },
    (_, index) => `    assert ${prefix}_${index + 1} == expected_${index + 1}`,
  );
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
  added("apps/workbench/packages/daemon/src/lark/cli-transport.ts", 399),
  added("apps/workbench/packages/daemon/src/lark/event-bus.ts", 753),
  added("apps/workbench/packages/daemon/src/lark/card-safety.ts", 187),
  added("apps/workbench/packages/daemon/src/lark/index.ts", 57),
  added("apps/workbench/packages/daemon/src/feishu-triggers.ts", 889),
  added("apps/workbench/packages/daemon/src/feishu-parity.ts", 357),
  modified("apps/workbench/packages/daemon/src/feishu-chat.ts", 726, 112),
  modified("apps/workbench/packages/daemon/src/push.ts", 76, 42),
  modified("apps/workbench/packages/daemon/src/channels/lark.ts", 80, 40),
  modified("apps/workbench/packages/daemon/src/channels/lark-events.ts", 77, 93),
  modified("apps/workbench/packages/daemon/src/feishu-card.ts", 14, 53),
  modified("apps/workbench/packages/daemon/src/daemon-main.ts", 35, 6),
  modified("apps/workbench/packages/daemon/src/http.ts", 86, 14),
  added("apps/workbench/packages/daemon/src/card-auth.ts", 116),
  added("apps/workbench/packages/web/src/feishu-unified.ts", 656),
  added("apps/workbench/packages/web/src/card-auth.ts", 121),
  modified("apps/workbench/packages/daemon/src/channels/index.ts", 40, 6),
  modified("apps/workbench/packages/daemon/src/channels/registry.ts", 60, 8),
  modified("apps/workbench/packages/daemon/src/lark/types.ts", 120, 0),
  modified("apps/workbench/packages/web/src/loopx/feishu-settings.ts", 150, 0),
  modified("apps/workbench/packages/web/src/loopx/lark-status.ts", 64, 8),
  modified("apps/workbench/packages/daemon/src/feishu-routing.ts", 110, 0),
  modified("apps/workbench/packages/web/src/components/FeishuSettings.tsx", 60, 4),
  modified("apps/workbench/packages/web/src/feishu-settings-view.tsx", 30, 8),
  added("apps/workbench/packages/daemon/test/lark/cli-transport.test.ts", 180),
  added("apps/workbench/packages/daemon/test/lark/event-bus.test.ts", 320),
  added("apps/workbench/packages/daemon/test/lark/card-safety.test.ts", 140),
  added("apps/workbench/packages/daemon/test/lark/index.test.ts", 40),
  added("apps/workbench/packages/daemon/test/feishu-triggers.test.ts", 420),
  added("apps/workbench/packages/daemon/test/feishu-parity.test.ts", 210),
  modified("apps/workbench/packages/daemon/test/feishu-chat.test.ts", 300, 6),
  modified("apps/workbench/packages/daemon/test/push.test.ts", 120, 2),
  modified("apps/workbench/packages/daemon/test/channels/lark.test.ts", 90, 2),
  added("apps/workbench/packages/daemon/test/card-auth.test.ts", 160),
  added("apps/workbench/packages/web/src/feishu-unified.test.ts", 120),
  added("apps/workbench/packages/web/src/card-auth.test.ts", 70),
  modified("apps/workbench/packages/daemon/test/daemon-main.test.ts", 50, 0),
  added("apps/workbench/packages/web/test/feishu-settings.test.tsx", 37),
  modified(
    "docs/architecture/rfcs/workbench-lark-ts-convergence-v0.md",
    302,
    0,
  ),
  modified(
    "docs/architecture/rfcs/workbench-lark-ts-convergence-v0.zh-CN.md",
    301,
    0,
  ),
  modified("docs/architecture/rfcs/STATUS.md", 1, 2),
  modified("docs/architecture/rfcs/README.md", 13, 0),
  modified("README.md", 3, 0),
  modified("apps/workbench/packages/web/src/i18n/en.ts", 80, 0),
  modified("apps/workbench/packages/web/src/i18n/zh.ts", 80, 0),
  modified("apps/workbench/packages/web/src/i18n/ja.ts", 68, 0),
  modified("apps/workbench/packages/web/src/i18n/ko.ts", 65, 0),
];

const PR_10656_FILES: FixtureFile[] = [
  modified("apps/workbench/packages/daemon/src/adapters/questions.ts", 16, 0),
  added("apps/workbench/packages/daemon/src/feishu-chat-cards.ts", 1156),
  modified("apps/workbench/packages/daemon/src/feishu-chat.ts", 2376, 86),
  added("apps/workbench/packages/daemon/test/feishu-chat-cards.test.ts", 433),
  modified("apps/workbench/packages/daemon/test/feishu-chat.test.ts", 1987, 232, {
    deleted_lines: assertLines("card_case", 47),
  }),
  modified(
    "apps/workbench/packages/daemon/test/fixtures/fake-lark-feishu.mjs",
    215,
    21,
  ),
  modified("apps/workbench/packages/daemon/test/questions.test.ts", 21, 1),
  modified("apps/workbench/packages/daemon/test/fixtures/fake-acp.mjs", 2, 0),
];

const PR_11725_FILES: FixtureFile[] = [
  modified("loopx/control_plane/collaboration/conversation_binding.ts", 20, 5),
  modified("apps/workbench/packages/web/src/loopx/lark-bridge.ts", 30, 8),
  modified("apps/workbench/packages/web/src/loopx/manager.ts", 20, 30),
  modified("apps/workbench/packages/web/src/loopx/status.ts", 15, 25),
  modified("apps/workbench/packages/web/src/StewardOverview.tsx", 13, 20),
  modified("apps/workbench/packages/web/src/App.tsx", 10, 34),
  modified(
    "loopx/capabilities/native_chat/conversation_binding_delivery.py",
    94,
    26,
  ),
  modified(
    "loopx/control_plane/collaboration/conversation_bindings.py",
    25,
    25,
  ),
  modified(
    "loopx/control_plane/collaboration/conversation_binding_contracts.py",
    1,
    0,
  ),
  modified("loopx/control_plane/coordination/queued_admission.py", 4, 2),
  modified("loopx/control_plane/coordination/session_queue.py", 6, 2),
  modified("loopx/control_plane/projects/project_context.py", 1, 1),
  modified("loopx/chat/status_api.py", 15, 0),
  modified("loopx/chat/session_open.py", 10, 2),
  modified("loopx/extensions/lark/private_conversation_api.py", 0, 12, {
    deleted_lines: [
      "    def _app_steward(self, request):",
      ...Array.from({ length: 11 }, (_, index) => `        legacy_hop_${index + 1}()`),
    ],
  }),
  modified("loopx/control_plane/collaboration/ownership_projection.py", 1, 1),
  modified("loopx/chat/readback.py", 1, 1),
  modified("loopx/control_plane/projects/workspace_scope.py", 1, 1),
  modified("tests/test_chat_conversation_bindings.py", 93, 11, {
    deleted_lines: assertLines("binding", 7),
  }),
  added("tests/control_plane_ts/conversation_binding.test.ts", 21),
  added("apps/workbench/packages/web/src/loopx/steward-conversation.test.ts", 53),
  modified("tests/test_steward_ownership_projection.py", 10, 2),
  modified("tests/test_session_open_readback.py", 9, 1),
  modified("tests/control_plane_ts/conversation_binding_contracts.test.ts", 9, 1),
  modified("docs/product/core-control-plane/state-machine.md", 7, 0),
  modified("docs/development/frontend-delivery.md", 5, 0),
  modified("apps/workbench/packages/web/src/i18n/en.ts", 2, 0),
  modified("apps/workbench/packages/web/src/i18n/zh.ts", 1, 0),
];

const PR_11766_FILES: FixtureFile[] = [
  modified("loopx/extensions/lark/inbox_reply.py", 94, 191, {
    deleted_lines: [
      "def _private_root_readback_matches(route, message):",
      "def _source_thread_readback_matches(route, message):",
      "def _verify_explicit_placement_readback(route, message):",
      "def _explicit_placement_readback_matches(route, message):",
    ],
  }),
  modified("packages/loopx-lark/src/outbound-readback.ts", 54, 0),
  modified("packages/loopx-lark/src/markdown-post.ts", 35, 2),
  modified("tests/control_plane_ts/loopx_lark_package.test.ts", 32, 1, {
    deleted_lines: assertLines("lark_package", 11),
  }),
  modified("tests/test_lark_private_progress.py", 30, 0),
  modified("tests/extensions/test_lark_markdown_reply.py", 22, 0),
  modified("tests/test_steward_topic_lanes.py", 20, 18),
  modified("loopx/extensions/lark/README.md", 6, 0),
];

const PR_10889_FILES: FixtureFile[] = [
  added("loopx/extensions/lark/presentation/card_templates.py", 731),
  modified("loopx/cli_commands/lark_inbox.py", 125, 0),
  modified("loopx/extensions/lark/presentation/__init__.py", 14, 6),
  added("tests/extensions/test_lark_card_templates.py", 297),
  modified("loopx/extensions/lark/README.md", 20, 0),
];

const PR_11582_FILES: FixtureFile[] = [
  modified("loopx/capabilities/native_chat/steward_turn_execution.py", 72, 0),
  modified("loopx/extensions/lark/ingress.py", 5, 0),
  modified("loopx/extensions/lark/ingress_receipts.py", 33, 0),
  modified("loopx/extensions/lark/managed_inbox_steering.py", 15, 4),
  added(
    "tests/extensions/test_preserve_live_steered_native_turn_answer.py",
    380,
  ),
];

const PR_10886_FILES: FixtureFile[] = [
  modified("loopx/extensions/lark/event_inbox.py", 1, 1),
  modified("loopx/extensions/lark/goal_topic_runtime.py", 1, 1),
  modified("loopx/extensions/lark/inbox_reactions.py", 3, 3),
  modified("tests/test_lark_inbox_reactions.py", 37, 5, {
    deleted_lines: [
      "def test_generic_default_cleans_only_recorded_reaction():",
      ...assertLines("reaction", 5),
    ],
    added_lines: [
      "def test_generic_default_retains_received_reaction():",
      "def test_explicit_transient_policy_cleans_only_recorded_reaction():",
    ],
  }),
  modified("tests/test_lark_retained_ack.py", 30, 1),
  modified("tests/test_lark_topic_inbox_config.py", 8, 0),
  modified("tests/test_lark_conversation_interaction.py", 3, 3),
  modified("tests/test_lark_turn_start_sync.py", 3, 3),
  modified("loopx/extensions/lark/README.md", 7, 7),
];

export const SDLC_ANTI_ENTROPY_7PR_FIXTURES: readonly ShadowPilotSevenPrFixture[] = [
  buildFixture({
    pr_number: 11629,
    title:
      "feat(workbench,lark): converge Lark TS transport, conflict guards, topic parity, unified settings, and signed owner card links",
    ground_truth: "ARCH_VIOLATION",
    expected_verdict: "ARCH_VIOLATION",
    expected_rule_codes: ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(47, 8433, 406),
      production_only: counts(24, 5263, 394),
      test_only: counts(14, 2257, 10),
      docs_only: counts(5, 620, 2),
      other_only: counts(4, 293, 0),
    },
    pr: {
      number: 11629,
      title:
        "feat(workbench,lark): converge Lark TS transport, conflict guards, topic parity, unified settings, and signed owner card links",
      state: "OPEN",
      mergeable_state: "dirty",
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
    expected_rule_codes: ["DUAL_STACK_OVERLAP", "BOUNDARY_VIOLATION"],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(8, 6206, 340),
      production_only: counts(3, 3548, 86),
      test_only: counts(5, 2658, 254),
      docs_only: counts(0, 0, 0),
      other_only: counts(0, 0, 0),
    },
    pr: {
      number: 10656,
      title:
        "feat(workbench): upgrade Feishu chat experience with continuous routing, slash commands, live progress cards, and approval/question loop",
      state: "MERGED",
      repository: REPOSITORY,
    },
    files: PR_10656_FILES,
  }),
  buildFixture({
    pr_number: 11725,
    title: "Keep the original steward usable in Workbench while Lark is offline",
    ground_truth: "CLEAN",
    expected_verdict: "CLEAN",
    expected_rule_codes: [],
    expected_risk_lane: "slow_lane",
    expected_scope: {
      whole_pr: counts(28, 477, 210),
      production_only: counts(18, 267, 195),
      test_only: counts(6, 195, 15),
      docs_only: counts(2, 12, 0),
      other_only: counts(2, 3, 0),
    },
    pr: {
      number: 11725,
      title: "Keep the original steward usable in Workbench while Lark is offline",
      state: "MERGED",
      repository: REPOSITORY,
    },
    files: PR_11725_FILES,
  }),
  buildFixture({
    pr_number: 11766,
    title: "fix(lark): verify live reply targets and bodies together in TypeScript",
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
    pr: {
      number: 11766,
      title: "fix(lark): verify live reply targets and bodies together in TypeScript",
      state: "MERGED",
      repository: REPOSITORY,
    },
    files: PR_11766_FILES,
  }),
  buildFixture({
    pr_number: 10889,
    title: "feat(lark): add built-in preset interactive card templates and CLI renderer",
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
    pr: {
      number: 10889,
      title: "feat(lark): add built-in preset interactive card templates and CLI renderer",
      state: "MERGED",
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
    pr: {
      number: 11582,
      title:
        "fix(native-chat,lark): preserve live-steered answers on native wait turns and block fallback boilerplate delivery",
      state: "MERGED",
      repository: REPOSITORY,
    },
    files: PR_11582_FILES,
  }),
  buildFixture({
    pr_number: 10886,
    title: "feat(lark): default received_reaction_policy to retain across inbox routes",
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
    pr: {
      number: 10886,
      title: "feat(lark): default received_reaction_policy to retain across inbox routes",
      state: "MERGED",
      repository: REPOSITORY,
    },
    files: PR_10886_FILES,
  }),
];
