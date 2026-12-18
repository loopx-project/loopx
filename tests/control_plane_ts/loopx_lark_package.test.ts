import assert from "node:assert/strict";
import { mkdtempSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";

import {
  LARK_CARD_V2_MAX_BYTES,
  LARK_CARD_V2_MAX_ELEMENTS,
  LARK_FORBIDDEN_CREDENTIAL_FLAGS,
  LarkOutboundTextError,
  acquireBotEventBusLease,
  buildLarkCardV2,
  buildPeriodicReportSourceReceipt,
  buildSafeLarkCliArgv,
  doctorLarkTsProvider,
  evaluatePeriodicReportSettlementPrecheck,
  extractLarkCommandError,
  inspectBotEventBusLease,
  larkProviderPreviewMatchesOutbound,
  larkReadbackMatchesOutbound,
  normalizeLarkOutboundText,
  presentLarkConversationText,
  readVerifiedReplyReceipt,
  recordVerifiedReplyReceipt,
  redactEmailsLinear,
  releaseBotEventBusLease,
  renewBotEventBusLease,
  runSafeLarkCli,
  splitLarkOutboundText,
  splitMarkdownCodeFenceSafe,
  validateLarkCardV2Budget,
  validateLarkPeriodicReportSurfaceView,
} from "../../packages/loopx-lark/src/index.ts";

test("cli_transport enforces explicit safe --profile and blocks all 11 credential flags", async () => {
  assert.throws(
    () => buildSafeLarkCliArgv(["im", "+messages-send"]),
    /requires an explicit --profile/,
  );
  assert.throws(
    () => buildSafeLarkCliArgv(["im", "+messages-send"], { profile: "../unsafe" }),
    /explicit safe lark-cli profile/,
  );

  for (const forbiddenFlag of LARK_FORBIDDEN_CREDENTIAL_FLAGS) {
    assert.throws(
      () =>
        buildSafeLarkCliArgv([forbiddenFlag, "placeholder"], {
          profile: "bot_project",
        }),
      /never accepts inline credentials/,
    );
    assert.throws(
      () =>
        buildSafeLarkCliArgv([`${forbiddenFlag.toUpperCase()}=placeholder`], {
          profile: "bot_project",
        }),
      /never accepts inline credentials/,
    );
  }

  const preview = await runSafeLarkCli(["im", "+messages-send", "--chat-id", "oc_demo"], {
    profile: "bot_project",
    execute: false,
  });
  assert.equal(preview.executed, false);
  assert.equal(preview.ok, true);
  assert.equal(preview.profile, "bot_project");
  assert.deepEqual(preview.argv.slice(0, 3), ["lark-cli", "--profile", "bot_project"]);

  const failed = await runSafeLarkCli(["im", "+messages-send"], {
    profile: "bot_project",
    execute: true,
    runner: async () => ({
      returncode: 0,
      stdout: JSON.stringify({ code: 99991663, msg: "bot not in chat" }),
      stderr: "",
    }),
  });
  assert.equal(failed.ok, false);
  assert.equal(extractLarkCommandError(failed), "bot not in chat");
});

test("event_bus_lease prevents cross-stack bot_app_id WebSocket collisions and reclaims dead or expired holders", () => {
  const leaseDir = mkdtempSync(join(tmpdir(), "loopx-lark-lease-"));
  try {
    const alivePids = new Set<number>([1001, 2002]);
    const isAlive = (pid: number): boolean => alivePids.has(pid);

    const first = acquireBotEventBusLease({
      leaseDir,
      botAppId: "cli_a1b2c3d4e5",
      profile: "bot_alpha",
      ownerStack: "loopx-core",
      holderId: "collector-alpha",
      pid: 1001,
      host: "host-a",
      ttlMs: 30_000,
      nowMs: 1_000_000,
      isProcessAlive: isAlive,
    });
    assert.equal(first.ok, true);
    assert.equal(first.status, "acquired");
    assert.ok(first.lease);

    const leaseFileStat = statSync(join(leaseDir, "cli_a1b2c3d4e5.lease.json"));
    if (process.platform !== "win32") {
      assert.equal(leaseFileStat.mode & 0o777, 0o600);
    }

    const busy = acquireBotEventBusLease({
      leaseDir,
      botAppId: "cli_a1b2c3d4e5",
      profile: "bot_alpha",
      ownerStack: "workbench-daemon",
      holderId: "native-bot-worker",
      pid: 2002,
      host: "host-a",
      ttlMs: 30_000,
      nowMs: 1_005_000,
      isProcessAlive: isAlive,
    });
    assert.equal(busy.ok, false);
    assert.equal(busy.status, "busy_elsewhere");
    assert.equal(busy.conflict_reason, "bot_app_busy_elsewhere");
    assert.equal(busy.blocking_owner?.owner_stack, "loopx-core");

    const renewed = renewBotEventBusLease({
      leaseDir,
      botAppId: "cli_a1b2c3d4e5",
      leaseToken: first.lease.lease_token,
      ttlMs: 30_000,
      nowMs: 1_010_000,
    });
    assert.equal(renewed.ok, true);
    assert.equal(renewed.status, "renewed");

    // Simulate process 1001 dying on the same host: Workbench daemon reclaims immediately.
    alivePids.delete(1001);
    const reclaimed = acquireBotEventBusLease({
      leaseDir,
      botAppId: "cli_a1b2c3d4e5",
      profile: "bot_alpha",
      ownerStack: "workbench-daemon",
      holderId: "native-bot-worker",
      pid: 2002,
      host: "host-a",
      ttlMs: 10_000,
      nowMs: 1_012_000,
      isProcessAlive: isAlive,
    });
    assert.equal(reclaimed.ok, true);
    assert.equal(reclaimed.status, "acquired");
    assert.ok(reclaimed.lease);

    const released = releaseBotEventBusLease({
      leaseDir,
      botAppId: "cli_a1b2c3d4e5",
      leaseToken: reclaimed.lease.lease_token,
      nowMs: 1_015_000,
    });
    assert.equal(released.ok, true);
    assert.equal(released.status, "released");
    assert.equal(
      inspectBotEventBusLease({ leaseDir, botAppId: "cli_a1b2c3d4e5" }).active,
      false,
    );
  } finally {
    rmSync(leaseDir, { recursive: true, force: true });
  }
});

test("card_v2 enforces 28KB + 200-element budget, splits fenced code cleanly, and redacts emails in O(n)", () => {
  const adversarial = `${"a".repeat(5000)}@${"b".repeat(5000)} contact reviewer.one@example.org.`;
  const redacted = redactEmailsLinear(adversarial);
  assert.ok(redacted.endsWith("contact [redacted-email]."));
  assert.ok(!redacted.includes("reviewer.one@example.org"));

  const fenced = [
    "Intro line",
    "```ts",
    ...Array.from({ length: 30 }, (_, i) => `const row_${i} = ${i};`),
    "```",
    "Outro line",
  ].join("\n");
  const chunks = splitMarkdownCodeFenceSafe(fenced, 160);
  assert.ok(chunks.length > 2);
  for (const chunk of chunks) {
    const fenceMarkers = chunk.match(/^```/gm) ?? [];
    assert.equal(
      fenceMarkers.length % 2,
      0,
      `unbalanced fenced code block in chunk:\n${chunk}`,
    );
  }

  const built = buildLarkCardV2({
    title: "Gate Confirmation",
    subtitle: "Owner contact owner@example.com",
    markdownSections: ["Please confirm action for ops@example.com."],
    enableForward: false,
    redactEmails: true,
    actions: [{ text: "Approve", type: "primary", value: { action: "approve" } }],
  });
  assert.equal(built.card.schema, "2.0");
  assert.equal(built.card.config.enable_forward, false);
  assert.equal(built.budget.ok, true);
  assert.ok(built.budget.byteLength <= LARK_CARD_V2_MAX_BYTES);
  assert.ok(built.budget.elementCount <= LARK_CARD_V2_MAX_ELEMENTS);
  assert.ok(built.budget.contentSha256.startsWith("sha256:"));
  assert.ok(!JSON.stringify(built.card).includes("example.com"));

  const tooManyElements = {
    schema: "2.0",
    body: {
      elements: Array.from({ length: 205 }, () => ({ tag: "hr" })),
    },
  };
  const rejected = validateLarkCardV2Budget(tooManyElements);
  assert.equal(rejected.ok, false);
  assert.ok(rejected.violations.some((item) => item.includes("200-element")));
});

test("outbound_readback validates mentions, splits losslessly, matches readback, and writes idempotent receipts", () => {
  assert.throws(
    () => normalizeLarkOutboundText("bad\\nnewline"),
    LarkOutboundTextError,
  );
  assert.throws(
    () => normalizeLarkOutboundText("hello @alice please check"),
    LarkOutboundTextError,
  );
  assert.equal(
    presentLarkConversationText("hello @alice\\nnext line"),
    "hello ＠alice\nnext line",
  );

  const longBody = Array.from({ length: 20 }, (_, i) => `Line ${i}: ${"word ".repeat(20)}\n`).join("");
  const parts = splitLarkOutboundText(longBody, { limit: 240 });
  assert.ok(parts.length > 1);
  assert.ok(parts.every((part) => part.length <= 240));

  const outbound = '<at open_id="ou_reviewer1">Reviewer One</at> please review PR';
  assert.equal(
    larkProviderPreviewMatchesOutbound({
      outboundText: outbound,
      payload: { data: { api: [{ body: { content: JSON.stringify({ text: outbound }) } }] } },
    }),
    true,
  );
  assert.equal(
    larkReadbackMatchesOutbound({
      outboundText: outbound,
      message: {
        content: JSON.stringify({ text: "@_user_1 please review PR" }),
        mentions: [{ key: "@_user_1", id: { open_id: "ou_reviewer1" }, name: "Reviewer One" }],
      },
    }),
    true,
  );
  assert.equal(
    larkReadbackMatchesOutbound({
      outboundText: outbound,
      message: {
        content: JSON.stringify({ text: "@_user_1 please review PR" }),
        mentions: [{ key: "@_user_1", id: { open_id: "ou_other" }, name: "Reviewer One" }],
      },
    }),
    false,
  );

  const inboxDir = mkdtempSync(join(tmpdir(), "loopx-lark-inbox-"));
  try {
    const digest = `sha256:${"a".repeat(32)}`;
    const firstWrite = recordVerifiedReplyReceipt({
      inboxDir,
      messageId: "om_src_msg_1",
      eventId: "evt_001",
      providerReceipt: digest,
      replyMessageId: "om_reply_1",
    });
    assert.equal(firstWrite, true);

    const duplicateWrite = recordVerifiedReplyReceipt({
      inboxDir,
      messageId: "om_src_msg_1",
      eventId: "evt_001",
      providerReceipt: digest,
      replyMessageId: "om_reply_1",
    });
    assert.equal(duplicateWrite, false);

    const readback = readVerifiedReplyReceipt({
      inboxDir,
      messageId: "om_src_msg_1",
      expectedEventId: "evt_001",
    });
    assert.equal(readback.verified, true);
    assert.equal(readback.receipt?.message_ref, "om_reply_1");
  } finally {
    rmSync(inboxDir, { recursive: true, force: true });
  }
});

test("periodic_report_source and provider doctor validate receipts, drift, views, and subsystems", () => {
  const inboxDir = mkdtempSync(join(tmpdir(), "loopx-lark-pr-"));
  try {
    const event = {
      message_id: "om_report_req_1",
      create_time: "2026-09-06T05:00:00Z",
      sender_type: "user",
      addressed_to_bot: true,
      addressing_source: "provider_mention",
      provider_mention_count: 1,
      target_mention_count: 1,
    };
    writeFileSync(join(inboxDir, "om_report_req_1.json"), JSON.stringify(event), "utf-8");

    const receipt = buildPeriodicReportSourceReceipt(event, {
      goalId: "goal-alpha",
      agentId: "agent-alpha",
      bindingRevision: `sha256:${"b".repeat(64)}`,
    });
    assert.equal(receipt.source_ref, "om_report_req_1");
    assert.equal(receipt.raw_content_returned, false);

    const drifted = evaluatePeriodicReportSettlementPrecheck({
      goalId: "goal-alpha",
      agentId: "agent-alpha",
      bindingRevision: `sha256:${"c".repeat(64)}`,
      sourceReceipt: receipt as unknown as Record<string, unknown>,
      event,
    });
    assert.equal(drifted.ok, false);
    if (!drifted.ok) {
      assert.equal(drifted.failure.failure_code, "source_binding_drift");
    }

    const view = validateLarkPeriodicReportSurfaceView({
      headline: "Weekly summary delivered",
      report_count: 3,
      channel_label: "ops-channel",
      last_delivered_at: "2026-12-19T00:00:00Z",
    });
    assert.equal(view.report_count, 3);

    const doctorReport = doctorLarkTsProvider();
    assert.equal(doctorReport.ok, true);
    assert.equal(doctorReport.package, "@loopx/lark");
  } finally {
    rmSync(inboxDir, { recursive: true, force: true });
  }
});
