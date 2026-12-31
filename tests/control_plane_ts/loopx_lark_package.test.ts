import assert from "node:assert/strict";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  FEISHU_CARD_MAX_BYTES, LARK_FORBIDDEN_CREDENTIAL_FLAGS, LARK_IDENTITY_SUCCESS_TTL_MS, LarkCliTransport, LarkEventConsumeSupervisor, LarkInteractiveCardTracker,
  acquireBotEventBusLease, botAppConsumerLockKey, buildApprovalCard, buildInputCard, buildLarkMarkdownReplyCard, buildSafeLarkCliArgv,
  cardActionOf, cardCallbackRpcDispatch, cardByteLength, compactMarkdown, compactPlainText, classifyLarkCliError, clipMarkdownSafe, compactLarkKanbanSyncReceipt, detectBotEventBusConflict, doctorLarkTsProvider,
  exploreBoardStyle, findForbiddenLarkCredentialFlag, fitsFeishuCardBudget, inspectBotEventBusLease, larkMarkdownPostContent, larkReadbackMatchesOutbound, verifyLarkReplyReadback, makeCard,
  maskFeishuEmails, maskFeishuSecrets, materialReviewReceipts, planManagedAnswers, planMarkdownRecovery, mdElement, normalizeLarkMarkdownEmphasis, parseCallbackTimestamp,
  imagePostMatches, postRequestBytes, postResourceKeys, privateAnswerImages, privateDeliveryHints, renderLarkKanbanMarkdown, splitLarkMarkdownPosts,
  outboundRpcDispatch, recommendedBotScopeApplyUrl, releaseBotEventBusLease, renderPresetCardTemplate, renewBotEventBusLease,
  resolveLarkCliExecutable, sanitizeLarkMdText, projectRoutedInboxPage, projectRoutedInboxUrgency, routedInboxCounts, selectIdleMentionRetries, selectManagedMentions, selectRoutedInboxPage, sourceProjectionCoverageGuard, splitLarkOutboundText, validateGoalChannelBindingRoute,
} from "../../packages/loopx-lark/src/index.ts";

const FAKE_VALUE = "zz9y8x7w6v5u4t3s";

test("private images keep code intact and number distinct targets in first-use order", () => {
  const literal = "![code](untouched)";
  const code = ["~~~md", literal, "~~~", "    " + literal, "\t" + literal, "\\" + literal,
    "\x60\x60" + literal + "\x60\x60"].join("\r\n");
  const text = code + '\r\n![](<https://example.test/a b> "figure") ![图](local.png) ![](local.png)';
  const targets = ["https://example.test/a b", "local.png"];
  assert.deepEqual(privateAnswerImages({ text, view: "answer" }),
    [code + "\r\n[图片 1](<https://example.test/a b>) 图 图片 2", targets]);
  assert.deepEqual(privateAnswerImages({ text, view: "historical" }), [text.replaceAll("\r\n", "\n"), targets]);
});

test("file downloads require a live reply in the original chat before accepting remapped keys", () => {
  const text = "Results";
  const content = JSON.parse(larkMarkdownPostContent(text));
  content.files = [{ key: "file_remote", name: "report.csv" }];
  const check = (change = {}, parents: string[] | null = ["om_source"]) => postResourceKeys({
    kind: "file", keys: ["file_upload"], names: ["report.csv"], text, chatId: "oc_here", sourceId: "om_source", parents,
    message: { message_id: "om_reply", chat_id: "oc_here", msg_type: "post", body: { content }, ...change },
  });
  assert.deepEqual(check({ sender: { sender_type: "app" }, deleted: false }), ["file_remote"]);
  assert.deepEqual(check({}, []), ["file_remote"]);
  for (const change of [
    { chat_id: null }, { chat_id: "oc_other" }, { message_id: "om_source" }, { deleted: true }, { deleted: "false" },
    { sender: null }, { sender: { sender_type: "user" } },
  ]) assert.equal(check(change), null);
  for (const parents of [null, ["om_other"], ["om_source", "om_other"]]) assert.equal(check({}, parents), null);
});

test("image receipts check the author and ordered original rows independently of the preview", () => {
  const chatId = "current";
  const text = "Figures";
  const imageKeys = ["img_one", "img_two"];
  const sender = { sender_type: "app", id: "bot" };
  const rows = JSON.parse(larkMarkdownPostContent(text, imageKeys)).zh_cn.content;
  const raw = { title: "", content_v2: rows, content: [[{ tag: "text", text: "Preview" }]] };
  const check = (content: unknown, change = {}) => imagePostMatches({
    chatId, text, imageKeys, botIds: ["app", "bot"],
    message: { chat_id: chatId, sender, msg_type: "post", body: { content }, ...change },
  });
  for (const content of [raw, JSON.stringify(raw)]) {
    assert.ok(check(content));
    assert.ok(check(content, { sender: { ...sender, id: "app" } }));
    for (const change of [{ deleted: true }, { deleted: "false" }, { chat_id: "other" },
      { sender: { ...sender, id: "other" } }, { sender: { ...sender, sender_type: "user" } }]) {
      assert.equal(check(content, change), false);
    }
  }
  assert.equal(imagePostMatches({
    chatId, text: "<at invalid>", imageKeys, botIds: null,
    message: { chat_id: chatId, sender, msg_type: "post", body: { content: raw } },
  }), false);
  assert.equal(check({ ...raw, content: rows, content_v2: null }), false);
  assert.equal(check({ ...raw, content_v2: [rows[0], rows[2], rows[1]] }), false);
  assert.equal(check({ ...raw, files: [{ key: "file_extra" }] }), false);
});

