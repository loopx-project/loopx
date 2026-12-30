#!/usr/bin/env node
import {managedAgentSessionsScenario} from "./personal-workspace-browser/managed-agent-sessions.mjs";
import {reportDownloadScenario} from "./personal-workspace-browser/report-download.mjs";
import { fixtureHosted, selectScenarioShard } from "./personal-workspace-browser/shard.mjs";
import {completedHistoryIsolationScenario} from "./personal-workspace-browser/completed-history-isolation.mjs";
import {researchWorkerReadbackScenario} from "./personal-workspace-browser/research-worker-readback.mjs";
import {researchSourceRecoveryScenario} from "./personal-workspace-browser/research-source-recovery.ts";
import {researchTurnCostsScenario} from "./personal-workspace-browser/research-turn-costs.mjs";
import {researchToolContextScenario} from "./personal-workspace-browser/research-tool-context.mjs";
import { zcodeGoalScenario } from "./personal-workspace-browser/zcode-goal.mjs";
import {goalWorkspaceCreateScenario} from "./personal-workspace-browser/goal-workspace-create.mjs";
import {agentModelSelectionScenario} from "./personal-workspace-browser/agent-model-selection.mjs";
import {goalWorkspaceM2Scenario} from "./personal-workspace-browser/goal-workspace-m2.mjs";
import {goalWorkspaceSelectionScenario} from "./personal-workspace-browser/goal-workspace-selection.mjs";
import {sinceYouLookedScenario} from "./personal-workspace-browser/since-you-looked.mjs";
import {sinceYouLookedLiveScenario} from "./personal-workspace-browser/since-you-looked-live.mjs";
import {firstGoalHomeScenario} from "./personal-workspace-browser/first-goal-home.mjs";
import {firstGoalAgentUnavailableScenario} from "./personal-workspace-browser/first-goal-agent-unavailable.mjs";
import {runtimeReadinessScenario} from "./personal-workspace-browser/runtime-readiness.mjs";
import {runtimeReadinessLiveScenario} from "./personal-workspace-browser/runtime-readiness-live.mjs";
import {attentionNotificationsScenario} from "./personal-workspace-browser/attention-notifications.mjs";
import {attentionNotificationsLiveScenario} from "./personal-workspace-browser/attention-notifications-live.mjs";
import {firstGoalHomeLiveScenario} from "./personal-workspace-browser/first-goal-home-live.mjs";
import {goalSuggestionsScenario} from "./personal-workspace-browser/goal-suggestions.mjs";
import {goalSuggestionsLiveScenario} from "./personal-workspace-browser/goal-suggestions-live.mjs";
import { replanCadenceScenario } from "./personal-workspace-browser/replan-cadence.mjs";
import {nativeChildActivityScenario} from "./personal-workspace-browser/native-child-activity.mjs";
import {privateStewardScopeScenario} from "./personal-workspace-browser/private-steward-scope.mjs";
import {goalHierarchyScenario} from "./personal-workspace-browser/goal-hierarchy.mjs";
import {configurationBackupScenario} from "./personal-workspace-browser/configuration-backup.mjs";
import {attentionUserActionScenario} from "./personal-workspace-browser/attention-user-action.mjs";
import {prReviewAgentOrderScenario} from "./personal-workspace-browser/pr-review-agent-order.mjs";
import {conversationDocumentRequestScenario} from "./personal-workspace-browser/conversation-document-request.mjs";
import {conversationImageRequestScenario} from "./personal-workspace-browser/conversation-image-request.mjs";
import {externalEvidenceReadbackScenario} from "./personal-workspace-browser/external-evidence-readback.mjs";
import {exploreCompositionOwnerScenario} from "./personal-workspace-browser/explore-composition-owner.mjs";
// Isolated browser acceptance scenarios for the personal Agent workspace.

import { mkdir, readFile, writeFile } from "node:fs/promises";
import { realpathSync } from "node:fs";
import { createHash } from "node:crypto";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

