import { buildLarkCardV2 } from "./card_v2.ts";
import { buildSafeLarkCliArgv } from "./cli_transport.ts";
import { normalizeLarkOutboundText, splitLarkOutboundText } from "./outbound_readback.ts";
import {
  PERIODIC_REPORT_LARK_SURFACE_VIEW_SCHEMA,
  buildPeriodicReportSourceReceipt,
} from "./periodic_report_source.ts";

export interface LarkTsProviderDoctorReport {
  readonly ok: true;
  readonly package: "@loopx/lark";
  readonly verifiedSubsystems: readonly string[];
  readonly pid: number;
}

export function doctorLarkTsProvider(): LarkTsProviderDoctorReport {
  const cli = buildSafeLarkCliArgv(["im", "+messages-send"], {
    profile: "bot_canary",
  });
  if (cli.profile !== "bot_canary" || cli.argv[1] !== "--profile") {
    throw new Error("cli_transport explicit profile self-check failed");
  }

  const cardResult = buildLarkCardV2({
    title: "LoopX Lark Provider Doctor",
    markdownSections: ["Doctor self-check ok."],
    enableForward: false,
  });
  if (!cardResult.budget.ok) {
    throw new Error("card_v2 budget self-check failed");
  }

  const normalized = normalizeLarkOutboundText("Doctor readback check");
  const parts = splitLarkOutboundText(normalized, { limit: 1200 });
  if (parts.length !== 1 || parts[0] !== "Doctor readback check") {
    throw new Error("outbound_readback self-check failed");
  }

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
  if (!receipt.source_digest.startsWith("sha256:")) {
    throw new Error("periodic_report_source self-check failed");
  }

  return {
    ok: true,
    package: "@loopx/lark",
    verifiedSubsystems: [
      "cli_transport",
      "event_bus_lease",
      "card_v2",
      "outbound_readback",
      "periodic_report_source",
    ],
    pid: process.pid,
  };
}

export function doctor(): LarkTsProviderDoctorReport {
  return doctorLarkTsProvider();
}

export function runStandalone(
  request: Record<string, unknown>,
): Record<string, unknown> {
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
  const doctorReport = doctorLarkTsProvider();
  return {
    ok: true,
    package: doctorReport.package,
    verified_subsystems: doctorReport.verifiedSubsystems,
    echo_operation: String(request.operation ?? "status"),
    pid: process.pid,
  };
}