test("private reply recovery keeps ambiguous sends and pending images out of the fresh body queue", () => {
  const ordinary = { receiptUnknown: false, imageFollowup: false, wait: false };
  const followup = { ...ordinary, imageFollowup: true };
  assert.deepEqual(privateDeliveryHints([
    [false, true, false, false, true, false, false, false], // No receipt
    [true, true, false, false, true, false, false, false],  // Steward card
    [false, true, true, false, true, false, false, false],  // Existing attempt
    [false, true, false, false, false, true, false, true],  // Unverified body
    [false, true, false, true, true, true, false, true],    // Verified body supersedes old error
    [false, true, true, true, false, true, false, false],   // Due now
    [false, true, true, true, false, true, true, true],     // Image receipt already present
  ]), [
    { ...ordinary, receiptUnknown: true }, ordinary, ordinary, ordinary,
    { ...followup, wait: true }, followup, followup,
  ]);
});

test("reply receipts distinguish missing parents, conflicts and recalled bodies in either view", () => {
  const observed = {
    chatId: "oc_chat", messageId: "om_reply", threadId: "omt_topic", rootId: "om_root",
    position: "1", parents: ["om_source"],
  };
  const message = {
    chat_id: "oc_chat", message_id: "om_reply", sender: { sender_type: "app" },
    msg_type: "post", body: { content: larkMarkdownPostContent("Draft") },
  };
  const receipt: Parameters<typeof verifyLarkReplyReadback>[0] = {
    message, markdown: true, text: "Final", previousText: "Draft", editing: true,
    attachmentKeys: [], attachmentNames: [], imageKeys: [], verifiedBotAliases: null,
    route: { mode: "source_thread", chatId: "oc_chat", sourceId: "om_source", source: { root_id: "om_root" }, observed },
  };
  const read = (row: typeof receipt.route.observed) => verifyLarkReplyReadback({
    ...receipt, route: { ...receipt.route, observed: row },
  }).placement;
  assert.deepEqual(verifyLarkReplyReadback(receipt), { placement: true, matches: false, previous: true });
  assert.equal(read(null), null);
  assert.equal(read({ ...observed, parents: [] }), null);
  assert.equal(read({ ...observed, parents: ["om_source", "om_other"] }), false);
  assert.equal(read({ ...observed, deleted: true }), false);
  assert.equal(read({ ...observed, deleted: "false" }), null);
  for (const markdown of [true, false]) {
    const body = { content: markdown ? larkMarkdownPostContent("Final") : JSON.stringify({ text: "Final" }) };
    const recalled = { ...message, msg_type: markdown ? "post" : "text", body, deleted: true };
    assert.deepEqual(verifyLarkReplyReadback({ ...receipt, editing: false, markdown, message: recalled }),
      { placement: false, matches: true, previous: false });
  }
});

test("Steward verifies opaque buttons strictly and recalled messages cannot prove delivery", () => {
  const title = { tag: "plain_text", content: "🚀" };
  const makeButton = (label: string) => ({ tag: "button", type: "default", text: { ...title, content: label } });
  const buttons = [makeButton("Next"), makeButton("Previous")];
  const expected = {
    header: { title }, config: { enable_forward: false },
    elements: [{ tag: "action", actions: buttons.map((b, i) => ({ ...b, value: { page: i } })) }],
  };
  const actions = buttons.map((b, i) => ({
    ...b, custom_action_id: "🚀".repeat(199) + i, behaviors: [{ type: "callback" }],
  }));
  const observed = (edits: object) => ({
    header: { title: { ...title, i18n: {} } },
    elements: [{ tag: "action", actions: [actions[0], { ...actions[1], ...edits }] }],
  });
  const verify = (content: unknown, deleted = false, op = "verify_callback_card") => cardCallbackRpcDispatch({
    op, steward: true, expected, card: expected, messageId: "om_1", chatId: "oc_1", appId: "app",
    payload: { ok: true, items: [{ message_id: "om_1", chat_id: "oc_1", deleted,
      sender: { sender_type: "app", id: "app" }, body: { content } }] },
  });
  assert.equal(verify(JSON.stringify(observed({}))), true);
  for (const edit of [{ custom_action_id: actions[0].custom_action_id }, { custom_action_id: "🚀".repeat(201) },
    { behaviors: [] }, { text: title }, { value: {} }]) assert.equal(verify(observed(edit)), false);
  assert.equal(verify({ ...observed({}), config: { enable_forward: true } }), false);
  assert.equal(verify(expected, true), null);
  assert.equal(verify(expected, false, "verify_result_card_readback"), true);
  assert.equal(verify(expected, true, "verify_result_card_readback"), false);
});

test("reply preparation keeps group roots flat except pinned topics and explicit threads", () => {
  const group = { chat_type: "group", root_id: "om_parent", parent_id: "om_parent" };
  const prepare = (source: unknown, options = {}) => outboundRpcDispatch({
    op: "prepare_reply", value: "  done 🚀  ", policy: "source_context", source, limit: 1, ...options,
  });
  const root = { text: "done 🚀", placement: "chat_root", contentFormat: "text", mentions: {} };
  const thread = { ...root, placement: "source_thread" };
  assert.deepEqual(prepare(group), root);
  assert.deepEqual(prepare(group, { topicRoot: "om_other" }), root);
  assert.deepEqual(prepare(group, { topicRoot: "om_parent" }), thread);
  assert.deepEqual(prepare({ ...group, chat_mode: " topic " }), thread);
  assert.deepEqual(prepare({ ...group, thread_id: "omt_1" }), thread);
  assert.deepEqual(prepare({ chat_type: "p2p", parent_id: "om_parent" }), thread);
  assert.deepEqual(prepare({}, { policy: "source_thread" }), thread);
  assert.deepEqual(prepare(null, { policy: "source_thread", limit: null }), root);
  assert.throws(() => prepare(null), /delivery limit/);
  assert.throws(() => prepare(group, { value: "文".repeat(50000) }), /150 KB/);
});

