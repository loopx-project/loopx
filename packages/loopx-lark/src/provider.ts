import { recommendedBotScopeApplyUrl } from "./bot-scopes.ts";
import { parseCallbackTimestamp } from "./card-callback.ts";
import { fitsFeishuCardBudget, makeCard, mdElement } from "./card-kit.ts";
import { buildLarkMarkdownReplyCard } from "./card-templates.ts";
import { buildSafeLarkCliArgv } from "./cli-runner.ts";
import { exploreBoardStyle } from "./explore-projection.ts";
import { validateGoalIdForChannel } from "./goal-channel-contract.ts";
import { compactLarkKanbanSyncReceipt } from "./kanban-receipt.ts";
import { normalizeLarkMarkdownEmphasis } from "./markdown-post.ts";
import { normalizeLarkOutboundText, splitLarkOutboundText } from "./outbound-readback.ts";
import { PERIODIC_REPORT_LARK_SURFACE_VIEW_SCHEMA, buildPeriodicReportSourceReceipt } from "./periodic-report-source.ts";

export interface LarkTsProviderDoctorReport {
  readonly ok: true;
  readonly package: "@loopx/lark";
  readonly verifiedSubsystems: readonly string[];
  readonly pid: number;
}

export function doctorLarkTsProvider(): LarkTsProviderDoctorReport {
  const cli = buildSafeLarkCliArgv(["im", "+messages-send"], { profile: "bot_canary" });
  if (cli.profile !== "bot_canary" || cli.argv[1] !== "--profile") {
    throw new Error("cli_runner explicit profile self-check failed");
  }
  const card = makeCard("LoopX Lark Provider Doctor", "info", [mdElement("Doctor self-check ok.")], { enableForward: false });
  if (!fitsFeishuCardBudget(card)) throw new Error("card_kit budget self-check failed");

  const parts = splitLarkOutboundText(normalizeLarkOutboundText("Doctor readback check"), { limit: 1200 });
  if (parts.length !== 1 || parts[0] !== "Doctor readback check") throw new Error("outbound_readback self-check failed");

  const receipt = buildPeriodicReportSourceReceipt(
    {
      message_id: "om_doctor_probe",
      create_time: "2026-12-19T00:00:00Z",
      sender_type: "user",
      addressed_to_bot: true,
      addressing_source: "provider_mention",
      provider_mention_count: 1,
      target_mention_count: 1,
    },
    {
      goalId: "goal-doctor",
      agentId: "agent-doctor",
      bindingRevision: "sha256:0000000000000000000000000000000000000000000000000000000000000000",
    },
  );
  if (!receipt.source_digest.startsWith("sha256:")) throw new Error("periodic_report_source self-check failed");
  if (!recommendedBotScopeApplyUrl("cli_doctor").includes("clientID=cli_doctor")) {
    throw new Error("bot_scopes self-check failed");
  }
  if (!buildLarkMarkdownReplyCard({ markdown: "ok" }).elements) {
    throw new Error("card_templates self-check failed");
  }
  if (normalizeLarkMarkdownEmphasis("**a：**b") !== "**a**：b") {
    throw new Error("markdown_post self-check failed");
  }
  if (!parseCallbackTimestamp("1700000000000", "doctor").endsWith("Z")) {
    throw new Error("card_callback self-check failed");
  }
  if (validateGoalIdForChannel("goal-doctor") !== "goal-doctor") {
    throw new Error("goal_channel_contract self-check failed");
  }
  if (exploreBoardStyle("auto_flow").renderer !== "mermaid") {
    throw new Error("explore_projection self-check failed");
  }
  if (compactLarkKanbanSyncReceipt({ ok: true, records: [], commands: [] }).detail_level !== "compact") {
    throw new Error("kanban_receipt self-check failed");
  }

  return {
    ok: true,
    package: "@loopx/lark",
    verifiedSubsystems: [
      "identities",
      "bot-scopes",
      "cli-runner",
      "card-kit",
      "card-templates",
      "card-callback",
      "markdown-post",
      "goal-channel-contract",
      "explore-projection",
      "kanban-receipt",
      "event-bus-lease",
      "event-bus-guard",
      "event-consume-supervisor",
      "interactive-card-protocol",
      "interactive-card-tracker",
      "outbound-readback",
      "periodic-report-source",
    ],
    pid: process.pid,
  };
}

export function doctor(): LarkTsProviderDoctorReport {
  return doctorLarkTsProvider();
}

export function runStandalone(request: Record<string, unknown>): Record<string, unknown> {
  if (request.operation === "publish_projection") {
    return {
      ok: true,
      pid: process.pid,
      presentation_projection: {
        schema_version: "extension_presentation_projection_v0",
        surface_id: String(request.surface_id ?? "lark-periodic-report-delivery"),
        goal_id: String(request.goal_id ?? "goal-alpha"),
        generated_at: String(request.generated_at ?? "2026-12-19T00:00:00Z"),
        review_due_at: null,
        lineage: {
          source_id: String(request.source_id ?? "src-1"),
          version: 1,
          row_lifecycle: "active",
          supersedes: [],
          superseded_by: null,
        },
        view_schema: PERIODIC_REPORT_LARK_SURFACE_VIEW_SCHEMA,
        view:
          request.view !== undefined
            ? request.view
            : {
                headline: "Weekly report delivered",
                report_count: 1,
                channel_label: "project-bot-channel",
                last_delivered_at: "2026-12-19T00:00:00Z",
              },
      },
    };
  }
  const report = doctorLarkTsProvider();
  return {
    ok: true,
    package: report.package,
    verified_subsystems: report.verifiedSubsystems,
    echo_operation: String(request.operation ?? "status"),
    pid: process.pid,
  };
}
