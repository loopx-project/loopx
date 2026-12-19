import assert from "node:assert/strict";
import { mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  FEISHU_CARD_MAX_BYTES, LARK_FORBIDDEN_CREDENTIAL_FLAGS, LARK_IDENTITY_SUCCESS_TTL_MS, LarkCliTransport, LarkInteractiveCardTracker,
  acquireBotEventBusLease, botAppConsumerLockKey, buildApprovalCard, buildInputCard, buildSafeLarkCliArgv,
  cardActionOf, classifyLarkCliError, clipMarkdownSafe, detectBotEventBusConflict, doctorLarkTsProvider,
  findForbiddenLarkCredentialFlag, fitsFeishuCardBudget, larkReadbackMatchesOutbound, makeCard,
  maskFeishuEmails, maskFeishuSecrets, mdElement, readVerifiedReplyReceipt, recordVerifiedReplyReceipt,
  releaseBotEventBusLease, renewBotEventBusLease, splitLarkOutboundText,
} from "../../packages/loopx-lark/src/index.ts";

const FAKE_VALUE = "zz9y8x7w6v5u4t3s";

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
    writeFileSync(join(dir, `${pyKey}.lock`), JSON.stringify({ pid: 4242, acquired_at: "2026-12-19T00:00:00Z" }), "utf-8");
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

test("@loopx/lark outbound-readback verifies mention identities, 0600 receipts, and provider doctor", () => {
  const dir = mkdtempSync(join(tmpdir(), "loopx-lark-receipt-"));
  try {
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

    const digest = `sha256:${"a".repeat(64)}`;
    assert.equal(
      recordVerifiedReplyReceipt({
        inboxDir: dir,
        messageId: "om_src_1",
        eventId: "evt_1",
        providerReceipt: digest,
        replyMessageId: "om_reply_1",
      }),
      true,
    );
    if (process.platform !== "win32") {
      assert.equal(statSync(join(dir, "replies", "receipts.json")).mode & 0o777, 0o600);
    }
    assert.equal(readVerifiedReplyReceipt({ inboxDir: dir, messageId: "om_src_1", expectedEventId: "evt_1" }).verified, true);
    assert.equal(doctorLarkTsProvider().ok, true);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