test("reply format, normalized text and canonical mention kinds travel together", () => {
  const prepare = (value: string) => outboundRpcDispatch({ op: "prepare_reply", value, preserveFormat: true });
  assert.deepEqual(prepare(" **Result**   🚀 "), {
    text: "**Result**   🚀", placement: "chat_root", contentFormat: "markdown", mentions: {},
  });
  const tags = '<at user_id="ou_bot">Bot</at> <at user_id="on_user">User</at>';
  assert.deepEqual(prepare(tags + "   🚀"), {
    text: tags + " 🚀", placement: "chat_root", contentFormat: "text",
    mentions: { ou_bot: "open_id", on_user: "union_id" },
  });
  assert.throws(() => prepare(tags + '<at union_id="ou_bot">Bot</at>'), /ambiguous/);
});

test("member responses prove the exact requested kind and unique bot aliases only", () => {
  const bot = { member_id: "ou_bot", app_id: "cli_bot" };
  assert.deepEqual(outboundRpcDispatch({ op: "member_identities", value: [bot] }), ["ou_bot"]);
  const verify = (open_id: unknown, user_id: unknown = { users: [{ user_id: "user" }] }) =>
    outboundRpcDispatch({ op: "verify_mentions", expected: { ou_bot: "open_id", user: "user_id" },
      responses: { open_id, user_id } });
  const data = { bots: [bot] };
  assert.deepEqual(verify({ ok: true, code: 0, data }), { cli_bot: "ou_bot" });
  assert.deepEqual(verify({ users: [bot] }), {});
  assert.deepEqual(verify({ items: [{ open_id: "ou_bot" }] }), {});
  assert.equal(verify({ bots: [bot], users: [{ member_id: "user" }] }, { users: [] }), null);
  for (const invalid of [{ ok: false, data }, { ok: "true", data }, { code: 1, data },
    { data: { ...data, ok: false } }, { ...data, member_id_type: "union_id" },
    { bots: [{ union_id: "ou_bot" }] }, { users: [{ inviter: bot }] },
    { users: [], items: [bot] }, { bots: [{ ...bot, open_id: "ou_other" }] }]) {
    assert.equal(verify(invalid), null);
  }
  for (const partial of [{ bots: [bot, { ...bot, member_id: "ou_other" }] },
    { ...data, has_more: true }, { ...data, truncations: [{ member_type: "bot" }] }]) {
    assert.deepEqual(verify(partial), {});
  }
});

test("@loopx/lark cli-runner blocks all 11 inline credential flags and binds explicit --profile", () => {
  assert.equal(LARK_FORBIDDEN_CREDENTIAL_FLAGS.length, 11);
  for (const flag of LARK_FORBIDDEN_CREDENTIAL_FLAGS) {
    assert.equal(findForbiddenLarkCredentialFlag(["im", `${flag}=x`]), flag);
    assert.throws(() => buildSafeLarkCliArgv(["im", flag, "x"], { profile: "bot_a" }), /forbidden_lark_credential_flag/);
  }
  assert.throws(() => buildSafeLarkCliArgv(["im"], { profile: "../bad" }), /invalid_lark_profile/);
  const built = buildSafeLarkCliArgv(["im", "+messages-send"], { profile: "bot_a" });
  assert.deepEqual(built.argv, ["lark-cli", "--profile", "bot_a", "im", "+messages-send"]);
  assert.equal(classifyLarkCliError({ name: "Error", message: "fail" }, '{"code":230028}'), "sensitive_rejected");
  assert.equal(classifyLarkCliError({ name: "Error", message: "fail" }, '{"code":230099}'), "card_rejected");
  assert.ok(LARK_IDENTITY_SUCCESS_TTL_MS === 30_000);
  const transport = new LarkCliTransport();
  transport.invalidateIdentityCache();
});