import {
  launchBrowser,
  loadPlaywright,
  waitForHttp,
} from "./dashboard-browser-smoke-support.mjs";
import { writeDashboardBrowserCoverage } from "./dashboard-browser-coverage.mjs";
import { conversationActivityScenario } from "./personal-workspace-browser/conversation-activity.mjs";
import { chatRecoveryScenario } from "./personal-workspace-browser/chat-recovery.mjs";
import { composerSessionAdmissionScenario } from "./personal-workspace-browser/composer-session-admission.mjs";
import { attachedHostFollowUpScenario } from "./personal-workspace-browser/attached-host-follow-up.mjs";
import { conversationReturnContinuityScenario } from "./personal-workspace-browser/conversation-return-continuity.mjs";
import { workspaceViewRecoveryScenario } from "./personal-workspace-browser/workspace-view-recovery.mjs";
import { conversationHistoryRecoveryScenario } from "./personal-workspace-browser/conversation-history-recovery.mjs";
import { executionChipScenario } from "./personal-workspace-browser/execution-chip.mjs";
import {
  collectCoverage,
  dashboardDir,
  outputDir,
  packaged,
  port,
  repoRoot,
  startServer,
} from "./personal-workspace-browser/fixture.mjs";
import { navigationSortingScenario } from "./personal-workspace-browser/navigation-sorting.mjs";
import { capabilityScopeScenario } from "./personal-workspace-browser/capability-scope.mjs";
import { performanceDiagnosisScenario } from "./personal-workspace-browser/performance-diagnosis.mjs";
import { blockedNoticeSettingsScenario } from "./personal-workspace-browser/blocked-notice-settings.mjs";
import { automationCadenceScenario } from "./personal-workspace-browser/automation-cadence.mjs";
import { turnStepsScenario } from "./personal-workspace-browser/turn-steps.mjs";
import { monitorReadbackScenario } from "./personal-workspace-browser/monitor-readback.mjs";
import { blockedReasonReadbackScenario } from "./personal-workspace-browser/blocked-reason-readback.mjs";
import { teamEvidenceScenario } from "./personal-workspace-browser/team-evidence.mjs";
import { taskInspectorReturnScenario } from "./personal-workspace-browser/task-inspector-return.mjs";
import { managedGoalResultsScenario } from "./personal-workspace-browser/managed-goal-results.mjs";
import { researchResultsScenario } from "./personal-workspace-browser/research-results.mjs";
import { researchHistoryScenario } from "./personal-workspace-browser/research-history.mjs";
import { researchRealBenchmarkScenario } from "./personal-workspace-browser/research-real-benchmark.mjs";
import { researchFindingReaderScenario } from "./personal-workspace-browser/research-finding-reader.mjs";
import { researchRecordSearchScenario } from "./personal-workspace-browser/research-record-search.mjs";
import { researchRouteReadingScenario } from "./personal-workspace-browser/research-route-reading.mjs";
import { researchDisplayLanguageScenario } from "./personal-workspace-browser/research-display-language.mjs";
import { researchMeasurementsScenario } from "./personal-workspace-browser/research-measurements.mjs";
import { researchNativeReadingScenario } from "./personal-workspace-browser/research-native-reading.mjs";
import { loopxModeScenario } from "./personal-workspace-browser/loopx-mode.mjs";
import { progressiveLoadingScenario } from "./personal-workspace-browser/progressive-loading.mjs";
import { stewardJourneyScenario } from "./personal-workspace-browser/steward-journey.mjs";
import { teamPlanScenario } from "./personal-workspace-browser/team-plan.mjs";
import { typedActionsScenario, proposalReadbackScopeScenario } from "./personal-workspace-browser/typed-actions.mjs";
import { goalDeletionScenario } from "./personal-workspace-browser/goal-deletion.mjs";
import { confirmedOperationsScenario } from "./personal-workspace-browser/confirmed-operations.mjs";
import { stewardModelSettingsScenario } from "./personal-workspace-browser/steward-model-settings.mjs";
import { workspaceLocaleScenario } from "./personal-workspace-browser/workspace-locale.mjs";
import { answerPresentationScenario } from "./personal-workspace-browser/answer-presentation.mjs";
import { newestDraftScenario } from "./personal-workspace-browser/newest-draft.mjs";

import { conversationInputScenario } from "./personal-workspace-browser/conversation-input.mjs";
import { goalActivityScenario } from "./personal-workspace-browser/goal-activity.mjs";
import { goalWorkMapScenario } from "./personal-workspace-browser/goal-work-map.mjs";
import { goalMastheadScenario } from "./personal-workspace-browser/goal-masthead.mjs";
import { goalShowcaseScenario } from "./personal-workspace-browser/goal-showcase.mjs";

import { stewardGroupTriggerScenario } from "./personal-workspace-browser/steward-group-trigger.mjs";

import { goalDraftScenario } from "./personal-workspace-browser/goal-draft.mjs";
import { goalDraftLiveScenario } from "./personal-workspace-browser/goal-draft-live.mjs";
import { larkCliMissingScenario } from "./personal-workspace-browser/lark-cli-missing.mjs";
import { executionServiceOfflineScenario } from "./personal-workspace-browser/execution-service-offline.mjs";

import { conversationStartupScenario } from "./personal-workspace-browser/conversation-startup.mjs";
import { chatTodoProposalScenario } from "./personal-workspace-browser/chat-todo-proposal.mjs";