test("@loopx/lark event-bus-lease fences both TS peers and Python Core sha256(app_id)[:32].lock holders", () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-lark-lease-"));
  try {
    const appId = "cli_a1b2c3d4e5f6";
    const first = acquireBotEventBusLease({
      leaseDir: dir, botAppId: appId, profile: "bot_one", ownerStack: "loopx-core",
      holderId: "core-bridge", pid: 1001, nowMs: 1_000, isProcessAlive: () => true,
    });
    assert.equal(first.ok, true);
    assert.equal(first.status, "acquired");

    const blocked = acquireBotEventBusLease({
      leaseDir: dir, botAppId: appId, profile: "bot_alias", ownerStack: "workbench-daemon",
      holderId: "workbench-feishu-chat", pid: 2002, nowMs: 2_000, isProcessAlive: () => true,
    });
    assert.equal(blocked.ok, false);
    assert.equal(blocked.status, "busy_elsewhere");
    assert.equal(blocked.blocking_owner?.owner_stack, "loopx-core");

    const renewed = renewBotEventBusLease({ leaseDir: dir, botAppId: appId, leaseToken: first.lease!.lease_token, nowMs: 3_000 });
    assert.equal(renewed.ok, true);
    assert.equal(releaseBotEventBusLease({ leaseDir: dir, botAppId: appId, leaseToken: first.lease!.lease_token }).ok, true);

    const pyKey = botAppConsumerLockKey(appId);
    writeFileSync(join(dir, process.platform === "win32" ? `${pyKey}.lock.holder` : `${pyKey}.lock`), JSON.stringify({ pid: 4242, acquired_at: "2026-12-19T00:00:00Z" }), "utf-8");
    const fencedByPy = acquireBotEventBusLease({
      leaseDir: dir, botAppId: appId, profile: "workbench_bot", ownerStack: "workbench-daemon",
      holderId: "workbench-feishu-chat", pid: 2002, isProcessAlive: (pid) => pid === 4242,
    });
    assert.equal(fencedByPy.ok, false);
    assert.equal(fencedByPy.blocking_owner?.owner_stack, "loopx-core");

    // Pure conflict detector ignores `--as user` and blocks shared-app `--as bot`.
    assert.equal(
      detectBotEventBusConflict({
        selfOwner: "workbench-lark-channel",
        eventKey: "vc.meeting.all_meeting_ended_v1",
        identity: "user",
        appId,
        peers: [{ owner: "core-lark-bridge", appId, active: true }],
      }),
      null,
    );
    assert.equal(
      detectBotEventBusConflict({
        selfOwner: "workbench-lark-channel",
        eventKey: "im.message.receive_v1",
        identity: "bot",
        appId,
        peers: [{ owner: "core-lark-bridge", appId, active: true }],
      })?.conflictingOwner,
      "core-lark-bridge",
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});

test("@loopx/lark a new consumer in the same process cannot adopt or revive a prior lease", () => {
  const leaseDir = mkdtempSync(join(tmpdir(), "loopx-lark-token-"));
  try {
    const app = { leaseDir, botAppId: "cli_lease" };
    const owner = { ...app, ownerStack: "workbench-daemon", holderId: "chat", ttlMs: 1000 } as const;
    const first = acquireBotEventBusLease({ ...owner, nowMs: 1000 });
    assert.equal(acquireBotEventBusLease({ ...owner, nowMs: 1100 }).status, "busy_elsewhere");
    const stale = { ...app, leaseToken: first.lease!.lease_token };
    assert.equal(renewBotEventBusLease({ ...stale, nowMs: 2000 }).ok, false);
    const next = acquireBotEventBusLease({ ...owner, nowMs: 2000 });
    assert.equal(next.status, "acquired");
    assert.equal(releaseBotEventBusLease(stale).ok, false);
  } finally {
    rmSync(leaseDir, { recursive: true, force: true });
  }
});

test("@loopx/lark contention and unreadable leases retry without starting a bot listener", async () => {
  const leaseDir = mkdtempSync(join(tmpdir(), "loopx-lark-contention-"));
  const botAppId = "cli_busy";
  let spawned = 0;
  let retries = 0;
  const supervisor = new LarkEventConsumeSupervisor({
    identity: "bot", eventKey: "im.message.receive_v1", executable: process.execPath, preflight: false,
    lease: { leaseDir, ownerStack: "workbench-daemon", holderId: "chat" },
    beforeConnect: () => ({ proceed: true, botAppId }),
    onLiveProcessSpawned: () => { spawned++; }, onEvent: () => {},
    schedule: () => { retries++; return () => {}; },
  });
  try {
    for (const [name, content] of [
      [".cli_busy.lease.lock", JSON.stringify({ pid: process.pid, ts: Date.now() - 30_000 })],
      ["cli_busy.lease.json", "{"],
    ]) {
      writeFileSync(join(leaseDir, name), content);
      supervisor.start();
      await new Promise<void>((resolve) => setImmediate(resolve));
      assert.equal(spawned, 0);
      assert.equal(supervisor.currentStatus(), "error");
      await supervisor.stop();
      rmSync(join(leaseDir, name));
    }
    assert.equal(retries, 2);
  } finally {
    await supervisor.stop();
    rmSync(leaseDir, { recursive: true, force: true });
  }
});

test("@loopx/lark a retiring bot releases only its token and renewal loss fences the replacement", async (t) => {
  t.mock.timers.enable({ apis: ["setInterval"] });
  const leaseDir = mkdtempSync(join(tmpdir(), "loopx-lark-restart-"));
  const app = { leaseDir, botAppId: "cli_restart" };
  let spawned: () => void;
  let retries = 0;
  const supervisor = new LarkEventConsumeSupervisor({
    identity: "bot", eventKey: "im.message.receive_v1", preflight: false, executable: process.execPath,
    lease: { leaseDir, ownerStack: "workbench-daemon", holderId: "chat", ttlMs: 1000 },
    beforeConnect: () => ({ proceed: true, botAppId: app.botAppId }),
    onLiveProcessSpawned: () => spawned(), onEvent: () => {},
    schedule: () => { retries++; return () => {}; },
  });
  // Inspect the real child synchronously at spawn, before its first I/O.
  const start = () => new Promise<void>((resolve) => { spawned = resolve; supervisor.start(); });
  try {
    await start();
    const first = inspectBotEventBusLease(app)!;
    const stopped = supervisor.stop();
    assert.equal(inspectBotEventBusLease(app)?.lease_token, first.lease_token);
    const restarted = start();
    await stopped;
    await restarted;
    const next = inspectBotEventBusLease(app)!;
    assert.notEqual(next.lease_token, first.lease_token);
    releaseBotEventBusLease({ ...app, leaseToken: next.lease_token });
    const peer = acquireBotEventBusLease({ ...app, ownerStack: "custom", holderId: "peer" });
    t.mock.timers.tick(334);
    assert.equal(supervisor.currentStatus(), "busy-elsewhere");
    await supervisor.stop();
    assert.equal(retries, 1);
    assert.equal(inspectBotEventBusLease(app)?.lease_token, peer.lease!.lease_token);
  } finally {
    await supervisor.stop();
    rmSync(leaseDir, { recursive: true, force: true });
  }
});

test("@loopx/lark card-kit & interactive-card-tracker enforce 28KB budget, fence safety, redaction, and action idempotency", async () => {
  assert.equal(maskFeishuEmails("Contact alice@example.com now"), "Contact [email] now");
  assert.match(maskFeishuSecrets(["Authori", "zation: Bea", "rer ", "abcd1234efgh5678"].join("")), /\[redacted\]/);
  const clipped = clipMarkdownSafe("> ```ts\n> const x = 1;\n> const y = 2;\n> ```", 24, "\n…");
  assert.match(clipped, /> ```/);

  const hugeCard = makeCard("Oversized", "info", [mdElement("x".repeat(FEISHU_CARD_MAX_BYTES + 500))]);
  assert.equal(fitsFeishuCardBudget(hugeCard), false);

  const approvalCard = buildApprovalCard({
    approvalId: "ap_1",
    threadId: "th_1",
    threadTitle: "Deploy",
    title: "Run command",
    toolCall: { command: `curl -H '${["Authori", "zation: Bea", "rer "].join("")}${FAKE_VALUE}' https://example.com` },
    options: [{ optionId: "allow", name: "Allow once", kind: "allow_once" }],
  });
  assert.equal(fitsFeishuCardBudget(approvalCard.card), true);
  assert.equal(approvalCard.cardJson.includes(FAKE_VALUE), false);

  const inputCard = buildInputCard({
    inputId: "in_1",
    threadId: "th_1",
    threadTitle: "Plan",
    title: "Pick mode",
    questions: [{ id: "q1", question: "Mode?", options: [{ value: "a", label: "Option A" }] }],
  });
  assert.equal(fitsFeishuCardBudget(inputCard.card), true);

  let persisted: Record<string, number> = {};
  let resolvedCount = 0;
  const tracker = new LarkInteractiveCardTracker({
    handledActionStore: { load: () => persisted, save: (entries) => { persisted = entries; } },
    resolveApproval: () => { resolvedCount += 1; return true; },
    answerInput: () => true,
    updateCard: async () => {},
  });
  tracker.approvals.set("ap_1", {
    approvalId: "ap_1",
    threadId: "th_1",
    turnId: "tu_1",
    threadTitle: "Deploy",
    title: "Run",
    options: [{ optionId: "allow", name: "Allow", kind: "allow_once" }],
    cardMessageId: "om_card_1",
    sending: Promise.resolve(),
    resolvedLocally: false,
    closed: false,
    at: Date.now(),
  });
  tracker.bindCardMessage("om_card_1", "approval", "ap_1");
  const ev = cardActionOf({
    type: "card.action.trigger",
    operator_id: "ou_owner_1",
    message_id: "om_card_1",
    chat_id: "oc_chat_1",
    action_tag: "button",
    action_value: { a: "approval", id: "ap_1", opt: "allow" },
  })!;
  assert.equal(await tracker.settleInteractiveCardAction(ev), true);
  assert.equal(resolvedCount, 1);

  // Restarted tracker rehydrates `handledActionStore` and deduplicates replayed clicks.
  const restarted = new LarkInteractiveCardTracker({
    handledActionStore: { load: () => persisted, save: () => {} },
    resolveApproval: () => { resolvedCount += 1; return true; },
    answerInput: () => true,
    updateCard: async () => {},
  });
  assert.equal(await restarted.settleInteractiveCardAction(ev), true);
  assert.equal(resolvedCount, 1);
});

test("@loopx/lark verifies mention identities and runs the provider doctor", () => {
  const outboundText = '<at open_id="ou_rev_1">Alice</at> please check';
  assert.equal(
    larkReadbackMatchesOutbound({
      outboundText,
      message: {
        content: JSON.stringify({ text: "@_user_1 please check" }),
        mentions: [{ key: "@_user_1", open_id: "ou_rev_1", name: "Alice" }],
      },
    }),
    true,
  );
  assert.equal(
    larkReadbackMatchesOutbound({
      outboundText,
      message: {
        content: JSON.stringify({ text: "@_user_1 please check" }),
        mentions: [{ key: "@_user_1", open_id: "ou_impostor", name: "Alice" }],
      },
    }),
    false,
  );
  assert.equal(splitLarkOutboundText("a".repeat(1300), { limit: 700 }).length, 2);
  assert.equal(doctorLarkTsProvider().ok, true);
});

test("@loopx/lark Wave A Python-canonical modules cover scopes, markdown-post, cards, callbacks, contracts, explore & kanban", () => {
  assert.ok(recommendedBotScopeApplyUrl("cli_a1").includes("clientID=cli_a1"));
  assert.equal(normalizeLarkMarkdownEmphasis("**标题：**正文"), "**标题**：正文");
  assert.ok(larkMarkdownPostContent("**a：**b").includes("**a**：b"));
  assert.equal(sanitizeLarkMdText("<invoke>x</invoke> <at id=ou_1></at>"), "＜invoke＞x＜/invoke＞ <at id=ou_1></at>");
  assert.equal(buildLarkMarkdownReplyCard({ markdown: "hello" }).header !== undefined, true);
  const preset = renderPresetCardTemplate("approval_escalation_alert", {
    title: "Gate",
    blocker: "Waiting",
    requested_action: "Approve",
  });
  assert.equal((preset.header as Record<string, unknown>).template, "red");
  assert.equal(parseCallbackTimestamp("1700000000000", "op"), "2023-11-14T22:13:20Z");
  assert.equal(parseCallbackTimestamp("1700000000123", "op"), "2023-11-14T22:13:20.123000Z");
  assert.equal(parseCallbackTimestamp("1700000000123001", "op"), "2023-11-14T22:13:20.123001Z");
  const binding = {
    goal_id: "goal-1",
    provider: "lark",
    enabled: true,
    channel: { chat_id: "oc_123" },
    identity: {
      mode: "project_bot",
      sender_identity: "bot",
      sender_profile: "bot_alpha",
      bot_app_id: "cli_123",
      bot_display_name: "Alpha",
    },
  };
  assert.equal(validateGoalChannelBindingRoute("goal-1", binding).chat_id, "oc_123");
  for (const bot_app_id of ["cli_", "prefix_cli_123", "cli_123/path"]) {
    assert.throws(() => recommendedBotScopeApplyUrl(bot_app_id), /app id/);
    assert.throws(() => validateGoalChannelBindingRoute("goal-1", {
      ...binding, identity: { ...binding.identity, bot_app_id },
    }), /identity/);
  }
  assert.throws(() => validateGoalChannelBindingRoute("goal-1", {
    ...binding, channel: { chat_id: "prefix_oc_123" },
  }), /identity/);
  assert.equal(exploreBoardStyle("semantic_lane_columns").input_format, "svg");
  assert.equal(
    sourceProjectionCoverageGuard({ local: {}, projection: { nodes: [], edges: [], findings: [] }, goalId: "g1" }).status,
    "no_registered_baseline",
  );
  assert.equal(compactLarkKanbanSyncReceipt({ ok: true, records: [], commands: [] }).detail_level, "compact");
  assert.equal(resolveLarkCliExecutable({ explicit: "/nonexistent/lark-cli", probeVersion: false }).available, false);
});