const scenarioCatalog = [conversationStartupScenario,goalDraftScenario, capabilityScopeScenario, stewardGroupTriggerScenario, conversationInputScenario, goalActivityScenario, conversationActivityScenario, navigationSortingScenario, automationCadenceScenario, chatRecoveryScenario, composerSessionAdmissionScenario, attachedHostFollowUpScenario, conversationReturnContinuityScenario, conversationHistoryRecoveryScenario, answerPresentationScenario, loopxModeScenario, teamEvidenceScenario, managedGoalResultsScenario, typedActionsScenario, teamPlanScenario, stewardJourneyScenario, executionChipScenario, stewardModelSettingsScenario, progressiveLoadingScenario, workspaceLocaleScenario, newestDraftScenario, larkCliMissingScenario, executionServiceOfflineScenario, chatTodoProposalScenario];
scenarioCatalog.push(reportDownloadScenario);
scenarioCatalog.push(confirmedOperationsScenario);
scenarioCatalog.push(proposalReadbackScopeScenario);
scenarioCatalog.push(goalDeletionScenario);
scenarioCatalog.push(conversationImageRequestScenario);
scenarioCatalog.push(workspaceViewRecoveryScenario);
scenarioCatalog.push(monitorReadbackScenario);
scenarioCatalog.push(blockedReasonReadbackScenario);
scenarioCatalog.push(researchWorkerReadbackScenario);
scenarioCatalog.push(turnStepsScenario);
scenarioCatalog.push(goalWorkMapScenario);
scenarioCatalog.push(goalMastheadScenario);
scenarioCatalog.push(goalShowcaseScenario);
scenarioCatalog.push(performanceDiagnosisScenario);
scenarioCatalog.push(blockedNoticeSettingsScenario);
// Catalog order sets the round-robin shards. Put the longer research reads
// on shard 3, where the two fixture-hosted ones add no paired bundle work.
scenarioCatalog.push(fixtureHosted(researchRouteReadingScenario));
scenarioCatalog.push(privateStewardScopeScenario);
scenarioCatalog.push(goalHierarchyScenario);
scenarioCatalog.push(externalEvidenceReadbackScenario);
scenarioCatalog.push(configurationBackupScenario);
scenarioCatalog.push(exploreCompositionOwnerScenario);
scenarioCatalog.push(fixtureHosted(researchRealBenchmarkScenario));
scenarioCatalog.push(researchResultsScenario);
scenarioCatalog.push(attentionUserActionScenario);
scenarioCatalog.push(fixtureHosted(researchSourceRecoveryScenario));
scenarioCatalog.push(replanCadenceScenario);
scenarioCatalog.push(fixtureHosted(researchMeasurementsScenario));
scenarioCatalog.push(fixtureHosted(researchToolContextScenario), fixtureHosted(researchTurnCostsScenario));
scenarioCatalog.push(fixtureHosted(researchNativeReadingScenario));
scenarioCatalog.push(fixtureHosted(researchFindingReaderScenario));
scenarioCatalog.push(researchRecordSearchScenario);
scenarioCatalog.push(nativeChildActivityScenario);
scenarioCatalog.push(fixtureHosted(researchDisplayLanguageScenario));
scenarioCatalog.push(prReviewAgentOrderScenario);
scenarioCatalog.push(taskInspectorReturnScenario);
scenarioCatalog.push(researchHistoryScenario);
scenarioCatalog.push(zcodeGoalScenario);
scenarioCatalog.push(goalWorkspaceM2Scenario);
scenarioCatalog.push(goalWorkspaceCreateScenario);
scenarioCatalog.push(goalWorkspaceSelectionScenario);
scenarioCatalog.push(sinceYouLookedScenario);
scenarioCatalog.push(sinceYouLookedLiveScenario);
scenarioCatalog.push(firstGoalHomeScenario);
scenarioCatalog.push(firstGoalAgentUnavailableScenario);
scenarioCatalog.push(runtimeReadinessScenario);
scenarioCatalog.push(runtimeReadinessLiveScenario);
scenarioCatalog.push(attentionNotificationsScenario);
scenarioCatalog.push(attentionNotificationsLiveScenario);
scenarioCatalog.push(firstGoalHomeLiveScenario);
scenarioCatalog.push(goalDraftLiveScenario);
scenarioCatalog.push(goalSuggestionsScenario);
scenarioCatalog.push(goalSuggestionsLiveScenario);
scenarioCatalog.push(fixtureHosted(managedAgentSessionsScenario));
scenarioCatalog.push(conversationDocumentRequestScenario);
scenarioCatalog.push(completedHistoryIsolationScenario);
scenarioCatalog.push(agentModelSelectionScenario);
export { scenarioCatalog };