test("reply titles, bodies and suffixes use Unicode code points without splitting an emoji", () => {
  for (const delta of [-1, 0, 1]) {
    for (const [budget, suffix] of [[72, "..."], [3600, "\n\n...truncated."]] as const) {
      const keep = budget - suffix.length;
      const text = "字".repeat(keep + delta) + "🚀" + "z".repeat(24);
      const expected = [...text].slice(0, keep).join("") + suffix;
      assert.equal(budget === 72 ? compactPlainText(text) : compactMarkdown(text), expected);
    }
  }
  assert.equal(compactPlainText("🚀".repeat(72)), "🚀".repeat(72));
  assert.equal(compactMarkdown("abcdef", 2, "x🚀!"), "🚀!");
  assert.equal(compactMarkdown("abcdef", 4, "🚀!"), "ab🚀!");
  const card = buildLarkMarkdownReplyCard({ title: "🚀".repeat(72), markdown: "🚀".repeat(3600) });
  assert.equal(cardByteLength(card), Buffer.byteLength(JSON.stringify(card), "utf8"));
  assert.ok(cardByteLength(card) < FEISHU_CARD_MAX_BYTES);
});

test("text parts use character budgets and rich posts use the actual request bytes", () => {
  assert.deepEqual(splitLarkOutboundText("🚀".repeat(1200)), ["🚀".repeat(1200)]);
  const first = "字".repeat(1189) + "🚀";
  assert.deepEqual(splitLarkOutboundText(first + "b".repeat(12)), ["(1/2) " + first, "(2/2) " + "b".repeat(12)]);
  const rows = "🚀\n".repeat(595);
  assert.deepEqual(splitLarkOutboundText(rows + first), ["(1/2) " + rows, "(2/2) " + first]);

  const post = "🚀".repeat(30);
  const part = "（1/2）\n\n" + "🚀".repeat(24);
  const bytes = postRequestBytes(part, {});
  assert.deepEqual(splitLarkMarkdownPosts(post, {}, bytes), [part, "（2/2）\n\n" + "🚀".repeat(6)]);
  const smaller = splitLarkMarkdownPosts(post, {}, bytes - 1);
  assert.deepEqual(smaller, ["（1/2）\n\n" + "🚀".repeat(23), "（2/2）\n\n" + "🚀".repeat(7)]);
});

test("post numbering reserves both counters when the total crosses ten", () => {
  // A one-digit estimate fits 32 bytes per part. Ten estimated parts
  // need two more header bytes, leaving 30 and requiring eleven parts.
  const limit = postRequestBytes("（1/2）\n\n" + "x".repeat(32), {});
  const parts = splitLarkMarkdownPosts("x".repeat(301), {}, limit);
  assert.deepEqual(parts, Array.from({ length: 11 }, (_, i) =>
    `（${i + 1}/11）\n\n` + "x".repeat(i === 10 ? 1 : 30)));
});

test("Kanban receipt and rendered diagnostics keep the last complete code point", () => {
  const prefix = "a".repeat(1799) + "🚀";
  for (const field of ["stderr", "stdout"]) {
    const receipt = compactLarkKanbanSyncReceipt({ records: [{ command: { ok: false, [field]: prefix + "extra" } }] });
    const [row] = receipt.records as Array<{ error: string }>;
    assert.equal(row.error, prefix);
  }
  const error = "b".repeat(218) + "🚀";
  const body = renderLarkKanbanMarkdown({ detail_level: "compact", records: [{ error: error + "extra" }] });
  assert.ok(body.endsWith(error + "..."));
});

test("routed inbox reserves replies and shares the remaining places by route", () => {
  // Chronological rank, joined route (null for configured), existing reply grant.
  const rows = [
    [8, null, false], [0, 1, false], [1, 1, false], [2, 1, false],
    [3, 1, true], [6, 2, false], [7, 3, false],
  ] as const;
  assert.deepEqual(selectRoutedInboxPage({ rows, limit: 1 }), [4]);
  assert.deepEqual(selectRoutedInboxPage({ rows, limit: 4 }), [1, 4, 5, 0]);
  assert.deepEqual(selectRoutedInboxPage({ rows, limit: 6 }), [1, 2, 4, 5, 6, 0]);
  assert.deepEqual(selectRoutedInboxPage({ rows: [
    [0, 1, false], [0, 1, false], [0, 2, false], [0, 3, true],
  ], limit: 4 }), [3, 0, 2, 1]);
});

test("joined guidance cannot lift a read-only veto or invent a speak grant", () => {
  const page = projectRoutedInboxPage({ rows: [
    [0, 1, false, [true, true, true]], [1, 2, false, [false, false, true]],
    [2, 3, false, [false, true, false]], [3, null, true, null],
  ], limit: 4 });
  assert.deepEqual(page.map(([index, guidance]) => [index, guidance?.outbound_reply_allowed,
    guidance?.speak_request_allowed, guidance?.proactive_speak_request_allowed,
    guidance?.mention_speak_request_allowed]), [
    [0, false, false, false, false], [1, false, true, false, true],
    [2, false, true, true, false], [3, undefined, undefined, undefined, undefined],
  ]);
});

test("routed urgency keeps healthy observations visible without granting a wakeup for unreadable chats", () => {
  const route = {
    enabled: true, thread_complete: true, pending_count: 1, reply_allowed: false, reply_due: true,
    oldest_pending_at: "2026-01-02T00:00:00+00:00", oldest_pending_age_seconds: 0,
    direct_question_count: 0, direct_mention_count: 1, reply_to_bot_count: 0, attention_required_count: 1,
    material_review_count: 0, material_attachment_count: 0, material_review_due: false, material_review_drain_limit: 1,
  };
  const joined = { count: 3, observed: 2, pending: 0, withPending: 0, authorizedPending: true,
    enabled: true, thread_complete: true };
  const args = { configured: [route], joined, deferMaterial: false };
  const partial = projectRoutedInboxUrgency(args);
  assert.equal(partial.enabled, true);
  assert.equal(partial.thread_complete, false);
  assert.equal(partial.reply_due, false);
  assert.equal(partial.oldest_pending_age_seconds, 0);
  assert.equal(projectRoutedInboxUrgency({ ...args, configured: [{ ...route, reply_allowed: true }] }).reply_due, true);
  const older = "2026-01-01T00:00:00+00:00";
  const recovered = projectRoutedInboxUrgency({ ...args, joined: {
    ...joined, observed: 3, pending: 4, withPending: 2, oldest_pending_at: older, oldest_pending_age_seconds: 86400,
  } });
  assert.equal(recovered.thread_complete, true);
  assert.equal(recovered.reply_due, true);
  assert.equal(recovered.pending_count, 5);
  assert.equal(recovered.routes_with_pending_count, 3);
  assert.equal(recovered.oldest_pending_at, older);
  assert.equal(recovered.oldest_pending_age_seconds, 86400);
  assert.equal(recovered.material_review_due, false);
});

test("joined activity never schedules material review or changes the configured page limit", () => {
  const quiet = {
    pending_count: 2, direct_question_count: 1, direct_mention_count: 0, reply_to_bot_count: 1,
    attention_required_count: 2, material_review_count: 0, material_attachment_count: 0,
    material_review_due: false, material_review_drain_limit: 1,
  };
  const active = { ...quiet, pending_count: 4, material_review_count: 2, material_attachment_count: 3,
    material_review_due: true, material_review_drain_limit: 7 };
  const args = { configured: [quiet, active, { ...active, material_review_drain_limit: 8 }],
    joinedPending: 50000, deferMaterial: false };
  assert.deepEqual(routedInboxCounts(args), {
    pending_count: 50010, direct_question_count: 3, direct_mention_count: 0, reply_to_bot_count: 3,
    attention_required_count: 6, material_review_count: 4, material_attachment_count: 6,
    material_review_due: true, material_review_drain_limit: 7,
  });
  const deferred = routedInboxCounts({ ...args, deferMaterial: true });
  assert.equal(deferred.material_review_due, false);
  assert.equal(deferred.material_review_drain_limit, 7);
  const onlyQuiet = routedInboxCounts({ ...args, configured: [quiet] });
  assert.equal(onlyQuiet.material_review_due, false);
  assert.equal(onlyQuiet.material_review_drain_limit, 20);
});

test("material recovery distinguishes pending work, partial evidence and verified final answers", () => {
  const read = (rows: Parameters<typeof materialReviewReceipts>[0]["rows"], verified = true) =>
    materialReviewReceipts({ rows, ack_routes_verified: verified });
  const ambiguous = read([["pending", false, "sent_verified", false, true]], false);
  assert.equal(ambiguous.recovery_available, false);
  assert.equal(read([["pending", false, "pending", false, false]], false).recovery_available, false);
  assert.equal(read([["committed", true, null, false, false]], false).verification.ok, true);
  assert.equal(read([["pending", false, "pending", false, false]]).recovery_available, true);
  for (const status of ["readback_unavailable", "source_changed", "not_captured", null]) {
    assert.equal(read([["pending", false, status, false, false]]).recovery_available, false);
    assert.equal(read([[status, false, "pending", false, false]]).recovery_available, false);
  }
  for (const flag of [false, null, undefined, 1, "true"] as unknown as boolean[]) {
    const result = read([["pending", false, "sent_verified", true, flag]]);
    assert.equal(result.verification.ok, false);
    assert.equal(result.recovery_available, false);
    assert.deepEqual(result.receipts, [null]);
  }
  const mixed = read([
    ["committed", false, "sent_verified", true, false],
    ["pending", false, "sent_verified", false, true],
    ["pending", false, "sent_verified", true, true],
    ["pending", false, "pending", true, false],
  ]);
  assert.equal(mixed.recovery_available, false);
  assert.equal(mixed.verification.settled_count, 1);
  assert.deepEqual(mixed.receipts, [
    { receipt_kind: "material_review", acknowledged: false },
    { receipt_kind: "reply", acknowledged: false },
    { receipt_kind: "reply", acknowledged: true },
    null,
  ]);
});

test("managed answers recover verified posts without repeating them", () => {
  const rows: Parameters<typeof planManagedAnswers>[0]["rows"] = [
    ["pending", false, false, false], ["pending", true, false, true], ["sent_verified", false, true, true],
    ["sent_verified", true, true, false], ["sent_verified", false, false, true], [null, null, false, false],
    ["readback_unavailable", false, false, true], ["pending", null, false, false], ["pending", false, false, true],
  ];
  for (const hasAnswer of [false, true]) {
    assert.deepEqual(planManagedAnswers({rows, hasAnswer}), [
      hasAnswer ? "send" : "answer_empty", "already_processed", "delivered", "already_processed",
      null, null, null, null, hasAnswer ? "recover" : null,
    ]);
  }
});