export function requireBackendReadback(scenario, result) {
  if (scenario.requiresBackendReadback && result.backendReadbackVerified !== true) {
    throw new Error(`Required backend readback did not execute: ${scenario.id}`);
  }
}

async function main() {
  const requestedScenario = process.env.LOOPX_PERSONAL_WORKSPACE_SCENARIO;
  const shard = process.env.LOOPX_PERSONAL_WORKSPACE_SHARD;
  // The packaged preflight also launches a source runner to test port ownership.
  const pairedBundle = packaged && process.env.LOOPX_PERSONAL_WORKSPACE_PAIRED_BUNDLE === "1";
  if (pairedBundle && (!shard || requestedScenario || process.env.LOOPX_RELEASE_SOURCES_FILE)) {
    throw new Error("Paired bundle selection requires a non-release packaged shard");
  }
  const scenarios = requestedScenario
    ? scenarioCatalog.filter((scenario) => scenario.id === requestedScenario)
    : selectScenarioShard(scenarioCatalog, shard, {pairedBundle});
  const releaseSourcesSha256 = process.env.LOOPX_RELEASE_SOURCES_FILE
    ? createHash("sha256").update(await readFile(process.env.LOOPX_RELEASE_SOURCES_FILE)).digest("hex")
    : undefined;
  if (collectCoverage && packaged) {
    throw new Error("Source coverage requires the development smoke with source maps");
  }
  if (scenarios.length === 0) {
    throw new Error(
      `Unknown personal workspace scenario ${requestedScenario}; expected one of ${scenarioCatalog.map((scenario) => scenario.id).join(", ")}`,
    );
  }
  await mkdir(outputDir, { recursive: true });
  const server = await startServer();
  let browser;
  const results = {};
  const coverageEntries = [];
  try {
    const url = `http://127.0.0.1:${port}/${packaged ? "chat/" : ""}?statusUrl=/status.json`;
    await waitForHttp(url);
    browser = await launchBrowser(loadPlaywright().chromium);
    for (const scenario of scenarios) {
      const startedAt = Date.now();
      console.log(`scenario-start=${scenario.id}`);
      try {
        // Existing scenarios assert Chinese copy; the locale scenario exercises
        // browser preferences explicitly and receives the unmodified browser.
        const scenarioBrowser = scenario.id === "workspace-locale"
          ? browser
          : { newPage: (options = {}) => browser.newPage({ locale: "zh-CN", ...options }) };
        const result = await scenario.run({ browser: scenarioBrowser, collectCoverage, url, pairedBundle });
        requireBackendReadback(scenario, result);
        coverageEntries.push(...result.coverageEntries);
        results[scenario.id] = {
          status: "PASS",
          note: result.note,
          ...(scenario.requiresBackendReadback ? {backend_readback_verified: true} : {}),
          ...(result.measurements ? {measurements: result.measurements} : {}),
          duration_ms: Date.now() - startedAt,
        };
      } catch (error) {
        results[scenario.id] = {
          status: "FAIL",
          note: error instanceof Error ? error.message : String(error),
          duration_ms: Date.now() - startedAt,
        };
        throw error;
      } finally {
        console.log(`scenario-end=${scenario.id} duration_ms=${Date.now() - startedAt}`);
        await writeFile(
          resolve(outputDir, "acceptance-results.json"),
          `${JSON.stringify({ shard, catalog_count: scenarioCatalog.length, release_sources_sha256: releaseSourcesSha256, selected: scenarios.map(scenario => scenario.id), scenarios: results }, null, 2)}\n`,
          "utf8",
        );
      }
    }
    if (collectCoverage) {
      await writeDashboardBrowserCoverage(coverageEntries, {
        repoRoot,
        dashboardDir,
        outputDir: resolve(repoRoot, "coverage/dashboard"),
      });
    }
    console.log(
      `personal-workspace-browser-smoke (${packaged ? "packaged" : "development"}): ok\n`
      + `preview=${url}\n`
      + `scenarios=${scenarios.map((scenario) => scenario.id).join(",")}`,
    );
  } finally {
    await browser?.close();
    server.kill("SIGTERM");
  }
}

// The release gate imports the same catalog without starting a server/browser.
function isDirectEntry() {
  if (!process.argv[1]) return false;
  try {
    return realpathSync(resolve(process.argv[1])) === realpathSync(fileURLToPath(import.meta.url));
  } catch (error) {
    // Imports from stdin or a virtual launcher can have no filesystem entry.
    if (error?.code === "ENOENT" || error?.code === "ENOTDIR") return false;
    throw error;
  }
}

if (isDirectEntry()) {
  await main();
}