test("an idle timeout needs an unanswered attempt, including during reaction cleanup", () => {
  type Attempt = Parameters<typeof selectIdleMentionRetries>[0]["rows"][number];
  const clear: Attempt = ["timed_out", true, "failed_cleaned", null, false, false, false, true, "pending", false];
  const cleanup: Attempt = ["timed_out", true, "cleanup_pending", "failed_cleaned", false, false, false, true, "pending", false];
  const blocked: Attempt[] = [
    ["failed", true, "failed_cleaned", null, false, false, false, true, "pending", false],
    ["timed_out", false, "failed_cleaned", null, false, false, false, true, "pending", false],
    ["timed_out", true, "cleanup_pending", "delivered", false, false, false, true, "pending", false],
    ["timed_out", true, "cleanup_pending", null, false, false, false, true, "pending", false],
    ["timed_out", true, "pending", null, false, true, false, true, "pending", false],
    ["timed_out", true, "pending", null, false, false, true, true, "pending", false],
    ["timed_out", true, "pending", null, false, false, false, false, "pending", false],
    ["timed_out", true, "pending", null, false, false, false, true, "sent_verified", false],
    ["timed_out", true, "pending", null, false, false, false, true, "pending", true],
  ];
  assert.deepEqual(selectIdleMentionRetries({ rows: [clear, cleanup, ...blocked] }),
    [true, true, ...blocked.map(() => false)]);
});

test("managed mentions distinguish live steering, delayed replies and one-shot ambient grants", () => {
  const rows = [
    [true, false, true, true, false, false, true, false, 101, false], // provider mention
    [true, false, true, false, false, false, true, false, 101, false], // legacy text
    [true, false, false, false, true, true, true, false, 102, false], // verified reply
    [true, false, false, false, true, false, true, false, 102, false],
    [true, false, false, false, false, false, true, false, null, true], // approved ambient
    [true, true, true, true, false, false, true, false, 102, true], // context only
    [false, false, true, true, false, false, true, false, 102, true], // non-human
    [true, false, true, true, false, false, true, false, 100, false],
    [true, false, true, true, false, false, true, false, 103, false],
    [true, false, true, true, false, false, false, true, 102, false],
  ] as const;
  assert.deepEqual(selectManagedMentions({rows, live: null}),
    [true, true, true, false, true, false, false, true, true, true]);
  assert.deepEqual(selectManagedMentions({rows, live: [100, 102]}),
    [true, false, true, false, false, false, false, false, false, false]);
  assert.deepEqual(selectManagedMentions({rows, live: [102, 100]}), rows.map(() => false));
  const legacy = [[null, false, true, true, false, false, true, false, 101, false]] as const;
  assert.deepEqual(selectManagedMentions({rows: legacy, live: null}), [true]);
  assert.deepEqual(selectManagedMentions({rows: legacy, live: [100, 102]}), [false]);
});

test("a preceding paragraph cannot split the first list link", () => {
  const lead = "a".repeat(68) + "\n\n";
  const rows = Array.from({ length: 5 }, (_, i) => `- https://github.com/acme/widgets/pull/${i} merge ready\n`);
  const limit = postRequestBytes("（5/5）\n\n" + lead + "- https://github.com", {});
  const parts = splitLarkMarkdownPosts(lead + rows.join(""), {}, limit);
  assert.ok(parts[0].endsWith(lead));
  for (const row of rows) assert.equal(parts.filter(p => p.includes(row)).length, 1);
});

test("an oversized row can wrap without cutting a bare URL", () => {
  const link = "https://example.test/long/42";
  const text = "- " + "a".repeat(70) + " " + link + " " + "b".repeat(100);
  const limit = postRequestBytes("（3/3）\n\n" + "x".repeat(86), {});
  const parts = splitLarkMarkdownPosts(text, {}, limit);
  assert.equal(parts.filter(p => p.includes(link)).length, 1);
  assert.equal(parts.map(p => p.split("\n").slice(2).join("\n")).join(""), text);
});

test("oversized lists preserve complete links and recover prior byte boundaries", () => {
  const rows = Array.from({ length: 212 }, (_, i) =>
    `- https://github.com/acme/widgets/pull/${i + 1} ${"检".repeat(100)}`);
  const text = rows.join("\n");
  const parts = splitLarkMarkdownPosts(text, {});
  const input = { text, template: {}, count: parts.length, sent: 1, positions: ["0"],
    cursor: false, matches: false, completed: false, attempted: true, direct: false, resume: true };
  assert.deepEqual(parts.flatMap(part => part.split("\n").slice(2).filter(Boolean)), rows);
  assert.deepEqual(planMarkdownRecovery(input)?.parts, parts);
  const prior = planMarkdownRecovery({ ...input, count: 3, legacySplit: true });
  assert.equal(prior?.verify, 1);
  assert.deepEqual(prior?.parts.map(part => part.length), [12407, 12463, 5570]);
});

test("markdown recovery validates one contiguous prefix before any provider reads", () => {
  const text = "测".repeat(20000);
  // 60,000 UTF-8 bytes plus the envelopes require a third post.
  const count = 3;
  const input = { text, template: {}, count, sent: 0, positions: ["0"], started: 0, cursor: true,
    matches: true, completed: false, attempted: true, direct: false, resume: true };
  const resume = planMarkdownRecovery(input);
  assert.equal(resume?.verify, 0);
  assert.equal(resume?.action, "resume");
  const readOnly = planMarkdownRecovery({ ...input, resume: false });
  assert.equal(readOnly?.verify, 1);
  assert.equal(readOnly?.action, "pending");
  for (const bad of [{ sent: 2 }, { count: count + 1 }, { positions: ["1"] }, { started: 1 },
    { matches: false }, { completed: true }, { cursor: false }, { positions: ["0", "0"], sent: 1 }]) {
    assert.equal(planMarkdownRecovery({ ...input, ...bad }), null);
  }
});
