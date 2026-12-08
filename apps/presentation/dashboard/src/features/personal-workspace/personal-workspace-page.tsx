import {DocumentAttachment, isTextDocument} from "./document-attachment";
import {appStewardUnavailableMessage} from "./app-steward-entry";
import {AlertCircle, Bot, CalendarClock, CircleHelp, FileText, MessageCircleQuestion, Paperclip, Plus, RefreshCw, Send, Square, X} from "lucide-react";
import {ContextHelp} from "./context-help";
import {readSettingsRoute, writeSettingsRoute} from "./workspace-settings-route";
import {hasConfiguredGoalChecks} from "../../data/goal-acceptance-observation";
import {useDeliveryReview} from "./delivery-review-state";
import {useGoalWorkspaceDigest} from "./goal-masthead";
import { goalCreateRequest, goalCreationAgentId, goalDraftReady } from "./goal-create-request";
import { goalCreatedManagedSession } from "./goal-created-session";
import { completedActionFeedback, todoCompletionPreviewFeedback, todoCompletionProofRequired } from "./todo-completion-feedback";
import { readSteeringRequest, retainSteeringRequest, retireSteeringRequest, legacySteeringRequests, restoreLegacySteeringRequest } from "./steering-recovery";
import { conversationInputKey, useConversationInputState } from "./use-conversation-input-state";
import { composerKeyAction } from "./composer-keyboard";
import type { ConversationHistoryStatus } from "../../data/use-conversation-history";
import { useConversationQueue } from "../../data/use-conversation-queue";
import { ConversationQueue } from "./conversation-queue";
import type { GoalDraft } from "../../../../../../loopx/control_plane/collaboration/goal_draft.js";
import {ConversationRequests, OriginalProjectRequests} from "./conversation-requests";
import {
  compileActionReviewPlan,
  isStaleActionFailure,
} from "../../../../../../loopx/control_plane/presentation/action_review_plan.js";
import { refreshAttention } from "./attention-details";
import { teamPlanAssignments, teamPlanAppliedLine, teamPlanAppliedOutcome, teamPlanFields, teamPlanGoalId, teamPlanLaneCount, teamPlanReceiptGapLanes, teamPlanTodoIds } from "./team-plan-preview";
import { Suspense, lazy, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ClipboardEvent as ReactClipboardEvent, type ReactNode } from "react";

import {
  applyTypedAction,
  cancelTypedAction,
  ChatApiError,
  configureGoalChannelAutoNotify,
  conversationContextKey,
  fetchGoalContexts,
  fetchGoalChannelTargets,
  fetchLarkConnections,
  fetchLoopXMode,
  loadTypedAction,
  previewTypedAction,
  setupGoalChannel,
  stewardPrompts,
  transitionTypedAction,
  listTypedActions,
  typedActionProposalSchema,
  type GoalRepositoryContext,
  type LarkGoalConnection,
  type ManagerChannelBinding,
  type ManagerRuntimeSessionReadback,
  type ManagedConversationTarget,
  type TypedActionProposal, agentBackendLabel } from "../../data/chat";
import { useTypedActionReadback, useTypedActionProposalReadback } from "../../data/use-typed-action-readback";

import { ChannelHeader } from "./channel-header";
import { ComposerActions, ComposerRuntimeControls } from "./composer-controls";
import { GoalLoopXMode } from "./goal-loopx-mode";
import { GoalTeamResults } from "./goal-team-results";
import { GoalManagedResults } from "./goal-managed-results";
import { GoalResearchResults, type GoalResearchApi } from "./goal-research-results";
import { sendLoopXMessage, type LoopXModeSnapshot } from "../../data/chat";
import { ChannelTimeline } from "./channel-timeline";
import { ContextDrawer } from "./context-drawer";
import { monitorScheduleReadback } from "./monitor-readback";
import {GoalAgentWorkPage} from "./goal-agent-work-page";
import { GoalSidebar } from "./goal-sidebar";
import { GoalTasksView } from "./goal-tasks-view";
import { GoalResearchMode } from "./goal-research-mode";
import { GoalResearchWorkbench } from "./goal-research-workbench";
import { GoalOverview, goalOverviewAttentionId } from "./goal-overview";
import { GoalVitals, GoalVitalsSkeleton, type GoalVitalRegion } from "./goal-masthead";
import { GoalWorkspacePanels } from "./goal-workspace-panels";
import {GoalWorkBrowseProvider, readGoalWorkBrowse, type GoalWorkBrowseState} from "./goal-work-browse";
import { localizedSessionStatus, useWorkspaceI18n, type WorkspaceTranslate } from "./i18n";
import {returnedAnswerStart} from "./message-reading";
import type {
  PersonalWorkspaceCallbacks,
  WorkspaceAgentOption,
  WorkspaceActionPreview,
  WorkspaceAttention,
  WorkspaceActionPreviewRequest,
  WorkspaceDrawerSelection,
  WorkspaceGoal,
  WorkspaceGoalArchiveLoadState,
  WorkspaceGoalTab,
  WorkspaceImageAttachment,
  WorkspaceModel,
  WorkspaceRun,
  WorkspaceHomeOnboarding,
  WorkspaceSystemHealth,
  WorkspaceConversationDirectory,
  WorkspaceTimelineItem,
  WorkspaceTodo,
} from "./personal-workspace-model";
import { goalHasExecutionSummary, goalTitleFor, workspaceHomeLaneForGoal } from "./personal-workspace-model";
import { goalWorkKind } from "./goal-activity";
import { WorkspaceActionForm, type WorkspaceActionDraft } from "./workspace-action-form";
import { GoalActivityChip, GoalIdentityMark } from "./goal-activity-view";
import { ManagerBrief } from "./manager-brief";
// Loaded on demand: settings and their editors are a separate chunk that
// arrives when the owner first opens Settings, not on every workspace visit.
const ContentProductionResults = lazy(() => import("./content-production-results").then(module => ({default: module.ContentProductionResults})));
const GoalReportReviews = lazy(() => import("./goal-report-reviews").then(module => ({default: module.GoalReportReviews})));

const WorkspaceSettingsPage = lazy(() => import("./workspace-settings-page").then((module) => ({ default: module.WorkspaceSettingsPage })));
import { UsageStatisticsNotice } from "./usage-statistics-notice";
import { readWorkspaceTheme, writeWorkspaceTheme, type WorkspaceTheme } from "./workspace-theme";
import {
  attentionNotificationContents,
  attentionNotificationKey,
  attentionNotificationSupport, notifiableAttention,
  attentionPollIntervalMs,
  newAttentionItems,
  readAttentionNotificationPreference,
  shouldNotifyAttention,
  writeAttentionNotificationPreference,
  type AttentionNotificationSupport,
} from "./attention-notifications";
import { compareProposalRecency } from "./proposal-recency";
import { deriveRuntimeReadiness, runtimeRequirement, runtimeSetupGuideUrl, type RuntimeAgentReadiness, type RuntimeReadiness } from "./runtime-readiness";
import { buildSeenMarker, compareSeenMarker, readSeenMarker, seenMarkerStorage, seenMarkerStorageKey, writeSeenMarker, type SeenMarkerInput, type SinceYouLookedDelta } from "./since-you-looked";
import { deriveGoalSuggestions, type GoalSuggestion } from "./goal-suggestions";
import { projectGoalAcceptanceCriteria } from "../../data/goal-acceptance-observation";
import { WorkspaceCommandPalette } from "./workspace-command-palette";
import { workspaceCommandEntries } from "./workspace-command-entries";
import { WorkspaceShell } from "./workspace-shell";
import type { StatusSourceControl } from "./status-source-switcher";
import "./personal-workspace.css";

function dedupeProposals(proposals: WorkspaceActionPreview[]): WorkspaceActionPreview[] {
  const latest = new Map<string, WorkspaceActionPreview>();
  proposals.forEach((proposal) => {
    const subject = proposal.fields.find((field) => field.key === "todo_id")?.value ?? "";
    const ownConfirmation = proposal.reviewPlan?.retryOriginal === true
      && (proposal.actionKind === "todo.create" || proposal.actionKind === "monitor.create");
    const key = proposal.actionKind === "operation.execute" || proposal.reviewPlan?.taskExecution || ownConfirmation ? proposal.previewId
      : [proposal.actionKind, proposal.goalId ?? "", subject, proposal.title].join(":");
    // Two records can describe the same draft; keep the newest by its stored
    // time rather than whichever one this list happened to end with, since a
    // restored list and a session-created draft arrive in opposite orders.
    const current = latest.get(key);
    if (!current || compareProposalRecency(proposal, current) < 0) latest.set(key, proposal);
  });
  return [...latest.values()];
}

function activityTimeLabel(value: string | undefined, locale: string, t: WorkspaceTranslate) {
  if (!value) return t("home.noFirstActivity");
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return value;
  const today = new Date();
  const time = new Intl.DateTimeFormat(locale, { hour: "2-digit", minute: "2-digit", hour12: false }).format(parsed);
  if (parsed.toDateString() === today.toDateString()) return t("home.todayAt", { time });
  return new Intl.DateTimeFormat(locale, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }).format(parsed);
}

function runtimeMissingLine(agent: RuntimeAgentReadiness, t: WorkspaceTranslate): string {
  const requirement = runtimeRequirement(agent);
  if (requirement.kind === "executable") return t("readiness.missingExecutable", { label: agent.label, name: requirement.name });
  if (requirement.kind === "environment_variable") return t("readiness.missingEnvironment", { label: agent.label, name: requirement.name });
  return requirement.reason ? t("readiness.missingOther", { label: agent.label, reason: requirement.reason }) : t("readiness.missingUnknown", { label: agent.label });
}

/** The home's in-place readiness notice: what is missing, where to set it up, and a re-check that reads back. */
function RuntimeReadinessNotice({ readiness, rechecking, onRecheck }: { readiness: RuntimeReadiness; rechecking: boolean; onRecheck?: () => void }) {
  const { t } = useWorkspaceI18n();
  if (readiness.kind !== "none_available") return null;
  return (
    <section aria-labelledby="runtime-readiness-title" className="personal-runtime-readiness" data-testid="runtime-readiness" role="status">
      <h2 id="runtime-readiness-title">{t("readiness.noneTitle")}</h2>
      <p>{t("readiness.noneLead")}</p>
      <ul>{readiness.missing.map((agent) => <li key={agent.agentId}>{runtimeMissingLine(agent, t)}</li>)}</ul>
      <div className="personal-runtime-readiness-actions">
        {onRecheck ? <button disabled={rechecking} onClick={onRecheck} type="button">{rechecking ? t("readiness.rechecking") : t("readiness.recheck")}</button> : null}
        <a href={runtimeSetupGuideUrl} rel="noreferrer" target="_blank">{t("readiness.guide")}</a>
      </div>
    </section>
  );
}

function ManagerHomeBoard({
  goals,
  attention,
  onSelectAttention,
  onSelectGoal,
  onRetry,
  onRetrySource,
  onboarding,
  onRequestGoalCreate,
  onSuggestRequest,
  runtimeReadiness,
  recheckingRuntimes,
  onRecheckRuntimes,
  systemHealth,
  operations,
  onSelectOperation,
}: {
  goals: WorkspaceGoal[];
  attention: WorkspaceAttention[];
  onSelectAttention: (item: WorkspaceAttention) => void;
  onSelectGoal: (goalId: string) => void;
  onRetry?: () => void;
  /** Re-read the whole source after its latest read failed. */
  onRetrySource?: () => void;
  onboarding?: WorkspaceHomeOnboarding;
  onRequestGoalCreate?: () => void;
  onSuggestRequest?: (text: string) => void;
  runtimeReadiness?: RuntimeReadiness;
  recheckingRuntimes?: boolean;
  onRecheckRuntimes?: () => void;
  systemHealth?: WorkspaceSystemHealth;
  operations: WorkspaceActionPreview[];
  onSelectOperation: (proposal: WorkspaceActionPreview) => void;
}) {
  const { locale, t } = useWorkspaceI18n();
  const currentGoals = goals.filter((goal) => goal.activationState === "active");
  const failedCount = currentGoals.filter((goal) => goal.loadState === "error").length;
  const activeHomeLanes = [
    { key: "needs_you", label: t("home.lane.needsYou") },
    { key: "running", label: t("home.lane.running") },
    { key: "claimed", label: t("home.lane.claimed") },
    { key: "observing", label: t("home.lane.observing") },
    { key: "scheduled", label: t("home.lane.scheduled") },
  ] as const;
  const active = Object.fromEntries(activeHomeLanes.map((lane) => [lane.key, [] as WorkspaceGoal[]])) as Record<(typeof activeHomeLanes)[number]["key"], WorkspaceGoal[]>;
  const history: WorkspaceGoal[] = [];
  goals.filter((goal) => !goal.loadState).forEach((goal) => {
    const lane = workspaceHomeLaneForGoal(goal);
    if (lane === "history") history.push(goal);
    else if (lane !== "stopped") active[lane].push(goal);
  });
  const goalCard = (goal: WorkspaceGoal) => (
    <button className="personal-home-goal-card" data-goal-state={goal.loadState ?? goal.state} data-load-error={goal.loadError} key={goal.goalId} onClick={() => onSelectGoal(goal.goalId)} type="button">
      <span className="personal-home-goal-title"><GoalIdentityMark goal={goal} /><strong>{goal.title}</strong></span>
      <span className="personal-home-goal-meta">{goal.agentLaneCount && goal.agentLaneCount > 1
        ? t("header.workAgentCount", { count: goal.agentLaneCount })
        : goal.agentLabel ?? goal.agentId}</span>
      <p>{goal.loadError ? t(`startup.error.${goal.loadError}`) : goal.needsYou ?? goal.nextSentence}</p>
      <footer>{goal.loadState ? <span>{t(goal.loadState === "error" ? "startup.goalError" : "startup.goalLoading")}</span> : <GoalActivityChip goal={goal} />}<small title={goal.latestActivity}>{goal.loadState ? "" : goal.latestActivity ? activityTimeLabel(goal.latestActivity, locale, t) : goal.agentTodos.length ? t("home.taskCount", { count: goal.agentTodos.length }) : t("home.noActivity")}</small></footer>
    </button>
  );
  return (
    <section aria-label={t("home.workspace")} className="personal-home-board">
      {runtimeReadiness ? <RuntimeReadinessNotice readiness={runtimeReadiness} rechecking={recheckingRuntimes ?? false} onRecheck={onRecheckRuntimes} /> : null}
      {systemHealth && (!systemHealth.ok || systemHealth.issues.length > 0 || systemHealth.freshnessWarning) ? (
        <div className="personal-system-health-banner" role="alert">
          <div className="personal-system-health-header">
            <AlertCircle size={15} />
            <strong>{t("home.systemHealth", { summary: systemHealth.summary })}</strong>
            {systemHealth.freshnessWarning ? <small>（{systemHealth.freshnessWarning}）</small> : null}
          </div>
          {systemHealth.issues.length > 0 ? (
            <ul className="personal-system-health-issues">
              {systemHealth.issues.map((issue, idx) => (
                <li key={idx}>{issue}</li>
              ))}
            </ul>
          ) : null}
          {systemHealth.diagnostics?.length ? (
            <details className="personal-system-health-diagnostics">
              <summary>{t("home.health.diagnostics")}</summary>
              <ul>{systemHealth.diagnostics.map((line, idx) => <li key={idx}>{line}</li>)}</ul>
            </details>
          ) : null}
          {systemHealth.retryable && onRetrySource ? (
            <button className="personal-system-health-retry" data-testid="personal-source-retry" onClick={onRetrySource} type="button">{t("home.health.retry")}</button>
          ) : null}
        </div>
      ) : null}
      {onboarding?.kind === "no_goals" && goals.length === 0 ? (
        <section aria-labelledby="personal-first-goal-title" className="personal-first-goal" data-testid="personal-first-goal">
          <h2 id="personal-first-goal-title">{t("home.firstGoal.title")}</h2>
          <p>{t("home.firstGoal.lead")}</p>
          {onRequestGoalCreate ? (
            <div className="personal-first-goal-actions">
              <button className="personal-first-goal-create" onClick={onRequestGoalCreate} type="button"><Plus size={16} /><span>{t("home.firstGoal.create")}</span></button>
            </div>
          ) : null}
          {onSuggestRequest ? (
            <ul className="personal-first-goal-examples">
              <li>{t("home.firstGoal.examplesTitle")}</li>
              {(["research", "issue", "monitor"] as const).map((example) => (
                <li key={example}>
                  <button onClick={() => onSuggestRequest(t(`home.firstGoal.example.${example}`))} type="button">{t(`home.firstGoal.example.${example}`)}</button>
                </li>
              ))}
            </ul>
          ) : null}
          {onboarding.diagnostics.length ? (
            <details className="personal-first-goal-diagnostics">
              <summary>{t("home.firstGoal.diagnostics")}</summary>
              <ul>{onboarding.diagnostics.map((line, idx) => <li key={idx}>{line}</li>)}</ul>
            </details>
          ) : null}
        </section>
      ) : null}
      {currentGoals.some((goal) => goal.loadState) ? <section className="personal-home-lane" aria-live="polite">
        <header>{t("startup.progress", { loaded: currentGoals.filter((goal) => !goal.loadState).length, total: currentGoals.length })}</header>
        {failedCount ? <div className="personal-stopped-goal-error" role="status"><span>{t("startup.failedCount", { count: failedCount })}</span>
          <button className="min-h-11 rounded-md border px-3 py-2 text-sm" onClick={onRetry} type="button">{t("startup.retryFailed")}</button></div> : null}
        {currentGoals.filter((goal) => goal.loadState).map(goalCard)}
      </section> : null}
      {goals.some((goal) => !goal.loadState) ? <ManagerBrief goals={goals} onSelectGoal={onSelectGoal}
        attention={attention} onSelectAttention={onSelectAttention}
        operations={operations} onSelectOperation={onSelectOperation} /> : null}
      {onboarding?.kind === "no_goals" && goals.length === 0 ? null : <h2 className="personal-home-section-title">{t("home.allGoals")}</h2>}
      <div className="personal-home-lanes">
        {activeHomeLanes.filter((lane) => active[lane.key].length > 0).map((lane) => (
          <section className={`personal-home-lane is-${lane.key}`} data-testid={`personal-home-lane-${lane.key}`} key={lane.key}>
            <header><span><i />{lane.label}</span><b>{active[lane.key].length}</b></header>
            <div className="personal-home-lane-list">
              {active[lane.key].map(goalCard)}
            </div>
          </section>
        ))}
      </div>
      {history.length ? <details className="personal-home-history">
        <summary><span>{t("home.history")}</span><b>{history.length}</b><small>{t("home.completedGoals")}</small></summary>
        <div>{history.map(goalCard)}</div>
      </details> : null}
    </section>
  );
}

function GoalOutputsView({
  active,
  items,
  onSelect,
  reportState,
  teamSessionId,
  goalId,
  localResults,
  researchApi,
  production,
  reviewMaterials,
}: {
  active: boolean;
  items: Array<Extract<WorkspaceTimelineItem, { kind: "output" }>>;
  onSelect: (selection: WorkspaceDrawerSelection) => void;
  reportState?: WorkspaceModel["periodicReports"];
  teamSessionId?: string;
  goalId: string;
  localResults: boolean;
  researchApi?: GoalResearchApi;
  production?: ReactNode;
  reviewMaterials?: ReactNode;
}) {
  const { locale, t } = useWorkspaceI18n();
  const [teamSnapshot, setTeamSnapshot] = useState<LoopXModeSnapshot | null>(null);
  const [teamError, setTeamError] = useState(false);
  const [teamRefresh, setTeamRefresh] = useState(0);
  useEffect(() => {
    if (!active || !teamSessionId) {
      setTeamSnapshot(null);
      setTeamError(false);
      return;
    }
    let current = true;
    setTeamSnapshot(null);
    setTeamError(false);
    void fetchLoopXMode(teamSessionId).then((snapshot) => {
      if (current) setTeamSnapshot(snapshot);
    }).catch(() => {
      if (current) setTeamError(true);
    });
    return () => { current = false; };
  }, [active, teamSessionId, teamRefresh]);
  const teamConfigured = Boolean(teamSnapshot?.session_id === teamSessionId
    && teamSnapshot?.settings.agent_id && teamSnapshot?.settings.execution_config);
  return (
    <>
      {reviewMaterials}
      {items.length > 0 || reportState?.loading || reportState?.error || !production ? <section className="personal-object-list personal-files-list" data-testid="personal-goal-outputs">
        <header><strong>{t("files.title")}</strong>{!teamConfigured && !production ? <span>{items.length}</span> : null}</header>
        {reportState?.loading ? (
          <p className="personal-object-list-state" role="status"><RefreshCw className="is-spinning" size={14} />{t("files.loadingReports")}</p>
        ) : null}
        {reportState?.error ? (
          <p className="personal-object-list-state is-error" role="alert"><AlertCircle size={14} />{t("files.reportLoadFailed")}: {reportState.error}</p>
        ) : null}
        {!reportState?.loading && !reportState?.error && items.length === 0 && !teamConfigured && !localResults
          && (!teamSessionId || Boolean(teamSnapshot)) ? (
          <p className="personal-object-list-state"><FileText size={14} />{t("files.empty")}</p>
        ) : null}
        {items.map((item) => (
          <button data-output-kind={item.output.kind} key={item.id} onClick={() => onSelect({ item: item.output, kind: "output" })} type="button">
            <span className="personal-file-icon"><FileText size={16} /></span>
            <strong>{item.output.title}</strong>
            {item.output.report ? <em>{t("files.reportDelta", { added: item.output.report.addedCount, changed: item.output.report.changedCount })}</em> : null}
            <p>{item.output.summary ?? item.output.safePreview ?? item.output.kind ?? t("files.emptySummary")}</p>
            <small title={item.output.createdAt}>{[
              item.output.kind === "report" ? t("files.verifiedReport") : null,
              activityTimeLabel(item.output.createdAt, locale, t),
            ].filter(Boolean).join(" · ")}</small>
          </button>
        ))}
        {localResults && !production ? <GoalManagedResults goalId={goalId} zh={locale === "zh-CN"} catalogOnly /> : null}
      </section> : null}
      {production}
      {production && localResults ? <GoalManagedResults goalId={goalId} zh={locale === "zh-CN"} hideEmpty catalogOnly /> : null}
      {active && researchApi ? <GoalResearchResults key={`${goalId}:${researchApi.indexUrl}:${researchApi.detailUrl}`} goalId={goalId} api={researchApi} zh={locale === "zh-CN"} catalogOnly /> : null}
      {active && teamSessionId && !teamSnapshot && !teamError ? <p className="personal-object-list-state" role="status">{t("files.checkingTeam")}</p> : null}
      {active && teamSessionId && teamError ? <p className="personal-object-list-state is-error" role="alert">{t("files.teamLoadFailed")} <button type="button" onClick={() => setTeamRefresh(value => value + 1)}>{t("startup.retry")}</button></p> : null}
      {active && teamConfigured && teamSessionId ? <GoalTeamResults sessionId={teamSessionId} zh={locale === "zh-CN"} refreshKey={JSON.stringify(teamSnapshot?.deliveries ?? [])} catalogOnly /> : null}
    </>
  );
}

function SessionRecordHeader({ onClose, onOpenDetails, run }: {
  onClose: () => void;
  onOpenDetails: () => void;
  run: WorkspaceRun;
}) {
  const { t } = useWorkspaceI18n();
  return (
    <section aria-label={t("session.record")} className="personal-session-record">
      <header>
        <span><Bot size={17} />{t("session.record")}</span>
        <button aria-label={t("session.closeRecord")} onClick={onClose} type="button"><X size={15} /></button>
      </header>
      <div>
        <strong>{run.title}</strong>
      </div>
      <dl>
        <div><dt>Agent</dt><dd>{run.agentLabel}</dd></div>
        <div><dt>{t("common.status")}</dt><dd>{localizedSessionStatus(run.sessionStatus ?? run.status, t)}</dd></div>
        <div><dt>Session</dt><dd title={run.sessionId}>{run.sessionId}</dd></div>
      </dl>
      <button className="personal-secondary-action" onClick={onOpenDetails} type="button">{t("session.details")}</button>
    </section>
  );
}

function defaultTimeline(model: WorkspaceModel, selectedGoalId: string | null, t: WorkspaceTranslate): WorkspaceTimelineItem[] {  const items: WorkspaceTimelineItem[] = [];
  if (selectedGoalId === null) {
    model.userTodos.slice(0, 4).forEach((attention) => items.push({
      attention: { ...attention, goalTitle: attention.goalTitle ?? goalTitleFor(model, attention.goalId) },
      id: `attention:${attention.todoId}`,
      kind: "attention",
    }));
    model.goals.filter((goal) => workspaceHomeLaneForGoal(goal) === "running").slice(0, 4).forEach((goal) => items.push({
      id: `run:${goal.goalId}`,
      kind: "run",
      run: {
        agentId: goal.agentId,
        agentLabel: goal.agentLabel ?? goal.agentId,
        completedSteps: goal.doneTodoCount ?? goal.agentTodos.filter((todo) => todo.done).length,
        goalId: goal.goalId,
        goalTitle: goal.title,
        latestActivity: goal.agentSentence,
        runId: `goal:${goal.goalId}`,
        status: goalWorkKind(goal) === "executing" ? "running" : "failed",
        title: goal.nextSentence,
        totalSteps: Math.max(
          (goal.doneTodoCount ?? 0) + goal.agentTodos.filter((todo) => !todo.done).length,
          1,
        ),
      },
    }));
    return items;
  }
  const goal = model.goals.find((candidate) => candidate.goalId === selectedGoalId);
  if (!goal) return items;
  if (goal.needsYou) {
    const currentAttention = model.userTodos.find((item) => item.goalId === goal.goalId);
    items.push({
      attention: currentAttention ? { ...currentAttention, goalTitle: goal.title } : {
        blocking: goal.needsYouBlocking ?? false,
        goalId: goal.goalId,
        goalTitle: goal.title,
        text: goal.needsYou,
        todoId: `${goal.goalId}:attention`,
      },
      id: `attention:${goal.goalId}`,
      kind: "attention",
    });
  }
  if (goalHasExecutionSummary(goal)) items.push({
    id: `run:${goal.goalId}`,
    kind: "run",
    run: {
      agentId: goal.agentId,
      agentLabel: goal.agentLabel ?? goal.agentId,
      completedSteps: goal.doneTodoCount ?? goal.agentTodos.filter((todo) => todo.done).length,
      goalId: goal.goalId,
      goalTitle: goal.title,
      latestActivity: goal.agentSentence,
      runId: `goal:${goal.goalId}`,
      status: goalWorkKind(goal) === "executing" ? "running" : goal.state === "需修复" ? "failed" : goal.state === "已安排" ? "queued" : "waiting",
      title: goal.nextSentence,
      totalSteps: Math.max(
        (goal.doneTodoCount ?? 0) + goal.agentTodos.filter((todo) => !todo.done).length,
        1,
      ),
    },
  });
  goal.agentTodos.filter((todo) => todo.taskClass === "continuous_monitor").forEach((todo) => {
    const monitorRun = model.timeline?.find((item): item is Extract<WorkspaceTimelineItem, { kind: "run" }> =>
      item.kind === "run"
      && item.run.goalId === goal.goalId
      && item.run.todoId === todo.todoId
      && Boolean(item.run.sessionId));
    items.push({
    id: `schedule:${goal.goalId}:${todo.todoId}`,
    kind: "schedule",
    schedule: {
      ...monitorScheduleReadback(todo),
      executionHistory: monitorRun ? [{
        label: monitorRun.run.latestActivity || monitorRun.run.title,
        runId: monitorRun.run.runId,
        status: monitorRun.run.status === "waiting" || monitorRun.run.status === "queued" ? "running" : monitorRun.run.status,
        timestamp: goal.latestActivity || t("common.recently"),
      }] : [],
      goalId: goal.goalId,
      label: todo.text,
      scheduleId: todo.todoId,
      scheduleKind: "monitor",
      sessionId: monitorRun?.run.sessionId,
      status: todo.done || todo.status === "paused" ? "paused" : "active",
      target: todo.targetKey || todo.text,
    },
    });
  });
  const heartbeatProposal = model.timeline?.find((item): item is Extract<WorkspaceTimelineItem, { kind: "proposal" }> =>
    item.kind === "proposal" && item.proposal.actionKind === "heartbeat.bind" && item.proposal.goalId === goal.goalId);
  if (heartbeatProposal) {
    const field = (key: string) => heartbeatProposal.proposal.fields.find((item) => item.key === key)?.value;
    items.push({
      id: `schedule:${goal.goalId}:heartbeat`,
      kind: "schedule",
      schedule: {
        agentId: goal.agentId,
        executionHistory: [],
        goalId: goal.goalId,
        label: `${t("schedule.heartbeat")} · ${goal.title}`,
        nextRunAt: t("drawer.schedulePending"),
        notificationRule: t("drawer.scheduleDefaultNotification"),
        schedule: field("cadence") ?? t("schedule.summary"),
        scheduleId: `${goal.goalId}:heartbeat`,
        scheduleKind: "heartbeat",
        status: heartbeatProposal.proposal.status === "applied" ? "active" : "draft",
        stopCondition: field("stop_condition") ?? t("drawer.scheduleDefaultStop"),
        timezone: field("timezone") ?? "Asia/Shanghai",
      },
    });
  }
  return items;
}

function proposalStatus(status: TypedActionProposal["status"]): WorkspaceActionPreview["status"] {
  if (status === "preview_ready") return "ready";
  if (status === "cancelled") return "draft";
  if (status === "failed") return "error";
  return status;
}

function workspaceBindingText(binding: NonNullable<TypedActionProposal["workspace_binding"]>, t: WorkspaceTranslate) {
  const named = t(binding.source === "goal_workspace" ? "proposal.workspace.goal" : "proposal.workspace.configured",
    { workspace: binding.label });
  return binding.selection === "default" ? t("proposal.workspace.default", { workspace: named }) : named;
}

function formatMonitorSignalScope(scope: Record<string, unknown>, t: WorkspaceTranslate): string {
  const parts: string[] = [];
  if (typeof scope.include_inbox === "boolean") {
    parts.push(t(scope.include_inbox ? "proposal.signalScope.inboxOn" : "proposal.signalScope.inboxOff"));
  }
  if (typeof scope.include_portfolio === "boolean") {
    parts.push(t(scope.include_portfolio ? "proposal.signalScope.portfolioOn" : "proposal.signalScope.portfolioOff"));
  }
  for (const [key, value] of Object.entries(scope)) {
    if (key === "schema_version" || key === "include_inbox" || key === "include_portfolio" || value === undefined || value === null) continue;
    const formatted = Array.isArray(value)
      ? value.join(", ")
      : typeof value === "object"
        ? JSON.stringify(value)
        : String(value);
    parts.push(`${key}: ${formatted}`);
  }
  return parts.length > 0 ? parts.join(" · ") : JSON.stringify(scope);
}

function proposalFields(parameters: Record<string, unknown>, t: WorkspaceTranslate,
  workspaceBinding?: TypedActionProposal["workspace_binding"]) {
  const fieldLabels: Record<string, string> = {
    agent_id: t("proposal.field.agentId"),
    cadence: t("proposal.field.cadence"),
    completion_criteria: t("proposal.field.completionCriteria"),
    execution_boundary: t("proposal.field.executionBoundary"),
    goal_id: t("proposal.field.goalId"),
    heartbeat: t("proposal.field.heartbeat"),
    initial_todos: t("proposal.field.initialTodos"),
    objective: t("proposal.field.objective"),
    operation: t("proposal.field.operation"),
    permission: t("proposal.field.permission"),
    reason: t("proposal.field.reason"),
    signal_scope: t("proposal.field.signalScope"),
    stop_condition: t("proposal.field.stopCondition"),
    target: t("proposal.field.target"),
    timezone: t("proposal.field.timezone"),
    title: t("proposal.field.title"),
    workspace_ref: t("proposal.field.workspace"),
  };
  const priority = ["title", "objective", "completion_criteria", "execution_boundary", "permission", "agent_id", "workspace_ref", "initial_todos", "heartbeat", "stop_condition", "goal_id"];
  return Object.entries(parameters)
    .filter(([key]) => key !== "start_execution")
    .sort(([left], [right]) => {
      const leftIndex = priority.indexOf(left);
      const rightIndex = priority.indexOf(right);
      return (leftIndex < 0 ? priority.length : leftIndex) - (rightIndex < 0 ? priority.length : rightIndex);
    })
    .slice(0, 10)
    .map(([key, value]) => ({
    key,
    label: fieldLabels[key] ?? key.replaceAll("_", " "),
    value: key === "workspace_ref"
      ? workspaceBinding ? workspaceBindingText(workspaceBinding, t)
      : value === "current"
        ? t("proposal.workspace.current")
        : t("proposal.workspace.named", { workspace: String(value ?? "current") })
      : key === "signal_scope" && typeof value === "object" && value !== null && !Array.isArray(value)
      ? formatMonitorSignalScope(value as Record<string, unknown>, t)
      : Array.isArray(value) ? value.join(" · ") : typeof value === "object" && value !== null
      ? JSON.stringify(value)
      : String(value ?? "—"),
    }));
}

function operationProposalFields(
  proposal: TypedActionProposal,
  reviewPlan: ReturnType<typeof compileActionReviewPlan>,
  t: WorkspaceTranslate,
) {
  const frame = reviewPlan.operationFrame;
  const projectedFields = frame?.content.fields.map((field, index) => ({
    key: `projection:${index}`,
    label: field.label,
    value: field.value,
  })).slice(0, 8) ?? [];
  return [
    {
      key: "operation_state",
      label: t("proposal.field.operationState"),
      value: frame?.kind === "pending" && frame.executionState
        ? t(`proposal.operationState.${frame.executionState}`)
        : frame?.kind === "inactive" ? t(`actionReview.${frame.reason}`)
        : frame?.kind === "result" && frame.resultKind === "unknown"
        ? t("proposal.operationState.submission_unknown")
        : frame?.kind === "result" && frame.resultKind === "cancelled"
        ? t("proposal.primary.operationCancelled")
        : frame?.kind === "confirmation" && !frame.confirmationDeliveryVerified
        ? t("proposal.primary.operationDeliveryPending")
        : frame?.lifecycleState ?? proposal.status,
    },
    ...(frame?.kind === "result" && frame.resultKind !== "cancelled" ? [{
      key: "result_delivery",
      label: t("proposal.field.resultDelivery"),
      value: frame.resultDeliveryVerified
        ? t("proposal.resultDelivery.verified")
        : t("proposal.resultDelivery.pending"),
    }] : []),
    ...projectedFields,
    ...(frame ? [{
      key: "warning",
      label: t("proposal.field.confirmationBoundary"),
      value: frame.content.warning,
    }] : []),
    ...(frame ? [{
      key: "expires_at",
      label: t("proposal.field.expiresAt"),
      value: frame.expiresAt,
    }] : []),
  ].slice(0, 10);
}

type GoalLifecycleOperation = "stop" | "resume" | "delete";

type GoalLifecycleProjection = {
  goalId: string;
  next: "active" | "stopped";
  optimisticApplied: boolean;
  previous: "active" | "stopped";
};

function lifecycleOperationFor(proposal: TypedActionProposal): GoalLifecycleOperation | undefined {
  if (proposal.action_kind !== "goal.lifecycle") return undefined;
  const operation = proposal.normalized_parameters.operation;
  return operation === "stop" || operation === "resume" || operation === "delete"
    ? operation
    : undefined;
}

function workspaceCandidatesFromGate(gate: Record<string, unknown> | null | undefined) {
  const candidates = Array.isArray(gate?.candidates) ? gate.candidates : [];
  return candidates.flatMap((candidate) => {
    if (!candidate || typeof candidate !== "object") return [];
    const item = candidate as Record<string, unknown>;
    return typeof item.workspace_ref === "string" && typeof item.label === "string"
      ? [{ label: item.label, workspaceRef: item.workspace_ref }]
      : [];
  });
}

function workspaceProposal(proposal: TypedActionProposal, t: WorkspaceTranslate): WorkspaceActionPreview {
  const lifecycleOperation = lifecycleOperationFor(proposal);
  const reviewPlan = compileActionReviewPlan(proposal, Date.now());
  const title = typeof proposal.normalized_parameters.title === "string"
    ? proposal.normalized_parameters.title
    : typeof proposal.normalized_parameters.goal_id === "string"
      ? proposal.normalized_parameters.goal_id
      : "";
  const workspaceCandidates = workspaceCandidatesFromGate(proposal.gate);
  const target = typeof proposal.normalized_parameters.target === "string"
    ? proposal.normalized_parameters.target
    : "";
  const operationFrame = reviewPlan.operationFrame;
  const decision = reviewPlan.decisionFrame?.decision;
  const retryGate = reviewPlan.retryOriginal && proposal.gate?.kind === "canonical_authority_required"
    ? [proposal.gate.summary, proposal.gate.next_action].filter(value => typeof value === "string").join(" ")
    : "";
  const operationTitle = operationFrame?.content.title ?? proposal.summary;
  const taskText = proposal.normalized_parameters.text;
  const localizedSummary = reviewPlan.reason === "canonical_create_projection_pending"
    && proposal.action_kind === "todo.create" && typeof taskText === "string" ? taskText
    : proposal.action_kind === "operation.execute"
    ? operationTitle
    : proposal.action_kind === "team.plan"
    ? proposal.status === "applied"
      ? teamPlanAppliedLine(teamPlanAppliedOutcome(proposal.receipt), t)
      : t("proposal.summary.teamPlan", {
      goal: teamPlanGoalId(proposal.normalized_parameters),
      count: teamPlanLaneCount(proposal.normalized_parameters),
    })
    : proposal.action_kind === "goal.create"
    ? t("proposal.summary.goalCreate", { title })
    : proposal.action_kind === "heartbeat.bind"
      ? t("proposal.summary.heartbeat")
      : proposal.action_kind === "monitor.create"
        ? t("proposal.summary.monitor", { target })
        : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "stop"
          ? t("proposal.summary.lifecycleStop", { title })
          : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "delete"
            ? t("proposal.summary.lifecycleDelete", { title })
            : proposal.action_kind === "goal.lifecycle"
              ? t("proposal.summary.lifecycleResume", { title })
        : proposal.summary;
  return {
    actionKind: proposal.action_kind,
    todoId: typeof proposal.normalized_parameters.todo_id === "string" ? proposal.normalized_parameters.todo_id : undefined,
    todoOperation: proposal.action_kind === "todo.update" && typeof proposal.normalized_parameters.operation === "string"
      ? proposal.normalized_parameters.operation : undefined,
    reviewPlan,
    createdManagedSession: goalCreatedManagedSession(proposal),
    fields: proposal.action_kind === "operation.execute"
      ? operationProposalFields(proposal, reviewPlan, t)
      : proposal.action_kind === "team.plan"
      ? teamPlanFields(proposal.normalized_parameters, t)
      : decision ? []
      : [
        ...proposalFields(proposal.normalized_parameters, t, proposal.workspace_binding)
          .filter(field => !(reviewPlan.creationExecution && ["permission", "title", "heartbeat", "stop_condition", "initial_todos", "goal_id"].includes(field.key)))
          .filter(field => !reviewPlan.creationProgress?.goalId
          || proposal.status === "applied"
          || ["objective", "completion_criteria", "execution_boundary", "permission", "workspace_ref"].includes(field.key)),
        ...(reviewPlan.monitorSignalScope ? [
          {
            key: "signal_scope_status",
            label: t("proposal.field.signalScopeDisposition"),
            value: t(`proposal.signalScopeStatus.${reviewPlan.monitorSignalScope.status}`),
          },
          ...(reviewPlan.monitorSignalScope.currentScope ? [{
            key: "current_signal_scope",
            label: t("proposal.field.currentSignalScope"),
            value: formatMonitorSignalScope(reviewPlan.monitorSignalScope.currentScope, t),
          }] : []),
        ] : []),
      ],
    goalId: typeof proposal.normalized_parameters.goal_id === "string" ? proposal.normalized_parameters.goal_id : undefined,
    impact: reviewPlan.retryOriginal ? retryGate || t(`actionReview.${reviewPlan.reason}`)
      : reviewPlan.reason === "monitor_signal_scope_preserved" ? t("actionReview.monitor_signal_scope_preserved")
      : proposal.action_kind === "operation.execute"
      ? operationFrame?.kind === "inactive" ? t(`actionReview.${operationFrame.reason}`)
        : operationFrame?.kind === "pending" && operationFrame.executionState
        ? t(operationFrame.executionState === "consumed_outcome_pending"
          ? "proposal.impact.operationConsumed" : operationFrame.executionState === "managed_turn_pending"
          ? "proposal.impact.operationManagedPending" : operationFrame.executionState === "managed_turn_started"
          ? "proposal.impact.operationManagedStarted" : "proposal.impact.operationAuthorized")
        : operationFrame?.kind === "result" && operationFrame.resultKind === "unknown"
        ? t("proposal.impact.operationUnknown")
        : operationFrame?.kind === "result"
        ? t(operationFrame.resultKind === "cancelled" ? "proposal.impact.operationCancelled" : "proposal.impact.operationResult")
        : operationFrame?.kind === "confirmation" && !operationFrame.confirmationDeliveryVerified
        ? t("proposal.impact.operationDeliveryPending") : t("proposal.impact.operation")
      : proposal.action_kind === "team.plan"
      ? proposal.status === "failed" || proposal.status === "stale" ? ""
        : proposal.status === "applied" ? t("proposal.teamPlan.assignedHint") : t("proposal.impact.teamPlan")
      : decision ? proposal.status === "applied" ? "" : t(`proposal.impact.gate.${decision}`)
      : proposal.action_kind === "goal.create"
      ? t(reviewPlan.creationExecution ? "proposal.impact.goalCreateExecution" : "proposal.impact.goalCreate")
      : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "stop"
        ? t("proposal.impact.lifecycleStop")
        : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "delete"
          ? t("proposal.impact.lifecycleDelete")
        : proposal.action_kind === "goal.lifecycle"
          ? t("proposal.impact.lifecycleResume")
      : proposal.permission_classification === "protected"
      ? t("proposal.impact.protected")
      : "",
    previewId: proposal.proposal_id,
    persisted: true,
    regeneratedFrom: proposal.regenerated_from,
    lifecycleOperation,
    gate: proposal.gate ? {
      kind: String(proposal.gate.kind ?? "protected_action"),
      nextAction: typeof proposal.gate.next_action === "string" ? proposal.gate.next_action : undefined,
      summary: String(proposal.gate.summary ?? t("proposal.gate.default")),
    } : undefined,
    sourceRequest: proposal.status === "gated" && proposal.action_kind === "goal.create" ? {
      actionKind: proposal.action_kind,
      context: proposal.context,
      idempotencyKey: `${proposal.proposal_id}-workspace`,
      normalizedParameters: proposal.normalized_parameters,
      summary: proposal.summary,
    } : undefined,
    workspaceCandidates,
    primaryLabel: reviewPlan.retryOriginal ? t("drawer.retryOriginal")
      : reviewPlan.reason === "monitor_signal_scope_preserved" ? t("proposal.signalScopeStatus.preserved_current")
      : proposal.action_kind === "operation.execute"
      ? operationFrame?.kind === "inactive" ? t(`actionReview.${operationFrame.reason}`)
        : operationFrame?.kind === "pending" && operationFrame.executionState
        ? t(`proposal.operationState.${operationFrame.executionState}`)
        : operationFrame?.kind === "result" && operationFrame.resultKind === "unknown"
        ? t("proposal.operationState.submission_unknown")
        : operationFrame?.kind === "result"
        ? operationFrame.resultKind === "cancelled"
          ? t("proposal.primary.operationCancelled") : operationFrame.resultDeliveryVerified
          ? t("proposal.primary.operationResultVerified")
          : t("proposal.primary.operationResultPending")
        : operationFrame?.kind === "confirmation" && operationFrame.confirmationDeliveryVerified
        ? t("proposal.primary.operationGroup") : t("proposal.primary.operationDeliveryPending")
      : proposal.action_kind === "team.plan" ? t(proposal.status === "applied" ? "proposal.teamPlan.viewResult" : "proposal.primary.teamPlan")
      : decision ? t(`proposal.primary.gate.${decision}`)
      : proposal.action_kind === "goal.create" ? t(reviewPlan.creationExecution ? "proposal.primary.goalCreate" : "proposal.primary.goalCreateOnly")
      : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "stop"
        ? t("proposal.primary.lifecycleStop")
        : proposal.action_kind === "goal.lifecycle" && lifecycleOperation === "delete"
          ? t("proposal.primary.lifecycleDelete")
        : proposal.action_kind === "goal.lifecycle"
          ? t("proposal.primary.lifecycleResume")
      : proposal.action_kind === "todo.create" && proposal.normalized_parameters.start_execution === true
        ? t("proposal.primary.todoStart")
        : t("proposal.primary.apply"),
    status: reviewPlan.retryOriginal || (operationFrame?.kind === "result" && operationFrame.resultKind === "unknown")
      ? "error" : proposal.status === "applied"
      && proposal.action_kind !== "operation.execute"
      && reviewPlan.interaction !== "completed"
      ? "error"
      : proposalStatus(proposal.status),
    teamPlanOutcome: proposal.action_kind === "team.plan" ? teamPlanAppliedOutcome(proposal.receipt) ?? undefined : undefined,
    teamPlanAssignments: proposal.action_kind === "team.plan" ? teamPlanAssignments(proposal.receipt, proposal.normalized_parameters) : undefined,
    teamPlanTodoIds: proposal.action_kind === "team.plan" ? teamPlanTodoIds(proposal.receipt) : undefined,
    teamPlanGapLanes: proposal.action_kind === "team.plan"
      ? teamPlanReceiptGapLanes(proposal.receipt, proposal.normalized_parameters)
      : undefined,
    title: localizedSummary,
    updatedAt: proposal.updated_at,
    createdAt: proposal.created_at,
  };
}

const acceptedImageTypes = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
const documentMime = (file: File) => /\.md$/i.test(file.name) ? "text/markdown" : /\.txt$/i.test(file.name) ? "text/plain" : null;
const maxImageAttachmentBytes = 5 * 1024 * 1024;
const maxImageAttachmentCount = 4;
// Project refs are alphanumeric, so this value can never name a workspace.
const stewardScopeValue = "@steward";
const maxImageAttachmentTotalBytes = 12 * 1024 * 1024;

async function readImageAttachment(file: File, t: WorkspaceTranslate): Promise<WorkspaceImageAttachment> {
  const mime = documentMime(file);
  if (mime) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    const text = new TextDecoder("utf-8", {fatal: true, ignoreBOM: true}).decode(bytes);
    if (text.includes("\0")) throw new Error("UTF-8 text required; binary files are not supported.");
    const dataUrl = `data:${mime};base64,${btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(""))}`;
    return {dataUrl, id: crypto.randomUUID(), mimeType: mime, name: file.name, size: bytes.length};
  }
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error(t("composer.imageReadError", { name: file.name })));
    reader.onload = () => resolve({
      dataUrl: String(reader.result ?? ""),
      id: crypto.randomUUID(),
      mimeType: file.type,
      name: file.name,
      size: file.size,
    });
    reader.readAsDataURL(file);
  });
}

export function PersonalWorkspacePage({
  conversationQueuesFollowUps = false,
  conversationSupportsSteering = false,
  conversationSessionId,
  conversationHistoryState,
  conversationMessageFocus,
  observedConversationRunning = false,
  workBrowseSearch,
  onWorkBrowseChange,
  agents = [{ agentId: "codex", available: true, capability: "代码与项目执行", label: "Codex" }],
  callbacks = {},
  goalArchiveLoadState = { error: null, phase: "ready" },
  selectedView: controlledView,
  selectedTodoId: routedTodoId,
  selectedWorkAgentId,
  selectedWorkSessionId,
  managerChannelBinding,
  managerRuntime,
  model,
  researchApi,
  readOnly: sourceReadOnly = false,
  selectedAgentId: controlledAgentId,
  selectedAgentModelId,
  selectedAgentModelReadback,
  selectedAgentReasoningEffort,
  selectedGoalId: controlledGoalId,
  statusSourceControl,
  serviceNotice,
  workspaceConversations,
  rootGoalId,
  onChangeGoalRoot,
}: {
  rootGoalId?: string;
  onChangeGoalRoot?: (goalId: string | null) => void;
  workspaceConversations?: WorkspaceConversationDirectory;
  /** The bound Session's mode queues a message sent while its Turn runs. */
  conversationQueuesFollowUps?: boolean;
  /** The bound managed executor offers native exact-turn steering. */
  conversationSupportsSteering?: boolean;
  conversationSessionId?: string;
  conversationHistoryState?: ConversationHistoryStatus;
  conversationMessageFocus?: {sessionId: string; messageId: string};
  observedConversationRunning?: boolean;
  workBrowseSearch?: Record<string, unknown>;
  onWorkBrowseChange?: (patch: Partial<GoalWorkBrowseState>, source: string, replace?: boolean) => void;
  agents?: WorkspaceAgentOption[];
  callbacks?: PersonalWorkspaceCallbacks;
  goalArchiveLoadState?: WorkspaceGoalArchiveLoadState;
  selectedView?: WorkspaceGoalTab;
  selectedTodoId?: string | null;
  selectedWorkAgentId?: string | null;
  selectedWorkSessionId?: string;
  managerChannelBinding?: ManagerChannelBinding | null;
  managerRuntime?: ManagerRuntimeSessionReadback | null;
  model: WorkspaceModel;
  researchApi?: GoalResearchApi;
  ownerLabel?: string;
  readOnly?: boolean;
  // Bumped when typed previews were stored outside this page, so the page
  // re-reads the store instead of waiting for the next mount.
  typedActionsRevision?: number;
  selectedAgentId?: string;
  selectedAgentModelId?: string;
  selectedAgentModelReadback?: import("../../data/chat").ChatSessionSummary;
  selectedAgentReasoningEffort?: string;
  selectedGoalId?: string | null;
  statusSourceControl?: StatusSourceControl;
  serviceNotice?: ReactNode;
}) {
  const { locale, t } = useWorkspaceI18n();
  const [localGoalId, setLocalGoalId] = useState<string | null>(controlledGoalId ?? null);
  const sourceGoal = model.goals.find(goal => goal.goalId === (controlledGoalId === undefined ? localGoalId : controlledGoalId));
  const directoryReadSourceUrl = statusSourceControl?.activeSource.kind === "runtime"
    && statusSourceControl.connectionState !== "loading" && statusSourceControl.connectionState !== "error"
    ? statusSourceControl.activeSource.statusUrl : undefined;
  const researchReadSourceUrl = sourceGoal?.sourceAccess
    ? `/status.json?source_namespace=${sourceGoal.sourceAccess.namespace}` : directoryReadSourceUrl;
  const readOnly = sourceReadOnly || sourceGoal?.sourceAccess?.readOnly === true;
  const hostReadOnly = statusSourceControl?.activeSource.readOnly ?? sourceReadOnly;
  const [localAgentId, setLocalAgentId] = useState(controlledAgentId ?? agents.find((agent) => agent.available)?.agentId ?? "codex");
  const selectionScope = `${statusSourceControl?.activeSource.statusUrl ?? "/status.json"}:${controlledGoalId === undefined ? localGoalId : controlledGoalId}`;
  const runtimeSourceUnavailable = statusSourceControl?.activeSource.kind === "runtime"
    && statusSourceControl.connectionState === "error";
  const [selectionState, setSelectionState] = useState<{scope: string; value: WorkspaceDrawerSelection | null} | null>(
    () => ({scope: selectionScope, value: readSettingsRoute(new URL(window.location.href))}));
  const selection = selectionState?.scope === selectionScope ? selectionState.value : null;
  const currentSelectionScope = useRef({scope: selectionScope, generation: 0});
  if (currentSelectionScope.current.scope !== selectionScope) {
    currentSelectionScope.current = {scope: selectionScope, generation: currentSelectionScope.current.generation + 1};
  }
  const selectionGeneration = currentSelectionScope.current.generation;
  const selectionRevision = useRef(0);
  function setSelection(value: WorkspaceDrawerSelection | null) {
    if (currentSelectionScope.current.generation !== selectionGeneration) return;
    selectionRevision.current += 1;
    setSelectionState({scope: selectionScope, value});
    const todoId = value?.kind === "todo" ? value.item.todoId : null;
    if (todoId !== (routedTodoId ?? null)) callbacks.onSelectTodo?.(todoId);
  }
  const restoredTodoRoute = useRef("");
  const paletteContext = `${selectionScope}:${sourceGoal?.sourceAccess?.namespace ?? ""}`;
  const paletteUnavailable = statusSourceControl?.connectionState === "error";
  const [paletteScope, setPaletteScope] = useState<string | null>(null);
  useEffect(() => setPaletteScope(null), [paletteContext]);
  const [railScope, setRailScope] = useState<string | null>(null);
  const [taskInspectorExpanded, setTaskInspectorExpanded] = useState(false);
  const [activeSessionRun, setActiveSessionRun] = useState<WorkspaceRun | null>(null);
  const [proposals, setProposals] = useState<Record<string, WorkspaceActionPreview>>({});
  const [localView, setLocalView] = useState<WorkspaceGoalTab>("overview");
  const selectedGoalTab = controlledView ?? localView;
  const agentWorkActive = Boolean(controlledGoalId === undefined ? localGoalId : controlledGoalId) && selectedGoalTab === "chat" && selectedWorkAgentId != null;
  const managedWorkActive = agentWorkActive && selectedWorkSessionId?.startsWith("managed:") === true;
  const workReturn = useRef<{scope: string; agentId: string} | null>(null);
  useEffect(() => {
    if (agentWorkActive) {workReturn.current = {scope: selectionScope, agentId: selectedWorkAgentId!}; return;}
    const previous = workReturn.current;
    workReturn.current = null;
    if (!previous || previous.scope !== selectionScope || selectedGoalTab !== "overview") return;
    const frame = requestAnimationFrame(() => {
      const entry = document.querySelector<HTMLButtonElement>(`.goal-owner-conversation[data-agent-id="${CSS.escape(previous.agentId)}"]`)
        ?? document.querySelector<HTMLButtonElement>('.personal-goal-tabs button[aria-current="page"]');
      entry?.focus({preventScroll: true});
    });
    return () => cancelAnimationFrame(frame);
  }, [agentWorkActive, selectionScope, selectedWorkAgentId, selectedGoalTab]);
  const selectedWorkspaceRef = workspaceConversations?.selectedRef ?? null;
  const originalConversation = workspaceConversations?.bound;
  const originalSourceUnresolved = Boolean(originalConversation && !originalConversation.session);
  const originalTitle = originalConversation?.source?.project_title
    ?? (locale === "zh-CN" ? "原会话" : "Original conversation");
  const selectedWorkspaceProject = workspaceConversations?.projects?.find((project) => project.project_ref === selectedWorkspaceRef) ?? null;
  // A workspace scope exists only inside the steward conversation tab.
  const managerChatOpen = selectedWorkspaceRef !== null || selectedGoalTab === "chat";
  const workspaceUnavailable = selectedWorkspaceRef !== null && workspaceConversations?.projects != null && !selectedWorkspaceProject;
  const workspaceTitle = selectedWorkspaceRef ? selectedWorkspaceProject?.title ?? t("workspace.unknownTitle") : null;
  const [verificationVisit, setVerificationVisit] = useState<{scope: string; count: number} | null>(null);
  function setSelectedGoalTab(view: WorkspaceGoalTab) {
    if (view === "chat" && originalConversation && workspaceConversations?.onOpenOriginal) {
      workspaceConversations.onOpenOriginal(originalConversation.target);
      return;
    }
    setLocalView(view);
    callbacks.onSelectView?.(view);
  }
  const [selectedReportReview, setSelectedReportReview] = useState<{goalId: string; todoId: string} | null>(null);
  const [actionDraft, setActionDraft] = useState<WorkspaceActionDraft | null>(null);
  const [loopxMode, setLoopxMode] = useState<LoopXModeSnapshot | null>(null);
  const [loopxDelivery, setLoopxDelivery] = useState<"queue" | "inbox" | "steer">("queue");
  const [lifecycleBusyGoalIds, setLifecycleBusyGoalIds] = useState<ReadonlySet<string>>(() => new Set());
  const [quickCompletingTodoIds, setQuickCompletingTodoIds] = useState<ReadonlySet<string>>(() => new Set());
  const [refreshState, setRefreshState] = useState<"idle" | "loading" | "done" | "error">("idle");
  const refreshResetTimer = useRef<number | null>(null);
  useEffect(() => () => {
    if (refreshResetTimer.current !== null) window.clearTimeout(refreshResetTimer.current);
  }, []);
  const refreshSequenceRef = useRef(0);
  const [historyRefreshRevision, setHistoryRefreshRevision] = useState(0);
  const [sessionProposalIds, setSessionProposalIds] = useState<string[]>([]);
  const [managerChannelProposalIds, setManagerChannelProposalIds] = useState<string[]>([]);
  // Cards this page created from the Manager channel. A card created from a
  // Goal conversation stays in that Goal's timeline and never joins Manager Chat.
  const [managerSessionProposalIds, setManagerSessionProposalIds] = useState<string[]>([]);
  const restoredProposalIdsRef = useRef(new Set<string>());
  const [mobileSidebarOpen, setMobileSidebarOpen] = useState(false);
  const [theme, setTheme] = useState<WorkspaceTheme>(readWorkspaceTheme);
  const [attentionNotificationsEnabled, setAttentionNotificationsEnabled] = useState<boolean>(readAttentionNotificationPreference);
  const [attentionNotificationSupportState, setAttentionNotificationSupportState] = useState<AttentionNotificationSupport>(() => attentionNotificationSupport());
  // Keys seen since notifications were enabled; null until the first read seeds it.
  const seenAttentionKeysRef = useRef<Set<string> | null>(null);
  const [goalContexts, setGoalContexts] = useState<Record<string, GoalRepositoryContext>>({});
  const [larkConnections, setLarkConnections] = useState<LarkGoalConnection[]>([]);
  const digestInitRef = useRef(false);
  const digestSinceRef = useRef(Number.NaN);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const channelScrollRef = useRef<HTMLDivElement>(null);
  const followConversationRef = useRef(true);
  const [followingConversation, setFollowingConversation] = useState(true);
  const setConversationFollowing = useCallback((following: boolean) => {
    followConversationRef.current = following;
    setFollowingConversation(following);
  }, []);
  const readReturnRef = useRef<string | undefined>(undefined);
  const conversationScrollTopRef = useRef(0);
  const [showLatestMessage, setShowLatestMessage] = useState(false);
  const settingsReturnFocusRef = useRef<HTMLElement | null>(null);
  const settingsFromModelMenuRef = useRef(false);
  const imageInputRef = useRef<HTMLInputElement>(null);
  const lifecyclePendingGoalIdsRef = useRef(new Set<string>());
  const quickCompletingTodoIdsRef = useRef(new Set<string>());
  const [digest, setDigest] = useState<{ done: number; failed: number } | null>(null);
  const selectedGoalId = controlledGoalId === undefined ? localGoalId : controlledGoalId;
  const actionReadback = useTypedActionReadback(readOnly, selectedGoalId);
  const selectedAgentId = controlledAgentId ?? localAgentId;
  const goalAgentId = goalCreationAgentId(selectedAgentId, agents);
  const goalDraftPreparations = useRef(new Map<string, Promise<WorkspaceActionPreview>>());
  // Only execution runtimes count: the read-only status projection answers
  // questions but runs nothing, and the loading placeholder is not a fact.
  const runtimeReadiness = useMemo(() => deriveRuntimeReadiness(agents
    .filter((agent) => agent.adapterKind !== "status_projection" && agent.source !== "detecting")
    .map((agent) => ({
      agentId: agent.agentId, label: agent.label, available: agent.available,
      unavailableReason: agent.unavailableReason ?? null, executable: agent.executable ?? null, environmentVariable: agent.environmentVariable ?? null,
    })), selectedAgentId), [agents, selectedAgentId]);
  // A re-check reads the runtime catalog again; the answer arrives as new agents.
  const [recheckingRuntimes, setRecheckingRuntimes] = useState(false);
  useEffect(() => { setRecheckingRuntimes(false); }, [agents]);
  useEffect(() => {
    if (!recheckingRuntimes) return;
    const timer = window.setTimeout(() => setRecheckingRuntimes(false), 8_000);
    return () => window.clearTimeout(timer);
  }, [recheckingRuntimes]);
  function recheckRuntimes() {
    if (!callbacks.onRecheckRuntimes) return;
    setRecheckingRuntimes(true);
    callbacks.onRecheckRuntimes();
  }
  const conversationKey = workspaceConversations?.managed ? conversationContextKey({kind: "managed", ...workspaceConversations.managed.target}) : originalConversation ? conversationContextKey({ kind: "bound", ...originalConversation.target }) : selectedWorkspaceRef
    ? conversationContextKey({ kind: "project", projectRef: selectedWorkspaceRef })
    : selectedGoalId ?? "manager";
  const composerDraftKey = conversationInputKey(conversationKey, selectedAgentId, managedWorkActive || Boolean(originalConversation));
  const [modelSettingsSaving, setModelSettingsSaving] = useState<Record<string, boolean>>({});
  async function saveModelSettings(change: () => void | Promise<void>) {
    const key = composerDraftKey;
    setModelSettingsSaving(current => ({...current, [key]: true}));
    try { await change(); }
    finally { setModelSettingsSaving(current => { const next = {...current}; delete next[key]; return next; }); }
  }
  const { composer, setComposer, restoreFailedSubmission,
    sending, setSending, steering, setSteering, actionFeedback, setActionFeedback,
    imageAttachments, setImageAttachments, imageAttachmentError, setImageAttachmentError,
    loopxMessageReceipt, setLoopxMessageReceipt, isCurrentConversation,
    retainedDrafts, restoreRetainedDraft,
  } = useConversationInputState(composerDraftKey, Boolean(originalConversation));
  useEffect(() => {
    const input = composerRef.current;
    if (!input) return;
    const resize = () => {
      input.style.height = "auto";
      input.style.height = `${Math.min(input.scrollHeight, 120)}px`;
    };
    resize();
    let width = input.clientWidth;
    const observer = new ResizeObserver(() => {
      if (input.clientWidth === width) return;
      width = input.clientWidth;
      resize();
    });
    observer.observe(input);
    return () => observer.disconnect();
  }, [composer, selectedGoalId, managerChatOpen]);
  async function reviewGoalDraft(draft: GoalDraft, edit = false, draftId = "") {
    // Source message + reviewed contents survive retry without merging distinct requests.
    if (!edit && goalDraftReady(draft)) {
      // Keep existing locale-scoped operation ids compatible, but discover
      // both languages so changing presentation cannot duplicate a Goal.
      const operationIds = await Promise.all((["zh-CN", "en"] as const).map(async language => {
        const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(
          JSON.stringify([draftId, draft, goalAgentId, language])));
        return Array.from(new Uint8Array(bytes), value => value.toString(16).padStart(2, "0")).join("");
      }));
      const operationId = operationIds[locale === "zh-CN" ? 0 : 1];
      const preparationKey = JSON.stringify([selectionScope, draftId, draft, goalAgentId]);
      const pendingPreparation = goalDraftPreparations.current.get(preparationKey);
      if (pendingPreparation) return await pendingPreparation;
      const preparation = (async () => {
        // A reload or language change reads the original operation before
        // preparing anything. Cached data cannot certify a failed read.
        const readback = await listTypedActions({contextKind: "manager"});
        const recorded = readback.find(proposal => proposal.action_kind === "goal.create"
          && operationIds.some(id => proposal.idempotency_key === `workspace-goal.create-${id}`
            && proposal.normalized_parameters.goal_id === `goal-${id}`));
        if (recorded) return workspaceProposal(recorded, t);
        return await createPreview(goalCreateRequest({ objective: draft.objective,
          completion: draft.completion_criteria, boundary: draft.execution_boundary,
          permission: "read_only", agentId: goalAgentId, contextGoalId: null, operationId,
          startExecution: agents.find(agent => agent.agentId === goalAgentId)?.adapterKind === "codex_app_server" }, t), { select: false });
      })();
      goalDraftPreparations.current.set(preparationKey, preparation);
      try { return await preparation; }
      finally { goalDraftPreparations.current.delete(preparationKey); }
    }
    setActionDraft({ kind: "goal", goalId: null, goalTitle: "", agentId: goalAgentId,
      text: draft.objective, completionCriteria: draft.completion_criteria,
      executionBoundary: draft.execution_boundary, permission: "read_only" });
  }
  async function confirmGoalDraft(proposal: WorkspaceActionPreview) {
    if (readOnly) throw new Error(t("source.readOnlyWriteError"));
    if (proposal.actionKind !== "goal.create") throw new Error(t("actionReview.targetChanged"));
    const current = proposals[proposal.previewId] ?? proposal;
    if (!current.reviewPlan?.canApply) {
      setSelection({ item: current, kind: "proposal" });
      return current;
    }
    return await applyProposal(current, { presentation: "inline" });
  }
  function suggestReply(text: string) {
    setComposer(composer ? `${composer}\n${text}` : text);
    composerRef.current?.focus();
  }
  // A draft for another Goal waits until that Goal's composer is the visible one.
  const [composerPrefill, setComposerPrefill] = useState<{ goalId: string; text: string; workAgentId?: string; workSessionId?: string; statusUrl?: string } | null>(null);
  const reportFeedback = agentWorkActive && composerPrefill?.workAgentId && composerPrefill.workAgentId === selectedWorkAgentId
    && composerPrefill.goalId === selectedGoalId && composerPrefill.statusUrl === (statusSourceControl?.activeSource.statusUrl ?? "/status.json")
    ? composerPrefill : null;
  const [stewardFeedbackDraft, setStewardFeedbackDraft] = useState<{ bindingId: string; sessionId: string; source: string; text: string } | null>(null);
  const feedbackStatusSource = statusSourceControl?.activeSource.statusUrl ?? "/status.json";
  useEffect(() => {
    if (!stewardFeedbackDraft) return;
    if (stewardFeedbackDraft.source !== feedbackStatusSource) { setStewardFeedbackDraft(null); return; }
    if (selectedGoalId || originalConversation?.target.bindingId !== stewardFeedbackDraft.bindingId
        || originalConversation.target.sessionId !== stewardFeedbackDraft.sessionId
        || conversationSessionId !== stewardFeedbackDraft.sessionId || !originalConversation.session?.resumable) return;
    setStewardFeedbackDraft(null);
    suggestReply(stewardFeedbackDraft.text);
  }, [stewardFeedbackDraft, feedbackStatusSource, selectedGoalId, originalConversation, conversationSessionId]);
  const previousReportFeedback = useRef(reportFeedback);
  useEffect(() => {
    const leftFeedbackDirectory = previousReportFeedback.current && previousReportFeedback.current === composerPrefill && !reportFeedback;
    previousReportFeedback.current = reportFeedback;
    if (leftFeedbackDirectory) {setComposerPrefill(null); return;}
    if (!composerPrefill || composerPrefill.goalId !== selectedGoalId) return;
    if (composerPrefill.statusUrl && composerPrefill.statusUrl !== (statusSourceControl?.activeSource.statusUrl ?? "/status.json")) {
      setComposerPrefill(null); return;
    }
    if (composerPrefill.workAgentId && (!reportFeedback?.workSessionId || selectedWorkSessionId !== reportFeedback.workSessionId
        || !workspaceConversations?.managed || `managed:${workspaceConversations.managed.target.sessionId}` !== reportFeedback.workSessionId)) return;
    setComposerPrefill(null);
    suggestReply(composerPrefill.text);
  }, [composerPrefill, reportFeedback, selectedGoalId, selectedWorkSessionId, workspaceConversations?.managed?.target.sessionId, conversationKey, statusSourceControl?.activeSource.statusUrl]);
  function draftAttentionMessage(attention: WorkspaceAttention, intent: "reply" | "explain") {
    // A display summary is not a usable reply context: it may cut through a URL.
    const task = attention.details?.requestText ?? attention.text;
    const key = intent === "reply" ? "drawer.attentionReplyPrefill"
      : attention.details?.interaction === "decision" ? "drawer.decisionExplainPrefill" : "drawer.attentionExplainPrefill";
    const reportAgent = attention.details?.reportReview ? attention.details.boundAgent ?? attention.details.createdBy : null;
    const route = attention.details?.reportFeedbackRoute;
    const edition = attention.details?.reportBundleSha256;
    const reference = edition && reportAgent
      ? `\n\nGoal: ${attention.goalId}\nAgent: ${reportAgent}\nTodo: ${attention.todoId}\nMaterial SHA-256: ${edition}`
      : attention.details?.todoIdentified ? `\n\nTodo: ${attention.todoId}` : "";
    const text = t(key, { task }) + reference;
    if (route?.kind === "bound") {
      if (!workspaceConversations?.onOpenOriginal || !edition || !reportAgent) return;
      const target = {bindingId: route.binding_id, sessionId: route.session_id};
      setSelection(null);
      setStewardFeedbackDraft({...target, source: feedbackStatusSource, text});
      workspaceConversations.onOpenOriginal(target);
      return;
    }
    if (route === null) return;
    const reportSessionId = route?.session_id ?? attention.details?.reportSessionId;
    if (attention.goalId !== selectedGoalId) selectGoal(attention.goalId, "chat");
    if (reportAgent && callbacks.onSelectWorkAgent) {
      setLocalView("chat"); setActiveSessionRun(null);
      callbacks.onSelectWorkAgent(reportAgent, reportSessionId ? `managed:${reportSessionId}` : undefined);
    } else openGoalConversation();
    setSelection(null);
    setComposerPrefill({ goalId: attention.goalId, text,
      ...(reportAgent && callbacks.onSelectWorkAgent ? {
        workAgentId: reportAgent,
        workSessionId: reportSessionId ? `managed:${reportSessionId}` : undefined,
        statusUrl: feedbackStatusSource,
      } : {}) });
  }
  // The steward prompt set is owned by the client model; the quick-prompt row
  // reuses it so one affordance answers "what now / what blocks / what is proven".
  function stewardPromptText(id: string) {
    return stewardPrompts.find((item) => item.id === id)?.prompt ?? "";
  }
  const workspaceGoals = useMemo(() => model.goals.map((goal) => {
    const repository = goalContexts[goal.goalId];
    return repository ? {
      ...goal,
      repository: {
        branch: repository.branch,
        identity: repository.identity,
        label: repository.label,
        readOnly: true as const,
      },
    } : goal;
  }), [goalContexts, model.goals]);
  const managerNeedsYouCount = useMemo(
    () => workspaceGoals.filter((goal) => workspaceHomeLaneForGoal(goal) === "needs_you").length,
    [workspaceGoals],
  );
  const managerBlockingCount = useMemo(
    () => workspaceGoals.filter((goal) =>
      workspaceHomeLaneForGoal(goal) === "needs_you"
      && (goal.needsYouBlocking || goal.state === "等你")
    ).length,
    [workspaceGoals],
  );
  const selectedGoal = workspaceGoals.find((goal) => goal.goalId === selectedGoalId) ?? null;
  const workBrowseSource = researchReadSourceUrl ?? statusSourceControl?.activeSource.statusUrl ?? "/status.json";
  const workBrowseKey = JSON.stringify([workBrowseSource, selectedGoalId]);
  const routedWorkBrowse = readGoalWorkBrowse(workBrowseSearch ?? {}, selectedGoalId ?? "", workBrowseSource);
  const [localWorkBrowse, setLocalWorkBrowse] = useState({scope: workBrowseKey, value: routedWorkBrowse});
  const workBrowse = onWorkBrowseChange ? routedWorkBrowse
    : localWorkBrowse.scope === workBrowseKey ? localWorkBrowse.value : routedWorkBrowse;
  const changeWorkBrowse = (patch: Partial<GoalWorkBrowseState>, replace?: boolean) => {
    if (onWorkBrowseChange) onWorkBrowseChange(patch, workBrowseSource, replace);
    else setLocalWorkBrowse({scope: workBrowseKey, value: {...workBrowse, ...patch}});
  };
  const rootUnavailable = Boolean(rootGoalId && !selectedGoal);
  function openSettings(target: Extract<WorkspaceDrawerSelection, { kind: "settings" }>, returnToModel = false) {
    settingsReturnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    settingsFromModelMenuRef.current = returnToModel;
    setMobileSidebarOpen(false);
    writeSettingsRoute(target);
    setSelection(target);
  }
  useEffect(() => {
    const restore = () => {
      const target = readSettingsRoute(new URL(window.location.href));
      selectionRevision.current += 1;
      // Task history has its own route reader. Leaving settings may clear its
      // selection, but an unrelated history event must not clear a restored task.
      setSelectionState(current => target ? {scope: currentSelectionScope.current.scope, value: target}
        : current?.value?.kind === "settings" ? null : current);
    };
    window.addEventListener("popstate", restore);
    return () => window.removeEventListener("popstate", restore);
  }, []);
  function closeSettings() {
    writeSettingsRoute(null, true);
    setSelection(null);
    window.requestAnimationFrame(() => {
      const target = settingsFromModelMenuRef.current
        ? document.querySelector<HTMLElement>(".personal-chat-model-menu > summary")
        : settingsReturnFocusRef.current;
      if (target?.isConnected && target.getClientRects().length) target.focus({ preventScroll: true });
      else document.querySelector<HTMLElement>(".personal-mobile-menu")?.focus({ preventScroll: true });
    });
  }
  // Device settings belong to this host, even while a linked Goal is read-only.
  const settingsOpen = selection?.kind === "settings" && !hostReadOnly;
  const managerProjectionId = selectedGoalId;
  const items = useMemo(() => {
    const heartbeatSchedules: WorkspaceTimelineItem[] = Object.values(proposals)
      .filter((proposal) => proposal.actionKind === "heartbeat.bind" && proposal.goalId && proposal.status === "applied")
      .map((proposal) => ({
        id: `schedule:${proposal.goalId}:heartbeat`,
        kind: "schedule" as const,
        schedule: {
          agentId: selectedAgentId,
          executionHistory: [],
          goalId: proposal.goalId!,
          label: proposal.title,
          nextRunAt: t("drawer.schedulePending"),
          notificationRule: t("drawer.scheduleDefaultNotification"),
          schedule: proposal.fields.find((field) => field.key === "cadence")?.value ?? t("schedule.summary"),
          scheduleId: `${proposal.goalId}:heartbeat`,
          scheduleKind: "heartbeat" as const,
          status: proposal.status === "applied" ? "active" as const : "draft" as const,
          stopCondition: proposal.fields.find((field) => field.key === "stop_condition")?.value ?? t("drawer.scheduleDefaultStop"),
          timezone: proposal.fields.find((field) => field.key === "timezone")?.value ?? "Asia/Shanghai",
        },
      }));
    const merged: WorkspaceTimelineItem[] = [
      ...defaultTimeline(model, managerProjectionId, t),
      ...(model.timeline ?? []),
      ...heartbeatSchedules,
      ...dedupeProposals(Object.values(proposals))
        .filter((proposal) => proposal.actionKind !== "heartbeat.bind" || proposal.status !== "applied")
        .map((proposal) => ({ id: `proposal:${proposal.previewId}`, kind: "proposal" as const, proposal })),
    ];
    const projected = [...new Map(merged.map((item) => [item.id, item])).values()]
      .filter((item) => item.kind !== "proposal"
        || !["stale", "error"].includes(item.proposal.status)
        || item.proposal.reviewPlan?.retryOriginal === true
        || (item.proposal.reviewPlan?.operationFrame?.kind === "result"
          && item.proposal.reviewPlan.operationFrame.resultKind === "unknown")
        || sessionProposalIds.includes(item.proposal.previewId));
    return projected.filter((item) => {
      if (!selectedGoalId) return true;
      if (item.kind === "message") return true;
      if (item.kind === "proposal") return !item.proposal.goalId || item.proposal.goalId === selectedGoalId;
      if (item.kind === "attention") return item.attention.goalId === selectedGoalId;
      if (item.kind === "run") return item.run.goalId === selectedGoalId;
      if (item.kind === "schedule") return item.schedule.goalId === selectedGoalId;
      return item.output.goalId === selectedGoalId;
    });
  }, [managerProjectionId, model, proposals, selectedAgentId, selectedGoalId, sessionProposalIds, t]);
  const visibleTimelineItems = useMemo(() => {
    if (!activeSessionRun) return items;
    return items.filter((item) => {
      if (item.kind === "message") return true;
      if (item.kind === "run") return item.run.runId === activeSessionRun.runId;
      if (item.kind === "output") return item.output.runId === activeSessionRun.runId;
      return false;
    });
  }, [activeSessionRun, items]);
  useEffect(() => {
    if (!activeSessionRun) return;
    const latestRun = items.find((item) => item.kind === "run" && item.run.runId === activeSessionRun.runId);
    if (!latestRun || latestRun.kind !== "run") return;
    const currentSignature = JSON.stringify({
      completedSteps: activeSessionRun.completedSteps,
      latestActivity: activeSessionRun.latestActivity,
      messages: activeSessionRun.sessionMessages,
      sessionStatus: activeSessionRun.sessionStatus,
      status: activeSessionRun.status,
      totalSteps: activeSessionRun.totalSteps,
    });
    const latestSignature = JSON.stringify({
      completedSteps: latestRun.run.completedSteps,
      latestActivity: latestRun.run.latestActivity,
      messages: latestRun.run.sessionMessages,
      sessionStatus: latestRun.run.sessionStatus,
      status: latestRun.run.status,
      totalSteps: latestRun.run.totalSteps,
    });
    if (currentSignature !== latestSignature) setActiveSessionRun(latestRun.run);
  }, [activeSessionRun, items]);
  const managerMessages = useMemo(
    () => items.flatMap((item) => item.kind === "message" ? [item.message] : []),
    [items],
  );
  // One composer; ordinary sends queue, while Command+Enter explicitly steers.
  const composingRef = useRef(false);
  useEffect(() => { composingRef.current = false; }, [composerDraftKey]);
  const loopxDeliveryOpen = Boolean(conversationSessionId && loopxMode?.session_id === conversationSessionId
    && loopxMode?.enabled && loopxMode.active_turn_id);
  const runningMessage = managerMessages.find((message) => message.pending && Boolean(message.sourceTurnId)
    && message.sourceSessionId === conversationSessionId);
  const conversationTurnRunning = !loopxDeliveryOpen && !conversationQueuesFollowUps && Boolean(runningMessage);
  const steeringTurnId = conversationTurnRunning && conversationSupportsSteering && !readOnly
    && callbacks.onSteerConversationTurn ? runningMessage?.sourceTurnId : undefined;
  const queueTurnId = !loopxDeliveryOpen && !readOnly && callbacks.onQueueConversationTurn
    ? runningMessage?.sourceTurnId : undefined;
  const interruptTurnId = !readOnly && callbacks.onInterruptConversationTurn
    ? runningMessage?.sourceTurnId : undefined;
  const conversationQueue = useConversationQueue({
    sessionId: !readOnly && !workspaceConversations?.entryGate ? conversationSessionId : undefined,
    scope: `${statusSourceControl?.activeSource.statusUrl ?? "/status.json"}:${conversationKey}`,
    active: Boolean(runningMessage || selectedAgentModelReadback?.active_turn_id),
    refreshKey: `${managerMessages.length}:${Boolean(managerMessages.at(-1)?.pending)}:${steering}`,
  });
  const queueTurns = conversationQueue.readReady ? conversationQueue.turns : undefined;
  const queuedTurnKeys = useMemo(() => queueTurns && new Set(queueTurns.map(turn =>
    JSON.stringify([conversationSessionId, turn.turn_id]))), [queueTurns, conversationSessionId]);
  const observedQueue = useRef<{scope: string; snapshot: string} | null>(null);
  useEffect(() => {
    const turnId = conversationQueue.activeTurnId;
    if (!conversationSessionId || !conversationQueue.readReady || !callbacks.onObserveConversationQueue) return;
    const scope = JSON.stringify([statusSourceControl?.activeSource.statusUrl, conversationKey, conversationSessionId]);
    const snapshot = JSON.stringify([turnId, conversationQueue.turns.map(turn => turn.turn_id)]);
    const previous = observedQueue.current;
    if (previous?.scope === scope && previous.snapshot === snapshot) return;
    observedQueue.current = {scope, snapshot};
    if (previous?.scope !== scope && (!turnId || turnId === runningMessage?.sourceTurnId)) return;
    // A queued Turn can start and finish between polls after reconnect. Its
    // disappearance still requires original history, even with no live Turn.
    void callbacks.onObserveConversationQueue(conversationKey, conversationSessionId).catch(() => {
      if (observedQueue.current?.scope === scope && observedQueue.current.snapshot === snapshot) {
        observedQueue.current = {scope, snapshot: ""};
      }
    });
  }, [conversationQueue.activeTurnId, conversationQueue.turns, conversationQueue.readReady, conversationSessionId, runningMessage?.sourceTurnId,
    callbacks.onObserveConversationQueue, conversationKey, statusSourceControl?.activeSource.statusUrl]);
  const legacyDrafts = conversationSessionId ? legacySteeringRequests(conversationSessionId, composerDraftKey) : [];
  function restoreLegacyDraft(key: string) {
    if (composer.trim() || !conversationSessionId) return;
    const restored = restoreLegacySteeringRequest(composerDraftKey, key, conversationSessionId);
    if (restored) {
      setComposer(restored.text);
      if (restored.delivery === "queue" && !imageAttachments.length) setImageAttachments(restored.attachments ?? []);
    }
  }
  useEffect(() => {
    if (!conversationSessionId) return;
    const recovered = readSteeringRequest(composerDraftKey);
    if (recovered?.sessionId === conversationSessionId && (!composer || composer === recovered.text)) {
      if (!composer) setComposer(recovered.text);
      if (!imageAttachments.length && recovered.delivery === "queue" && recovered.attachments?.length) setImageAttachments(recovered.attachments);
    }
    else if (!composer && legacyDrafts[0]) restoreLegacyDraft(legacyDrafts[0][0]);
    // Recover only on conversation entry; clearing a draft must stay cleared.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [composerDraftKey, conversationSessionId]);
  const retainedSteering = readSteeringRequest(composerDraftKey);
  const retryingSteering = retainedSteering && retainedSteering.sessionId === conversationSessionId
    && retainedSteering.text.trim() === composer.trim() ? retainedSteering : undefined;
  const composerBlocked = Boolean(workspaceConversations?.entryGate) || steering || (!(retryingSteering || queueTurnId) && (sending || conversationTurnRunning));
  const historyBlocksSend = Boolean(conversationHistoryState?.sendBlocked
    || (originalConversation && conversationHistoryState?.phase === "unavailable"));
  const quickPromptBlocked = Boolean(workspaceConversations?.entryGate) || Boolean(originalConversation && !originalConversation.session?.resumable) || steering || sending || conversationTurnRunning;
  // The Goal overview is for reading; its composer folds to one line until asked for.
  const [overviewComposerOpen, setOverviewComposerOpen] = useState(false);
  useEffect(() => setOverviewComposerOpen(false), [selectedGoalId, selectedGoalTab]);
  function focusTurnComposer(turnId: string) {
    if (turnId !== steeringTurnId) return;
    setOverviewComposerOpen(true);
    composerRef.current?.focus();
    composerRef.current?.scrollIntoView({ block: "nearest" });
  }
  const composerCollapsed = Boolean(selectedGoal) && selectedGoalTab !== "chat" && !overviewComposerOpen
    && !composer.trim() && !actionDraft && !imageAttachments.length && !imageAttachmentError && !sending && !conversationTurnRunning;
  const managerChatItems = useMemo(
    () => items.filter((item) => item.kind === "message"
      || (item.kind === "proposal" && (managerSessionProposalIds.includes(item.proposal.previewId)
        || managerChannelProposalIds.includes(item.proposal.previewId)))),
    [items, managerSessionProposalIds, managerChannelProposalIds],
  );
  const boundManagerChat = Boolean(selectedWorkspaceRef || originalConversation);
  const managerTimelineItems = useMemo(() => boundManagerChat
    ? managerChatItems.filter(item => item.kind === "message") : managerChatItems, [boundManagerChat, managerChatItems]);
  const managedTimelineItems = useMemo(() => visibleTimelineItems.filter(item => item.kind === "message"), [visibleTimelineItems]);
  const managerTimelineUnavailable = Boolean(originalConversation && (originalSourceUnresolved
    || (conversationHistoryState && conversationHistoryState.phase !== "ready")));
  const managerTimelineTitle = managerTimelineUnavailable
    ? originalConversation?.error || conversationHistoryState?.phase === "unavailable" || conversationHistoryState?.phase === "partial"
      ? (locale === "zh-CN" ? "原会话暂不可用" : "Original conversation unavailable")
      : (locale === "zh-CN" ? "正在读取原会话…" : "Reading the original conversation…")
    : workspaceTitle;
  const managerTimelineDescription = managerTimelineUnavailable ? "" : t("workspace.empty");
  const managerTimelineEmpty = useMemo(() => managerTimelineTitle
    ? {title: managerTimelineTitle, description: managerTimelineDescription} : undefined,
    [managerTimelineTitle, managerTimelineDescription]);
  const timelineKey = `${selectionScope}:${conversationKey}:${selectedAgentId}`;

  // Draft edits do not change history. A retained history action still calls
  // the latest committed handler in its own conversation.
  const currentTimelineActions = useRef<typeof nextTimelineActions>(null);
  const timelineActionTarget = agentWorkActive ? conversationKey : selectedGoal?.goalId ?? conversationKey;
  const canCancelTimelineTurn = !readOnly && Boolean(callbacks.onCancelConversationPreparation);
  const canInterruptTimelineTurn = !readOnly && Boolean(callbacks.onInterruptConversationTurn);
  const goalDraftTargetChanged = t("actionReview.targetChanged");
  const nextTimelineActions = {
    key: timelineKey,
    select: setSelection,
    review: readOnly ? undefined : reviewGoalDraft,
    apply: readOnly ? undefined : confirmGoalDraft,
    suggest: readOnly ? undefined : suggestReply,
    adjust: focusTurnComposer,
    cancel: canCancelTimelineTurn ? () => callbacks.onCancelConversationPreparation?.(timelineActionTarget) : undefined,
    interrupt: canInterruptTimelineTurn ? (turnId: string) => callbacks.onInterruptConversationTurn?.(timelineActionTarget, turnId) : undefined,
    openGoalChat: (goalId: string, target?: ManagedConversationTarget) => { selectGoal(goalId, "chat", target); },
  };
  useLayoutEffect(() => { currentTimelineActions.current = nextTimelineActions; });
  const timelineActions = useMemo(() => {
    const current = () => currentTimelineActions.current?.key === timelineKey ? currentTimelineActions.current : null;
    return {
      onSelect: (value: WorkspaceDrawerSelection) => current()?.select(value),
      onReviewGoalDraft: async (...args: Parameters<typeof reviewGoalDraft>) => current()?.review?.(...args),
      onApplyGoalDraft: async (proposal: WorkspaceActionPreview) => {
        const apply = current()?.apply;
        if (!apply) throw new Error(goalDraftTargetChanged);
        return apply(proposal);
      },
      onSuggestReply: (text: string) => current()?.suggest?.(text),
      onAdjustTurn: (turnId: string) => current()?.adjust(turnId),
      onCancelPreparation: () => current()?.cancel?.(),
      onInterruptTurn: async (turnId: string) => { await current()?.interrupt?.(turnId); },
      onOpenGoalChat: (goalId: string, target?: ManagedConversationTarget) => current()?.openGoalChat(goalId, target),
    };
  }, [timelineKey, goalDraftTargetChanged]);
  const conversationOpen = (!agentWorkActive || managedWorkActive) && (selectedGoal ? selectedGoalTab === "chat" : managerChatOpen);
  const boundHistory = Boolean(originalConversation);
  const onReadTimelineMessage = useCallback(() => { setConversationFollowing(false); }, [setConversationFollowing]);
  const historyPositionScope = JSON.stringify([selectionScope, conversationKey, selectedAgentId,
    conversationMessageFocus?.sessionId, conversationMessageFocus?.messageId]);
  const [positionedHistoryScope, setPositionedHistoryScope] = useState<string | null>(null);
  const timelineReading = {
    queuedTurnKeys,
    messageFocus: conversationMessageFocus,
    historyPhase: conversationHistoryState?.phase,
    historyPositionReady: !boundHistory || (conversationOpen && positionedHistoryScope === historyPositionScope),
    onRetryHistory: conversationHistoryState?.retry,
    onReadMessage: onReadTimelineMessage,
  };
  const latestMessage = managerMessages.at(-1);
  const latestMessageTextLength = latestMessage?.text.length ?? 0;
  function scrollToLatestMessage() {
    setConversationFollowing(true);
    setShowLatestMessage(false);
    const scroller = channelScrollRef.current;
    if (scroller) {
      readReturnRef.current = returnedAnswerStart(scroller)?.key;
      scroller.scrollTop = scroller.scrollHeight;
      conversationScrollTopRef.current = scroller.scrollTop;
    }
  }
  function readReturnedAnswer() {
    const scroller = channelScrollRef.current;
    const start = scroller ? returnedAnswerStart(scroller) : null;
    if (!scroller || !start || start.key === readReturnRef.current) return false;
    readReturnRef.current = start.key;
    setConversationFollowing(false);
    scroller.scrollTop = start.top;
    conversationScrollTopRef.current = scroller.scrollTop;
    setShowLatestMessage(false);
    return true;
  }
  useLayoutEffect(() => {
    readReturnRef.current = undefined;
    setConversationFollowing(!conversationMessageFocus);
    conversationScrollTopRef.current = channelScrollRef.current?.scrollTop ?? 0;
    setPositionedHistoryScope(null);
    setShowLatestMessage(false);
    if (conversationOpen && !conversationMessageFocus) readReturnedAnswer();
  }, [historyPositionScope, conversationOpen]);
  useLayoutEffect(() => {
    if (!boundHistory || !conversationOpen || !managerMessages.length || conversationHistoryState?.phase === "loading"
      || positionedHistoryScope === historyPositionScope) return;
    // Linked images have no src until the scroll anchor is in place. Native
    // lazy loading can otherwise start fetching at the top before we move.
    if (followConversationRef.current && !readReturnedAnswer()) scrollToLatestMessage();
    setPositionedHistoryScope(historyPositionScope);
  }, [boundHistory, conversationOpen, managerMessages.length, conversationHistoryState?.phase, historyPositionScope, positionedHistoryScope]);
  useEffect(() => {
    if (!conversationOpen) return;
    let frame = 0;
    const follow = () => {
      if (!followConversationRef.current) return;
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(() => {
        if (!followConversationRef.current) return;
        if (!readReturnedAnswer()) scrollToLatestMessage();
      });
    };
    follow();
    // Images, expanded replies and a resized window can change the viewport
    // without a new message. Keep following only while the reader is at the end.
    const observer = new ResizeObserver(follow);
    const scroller = channelScrollRef.current;
    const readQuote = (event: Event) => {
      const details = event.target;
      if (!(details instanceof HTMLDetailsElement) || !details.open || !details.classList.contains("conversation-reply-context")) return;
      setConversationFollowing(false);
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(() => details.querySelector("summary")?.scrollIntoView({block: "nearest"}));
    };
    if (scroller) {
      scroller.addEventListener("toggle", readQuote, true);
      observer.observe(scroller);
      scroller.querySelectorAll(".personal-channel-timeline").forEach(element => observer.observe(element));
    }
    return () => {observer.disconnect(); scroller?.removeEventListener("toggle", readQuote, true); window.cancelAnimationFrame(frame);};
  }, [conversationOpen, conversationKey, selectedAgentId, managerMessages.length,
    latestMessageTextLength, latestMessage?.pending, latestMessage?.activity?.length, latestMessage?.steps]);
  useEffect(() => {
    const route = `${selectionScope}:${routedTodoId ?? ""}`;
    if (restoredTodoRoute.current === route || !selectedGoal || selectedGoal.loadState) return;
    restoredTodoRoute.current = route;
    selectionRevision.current += 1;
    if (!routedTodoId) {
      setSelectionState(current => current?.value?.kind === "todo" ? null : current);
      return;
    }
    // A URL update caused by a current selection must not discard the facts
    // just read by the completed-history owner outside the active Todo window.
    if (selectionState?.scope === selectionScope && selectionState.value?.kind === "todo"
      && selectionState.value.item.todoId === routedTodoId) return;
    const todo = selectedGoal.agentTodos.find(item => item.todoId === routedTodoId);
    // Unknown local IDs may read the exact request through the existing owner;
    // remote status cannot grant a fallback request to the local backend.
    if (!todo && readOnly) {setSelectionState(null); return;}
    const item = todo ?? {todoId: routedTodoId, sourceTodoId: routedTodoId, detailMode: "request_only" as const,
      text: locale === "zh-CN" ? "任务详情待读取" : "Task details pending", done: false};
    setSelectionState({scope: selectionScope, value: {kind: "todo", item: {...item,
      goalId: selectedGoal.goalId, goalTitle: selectedGoal.title, ownerLabel: item.claimedBy}}});
  }, [selectionScope, routedTodoId, selectedGoal, readOnly, locale, selectionState]);
  const workspaceReview = useDeliveryReview(selectedGoal, model.userTodos, !readOnly && !settingsOpen
    && (selectedGoalTab === "overview" || selectedGoalTab === "tasks" || selectedGoalTab === "files") && !selectedGoal?.loadState, selectionScope);
  const workspaceDigest = useGoalWorkspaceDigest(selectedGoal, model.userTodos, items,
    workspaceReview.usable ? workspaceReview.snapshot?.goal_map : null);
  // "Since you looked" (RFC goal-workspace-surface §5.7): compare the current
  // digest with this browser's last acknowledged look at this Goal on this
  // source. Nothing here writes to the service or reads cost. Comparing on
  // open can only under-count while a Goal is still loading (every count is
  // "present now and not in the marker"); the marker itself advances from
  // the latest complete look when the owner marks it seen or leaves.
  const seenStatusSource = statusSourceControl?.activeSource.statusUrl ?? "/status.json";
  const seenGoalLoaded = Boolean(selectedGoal && !selectedGoal.loadState);
  const seenMarkerInput = useMemo<SeenMarkerInput | null>(() => {
    if (!selectedGoal || !seenGoalLoaded) return null;
    return {
      observedAt: workspaceDigest.observedAt,
      counts: {
        open: workspaceDigest.work.open, blocked: workspaceDigest.work.classes.blocked, done: workspaceDigest.work.done,
        decisions: workspaceDigest.needsYou.availability === "ok" ? workspaceDigest.needsYou.blocking : null,
      },
      // Only an item that waits on the owner is a decision; an optional user action keeps the typed owner's classification.
      decisionIds: model.userTodos.filter((item) => item.goalId === selectedGoal.goalId && item.blocking).map((item) => item.todoId),
      doneTodoIds: workspaceDigest.work.rail.done,
      blockedTodoIds: workspaceDigest.work.rail.blocked,
      resultIds: items.flatMap((item) => item.kind === "output" && item.output.goalId === selectedGoal.goalId ? [item.output.outputId] : []),
    };
  }, [selectedGoal, seenGoalLoaded, workspaceDigest, model.userTodos, items]);
  const latestSeenInputsRef = useRef(new Map<string, SeenMarkerInput>());
  const seenScopeKey = (source: string, goalId: string) => JSON.stringify([source, goalId]);
  useEffect(() => {
    if (selectedGoal && seenMarkerInput) latestSeenInputsRef.current.set(seenScopeKey(seenStatusSource, selectedGoal.goalId), seenMarkerInput);
  }, [selectedGoal, seenMarkerInput, seenStatusSource]);
  const [sinceYouLooked, setSinceYouLooked] = useState<{ goalId: string; source: string; delta: SinceYouLookedDelta } | null>(null);
  const seenComparedRef = useRef<string | null>(null);
  const comparedSeenInputsRef = useRef(new Map<string, SeenMarkerInput>());
  const seenVisitRef = useRef<{ source: string; goalId: string } | null>(null);
  // "Mark seen" acknowledges what is on screen now and becomes the look this
  // visit stands on; leaving acknowledges only the compared look (shown when
  // material), so a change that arrived during the visit without being
  // presented is still reported next time. No write moves the marker back
  // behind a newer acknowledgment.
  function advanceSeenMarker(goalId: string, source: string, look: "latest" | "compared") {
    const scope = seenScopeKey(source, goalId);
    const input = look === "latest" ? latestSeenInputsRef.current.get(scope) : comparedSeenInputsRef.current.get(scope);
    if (!input) return;
    const storage = seenMarkerStorage();
    const key = seenMarkerStorageKey(source, goalId);
    const stored = readSeenMarker(storage, key);
    if (stored && stored.observedAt > input.observedAt) return;
    writeSeenMarker(storage, key, buildSeenMarker(input));
    if (look === "latest") comparedSeenInputsRef.current.set(scope, input);
  }
  useEffect(() => {
    if (!selectedGoal || !seenGoalLoaded || !seenMarkerInput) return;
    // An owner refresh still in flight when the Goal opens belongs to this
    // look: against a real service it lands after the open, so compare once
    // it has, not against the snapshot it is about to replace.
    if (refreshState === "loading") return;
    const scope = seenScopeKey(seenStatusSource, selectedGoal.goalId);
    if (seenComparedRef.current === scope) return;
    seenComparedRef.current = scope;
    comparedSeenInputsRef.current.set(scope, seenMarkerInput);
    const storage = seenMarkerStorage();
    const key = seenMarkerStorageKey(seenStatusSource, selectedGoal.goalId);
    const previous = readSeenMarker(storage, key);
    if (!previous) { writeSeenMarker(storage, key, buildSeenMarker(seenMarkerInput)); return; }
    const delta = compareSeenMarker(previous, seenMarkerInput);
    if (delta.material) setSinceYouLooked({ goalId: selectedGoal.goalId, source: seenStatusSource, delta });
  }, [selectedGoal, seenGoalLoaded, seenMarkerInput, seenStatusSource, refreshState]);
  // Leaving a Goal records the look that was compared on this visit; if the
  // line was shown, that look acknowledges it.
  useEffect(() => {
    const current = selectedGoal && seenGoalLoaded ? { source: seenStatusSource, goalId: selectedGoal.goalId } : null;
    const previous = seenVisitRef.current;
    if (previous && (!current || current.goalId !== previous.goalId || current.source !== previous.source)) {
      advanceSeenMarker(previous.goalId, previous.source, "compared");
      seenComparedRef.current = null;
      setSinceYouLooked((shown) => shown && shown.goalId === previous.goalId && shown.source === previous.source ? null : shown);
    }
    if (current) seenVisitRef.current = current;
    else if (!selectedGoal) seenVisitRef.current = null;
  }, [selectedGoal, seenGoalLoaded, seenStatusSource]);
  function markSeen() {
    if (!sinceYouLooked) return;
    advanceSeenMarker(sinceYouLooked.goalId, sinceYouLooked.source, "latest");
    setSinceYouLooked(null);
  }
  const goalSuggestions = useMemo<GoalSuggestion[]>(() => {
    if (!selectedGoal) return [];
    const contract = selectedGoal.acceptanceObservation?.goal_acceptance_contract;
    return deriveGoalSuggestions({
      digest: workspaceDigest,
      todos: selectedGoal.agentTodos.map((todo) => ({ todoId: todo.todoId, text: todo.text })),
      execution: selectedGoal.execution ? { kind: selectedGoal.execution.kind } : null,
      criteria: hasConfiguredGoalChecks(contract) ? projectGoalAcceptanceCriteria(contract) : null,
    });
  }, [selectedGoal, workspaceDigest]);
  function goalSuggestionLabel(suggestion: GoalSuggestion): string {
    switch (suggestion.kind) {
      case "open_decisions": return t("suggestions.openDecisions", { count: suggestion.count });
      case "explain_blocked": return t("suggestions.explainBlocked", { count: suggestion.count });
      case "explain_failed_criterion": return t("suggestions.explainFailedCriterion", { criterion: suggestion.criterion });
      case "continue_idle": return t("suggestions.continueIdle", { count: suggestion.open });
      case "review_results": return t("suggestions.reviewResults", { count: suggestion.done });
    }
  }
  function applyGoalSuggestion(suggestion: GoalSuggestion) {
    const quote = (title: string) => locale === "zh-CN" ? `「${title}」` : `“${title}”`;
    switch (suggestion.kind) {
      case "open_decisions":
        setSelectedGoalTab("overview");
        setRailScope(selectionScope);
        return;
      case "review_results":
        setSelectedGoalTab("files");
        return;
      case "explain_blocked":
        void sendMessage(t("suggestions.explainBlockedPrompt", { count: suggestion.count, titles: suggestion.titles.map(quote).join(locale === "zh-CN" ? "、" : ", ") }));
        return;
      case "explain_failed_criterion":
        void sendMessage(t("suggestions.explainFailedCriterionPrompt", { criterion: suggestion.criterion }));
        return;
      case "continue_idle":
        void sendMessage(t("suggestions.continueIdlePrompt", { count: suggestion.open }));
        return;
    }
  }
  const drawerSelection = useMemo<Exclude<WorkspaceDrawerSelection, { kind: "settings" }> | null>(() => {
    if (selection?.kind === "settings") return null;
    if (selection?.kind === "proposal") {
      const current = proposals[selection.item.previewId];
      return current ? { kind: "proposal", item: current } : selection;
    }
    if (selection?.kind === "attention") return { kind: "attention", item: refreshAttention(selection.item, model.attentionHistory ?? model.userTodos) };
    if (selection?.kind === "goal") {
      const currentGoal = workspaceGoals.find((goal) => goal.goalId === selection.item.goalId);
      return currentGoal ? { ...selection, item: currentGoal } : selection;
    }
    if (selection?.kind === "todo") {
      const goal = workspaceGoals.find((goal) => goal.goalId === selection.item.goalId);
      const todo = goal?.agentTodos.find((item) => item.todoId === selection.item.todoId);
      return goal && !goal.loadState && todo ? { kind: "todo", item: {
        ...todo, goalId: goal.goalId, goalTitle: goal.title,
        ownerLabel: goal.agentLanes?.find((lane) => lane.agentId === todo.claimedBy)?.label ?? todo.claimedBy,
      } } : goal && !goal.loadState && selection.item.done ? selection
        : readOnly ? null : {kind: "todo", item: {...selection.item, detailMode: selection.item.detailMode ?? "missing_current", done: false, status: undefined}};
    }
    if (selection?.kind !== "run") return selection;
    const currentRun = items.find((item): item is Extract<WorkspaceTimelineItem, { kind: "run" }> =>
      item.kind === "run" && item.run.runId === selection.item.runId
    );
    return currentRun ? { item: currentRun.run, kind: "run" } : selection;
  }, [items, selection, proposals, workspaceGoals, model.attentionHistory, model.userTodos, readOnly]);
  // Home can inspect a linked Goal's request without selecting that Goal first.
  // Preserve the request owner's source boundary in the shared drawer.
  const drawerReadOnly = readOnly || workspaceGoals.some(goal => goal.goalId === drawerSelection?.item.goalId
    && goal.sourceAccess?.readOnly === true);

  const creationProposalId = drawerSelection?.kind === "proposal"
    && drawerSelection.item.actionKind === "goal.create"
    && drawerSelection.item.persisted !== false
      ? drawerSelection.item.previewId : null;
  const proposalReadback = useTypedActionProposalReadback(readOnly, creationProposalId);
  useEffect(() => {
    if (readOnly || !proposalReadback.isSuccess || !proposalReadback.data) return;
    const canonical = proposalReadback.data;
    // Readback updates an existing card only; it never discovers foreign cards
    // or changes the conversation that originally offered this operation.
    setProposals(current => current[canonical.proposal_id]
      ? { ...current, [canonical.proposal_id]: workspaceProposal(canonical, t) } : current);
  }, [readOnly, proposalReadback.data, proposalReadback.dataUpdatedAt, proposalReadback.isSuccess, t]);

  useEffect(() => {
    if (readOnly) {
      setGoalContexts({});
      setLarkConnections([]);
      return;
    }
    let cancelled = false;
    // Goal repositories and Lark connections are independent optional sources:
    // a missing lark-cli must not also hide every Goal's repository context.
    void fetchGoalContexts()
      .then((contexts) => {
        if (!cancelled) setGoalContexts(Object.fromEntries(contexts.map((row) => [row.goal_id, row.repository])));
      })
      .catch(() => {
        // Local context is optional; the Goal workspace stays usable without it.
      });
    void fetchLarkConnections()
      .then((connections) => {
        if (!cancelled) setLarkConnections(connections);
      })
      .catch(() => {
        // Lark is optional; Settings reports why it is unavailable.
      });
    return () => { cancelled = true; };
  }, [readOnly]);

  useEffect(() => {
    if (!mobileSidebarOpen) return;
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") setMobileSidebarOpen(false);
    }
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [mobileSidebarOpen]);

  useEffect(() => {
    if (selectedGoalId || !items.length) return;
    if (!digestInitRef.current) {
      digestInitRef.current = true;
      try {
        digestSinceRef.current = Date.parse(window.localStorage.getItem("loopx-pw-last-visit") ?? "");
        window.localStorage.setItem("loopx-pw-last-visit", new Date().toISOString());
      } catch {
        digestSinceRef.current = Number.NaN;
      }
    }
    const since = digestSinceRef.current;
    const runs = items.filter((item): item is Extract<WorkspaceTimelineItem, { kind: "run" }> => item.kind === "run").map((item) => item.run);
    const isFresh = (time?: string) => {
      const parsed = Date.parse(time ?? "");
      return !Number.isNaN(since) && !Number.isNaN(parsed) && parsed > since;
    };
    const nextDigest = {
      done: runs.filter((run) => run.status === "completed" && isFresh(run.latestActivity)).length,
      failed: runs.filter((run) => (run.status === "failed" || run.status === "interrupted") && isFresh(run.latestActivity)).length,
    };
    setDigest((current) => current?.done === nextDigest.done && current.failed === nextDigest.failed ? current : nextDigest);
  }, [items, selectedGoalId]);

  useEffect(() => {
    if (readOnly) {
      setProposals({});
      restoredProposalIdsRef.current.clear();
      setManagerChannelProposalIds([]);
      return;
    }
    if (!actionReadback.isSuccess || !actionReadback.data) return;
    const knownGoals = new Set(workspaceGoals.map(goal => goal.goalId));
    const stored = actionReadback.data.filter(proposal => selectedGoalId || proposal.context.kind === "manager"
      || (proposal.action_kind === "operation.execute" && knownGoals.has(String(proposal.normalized_parameters.goal_id))));
    const restoreable = stored
      // Acceptance plans are reviewed beside the delivery they check.
      .filter((proposal) => proposal.action_kind !== "goal.acceptance.check")
      .filter((proposal) => ["preview_ready", "gated", "deferred", "applying"].includes(proposal.status)
        || compileActionReviewPlan(proposal).retryOriginal === true
        || (proposal.action_kind === "team.plan" && proposal.status === "applied")
        || (proposal.action_kind === "todo.create" && proposal.status === "applied")
        || ((proposal.action_kind === "monitor.create" || proposal.action_kind === "monitor.update")
          && proposal.status === "applied"
          && compileActionReviewPlan(proposal).monitorSignalScope?.status === "preserved_current")
        || goalCreatedManagedSession(proposal) !== undefined
        // Terminal operations replace cached gated cards, including in an
        // already-open drawer. They never authorize local execution.
        || proposal.action_kind === "operation.execute")
      .map((proposal) => workspaceProposal(proposal, t))
      // Keep a launch receipt reachable after a reload; plain creation does
      // not have a Turn to revisit.
      .filter(proposal => proposal.actionKind !== "todo.create" || proposal.status !== "applied"
        || Boolean(proposal.reviewPlan?.taskExecution));
    const previousIds = restoredProposalIdsRef.current;
    restoredProposalIdsRef.current = new Set(restoreable.map(proposal => proposal.previewId));
    setProposals((current) => {
      const next = Object.fromEntries(Object.entries(current).filter(([id]) => !previousIds.has(id)));
      for (const proposal of restoreable) {
        const previous = current[proposal.previewId];
        // The stored confirmation outlives a failed dispatch attempt.
        // Keep the local reason until readback observes a different confirmation.
        const retryError = proposal.reviewPlan?.retryOriginal && previous?.reviewPlan?.retryOriginal
          && previous.actionKind === proposal.actionKind && previous.goalId === proposal.goalId
          && previous.updatedAt === proposal.updatedAt ? previous.errorMessage : undefined;
        next[proposal.previewId] = retryError ? { ...proposal, errorMessage: retryError } : proposal;
      }
      return next;
    });
    // The manager conversation shows the cards this channel offered: a team
    // plan the steward proposed from here is confirmed here, instead of the
    // owner hunting for the Goal whose workspace happens to hold the card.
    // A Goal-scoped fetch belongs to that Goal's workspace, not to this
    // conversation, so it is left alone.
    if (!selectedGoalId) setManagerChannelProposalIds(stored.filter(proposal => proposal.context.kind === "manager"
      || proposal.action_kind === "operation.execute")
      .map(proposal => proposal.proposal_id));
  }, [readOnly, selectedGoalId, actionReadback.data, actionReadback.dataUpdatedAt, actionReadback.isSuccess, t, workspaceGoals]);

  const homeOperations = Object.values(proposals).filter(proposal => proposal.actionKind === "operation.execute"
    && proposal.reviewPlan?.operationFrame?.kind === "confirmation" && proposal.status === "gated");
  function rememberSessionProposal(previewId: string, channelGoalId: string | null) {
    setSessionProposalIds((current) => current.includes(previewId) ? current : [...current, previewId]);
    if (channelGoalId === null) {
      setManagerSessionProposalIds((current) => current.includes(previewId) ? current : [...current, previewId]);
    }
  }

  async function createPreview(
    request: WorkspaceActionPreviewRequest,
    options: { select?: boolean } = {},
  ) {
    // The card belongs to the conversation on screen when the request started
    // (this render's selectedGoalId), even if its answer lands after the owner
    // moved elsewhere.
    if (readOnly || workspaceGoals.some(goal => goal.goalId === request.normalizedParameters.goal_id
      && goal.sourceAccess?.readOnly === true)) throw new Error(t("source.readOnlyWriteError"));
    const originatingSelection = selectionRevision.current;
    let local: WorkspaceActionPreview;
    try {
      local = callbacks.onPreviewAction
        ? await callbacks.onPreviewAction(request)
        : workspaceProposal(await previewTypedAction(request), t);
    } catch (error) {
      const completionFeedback = todoCompletionPreviewFeedback(error, request, t);
      if (completionFeedback !== null && error instanceof ChatApiError) {
        // All Task entrypoints use this preview route. Keep the owner's code
        // and diagnostics while explaining why this caller cannot complete.
        throw new ChatApiError(completionFeedback, error.payload);
      }
      if (!(error instanceof ChatApiError) || error.payload.error_code !== "action_preview_gate") throw error;
      const rawGate = error.payload.gate && typeof error.payload.gate === "object"
        ? error.payload.gate as Record<string, unknown>
        : {};
      const workspaceCandidates = workspaceCandidatesFromGate(rawGate);
      const gateKind = String(rawGate.kind ?? "workspace_selection_required");
      const requiresAgentBinding = gateKind === "agent_binding_required"
        || gateKind === "agent_identity_selection_required";
      // An unavailable first Agent is told in the owner's language from the
      // service's typed facts (which Agent, the catalog's own reason), never
      // from its protocol sentence; the form and its draft stay available.
      const agentGate = gateKind === "agent_unavailable" ? (() => {
        const agent = agentBackendLabel(String(rawGate.agent_id ?? "codex"));
        const reasonCode = String(rawGate.unavailable_reason ?? "");
        const reason = reasonCode === "executable_not_found" && typeof rawGate.executable === "string"
          ? t("proposal.agentGate.reason.executable_not_found", { executable: rawGate.executable })
          : reasonCode === "api_key_not_set" && typeof rawGate.environment_variable === "string"
            ? t("proposal.agentGate.reason.api_key_not_set", { variable: rawGate.environment_variable })
            : rawGate.registered === false ? t("proposal.agentGate.reason.unregistered") : t("proposal.agentGate.reason.unavailable");
        return {
          title: t("proposal.agentGate.title", { agent }),
          summary: t("proposal.agentGate.summary", { reason }),
          nextAction: t("proposal.agentGate.nextAction", { agent }),
          impact: t("proposal.agentGate.impact"),
        };
      })() : null;
      local = {
        actionKind: request.actionKind,
        fields: workspaceCandidates.map((candidate) => ({
          key: `workspace_ref:${candidate.workspaceRef}`,
          label: candidate.label,
          value: t("proposal.workspaceGate.candidateValue"),
        })),
        gate: {
          kind: gateKind,
          nextAction: agentGate ? agentGate.nextAction : typeof rawGate.next_action === "string" ? rawGate.next_action : undefined,
          summary: agentGate ? agentGate.summary : String(rawGate.summary ?? t("proposal.workspaceGate.defaultSummary")),
        },
        impact: agentGate ? `${agentGate.summary} ${agentGate.impact}` : requiresAgentBinding
          ? t("proposal.workspaceGate.agentImpact")
          : t("proposal.workspaceGate.selectionImpact"),
        previewId: `workspace-choice-${Date.now().toString(36)}`,
        persisted: false,
        sourceRequest: request,
        status: "gated",
        title: agentGate ? agentGate.title : requiresAgentBinding ? t("proposal.workspaceGate.agentTitle") : t("proposal.workspaceGate.selectionTitle"),
        workspaceCandidates,
      };
    }
    if (request.actionKind === "todo.update" && callbacks.onPreviewAction) {
      local = { ...local, todoOperation: typeof request.normalizedParameters.operation === "string"
        ? request.normalizedParameters.operation : undefined };
    }
    rememberSessionProposal(local.previewId, selectedGoalId);
    setProposals((current) => ({ ...current, [local.previewId]: local }));
    if (options.select !== false && isCurrentConversation() && selectionRevision.current === originatingSelection) {
      setSelection({ item: local, kind: "proposal" });
    }
    return local;
  }

  function requestGoalCreate() {
    setActionDraft({ kind: "goal", goalId: null, goalTitle: "", agentId: goalAgentId });
  }

  /** `keepGoalSelected` reads the result back on the Goal page instead of returning to the directory. */
  async function requestGoalLifecycle(goal: WorkspaceGoal, operation: GoalLifecycleOperation, { keepGoalSelected = false } = {}) {
    setMobileSidebarOpen(false);
    const reasonByOperation: Record<GoalLifecycleOperation, string> = {
      delete: "Deleted from the owner workspace",
      resume: "Resumed from the owner workspace",
      stop: "Stopped from the owner workspace",
    };
    const summaryByOperation: Record<GoalLifecycleOperation, string> = {
      delete: t("proposal.summary.lifecycleDelete", { title: goal.title }),
      resume: t("proposal.summary.lifecycleResume", { title: goal.title }),
      stop: t("proposal.summary.lifecycleStop", { title: goal.title }),
    };
    let stopProjection: GoalLifecycleProjection | null = null;
    let projectionOwnedByApply = false;
    try {
      if (operation === "stop") {
        if (lifecyclePendingGoalIdsRef.current.has(goal.goalId)) return;
        lifecyclePendingGoalIdsRef.current.add(goal.goalId);
        setLifecycleBusyGoalIds(new Set(lifecyclePendingGoalIdsRef.current));
        setSelection(null);
        stopProjection = {
          goalId: goal.goalId,
          next: "stopped",
          optimisticApplied: true,
          previous: goal.activationState,
        };
        setActionFeedback(t("feedback.applying", { title: summaryByOperation.stop }));
        callbacks.onGoalActivationStateChange?.(goal.goalId, "stopped");
      }
      if (callbacks.onExecuteGoalLifecycle) {
        if (operation === "delete") {
          throw new Error("The selected status source does not authorize Goal deletion.");
        }
        const result = await callbacks.onExecuteGoalLifecycle({
          goalId: goal.goalId,
          operation,
          reason: reasonByOperation[operation],
        });
        if (!result.projectionVerified) {
          throw new Error("Goal lifecycle projection did not verify.");
        }
        projectionOwnedByApply = true;
        callbacks.onGoalActivationStateChange?.(goal.goalId, result.activationState);
        setActionFeedback(t("feedback.completed", { title: summaryByOperation[operation] }));
        if (operation === "stop" && !keepGoalSelected) selectGoal(null);
        await reconcileStatus([goal.goalId]);
        return;
      }
      const proposal = await createPreview({
        actionKind: "goal.lifecycle",
        context: { kind: "goal_directory", goal_id: goal.goalId },
        idempotencyKey: `workspace-goal-${operation}-${goal.goalId}-${Date.now().toString(36)}`,
        normalizedParameters: {
          goal_id: goal.goalId,
          operation,
          reason: reasonByOperation[operation],
        },
        summary: summaryByOperation[operation],
      }, { select: operation !== "stop" });
      if (proposal.goalId !== goal.goalId || proposal.lifecycleOperation !== operation) {
        setSelection(null);
        throw new Error(t("actionReview.targetChanged"));
      }
      if (operation === "stop") {
        if (proposal.reviewPlan?.interaction === "direct") {
          projectionOwnedByApply = true;
          await applyProposal(proposal, {
            keepGoalSelected,
            lifecycleProjection: stopProjection ?? undefined,
            presentation: "feedback",
          });
        } else {
          if (stopProjection) {
            callbacks.onGoalActivationStateChange?.(stopProjection.goalId, stopProjection.previous);
          }
          setActionFeedback(proposal.gate
            ? t("feedback.gateRequired", { summary: proposal.gate.summary })
            : t("feedback.notCompleted", { status: proposal.status }));
          setSelection({ item: proposal, kind: "proposal" });
        }
      }
    } catch (error) {
      if (stopProjection && !projectionOwnedByApply) {
        callbacks.onGoalActivationStateChange?.(stopProjection.goalId, stopProjection.previous);
      }
      setActionFeedback(t("feedback.executionFailed", {
        error: error instanceof Error ? error.message : String(error),
      }));
    } finally {
      if (operation === "stop") {
        lifecyclePendingGoalIdsRef.current.delete(goal.goalId);
        setLifecycleBusyGoalIds(new Set(lifecyclePendingGoalIdsRef.current));
      }
    }
  }

  function focusGoalRegion(region: GoalVitalRegion) {
    if (!selectedGoal) return;
    if (region === "usage") {
      setSelection({ kind: "goal", item: selectedGoal });
      return;
    }
    setSelectedGoalTab(region === "tasks" ? "tasks" : "overview");
    window.requestAnimationFrame(() => {
      const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
      const target = region === "attention" ? document.getElementById(goalOverviewAttentionId) : null;
      if (target) {
        target.scrollIntoView({ behavior, block: "nearest" });
        target.focus({ preventScroll: true });
      } else if (region !== "tasks") {
        channelScrollRef.current?.scrollTo({ behavior, top: 0 });
      }
    });
  }

  function prepareScheduleDraft(kind: "heartbeat" | "monitor", goalId: string | null) {
    setActionDraft({ kind, goalId, goalTitle: workspaceGoals.find((goal) => goal.goalId === goalId)?.title ?? "", agentId: selectedAgentId });
    setSelection(null);
  }

  async function requestQuickTodoCompletion(todo: WorkspaceTodo) {
    if (quickCompletingTodoIdsRef.current.has(todo.todoId)) return;
    quickCompletingTodoIdsRef.current.add(todo.todoId);
    setQuickCompletingTodoIds(new Set(quickCompletingTodoIdsRef.current));
    setActionFeedback(t("feedback.preparingPreview", { title: todo.text }));
    try {
      await createPreview({
        actionKind: "todo.update",
        context: { goal_id: todo.goalId, kind: "todo", todo_id: todo.todoId },
        idempotencyKey: `workspace-todo-${todo.todoId}-complete-${Date.now().toString(36)}`,
        normalizedParameters: {
          ...(todo.claimedBy ? { agent_id: todo.claimedBy } : {}),
          goal_id: todo.goalId,
          operation: "complete",
          todo_id: todo.todoId,
        },
        summary: t("tasks.markComplete", { name: todo.text }),
      });
      setActionFeedback(null);
    } catch (error) {
      if (todoCompletionProofRequired(error)) {
        setSelection({kind: "todo", item: todo});
      }
      setActionFeedback(t("feedback.previewFailed", {
        error: error instanceof Error ? error.message : String(error),
      }));
    } finally {
      quickCompletingTodoIdsRef.current.delete(todo.todoId);
      setQuickCompletingTodoIds(new Set(quickCompletingTodoIdsRef.current));
    }
  }

  /**
   * Reconcile the projection after an applied action. The touched Goal is the
   * only one whose snapshot is dropped; a peer keeps the snapshot it already
   * had, so one Goal's pause does not send the rest of the workspace back to
   * its loading lane.
   */
  function reconcileStatus(invalidateGoalIds?: string[]) {
    const reconcile = callbacks.onReconcileStatus;
    const request = reconcile
      ? reconcile({ invalidateGoalIds })
      : callbacks.onRefresh?.();
    return Promise.resolve(request).catch(() => {
      setActionFeedback(t("feedback.goalRefreshFailed"));
    });
  }

  async function applyProposal(
    proposal: WorkspaceActionPreview,
    options: {
      keepGoalSelected?: boolean;
      lifecycleProjection?: GoalLifecycleProjection;
      presentation?: "drawer" | "feedback" | "inline";
    } = {},
  ) {
    if (proposal.reviewPlan && !proposal.reviewPlan.canApply) return proposal;
    if (proposal.actionKind === "team.plan" && proposal.status === "error"
      && !proposal.reviewPlan?.retryOriginal) return proposal;
    const isTodoCreation = proposal.actionKind === "todo.create" || proposal.actionKind === "monitor.create";
    const matchesTodoTarget = (observed: TypedActionProposal) => proposal.actionKind !== "todo.update" || (
      observed.normalized_parameters.goal_id === proposal.goalId
      && (!proposal.sourceRequest || observed.normalized_parameters.todo_id === proposal.sourceRequest.normalizedParameters.todo_id)
    );
    const showDrawer = options.presentation !== "feedback" && options.presentation !== "inline";
    const inferredLifecycleChange = proposal.actionKind === "goal.lifecycle"
      && proposal.goalId
      && (proposal.lifecycleOperation === "stop" || proposal.lifecycleOperation === "resume")
      ? {
          goalId: proposal.goalId,
          next: proposal.lifecycleOperation === "stop" ? "stopped" as const : "active" as const,
          optimisticApplied: false,
          previous: model.goals.find((goal) => goal.goalId === proposal.goalId)?.activationState
            ?? (proposal.lifecycleOperation === "stop" ? "active" as const : "stopped" as const),
        }
      : null;
    const lifecycleChange = options.lifecycleProjection ?? inferredLifecycleChange;
    setActionFeedback(t("feedback.applying", { title: proposal.title }));
    const applying = { ...proposal, errorMessage: undefined, reviewPlan: proposal.reviewPlan ? { ...proposal.reviewPlan, interaction: "pending" as const, reason: "apply_pending" as const, canApply: false as const } : undefined, status: "applying" as const };
    setProposals((current) => ({ ...current, [proposal.previewId]: applying }));
    if (showDrawer) setSelection({ item: applying, kind: "proposal" });
    let applyingSelection = selectionRevision.current;
    const stillSelected = () => selectionRevision.current === applyingSelection
      && currentSelectionScope.current.generation === selectionGeneration;
    const selectReceipt = (item: WorkspaceActionPreview) => {
      if (!stillSelected()) return;
      setSelection({item, kind: "proposal"});
      applyingSelection = selectionRevision.current;
    };
    if (lifecycleChange && !lifecycleChange.optimisticApplied) {
      callbacks.onGoalActivationStateChange?.(lifecycleChange.goalId, lifecycleChange.next);
    }
    try {
      if (callbacks.onApplyProposal) {
        await callbacks.onApplyProposal(proposal);
        const applied = { ...proposal, status: "applied" as const };
        setProposals((current) => ({ ...current, [proposal.previewId]: applied }));
        if (showDrawer) selectReceipt(applied);
        setActionFeedback(completedActionFeedback(applied, t));
        if (proposal.actionKind === "goal.lifecycle") {
          if (proposal.lifecycleOperation === "delete" || (proposal.lifecycleOperation === "stop" && !options.keepGoalSelected)) {
            if (stillSelected()) selectGoal(null);
          }
          if (proposal.lifecycleOperation === "delete" && proposal.goalId) {
            callbacks.onGoalDeleted?.(proposal.goalId);
          }
          void reconcileStatus(proposal.goalId ? [proposal.goalId] : undefined);
        }
        if (proposal.actionKind === "todo.update") {
          void reconcileStatus(proposal.goalId ? [proposal.goalId] : undefined);
        }
        return applied;
      }
      const result = await applyTypedAction(proposal.previewId);
      if (result.proposal.proposal_id !== proposal.previewId
        || result.proposal.action_kind !== proposal.actionKind
        || !matchesTodoTarget(result.proposal)
        || (isTodoCreation && result.proposal.normalized_parameters.goal_id !== proposal.goalId)
        || (proposal.actionKind === "goal.lifecycle" && (
          result.proposal.normalized_parameters.goal_id !== proposal.goalId
          || lifecycleOperationFor(result.proposal) !== proposal.lifecycleOperation
        ))) {
        throw new ChatApiError(t("actionReview.targetChanged"), { error_code: "action_response_mismatch" });
      }
      await actionReadback.acceptProposal(result.proposal);
      const applied = workspaceProposal(result.proposal, t);
      setProposals((current) => ({ ...current, [proposal.previewId]: applied }));
      if (showDrawer) selectReceipt(applied);
      if (applied.reviewPlan?.interaction !== "completed") {
        if (lifecycleChange) {
          callbacks.onGoalActivationStateChange?.(lifecycleChange.goalId, lifecycleChange.previous);
        }
        if (options.presentation !== "inline") selectReceipt(applied);
        setActionFeedback(
          result.proposal.status === "stale"
            ? t("feedback.stale")
            : applied.actionKind === "team.plan" && applied.status === "error" && !applied.reviewPlan?.canApply
              ? t("proposal.teamPlan.retryUnavailable")
            : t(`actionReview.${applied.reviewPlan!.reason}`),
        );
        return applied;
      }
      setActionFeedback(completedActionFeedback(applied, t));
      // Keep the success receipt visible for reviewed actions. Direct actions
      // surface the same result through the persistent feedback receipt.
      if (isTodoCreation || applied.actionKind === "goal.create" || applied.actionKind === "team.plan") {
        await callbacks.onRefresh?.();
      }
      if (applied.actionKind === "goal.lifecycle" && (applied.lifecycleOperation === "delete" || (applied.lifecycleOperation === "stop" && !options.keepGoalSelected))) {
        if (stillSelected()) selectGoal(null);
      }
      if (applied.actionKind === "goal.lifecycle" && applied.lifecycleOperation === "delete" && applied.goalId) {
        callbacks.onGoalDeleted?.(applied.goalId);
      }
      if (applied.actionKind === "goal.lifecycle" || applied.actionKind === "gate.resolve" || applied.actionKind === "todo.update") {
        void reconcileStatus(applied.goalId ? [applied.goalId] : undefined);
      }
      return applied;
    } catch (error) {
      if (lifecycleChange) {
        callbacks.onGoalActivationStateChange?.(lifecycleChange.goalId, lifecycleChange.previous);
      }
      if (error instanceof ChatApiError && error.payload.error_code === "protected_action") {
        const rawGate = error.payload.gate;
        const gate = rawGate && typeof rawGate === "object" ? rawGate as Record<string, unknown> : {};
        const returned = typedActionProposalSchema.safeParse(error.payload.proposal);
        const observed = returned.success && returned.data.proposal_id === proposal.previewId
          && returned.data.action_kind === proposal.actionKind && returned.data.normalized_parameters.goal_id === proposal.goalId
          ? workspaceProposal(returned.data, t) : proposal;
        const retryOriginal = returned.success && returned.data.status === "gated"
          && observed !== proposal && observed.reviewPlan?.retryOriginal === true
          && observed.reviewPlan.sourceFingerprint === proposal.reviewPlan?.sourceFingerprint;
        if (retryOriginal) await actionReadback.acceptProposal(returned.data);
        const gated = {
          ...observed,
          ...(retryOriginal ? {} : {
            reviewPlan: proposal.reviewPlan ? { ...proposal.reviewPlan, retryOriginal: undefined, interaction: "gated" as const, reason: "authority_gate" as const, canApply: false as const } : undefined,
            impact: proposal.reviewPlan?.retryOriginal ? "" : proposal.impact,
            primaryLabel: proposal.reviewPlan?.retryOriginal ? undefined : proposal.primaryLabel,
            status: "gated" as const,
          }),
          gate: {
            kind: String(gate.kind ?? "protected_action"),
            nextAction: typeof gate.next_action === "string" ? gate.next_action : undefined,
            summary: String(gate.summary ?? error.message),
          },
        };
        setProposals((current) => ({ ...current, [proposal.previewId]: gated }));
        // A newly discovered authority gate always deserves review. Preserve
        // its receipt and feedback without replacing a newer selection.
        if (options.presentation !== "inline") selectReceipt(gated);
        setActionFeedback(t("feedback.gateRequired", { summary: gated.gate.summary }));
        if (proposal.actionKind === "goal.create" && proposal.goalId) {
          callbacks.onRefresh?.();
          if (stillSelected()) selectGoal(proposal.goalId);
        }
        return gated;
      }
      const stale = error instanceof ChatApiError && isStaleActionFailure(error.payload);
      const readbackMismatch = error instanceof ChatApiError && error.payload.error_code === "action_response_mismatch";
      // Failed apply responses may carry the stored proposal. Otherwise read
      // it back: only the typed owner can authorize recovery of this identity.
      const returned = error instanceof ChatApiError
        ? typedActionProposalSchema.safeParse(error.payload.proposal) : null;
      let stored = returned?.success ? returned.data : undefined;
      const scopedReadback = isTodoCreation || ["team.plan", "goal.create", "todo.update"].includes(proposal.actionKind);
      if (!stored && isTodoCreation && !readbackMismatch && !stale) {
        try {
          // The Goal list can fail independently of a single confirmation.
          stored = await loadTypedAction(proposal.previewId, AbortSignal.timeout(8000));
        } catch { /* The Goal list may still be readable. */ }
      }
      if (!stored && scopedReadback && !readbackMismatch) {
        const readback = await actionReadback.refetch();
        // Query errors retain cached data; it cannot certify this attempt.
        if (readback.isSuccess) stored = readback.data?.find(item => item.proposal_id === proposal.previewId);
      }
      if (stored?.proposal_id === proposal.previewId && stored.action_kind === proposal.actionKind
        && matchesTodoTarget(stored)
        && (!scopedReadback || stored.normalized_parameters.goal_id === proposal.goalId)) {
        await actionReadback.acceptProposal(stored);
        const observed = workspaceProposal(stored, t);
        const reconciled = { ...observed, errorMessage: observed.status === "error"
          ? error instanceof Error ? error.message : String(error) : undefined };
        setProposals(current => ({ ...current, [proposal.previewId]: reconciled }));
        if (options.presentation !== "inline") selectReceipt(reconciled);
        if (observed.reviewPlan?.creationProgress?.goalId) void callbacks.onRefresh?.();
        setActionFeedback(stored.status === "stale" ? t("feedback.stale")
          : observed.reviewPlan?.interaction === "completed" ? completedActionFeedback(observed, t)
          : observed.reviewPlan?.retryOriginal ? t(`actionReview.${observed.reviewPlan.reason}`)
          : isTodoCreation ? t("actionReview.readback_unverified")
          : t("feedback.executionFailed", { error: error instanceof Error ? error.message : String(error) }));
        return reconciled;
      }
      const httpStatus = error instanceof ChatApiError ? error.payload.http_status : undefined;
      const interruptedResponse = error instanceof ChatApiError && error.payload.error_code === "chat_api_unavailable"
        && (httpStatus === undefined || (typeof httpStatus === "number"
          && (httpStatus < 400 || (httpStatus >= 500 && httpStatus < 600))));
      if (!stored && !stale && !readbackMismatch && interruptedResponse
          && isTodoCreation && proposal.reviewPlan?.reason === "canonical_create_projection_pending") {
        // A lost response or gateway 5xx without a typed result cannot erase
        // an observed commitment. The original apply rechecks its authority.
        setProposals(current => ({ ...current, [proposal.previewId]: proposal }));
        if (options.presentation !== "inline") selectReceipt(proposal);
        setActionFeedback(t("actionReview.readback_unverified"));
        return proposal;
      }
      const failed = {
        ...proposal,
        reviewPlan: proposal.reviewPlan ? { ...proposal.reviewPlan, retryOriginal: undefined, interaction: stale ? "refresh" as const : "repair" as const, reason: readbackMismatch || (isTodoCreation && !stale) ? "readback_unverified" as const : stale ? "stale_proposal" as const : "apply_failed" as const, canApply: false as const } : undefined,
        impact: proposal.reviewPlan?.retryOriginal ? "" : proposal.impact,
        primaryLabel: proposal.reviewPlan?.retryOriginal ? undefined : proposal.primaryLabel,
        errorMessage: error instanceof Error ? error.message : String(error),
        status: (stale ? "stale" : "error") as "stale" | "error",
      };
      setProposals((current) => ({ ...current, [proposal.previewId]: failed }));
      if (options.presentation !== "inline") selectReceipt(failed);
      setActionFeedback(isTodoCreation && !stale ? t("actionReview.readback_unverified") : t("feedback.executionFailed", { error: failed.errorMessage }));
      return failed;
    }
  }

  function openGoalConversation() {
    setSelectedGoalTab("chat");
    setActiveSessionRun(null);
    window.requestAnimationFrame(() => {
      const replies = channelScrollRef.current?.querySelectorAll<HTMLElement>(".personal-message.is-assistant");
      replies?.item(replies.length - 1)?.scrollIntoView({ block: "start" });
    });
  }

  const drawerCallbacks: PersonalWorkspaceCallbacks = {
    ...callbacks,
    onOpenRunSession: async (run) => {
      if (run.goalId !== selectedGoalId) selectGoal(run.goalId, "chat");
      else setSelectedGoalTab("chat");
      await callbacks.onOpenRunSession?.(run);
      setActiveSessionRun(run);
      setSelection(null);
    },
    onOpenGoal: (goalId, managedSession) => {
      selectGoal(goalId, managedSession ? "chat" : "overview", managedSession);
      void reconcileStatus([goalId]);
    },
    onOpenGoalView: (tab) => {
      if (tab === "chat") openGoalConversation();
      else setSelectedGoalTab(tab);
      setSelection(null);
    },
    onOpenOutput: (output) => {
      if (output.goalId !== selectedGoalId) selectGoal(output.goalId, "files");
      else setSelectedGoalTab("files");
      callbacks.onOpenOutput?.(output);
    },
    onApplyProposal: async proposal => { await applyProposal(proposal); },
    onSaveTodoRequirements: async (todo, text, basis, retry) => {
      if (retry?.status === "applied") return retry;
      let original = retry;
      if (retry) {
        const stored = await loadTypedAction(retry.previewId);
        if (stored.action_kind !== "todo.update" || stored.normalized_parameters.goal_id !== todo.goalId
          || stored.normalized_parameters.todo_id !== (todo.sourceTodoId ?? todo.todoId)
          || stored.normalized_parameters.text !== text) {
          throw new ChatApiError(t("actionReview.targetChanged"), {error_code: "action_response_mismatch"});
        }
        await actionReadback.acceptProposal(stored);
        original = {...workspaceProposal(stored, t), sourceRequest: retry.sourceRequest};
        if (original.status === "applied") return original;
      }
      const proposal = original ?? await createPreview({actionKind: "todo.update",
        context: {goal_id: todo.goalId, kind: "todo", todo_id: todo.sourceTodoId ?? todo.todoId},
        idempotencyKey: `workspace-todo-requirements-${todo.todoId}-${Date.now().toString(36)}`,
        normalizedParameters: {goal_id: todo.goalId, todo_id: todo.sourceTodoId ?? todo.todoId,
          ...(todo.claimedBy ? {agent_id: todo.claimedBy} : {}), operation: "edit", text, review_basis: basis},
        summary: t("drawer.requirementsSave"),
      }, {select: false});
      return applyProposal(proposal, {presentation: "inline"});
    },
    onExplainDecision: callbacks.onExplainDecision ?? ((attention) => draftAttentionMessage(attention, "explain")),
    onReplyToAttention: callbacks.onReplyToAttention ?? draftAttentionMessage,
    onCancelProposal: async (proposal) => {
      setSelection(null);
      setProposals((current) => {
        const next = { ...current };
        delete next[proposal.previewId];
        return next;
      });
      try {
        callbacks.onCancelProposal?.(proposal);
        if (!callbacks.onCancelProposal) {
          await actionReadback.acceptProposal(await cancelTypedAction(proposal.previewId));
        }
      } catch (error) {
        setProposals((current) => ({ ...current, [proposal.previewId]: proposal }));
        setActionFeedback(t("feedback.cancelFailed", { error: error instanceof Error ? error.message : String(error) }));
      }
    },
    onTransitionProposal: async (proposal, transition) => {
      if (proposal.persisted === false) {
        if (transition === "regenerate" && proposal.sourceRequest) {
          await createPreview(proposal.sourceRequest);
          setProposals((current) => {
            const next = { ...current };
            delete next[proposal.previewId];
            return next;
          });
        }
        return;
      }
      const result = await transitionTypedAction(proposal.previewId, transition);
      await actionReadback.acceptProposal(result, transition === "regenerate" ? proposal.previewId : undefined);
      const transitioned = workspaceProposal(result, t);
      const managerOwned = managerSessionProposalIds.includes(proposal.previewId)
        || managerChannelProposalIds.includes(proposal.previewId);
      rememberSessionProposal(transitioned.previewId, managerOwned ? null : proposal.goalId ?? selectedGoalId);
      setProposals((current) => {
        const next = { ...current };
        if (transition === "regenerate") delete next[proposal.previewId];
        next[transitioned.previewId] = transitioned;
        return next;
      });
      setSelection({ item: transitioned, kind: "proposal" });
    },
    onSelectWorkspaceCandidate: async (proposal, workspaceRef) => {
      if (!proposal.sourceRequest) return;
      setProposals((current) => {
        const next = { ...current };
        delete next[proposal.previewId];
        return next;
      });
      await createPreview({
        ...proposal.sourceRequest,
        idempotencyKey: `${proposal.sourceRequest.idempotencyKey}-${workspaceRef}`,
        normalizedParameters: { ...proposal.sourceRequest.normalizedParameters, workspace_ref: workspaceRef },
      });
    },
    onPreviewAction: createPreview,
    onRequestScheduleConfig: (kind, goalId) => prepareScheduleDraft(kind, goalId),
    onOpenNotificationSettings: (goalId) => openSettings({ goalId, kind: "settings", tab: "lark" }),
    onFetchNotificationTargets: () => fetchGoalChannelTargets(),
    onSetupGoalChannel: (options) => setupGoalChannel(options),
    onToggleGoalAutoNotify: (options) => configureGoalChannelAutoNotify(options),
    onUpdateSchedule: async (schedule, operation) => {
      const timestamp = Date.now().toString(36);
      const heartbeat = schedule.scheduleKind === "heartbeat";
      await createPreview({
        actionKind: heartbeat ? "heartbeat.bind" : "monitor.update",
        context: { kind: "schedule", goal_id: schedule.goalId },
        idempotencyKey: `workspace-monitor-${schedule.scheduleId}-${operation}-${timestamp}`,
        normalizedParameters: {
          agent_id: schedule.agentId ?? selectedAgentId,
          ...(!heartbeat && operation === "run_now" ? { endpoint_id: selectedAgentId } : {}),
          ...(operation === "edit" ? { cadence: "2h", ...(heartbeat ? { timezone: schedule.timezone ?? "Asia/Shanghai" } : {}) } : {}),
          goal_id: schedule.goalId,
          operation,
          ...(!heartbeat && operation === "run_now" && schedule.sessionId ? { session_id: schedule.sessionId } : {}),
          ...(!heartbeat ? { todo_id: schedule.scheduleId } : {}),
        },
        summary: operation === "pause" ? `暂停自动运行：${schedule.label}`
          : operation === "resume" ? `恢复自动运行：${schedule.label}`
            : operation === "run_now" ? `立即运行：${schedule.label}`
              : operation === "stop" ? `停止自动运行：${schedule.label}`
                : `编辑自动运行生命周期：${schedule.label}`,
      });
    },
  };
  const effectiveDrawerCallbacks: PersonalWorkspaceCallbacks = drawerReadOnly ? {
    onOpenGoal: drawerCallbacks.onOpenGoal,
    onOpenGoalView: drawerCallbacks.onOpenGoalView,
    onOpenOutput: drawerCallbacks.onOpenOutput,
  } : drawerCallbacks;

  function selectGoal(goalId: string | null, view: WorkspaceGoalTab = "overview", managedSession?: ManagedConversationTarget) {
    setLocalGoalId(goalId);
    setActiveSessionRun(null);
    setSelection(null);
    setLocalView(view);
    setMobileSidebarOpen(false);
    callbacks.onSelectGoal?.(goalId, view, managedSession);
  }

  function openAttention(item: WorkspaceAttention) {
    if (item.details?.reportReview) {
      setSelectedReportReview({goalId: item.goalId, todoId: item.todoId});
      selectGoal(item.goalId, "files");
    } else setSelection({kind: "attention", item});
  }

  function selectAgent(agentId: string) {
    setLocalAgentId(agentId);
    callbacks.onSelectAgent?.(agentId);
  }

  function updateTheme(next: WorkspaceTheme) {
    setTheme(next);
    writeWorkspaceTheme(next);
  }

  /**
   * Turning notifications on asks the browser once, from this click, and
   * only keeps the preference when the browser granted it. Items already
   * waiting are seeded as seen so enabling never replays the current lane.
   */
  async function updateAttentionNotifications(enabled: boolean) {
    if (!enabled) {
      setAttentionNotificationsEnabled(false);
      writeAttentionNotificationPreference(false);
      seenAttentionKeysRef.current = null;
      return;
    }
    let support = attentionNotificationSupport();
    if (support === "default") {
      try {
        support = attentionNotificationSupport({ Notification: { permission: await Notification.requestPermission() } });
      } catch {
        support = "denied";
      }
    }
    setAttentionNotificationSupportState(support);
    if (support !== "granted") {
      setAttentionNotificationsEnabled(false);
      writeAttentionNotificationPreference(false);
      return;
    }
    seenAttentionKeysRef.current = new Set(model.userTodos.map(attentionNotificationKey));
    setAttentionNotificationsEnabled(true);
    writeAttentionNotificationPreference(true);
  }

  // A notification opens its item in place. Selection is scoped to the
  // current Goal, so an item in another Goal waits until that Goal is shown.
  const [pendingNotificationItem, setPendingNotificationItem] = useState<WorkspaceAttention | null>(null);
  useEffect(() => {
    if (!pendingNotificationItem || pendingNotificationItem.goalId !== selectedGoalId) return;
    setPendingNotificationItem(null);
    setSelection({ kind: "attention", item: pendingNotificationItem });
  }, [pendingNotificationItem, selectedGoalId]);
  function openAttentionFromNotification(item: WorkspaceAttention) {
    window.focus();
    if (item.details?.reportReview) {openAttention(item); return;}
    if (item.goalId === selectedGoalId) { setSelection({ kind: "attention", item }); return; }
    setPendingNotificationItem(item);
    selectGoal(item.goalId, "overview");
  }

  async function sendMessage(messageOverride?: string, intent: "send" | "steer" = "send") {
    if (modelSettingsSaving[composerDraftKey]) return;
    const pendingImages = messageOverride ? [] : imageAttachments;
    const message = (messageOverride ?? composer).trim() || (pendingImages.length ? t("composer.imageAnalysisPrompt") : "");
    if (!message || composerBlocked || workspaceUnavailable || (originalConversation && !originalConversation.session?.resumable) || (workspaceConversations?.managed && !workspaceConversations.managed.session?.resumable) || historyBlocksSend) return;
    // A retained uncertain request must be durably recovered before any new
    // dispatch. Restoring its text alone cannot turn it into a fresh send.
    if (conversationSessionId && !readSteeringRequest(composerDraftKey)) {
      const legacy = legacySteeringRequests(conversationSessionId, composerDraftKey)[0];
      if (legacy) {
        restoreLegacySteeringRequest(composerDraftKey, legacy[0], conversationSessionId);
        if (!readSteeringRequest(composerDraftKey)) {
          setActionFeedback(t("feedback.steeringStorageUnavailable"));
          return;
        }
      }
    }
    const previousSteering = readSteeringRequest(composerDraftKey);
    const retry = previousSteering && previousSteering.sessionId === conversationSessionId && previousSteering.text.trim() === message
      ? previousSteering : undefined;
    if (previousSteering && !retry && previousSteering.sessionId === conversationSessionId) {
      setActionFeedback(locale === "zh-CN" ? "上条投递尚未确认，请先恢复原文重试。当前草稿已保留。" : "The previous delivery is unconfirmed. Restore its text to retry; this draft is retained.");
      return;
    }
    const queue = retry?.delivery === "queue" || (!retry && intent === "send" && Boolean(queueTurnId));
    if (queue && conversationSessionId && callbacks.onQueueConversationTurn) {
      if (retry && JSON.stringify(pendingImages) !== JSON.stringify(retry.attachments ?? [])) {
        setImageAttachmentError(locale === "zh-CN" ? "待确认消息的附件不能替换；原请求与当前附件已保留。" : "Unconfirmed attachments cannot be replaced. Original request and current attachments retained.");
        return;
      }
      const request = retry ?? { sessionId: conversationSessionId, turnId: queueTurnId!, text: message,
        id: crypto.randomUUID(), delivery: "queue" as const, attachments: pendingImages };
      if (!retainSteeringRequest(composerDraftKey, request)) {
        setActionFeedback(t("feedback.steeringStorageUnavailable"));
        return;
      }
      setSteering(true);
      setActionFeedback(null);
      try {
        await callbacks.onQueueConversationTurn(conversationKey, request.sessionId, request.text, request.id, request.attachments);
        retireSteeringRequest(composerDraftKey, request.id);
        if (!messageOverride) {
          setComposer("", composer);
          const acceptedImages = new Set(request.attachments?.map(image => image.id));
          setImageAttachments(current => current.filter(image => !acceptedImages.has(image.id)));
        }
      } catch (error) {
        if (error instanceof ChatApiError && error.payload.delivery_state === "not_delivered") retireSteeringRequest(composerDraftKey, request.id);
        setActionFeedback(error instanceof Error ? error.message : t("feedback.sendGenericError"));
      } finally { setSteering(false); }
      return;
    }
    if ((retry || (intent === "steer" && steeringTurnId)) && conversationSessionId && callbacks.onSteerConversationTurn) {
      if (pendingImages.length) {
        setImageAttachmentError(locale === "zh-CN" ? "本轮追加指令暂不支持附件，附件和草稿已保留。" : "This turn accepts text instructions only. Attachments and draft retained.");
        return;
      }
      const request = retry ?? { sessionId: conversationSessionId, turnId: steeringTurnId!, text: message, id: crypto.randomUUID() };
      if (!retainSteeringRequest(composerDraftKey, request)) {
        setActionFeedback(t("feedback.steeringStorageUnavailable"));
        return;
      }
      setSteering(true);
      setActionFeedback(null);
      setImageAttachmentError(null);
      try {
        await callbacks.onSteerConversationTurn(conversationKey, request.turnId, message, request.id);
        retireSteeringRequest(composerDraftKey, request.id);
        if (!messageOverride) setComposer("", composer);
        setActionFeedback(locale === "zh-CN" ? "执行器已接收本轮追加指令。" : "The executor accepted instructions for this turn.");
      } catch (error) {
        // Unknown delivery retries the original Turn even after it completes.
        // A confirmed non-delivery may use a new ingress after recovery.
        if (error instanceof ChatApiError && error.payload.delivery_state === "not_delivered") {
          retireSteeringRequest(composerDraftKey, request.id);
        }
        setActionFeedback(error instanceof Error ? error.message : t("feedback.sendGenericError"));
      } finally { setSteering(false); }
      return;
    }
    if (intent === "steer" && (conversationTurnRunning || queueTurnId)) {
      setActionFeedback(locale === "zh-CN" ? "此执行器不支持本轮纠偏；可按 Enter 排队，草稿已保留。" : "This executor cannot steer this turn. Press Enter to queue; draft retained.");
      return;
    }
    if (sending) return;
    setConversationFollowing(true);
    setShowLatestMessage(false);
    if (loopxMode?.session_id === conversationSessionId && loopxMode?.enabled && loopxMode.active_turn_id && conversationSessionId) {
      if (pendingImages.length) {
        setImageAttachmentError(locale === "zh-CN" ? "运行中的消息投递暂不支持图片，请暂停后发送。" : "Pause execution before sending images.");
        return;
      }
      setSending(true);
      try {
        const receipt = await sendLoopXMessage(conversationSessionId, message, loopxDelivery);
        if (!messageOverride) setComposer("", composer);
        setLoopxMessageReceipt(locale === "zh-CN" ? `${loopxDelivery === "queue" ? "已排队，等待后续回合" : loopxDelivery === "inbox" ? "已进入收件箱" : "已提交纠偏"} · ${receipt.status}` : `${loopxDelivery}: ${receipt.status}`);
      } catch (error) {setImageAttachmentError(error instanceof Error ? error.message : String(error));}
      finally {setSending(false);}
      return;
    }
    if (conversationTurnRunning) return;
    if (!messageOverride) {
      if (!selectedGoalId && !managerChatOpen && model.onboarding?.kind === "no_goals" && workspaceGoals.length === 0) {
        setSelectedGoalTab("chat");
      }
      setComposer("");
      setImageAttachments([]);
    }
    setImageAttachmentError(null);
    setSending(true);
    try {
      const previews = await callbacks.onSendMessage?.(message, selectedAgentId, conversationKey, pendingImages.length ? pendingImages : undefined);
      if (previews?.candidates?.length) {
        const drafted = await Promise.allSettled(previews.candidates.map((request) => createPreview(request, { select: false })));
        if (drafted.some((result) => result.status === "rejected")) setActionFeedback(t("feedback.proposalDraftFailed"));
      }
      // The decision is created last so it keeps the drawer selection.
      if (previews?.decision) await createPreview(previews.decision);
    } catch (error) {
      if (!messageOverride) {
        restoreFailedSubmission(message, pendingImages);
      }
      const errorMessage = error instanceof ChatApiError && error.payload.error_code === "unsupported_configuration"
        ? (locale === "zh-CN" ? "请在模型菜单调整配置后重试。" : "Adjust the model menu and retry.")
        : error instanceof Error ? error.message : t("feedback.sendGenericError");
      setActionFeedback(t("feedback.sendFailed", { error: errorMessage }));
    } finally {
      setSending(false);
    }
  }



  async function selectImages(files: FileList | readonly File[] | null) {
    if (!files?.length) return;
    const available = maxImageAttachmentCount - imageAttachments.length;
    const selected = Array.from(files).slice(0, Math.max(0, available));
    const invalid = selected.find((file) => !acceptedImageTypes.has(file.type) && !documentMime(file));
    const oversized = selected.find((file) => file.size > maxImageAttachmentBytes);
    if (selected.some(file => documentMime(file) && file.size > 48_000)) {
      setImageAttachmentError(locale === "zh-CN" ? "文本文件和消息共用 64KB 限额，请缩小文件。" : "Documents and message share a 64KB limit. Choose a smaller file.");
      return;
    }
    if (available <= 0) {
      setImageAttachmentError(t("composer.imageCountError", { count: maxImageAttachmentCount }));
      return;
    }
    if (invalid) {
      setImageAttachmentError(t("composer.imageTypeError"));
      return;
    }
    if (oversized) {
      setImageAttachmentError(t("composer.imageSizeError", { size: maxImageAttachmentBytes / 1024 / 1024 }));
      return;
    }
    if ([...imageAttachments, ...selected].reduce((total, image) => total + image.size, 0) > maxImageAttachmentTotalBytes) {
      setImageAttachmentError(t("composer.imageTotalSizeError", { size: maxImageAttachmentTotalBytes / 1024 / 1024 }));
      return;
    }
    try {
      const loaded = await Promise.all(selected.map((file) => readImageAttachment(file, t)));
      const envelope = {message: composer, attachments: [...imageAttachments, ...loaded].map(file => ({
        name: file.name, size: file.size, id: file.id, mime_type: file.mimeType,
        ...(isTextDocument(file.mimeType) ? {data_url: file.dataUrl} : {}),
      }))};
      if (new TextEncoder().encode(JSON.stringify(envelope)).length > 63_000) {
        throw new Error(locale === "zh-CN" ? "文本文件和消息共用 64KB 限额，请缩小文件。" : "Documents and message share a 64KB limit. Choose a smaller file.");
      }
      setImageAttachments((current) => [...current, ...loaded].slice(0, maxImageAttachmentCount));
      setImageAttachmentError(files.length > selected.length ? t("composer.imageCountError", { count: maxImageAttachmentCount }) : null);
    } catch (error) {
      setImageAttachmentError(error instanceof Error ? error.message : t("composer.imageReadGenericError"));
    } finally {
      if (imageInputRef.current) imageInputRef.current.value = "";
    }
  }

  function handleComposerPaste(event: ReactClipboardEvent<HTMLTextAreaElement>) {
    const images = Array.from(event.clipboardData.items)
      .filter((item) => item.kind === "file" && item.type.startsWith("image/"))
      .flatMap((item) => {
        const file = item.getAsFile();
        return file ? [file] : [];
      });
    if (!images.length) return;
    event.preventDefault();
    void selectImages(images);
  }

  async function refreshLarkState() {
    const connections = await fetchLarkConnections();
    setLarkConnections(connections);
  }

  async function refreshSettingsState() {
    await Promise.all([
      refreshLarkState(),
      callbacks.onRefresh?.(),
    ]);
  }

  async function refreshWorkspace() {
    if (!callbacks.onRefresh || refreshState === "loading") return;
    const sequence = ++refreshSequenceRef.current;
    if (refreshResetTimer.current !== null) {
      window.clearTimeout(refreshResetTimer.current);
      refreshResetTimer.current = null;
    }
    setRefreshState("loading");
    try {
      const result = await callbacks.onRefresh();
      if (result && result.ok === false) {
        setRefreshState("error");
      } else {
        setHistoryRefreshRevision((revision) => revision + 1);
        setRefreshState("done");
      }
    } catch {
      setRefreshState("error");
    }
    refreshResetTimer.current = window.setTimeout(() => {
      refreshResetTimer.current = null;
      if (refreshSequenceRef.current === sequence) setRefreshState("idle");
    }, 1800);
  }

  const settingsTarget = selection?.kind === "settings" ? selection : null;
  const settingsPage = settingsOpen ? (
    <Suspense fallback={<p className="personal-lazy-loading" role="status">{t("common.loading")}</p>}>
      <WorkspaceSettingsPage
        scope={settingsTarget?.scope ?? (settingsTarget?.goalId ? "goal" : "machine")}
        onNavigate={target => {writeSettingsRoute(target); setSelection(target);}}
        onOpenOriginalConversation={!readOnly && !rootGoalId && workspaceConversations?.onOpenOriginal ? target => {
          closeSettings(); workspaceConversations.onOpenOriginal!(target);
        } : undefined}
        callbacks={drawerCallbacks}
        focusGoalConnection={Boolean(settingsTarget?.goalId && settingsTarget.tab === "lark")}
        goalNotifications={model.goalNotifications ?? []}
        goals={workspaceGoals}
        initialGoalId={settingsTarget?.goalId}
        initialTab={settingsTarget?.tab ?? (settingsTarget?.goalId ? "capabilities" : "steward")}
        onChanged={() => void refreshSettingsState()}
        onClose={closeSettings}
        onThemeChange={updateTheme}
        theme={theme}
        attentionNotifications={hostReadOnly ? undefined : { enabled: attentionNotificationsEnabled, support: attentionNotificationSupportState }}
        onAttentionNotificationsChange={hostReadOnly ? undefined : updateAttentionNotifications}
      />
    </Suspense>
  ) : null;

  // The browser's answer can change outside this page (site settings). Read
  // it back whenever the owner returns or opens settings, and when the
  // permission owner reports a change, so a grant can be turned on from here
  // and a revocation shows as what it is. Nothing here asks for permission.
  useEffect(() => {
    const readBack = () => setAttentionNotificationSupportState((current) => {
      const support = attentionNotificationSupport();
      return support === current ? current : support;
    });
    readBack();
    window.addEventListener("focus", readBack);
    document.addEventListener("visibilitychange", readBack);
    let status: PermissionStatus | null = null;
    try {
      void navigator.permissions?.query({ name: "notifications" }).then((result) => { status = result; result.onchange = readBack; }).catch(() => {});
    } catch {
      // No permission owner to subscribe to; focus and settings still read back.
    }
    return () => {
      window.removeEventListener("focus", readBack);
      document.removeEventListener("visibilitychange", readBack);
      if (status) status.onchange = null;
    };
  }, [settingsOpen]);
  const attentionNotificationsActive = attentionNotificationsEnabled && attentionNotificationSupportState === "granted" && !readOnly;
  const backgroundRefreshRef = useRef(callbacks.onBackgroundRefresh);
  backgroundRefreshRef.current = callbacks.onBackgroundRefresh;
  const openAttentionRef = useRef(openAttentionFromNotification);
  openAttentionRef.current = openAttentionFromNotification;
  // Background freshness: while notifications are on, re-read the workspace
  // on a slow cadence so a decision raised elsewhere reaches this page.
  useEffect(() => {
    if (!attentionNotificationsActive || !backgroundRefreshRef.current) return;
    let cancelled = false;
    let timer = 0;
    const schedule = () => {
      timer = window.setTimeout(async () => {
        try { await backgroundRefreshRef.current?.(); } catch { /* the next tick retries */ }
        if (!cancelled) schedule();
      }, attentionPollIntervalMs(document.hidden));
    };
    const onVisibility = () => { if (!document.hidden && !cancelled) { window.clearTimeout(timer); schedule(); } };
    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => { cancelled = true; window.clearTimeout(timer); document.removeEventListener("visibilitychange", onVisibility); };
  }, [attentionNotificationsActive]);
  // The effect keys on the item identities, so a text or ordering change alone
  // never re-notifies; the items are read through a ref for the same reason.
  const attentionItemsRef = useRef(model.userTodos);
  attentionItemsRef.current = model.userTodos;
  const attentionKeySignature = model.userTodos.map(attentionNotificationKey).join("\n");
  useEffect(() => {
    if (!attentionNotificationsActive) { seenAttentionKeysRef.current = null; return; }
    const items = attentionItemsRef.current;
    const seen = seenAttentionKeysRef.current;
    // Identities seen while on are kept for the whole activation: a partial
    // read that omits an item must not turn its return into a new decision.
    const remembered = seen ? new Set(seen) : new Set<string>();
    for (const item of items) remembered.add(attentionNotificationKey(item));
    seenAttentionKeysRef.current = remembered;
    if (!seen) return;
    // Every listed item is remembered, so an optional action that later turns
    // blocking is not a new item; only an item first seen while it waits on
    // the owner interrupts.
    const fresh = notifiableAttention(newAttentionItems(seen, items));
    if (!fresh.length || !shouldNotifyAttention({
      enabled: true, support: attentionNotificationSupportState,
      visible: document.visibilityState === "visible", focused: document.hasFocus(),
    })) return;
    for (const content of attentionNotificationContents(fresh, { fallbackTitle: "LoopX", more: (count) => t("notifications.attentionMore", { count }) })) {
      try {
        const notification = new Notification(content.title, { body: content.body, tag: content.tag });
        const target = fresh.find((item) => attentionNotificationKey(item) === content.tag);
        notification.onclick = () => { notification.close(); openAttentionRef.current(target ?? fresh[0]); };
      } catch {
        // A constructor the environment refuses is not a page error.
      }
    }
  }, [attentionKeySignature, attentionNotificationsActive, attentionNotificationSupportState, t]);

  const composerSuggestions = (!originalConversation || !managerChatOpen) && !selectedWorkspaceRef && (!conversationOpen || !managerMessages.length) ? <div className="personal-composer-tools-panel">
            {selectedGoal && goalSuggestions.length ? (
              <div aria-label={t("suggestions.row")} className="personal-goal-suggestions" data-testid="goal-suggestions" role="group">
                {goalSuggestions.map((suggestion) => (
                  <button data-suggestion={suggestion.kind} disabled={quickPromptBlocked && suggestion.kind !== "open_decisions" && suggestion.kind !== "review_results"}
                    key={suggestion.kind} onClick={() => applyGoalSuggestion(suggestion)} type="button">{goalSuggestionLabel(suggestion)}</button>
                ))}
              </div>
            ) : null}
            {selectedGoal ? (
              <div className="personal-quick-prompts">
                <button aria-label={t("composer.nextAction")} disabled={quickPromptBlocked} onClick={() => void sendMessage(t("composer.nextActionPrompt"))} title={t("composer.sendMessageHint")} type="button"><MessageCircleQuestion size={13} /><span>{t("composer.nextAction")}</span></button>
                <button aria-label={t("composer.agentProgress")} disabled={quickPromptBlocked} onClick={() => void sendMessage(t("composer.agentProgressPrompt"))} title={t("composer.sendMessageHint")} type="button"><Send size={13} /><span>{t("composer.agentProgress")}</span></button>
                <button aria-label={t("composer.monitor")} disabled={sending} onClick={() => prepareScheduleDraft("monitor", selectedGoalId)} title={t("composer.sendMessageHint")} type="button"><CalendarClock size={13} /><span>{t("composer.monitor")}</span></button>
                <button aria-label={t("composer.blockers")} disabled={quickPromptBlocked || !stewardPromptText("gate")} onClick={() => void sendMessage(stewardPromptText("gate"))} title={t("composer.sendMessageHint")} type="button"><AlertCircle size={13} /><span>{t("composer.blockers")}</span></button>
                <button aria-label={t("composer.evidence")} disabled={quickPromptBlocked || !stewardPromptText("evidence")} onClick={() => void sendMessage(stewardPromptText("evidence"))} title={t("composer.sendMessageHint")} type="button"><FileText size={13} /><span>{t("composer.evidence")}</span></button>
              </div>
            ) : (
              <div className="personal-quick-prompts">
                <button aria-label={t("composer.globalTasks")} disabled={quickPromptBlocked} onClick={() => void sendMessage(t("composer.globalTasksPrompt"))} title={t("composer.sendMessageHint")} type="button"><MessageCircleQuestion size={13} /><span>{t("composer.globalTasks")}</span></button>
                <button aria-label={t("composer.globalProgress")} disabled={quickPromptBlocked} onClick={() => void sendMessage(t("composer.globalProgressPrompt"))} title={t("composer.sendMessageHint")} type="button"><Send size={13} /><span>{t("composer.globalProgress")}</span></button>
                <button aria-label={t("composer.createGoal")} onClick={requestGoalCreate} title={t("composer.createGoalHint")} type="button"><Plus size={13} /><span>{t("composer.createGoal")}</span></button>
              </div>
            )}
            </div>
             : null;
  const taskBoard = (active: boolean) => selectedGoal ? (<GoalTasksView digest={workspaceDigest}
                    historyEnabled={!readOnly || Boolean(selectedGoal.sourceAccess)} historyActive={active}
                    historyRefreshRevision={historyRefreshRevision}
                    goal={selectedGoal}
                    items={items}
                    onDraftTaskFromMessage={readOnly ? undefined : (reply) => {
                      const taskDraft = reply.trim();
                      setActionDraft({ kind: "todo", text: taskDraft, goalId: selectedGoalId, goalTitle: selectedGoal.title, agentId: selectedAgentId });
                    }}
                    onOpenChat={openGoalConversation}
                    onQuickComplete={readOnly ? undefined : requestQuickTodoCompletion}
                    onSelect={setSelection}
                    quickCompletingTodoIds={quickCompletingTodoIds}
                    selectedTodoId={drawerSelection?.kind === "todo" ? drawerSelection.item.todoId : null}
                    userTodos={model.userTodos}
                  />) : null;
  const goalResults = (active: boolean) => selectedGoal ? (<GoalOutputsView
                    active={active}
                    items={items.filter((item): item is Extract<WorkspaceTimelineItem, { kind: "output" }> => item.kind === "output")}
                    onSelect={setSelection}
                    reportState={model.periodicReports}
                    teamSessionId={!readOnly && selectedAgentId === "codex" ? conversationSessionId : undefined}
                    goalId={selectedGoal.goalId}
            localResults={!readOnly && active}
            reviewMaterials={!readOnly && active ? <Suspense fallback={<p role="status">{locale === "zh-CN" ? "正在读取审阅材料…" : "Loading review materials…"}</p>}>
              <GoalReportReviews key={JSON.stringify([seenStatusSource, selectedGoal.goalId])} goalId={selectedGoal.goalId} sourceId={seenStatusSource}
                zh={locale === "zh-CN"} callbacks={effectiveDrawerCallbacks}
                focusTodoId={selectedReportReview?.goalId === selectedGoal.goalId ? selectedReportReview.todoId : undefined}
                onSelectionChange={(todoId) => setSelectedReportReview(todoId ? {goalId: selectedGoal.goalId, todoId} : null)}
                refreshKey={JSON.stringify(model.userTodos.filter(item => item.goalId === selectedGoal.goalId))}/>
            </Suspense> : undefined}
            researchApi={researchApi}
            production={active && !readOnly && selectedGoalTab === "files" ? <Suspense fallback={<p role="status">{locale === "zh-CN" ? "正在读取作品…" : "Loading artifacts…"}</p>}>
              <ContentProductionResults key={selectedGoal.goalId} goalId={selectedGoal.goalId} review={workspaceReview}
                onOpenConversation={() => {setSelectedGoalTab("chat"); requestAnimationFrame(() => composerRef.current?.focus());}} />
            </Suspense> : undefined}
                  />) : null;
  const goalStatusNotice = selectedGoal?.loadState ? (
    <section className="personal-manager-greeting" role="status" data-testid="goal-status-loading">
      <div><strong>{t(selectedGoal.loadState === "error" ? "startup.goalError" : "startup.goalLoading")}</strong>
      <p>{t(selectedGoal.loadError ? `startup.error.${selectedGoal.loadError}` : "startup.independent")}</p>
      {selectedGoal.loadState === "error" ? selectedGoal.loadError === "authority" && !readOnly ?
        <button className="min-h-11 rounded-md border px-3 py-2 text-sm" type="button" onClick={() => openSettings({goalId: selectedGoal.goalId, kind: "settings", tab: "ownership"})}>{t("startup.storageSettings")}</button>
        : <button className="min-h-11 rounded-md border px-3 py-2 text-sm" type="button" onClick={() => void callbacks.onRefresh?.("missing")}>{t("startup.retry")}</button> : null}</div>
    </section>
  ) : null;
  const researchPanel = selectedGoal && (!readOnly || researchReadSourceUrl)
    ? <GoalResearchWorkbench goalId={selectedGoal.goalId} goals={workspaceGoals} onSelectGoal={id => selectGoal(id, "research")}
        onOpenTasks={() => setSelectedGoalTab("tasks")} active={!settingsOpen && selectedGoalTab === "research"}
        zh={locale === "zh-CN"} refreshRevision={historyRefreshRevision} readSourceUrl={researchReadSourceUrl}
        directoryReadSourceUrl={directoryReadSourceUrl} statusNotice={goalStatusNotice}
        showVerification={verificationVisit?.scope === selectionScope ? verificationVisit.count : undefined}
        verification={{
          acceptance: workspaceReview.usable ? workspaceReview.snapshot?.acceptance ?? selectedGoal.acceptanceObservation
            : selectedGoal.acceptanceObservation,
          lifecycle: selectedGoal.artifactLifecycle,
          liveAcceptance: !readOnly && !selectedGoal.sourceAccess,
        }} />
    : goalStatusNotice ?? <ContextHelp label={locale === "zh-CN" ? "来源无研究读取入口" : "Research source unavailable"} icon={CircleHelp}><p role="status">{locale === "zh-CN" ? "此来源尚未提供研究记录的读取入口。" : "This source does not provide a research history endpoint."}</p></ContextHelp>;
  return (
    <>
    <div hidden={settingsOpen}>
    <WorkspaceShell
      overlay={<WorkspaceCommandPalette key={paletteContext} open={paletteScope === paletteContext}
        enabled={!settingsOpen && !mobileSidebarOpen} readOnly={readOnly} unavailable={paletteUnavailable}
        onOpen={() => setPaletteScope(paletteContext)} onClose={() => setPaletteScope(null)}
        entries={workspaceCommandEntries({ goals: workspaceGoals, goalId: selectedGoalId, readOnly,
          userTodos: model.userTodos, sourceId: seenStatusSource,
          unavailable: paletteUnavailable, items: items.filter(item => item.kind !== "proposal"
            || (!actionReadback.isError && actionReadback.data?.some(current => current.proposal_id === item.proposal.previewId))) })}
        onSelect={entry => {
          if (entry.destination.kind === "goal") selectGoal(entry.destination.goalId);
          else setSelection(entry.destination.selection);
        }} />}
      notice={serviceNotice}
      drawer={drawerSelection ? <ContextDrawer agents={agents} attentionHistory={model.attentionHistory ?? model.userTodos} onSelectAttention={(item) => setSelection({ kind: "attention", item })}
        callbacks={effectiveDrawerCallbacks} goalNotifications={model.goalNotifications ?? []} goals={workspaceGoals} inspectorExpanded={taskInspectorExpanded} larkConnections={drawerReadOnly ? [] : larkConnections}
        todoReadbackUnavailable={drawerSelection.kind === "todo" && !workspaceGoals.some((goal) =>
          goal.goalId === drawerSelection.item.goalId && !goal.loadState && (drawerSelection.item.detailMode !== undefined || drawerSelection.item.done
            || goal.agentTodos.some((todo) => todo.todoId === drawerSelection.item.todoId)))}
        proposalReadbackUnavailable={drawerSelection.kind === "proposal" && drawerSelection.item.persisted === false ? false
          : creationProposalId ? proposalReadback.isError || !proposalReadback.data
          : actionReadback.isError || !actionReadback.data
            || (drawerSelection.kind === "proposal" && !actionReadback.data.some(proposal => proposal.proposal_id === drawerSelection.item.previewId))}
        proposalReadbackFetching={creationProposalId ? proposalReadback.isFetching : actionReadback.isFetching}
        onRetryProposalReadback={() => void (creationProposalId ? proposalReadback.refetch() : actionReadback.refetch())} onClose={() => {
        if (drawerSelection.kind === "proposal"
          && ["applied", "rejected"].includes(drawerSelection.item.status)
          && !(drawerSelection.item.status === "applied" && (drawerSelection.item.reviewPlan?.taskExecution
            || ["heartbeat.bind", "team.plan"].includes(drawerSelection.item.actionKind)))) {
          setProposals((current) => {
            const next = { ...current };
            delete next[drawerSelection.item.previewId];
            return next;
          });
        }
        setTaskInspectorExpanded(false);
        setSelection(null);
      }} onToggleInspectorSize={() => setTaskInspectorExpanded((current) => !current)} readOnly={drawerReadOnly} runs={items.flatMap((item) => item.kind === "run" ? [item.run] : [])} selection={drawerSelection} /> : null}
      drawerMode={drawerSelection?.kind === "todo" ? (taskInspectorExpanded ? "inspector-full" : "inspector") : "panel"}
      drawerOpen={drawerSelection !== null}
      mobileSidebarOpen={mobileSidebarOpen}
      onCloseMobileSidebar={() => setMobileSidebarOpen(false)}
      theme={theme}
      main={(
        <div className="personal-channel">
          <div>
          <ChannelHeader
            requestInventory={!readOnly && !rootUnavailable && !runtimeSourceUnavailable && originalConversation
              && (originalConversation.source?.context_kind === "project" || originalConversation.error)
              ? <OriginalProjectRequests key={originalConversation.target.sessionId} sessionId={originalConversation.target.sessionId} refreshKey={`${managerMessages.length}:${Boolean(managerMessages.at(-1)?.pending)}`}/>
              : !workspaceConversations?.entryGate && !readOnly && !rootUnavailable && !runtimeSourceUnavailable && !selectedGoalId && !selectedWorkspaceRef
              && (!originalConversation || originalConversation.source?.context_kind === "steward") ? <ConversationRequests
                key={originalConversation?.session?.session_id ?? "owner"} sessionId={conversationSessionId} ownerFallback={!originalConversation}
                refreshKey={`${managerMessages.length}:${managerMessages.at(-1)?.id ?? ""}:${Boolean(managerMessages.at(-1)?.pending)}`}/> : undefined}
            originalConversationTitle={workspaceConversations?.entryGate ? (locale === "zh-CN" ? "管家来源未核验" : "Steward source unverified") : originalConversation ? `${originalConversation.source?.app_ref ?? "Lark"} · ${originalTitle}` : undefined}
            agents={agents}
            scopeUnavailable={rootUnavailable}
            agentWorkActive={agentWorkActive}
            conversationScope={!workspaceConversations?.entryGate && !originalConversation && workspaceConversations && (workspaceConversations.projects?.length || workspaceConversations.readFailed || selectedWorkspaceRef) ? {
              onChange: (value) => {
                setActiveSessionRun(null);
                workspaceConversations.onSelect(value === stewardScopeValue ? null : value);
              },
              options: [
                { label: t("header.manager"), value: stewardScopeValue },
                ...(workspaceConversations.projects ?? []).map((project) => ({ label: project.title, value: project.project_ref })),
                ...(selectedWorkspaceRef && !selectedWorkspaceProject ? [{ disabled: true, label: workspaceTitle!, value: selectedWorkspaceRef }] : []),
                ...(workspaceConversations.readFailed ? [{ disabled: true, label: t("header.scopeWorkspacesUnavailable"), value: "workspaces-unavailable" }] : []),
              ],
              value: selectedWorkspaceRef ?? stewardScopeValue,
            } : null}
            workspaceGrantLabel={selectedWorkspaceRef ? t(workspaceUnavailable ? "workspace.grantRevoked" : selectedWorkspaceProject?.grant === "workspace_write" ? "workspace.grantWrite" : "workspace.grantRead") : null}
            conversationRunning={Boolean(observedConversationRunning || (runningMessage && !runningMessage.queued) || loopxDeliveryOpen)}
            managerChatOpen={managerChatOpen}
            managerChannelBinding={managerChannelBinding}
            managerRuntime={managerRuntime}
            mobileNavigationOpen={mobileSidebarOpen}
            allWorkOpen={railScope === selectionScope}
            onOpenAllWork={selectedGoal ? () => {setSelectedGoalTab("overview"); setRailScope(selectionScope);} : undefined}
            onOpenGoalDetails={selectedGoal ? (openingControl) => setSelection({ kind: "goal", item: selectedGoal, openingControl }) : undefined}
            onOpenGoalCapabilities={selectedGoal && !readOnly ? () => openSettings({ goalId: selectedGoal.goalId, kind: "settings", tab: "capabilities" }) : undefined}
            onOpenManagerSettings={!readOnly ? () => openSettings({ kind: "settings", tab: "steward" }) : undefined}
            onRefresh={callbacks.onRefresh && !runtimeSourceUnavailable ? () => void refreshWorkspace() : undefined}
            onOpenNavigation={() => setMobileSidebarOpen(true)}
            onOpenManagerChat={() => setSelectedGoalTab("chat")}
            onSelectGoalTab={(tab) => {
              if (tab === "chat") openGoalConversation();
              else setSelectedGoalTab(tab);
            }}
            onSelectAgent={selectAgent}
            onReturnManagerHome={() => {
              if (selectedWorkspaceRef || originalConversation) workspaceConversations?.onSelect(null);
              setSelectedGoalTab("overview");
              window.requestAnimationFrame(() => channelScrollRef.current?.scrollTo({ behavior: "smooth", top: 0 }));
            }}
            selectedAgentId={selectedAgentId}
            refreshState={refreshState}
            readOnlySourceLabel={readOnly ? sourceGoal?.sourceAccess?.label ?? statusSourceControl?.activeSource.label : undefined}
            selectedGoal={runtimeSourceUnavailable ? null : selectedGoal}
            selectedGoalTab={selectedGoalTab}
            composerVisible={!composerCollapsed}
            researchControl={selectedGoal && !selectedGoal.loadState && !readOnly && !runtimeSourceUnavailable && selectedGoalTab === "research" ? <GoalResearchMode key={selectionScope} goalId={selectedGoal.goalId} zh={locale === "zh-CN"} refreshRevision={historyRefreshRevision} onSettings={() => openSettings({goalId: selectedGoal.goalId, kind: "settings", tab: "capabilities"})}/> : undefined}
            goalLifecycleBusy={selectedGoal ? lifecycleBusyGoalIds.has(selectedGoal.goalId) : false}
            onOpenWorkspace={() => selectGoal(null)}
            onRequestGoalLifecycle={selectedGoal && (!readOnly || callbacks.onExecuteGoalLifecycle)
              ? (operation) => void requestGoalLifecycle(selectedGoal, operation, { keepGoalSelected: true })
              : undefined}
            resumeReviewed={!callbacks.onExecuteGoalLifecycle}
          />
          {runtimeSourceUnavailable ? <section className="personal-runtime-source-error" role="alert">
            <div><strong>{t("source.runtimeUnavailable", {source: statusSourceControl.activeSource.label})}</strong>
              {statusSourceControl.errorMessage ? <details><summary>{t("source.failureDetails")}</summary><p>{statusSourceControl.errorMessage}</p></details> : null}</div>
            {callbacks.onRefresh ? <button disabled={refreshState === "loading"} type="button" onClick={() => void refreshWorkspace()}>{t("startup.retry")}</button> : null}
          </section> : null}
          {!runtimeSourceUnavailable && selectedGoal && !selectedGoal.loadState && !agentWorkActive && selectedGoalTab === "overview" ? <GoalVitals digest={workspaceDigest} goal={selectedGoal} items={items} userTodos={model.userTodos} onFocusRegion={focusGoalRegion} />
            : !runtimeSourceUnavailable && selectedGoal?.loadState === "loading" && selectedGoalTab === "overview" ? <GoalVitalsSkeleton /> : null}
          {!readOnly ? <UsageStatisticsNotice onDetails={() => openSettings({ kind: "settings", tab: "machine" })} /> : null}
          </div>
            {selectedGoalId && selectedGoalTab === "chat" && (!agentWorkActive || managedWorkActive) && !readOnly && selectedAgentId === "codex" && (managedWorkActive ? callbacks.onObserveConversationQueue : callbacks.onStartLoopX) ? <GoalLoopXMode
              managed={managedWorkActive && workspaceConversations?.managed ? {target: workspaceConversations.managed.target,
                onObserve: async () => {await callbacks.onObserveConversationQueue!(conversationKey, workspaceConversations.managed!.target.sessionId);}} : undefined}
              onPrepare={() => callbacks.onPrepareLoopX!(selectedAgentId, selectedGoalId)}
              key={`${selectedGoalId}:${selectedAgentId}`} sessionId={conversationSessionId} onChange={setLoopxMode}
              onExecute={(operation, settings) => callbacks.onStartLoopX?.(operation, selectedAgentId, selectedGoalId, settings)}
            /> : null}
          <div className="personal-channel-scroll" data-agent-work={agentWorkActive && !managedWorkActive || undefined} data-active-goal-view={selectedGoal ? selectedGoalTab : undefined} ref={channelScrollRef}
            // The app owns return/latest anchoring while following. Browser
            // anchoring can otherwise look like an upward reader scroll when
            // native history grows. Restore native anchoring while reading.
            style={conversationOpen && followingConversation ? {overflowAnchor: "none"} : undefined}
            onScroll={(event) => {
              if (!conversationOpen) return;
              const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
              const nearBottom = scrollHeight - scrollTop - clientHeight < 64;
              // Growing content or a shorter viewport is not a reader moving up.
              if (nearBottom) setConversationFollowing(true);
              else if (scrollTop < conversationScrollTopRef.current) setConversationFollowing(false);
              conversationScrollTopRef.current = scrollTop;
              setShowLatestMessage(!nearBottom);
            }}>
            {!rootUnavailable && !runtimeSourceUnavailable ? <>
            {selectedGoalId && selectedGoalTab === "chat" && !agentWorkActive && callbacks.onSelectWorkAgent ? <section className="attached-agent-conversations"><button type="button" className="attached-conversation-entry" onClick={() => callbacks.onSelectWorkAgent?.("")}>{locale === "zh-CN" ? "Agent 工作记录" : "Agent work conversations"}</button></section> : null}
            {selectedGoalId && selectedGoalTab === "chat" && !agentWorkActive && !readOnly && selectedAgentId === "codex" && conversationSessionId && loopxMode?.settings.execution_config && loopxMode.settings.agent_id ? <GoalTeamResults
              key={`${conversationSessionId}:${loopxMode.settings.agent_id}:${loopxMode.settings.execution_config}`}
              sessionId={conversationSessionId} zh={locale === "zh-CN"}
              refreshKey={JSON.stringify(loopxMode.deliveries)}/>
              : null}
            {!selectedGoal && !managerChatOpen && digest && (digest.done + digest.failed) > 0 ? (
              <section className="personal-digest-card" aria-label={t("digest.away")}>
                <strong>{t("digest.away")}</strong>
                <div className="personal-digest-stats">
                  {digest.done > 0 ? <span><b>{digest.done}</b>{t("digest.completed")}</span> : null}
                  {digest.failed > 0 ? <span><b>{digest.failed}</b>{t("digest.failed")}</span> : null}
                </div>
              </section>
            ) : null}
            {!selectedGoal && !managerChatOpen ? (
              <section className="personal-manager-greeting">
                <span><Bot size={20} /></span>
                <div><small className="personal-brief-date">{t("brief.title")} · {new Intl.DateTimeFormat(locale, { month: "long", day: "numeric", weekday: "short" }).format(new Date())}</small><strong>{t("home.greeting")}</strong><p>{model.goals.some((goal) => goal.activationState === "active" && goal.loadState) ? t("startup.partial") : model.onboarding?.kind === "no_goals" && model.goals.length === 0 ? t("home.firstGoal.greeting") : <>{t("home.waitingCount", { count: managerNeedsYouCount })} {managerBlockingCount > 0 ? t("home.blockingSummary", { count: managerBlockingCount }) : null} {!actionReadback.isError && homeOperations.length ? t("home.operationSummary", {count: homeOperations.length}) : null}</>}</p></div>
              </section>
            ) : null}
            {selectedGoal && !selectedGoal.loadState && readOnly && routedTodoId
              && !selectedGoal.agentTodos.some(todo => todo.todoId === routedTodoId) ? <ContextHelp label={locale === "zh-CN" ? "链接任务未读到" : "Linked task unavailable"} icon={CircleHelp}><p className="goal-overview-source-note" role="status">
                {locale === "zh-CN" ? "链接中的任务未出现在此来源的当前快照中；暂时无法查看其详情。" : "The linked task is not in this source’s current snapshot; its details are unavailable."}
              </p></ContextHelp> : null}
            {selectedGoal && (!goalStatusNotice || selectedGoalTab === "research") ? (
              <GoalWorkBrowseProvider key={workBrowseKey} value={workBrowse} onChange={changeWorkBrowse}>
              <GoalWorkspacePanels
                activeTab={selectedGoalTab} scrollRef={channelScrollRef} panels={goalStatusNotice ? {
                  overview: null, tasks: null, research: researchPanel, files: null, chat: null,
                } : {
                  overview: <GoalOverview sinceYouLooked={sinceYouLooked?.goalId === selectedGoal.goalId ? sinceYouLooked.delta : null} onMarkSeen={markSeen} onOpenAgentConversation={callbacks.onSelectWorkAgent} railOpen={railScope === selectionScope} onCloseRail={() => setRailScope(null)} digest={workspaceDigest} review={workspaceReview} active={!settingsOpen && selectedGoalTab === "overview"} goal={selectedGoal} items={items} userTodos={model.userTodos} readOnly={readOnly}
                    onOpenDetails={(openingControl) => setSelection({ kind: "goal", item: selectedGoal, openingControl })} onSelect={setSelection} onView={setSelectedGoalTab} onOpenVerification={() => {
                      setVerificationVisit(previous => ({scope: selectionScope, count: (previous?.count ?? 0) + 1}));
                      setSelectedGoalTab("research");
                    }}
                    selectedTodoId={drawerSelection?.kind === "todo" ? drawerSelection.item.todoId : null}
                    board={taskBoard(!settingsOpen && selectedGoalTab === "overview")}
                    historyRefreshRevision={historyRefreshRevision} proposals={proposals} onPreview={createPreview} />,
                  tasks: taskBoard(!settingsOpen && selectedGoalTab === "tasks"),
                  research: researchPanel,
                  files: goalResults(selectedGoalTab === "files" && !settingsOpen),
                  chat: agentWorkActive ? <GoalAgentWorkPage key={`${selectionScope}:${selectedWorkAgentId}`} goal={selectedGoal} agentId={selectedWorkAgentId!} readOnly={readOnly}
                    sessionId={selectedWorkSessionId} requireSessionChoice={Boolean(reportFeedback && !reportFeedback.workSessionId)}
                    attachedFeedback={reportFeedback && selectedWorkSessionId && selectedWorkSessionId === reportFeedback.workSessionId
                      ? {sessionId: selectedWorkSessionId, text: reportFeedback.text, onApplied: () => setComposerPrefill(null)} : undefined}
                    onSession={(id, replace) => {
                      if (reportFeedback && !replace && id !== reportFeedback.workSessionId) {
                        setComposerPrefill(reportFeedback.workSessionId ? null : {...reportFeedback, workSessionId: id});
                      }
                      callbacks.onSelectWorkSession?.(id, replace);
                    }}
                    onRetryManagedSession={workspaceConversations?.managed?.retry}
                    onSelect={id => callbacks.onSelectWorkAgent?.(id)} onClose={() => callbacks.onSelectWorkAgent?.(null)}>
                    {workspaceConversations?.managed?.error ? <p role="alert">{workspaceConversations.managed.error} <button type="button" onClick={workspaceConversations.managed.retry}>{t("history.retry")}</button></p> : null}
                    <ChannelTimeline key={timelineKey} {...timelineReading} readOnly={readOnly} items={managedTimelineItems} onSelect={timelineActions.onSelect} selectedGoal={selectedGoal}
                      onAdjustTurn={steeringTurnId ? timelineActions.onAdjustTurn : undefined}
                      onCancelPreparation={canCancelTimelineTurn ? timelineActions.onCancelPreparation : undefined}
                      onInterruptTurn={canInterruptTimelineTurn ? timelineActions.onInterruptTurn : undefined}/>
                  </GoalAgentWorkPage> : (<>
                    {selectedGoal && activeSessionRun?.goalId === selectedGoal.goalId ? (
                      <SessionRecordHeader
                        onClose={() => setActiveSessionRun(null)}
                        onOpenDetails={() => setSelection({ item: activeSessionRun, kind: "run" })}
                        run={activeSessionRun}
                      />
                    ) : null}
                    <ChannelTimeline key={timelineKey} {...timelineReading} readOnly={readOnly}
                      goalDraftPreparationContext={`${goalAgentId}:${locale}`}
                      onReviewGoalDraft={readOnly ? undefined : timelineActions.onReviewGoalDraft}
                      onApplyGoalDraft={readOnly ? undefined : timelineActions.onApplyGoalDraft}
                      onSuggestReply={readOnly ? undefined : timelineActions.onSuggestReply}
                      onOpenGoalChat={timelineActions.onOpenGoalChat}
                      items={visibleTimelineItems} onSelect={timelineActions.onSelect} selectedGoal={selectedGoal}
                      onAdjustTurn={steeringTurnId ? timelineActions.onAdjustTurn : undefined}
                      onCancelPreparation={canCancelTimelineTurn ? timelineActions.onCancelPreparation : undefined}
                      onInterruptTurn={canInterruptTimelineTurn ? timelineActions.onInterruptTurn : undefined} />
                  </>),
                }} />
              </GoalWorkBrowseProvider>
            ) : goalStatusNotice ?? (!managerChatOpen ? (
              <ManagerHomeBoard goals={workspaceGoals} attention={model.userTodos} onSelectAttention={openAttention}
                onRetry={() => void callbacks.onRefresh?.("missing")} onRetrySource={() => void refreshWorkspace()} onSelectGoal={selectGoal} systemHealth={model.systemHealth}
                onboarding={model.onboarding} onRequestGoalCreate={readOnly ? undefined : requestGoalCreate} onSuggestRequest={readOnly ? undefined : suggestReply}
                runtimeReadiness={readOnly || originalSourceUnresolved ? undefined : runtimeReadiness}
                recheckingRuntimes={recheckingRuntimes} onRecheckRuntimes={callbacks.onRecheckRuntimes ? recheckRuntimes : undefined}
                operations={actionReadback.isError ? [] : homeOperations} onSelectOperation={proposal => setSelection({kind: "proposal", item: proposal})} />
            ) : (
              <ChannelTimeline key={timelineKey} {...timelineReading} readOnly={readOnly} emptyState={managerTimelineEmpty}
                goalDraftPreparationContext={`${goalAgentId}:${locale}`}
                onReviewGoalDraft={readOnly ? undefined : timelineActions.onReviewGoalDraft}
                onApplyGoalDraft={readOnly ? undefined : timelineActions.onApplyGoalDraft}
                onSuggestReply={readOnly ? undefined : timelineActions.onSuggestReply}
                items={managerTimelineItems} onSelect={timelineActions.onSelect} selectedGoal={null} showManagerTeamResults={!boundManagerChat}
                onAdjustTurn={steeringTurnId ? timelineActions.onAdjustTurn : undefined}
                onCancelPreparation={canCancelTimelineTurn ? timelineActions.onCancelPreparation : undefined}
                onInterruptTurn={canInterruptTimelineTurn ? timelineActions.onInterruptTurn : undefined}
                onOpenGoalChat={timelineActions.onOpenGoalChat} />
            ))}
            </> : null}
          </div>
          {!rootUnavailable ? <div className="personal-composer-wrap" hidden={agentWorkActive && !managedWorkActive}>
            {workspaceConversations?.entryGate ? <div className="personal-history-notice" role={workspaceConversations.entryGate.unavailable ? "alert" : "status"}>
              <span>{workspaceConversations.entryGate.unavailable
                ? appStewardUnavailableMessage(workspaceConversations.entryGate.ownerLoginUnavailable === true, locale === "zh-CN")
                : (locale === "zh-CN" ? "正在核验管家会话…" : "Verifying the steward conversation…")}</span>
              {workspaceConversations.entryGate.unavailable ? <>
                <button type="button" onClick={workspaceConversations.entryGate.retry}>{t("history.retry")}</button>
                <button type="button" onClick={() => openSettings({kind: "settings", tab: "lark"}, true)}>{locale === "zh-CN" ? "会话设置" : "Conversation settings"}</button>
              </> : null}
            </div> : null}
            {originalConversation && !originalConversation.session?.resumable ? <div className="personal-history-notice" role={originalConversation.error ? "alert" : "status"}>
              <span>{originalConversation.session
                ? (locale === "zh-CN" ? "可以回看原记录；此执行器暂不支持继续原会话。" : "Original history is available; this executor cannot continue its Session.")
                : originalConversation.error
                ? (locale === "zh-CN" ? "原会话暂不可用。请检查飞书连接后重试。" : "Original conversation unavailable. Check the Lark connection and retry.")
                : (locale === "zh-CN" ? "正在核验原会话…" : "Verifying the original conversation…")}</span>
              {originalConversation.error ? <button type="button" onClick={originalConversation.retry}>{t("history.retry")}</button> : null}
            </div> : null}
            {!readOnly && actionReadback.isError ? <div className="personal-history-notice" role="status" data-testid="personal-action-readback-error">
              <span>{t("proposal.readbackUnavailable")}</span><button type="button" disabled={actionReadback.isFetching}
                onClick={() => void actionReadback.refetch()}>{t("proposal.readbackRetry")}</button>
            </div> : null}
            {workspaceUnavailable ? <div className="personal-history-notice" role="status" data-testid="workspace-scope-unavailable">
              <span>{t("workspace.unavailable")}</span>
            </div> : null}
            {conversationHistoryState && conversationHistoryState.phase !== "ready" ? (
              <div className={conversationHistoryState.phase === "loading" ? "sr-only" : "personal-history-notice"} role="status">
                <div><span>{t(`history.${conversationHistoryState.phase}`)}</span>
                  {historyBlocksSend && conversationHistoryState.phase !== "loading"
                    ? <span>{t("history.currentSessionRecovering")}</span> : null}</div>
                {conversationHistoryState.phase !== "loading" ? <button type="button"
                  disabled={conversationHistoryState.reading} onClick={conversationHistoryState.retry}>
                  {t(conversationHistoryState.reading ? "history.retrying" : "history.retry")}
                </button> : null}
              </div>
            ) : null}

            {loopxMessageReceipt ? <p className="personal-composer-status" role="status">{loopxMessageReceipt}</p> : null}
            {readOnly ? (
              sourceGoal?.sourceAccess ? null : <div className="personal-read-only-notice"><strong>{t("source.readOnlyNoticeTitle")}</strong><ContextHelp label={t("source.readOnlyNoticeTitle")}><p>{t("source.readOnlyNoticeDescription")}</p></ContextHelp></div>
            ) : <>
            {actionFeedback ? (
              <div className="personal-action-feedback" role="status">
                <span>{actionFeedback}</span>
                <button aria-label={t("common.closeActionReceipt")} onClick={() => setActionFeedback(null)} type="button"><X size={14} /></button>
              </div>
            ) : null}
            {conversationOpen && showLatestMessage ? <button className="personal-conversation-latest" type="button" onClick={scrollToLatestMessage}>
              {locale === "zh-CN" ? "回到最新消息 ↓" : "Latest message ↓"}
            </button> : null}
            <div className={composerCollapsed ? "personal-composer-folded" : undefined}>
            {composerCollapsed && selectedGoal ? <>
              <button className="personal-composer-pill" data-testid="overview-composer-pill" type="button"
                onClick={() => setOverviewComposerOpen(true)}>
                <MessageCircleQuestion aria-hidden size={15} /><span>{t("composer.goalPrompt")}</span>
              </button>
            </> : null}
            {composerCollapsed && composerSuggestions ? <ComposerActions>{composerSuggestions}</ComposerActions> : null}
            </div>
            {!composerCollapsed ? <>
            {actionDraft ? <WorkspaceActionForm draft={actionDraft} workspaceGoals={workspaceGoals} workspaceProjects={workspaceConversations?.projects ?? []}
              startExecution={agents.find(agent => agent.agentId === actionDraft.agentId)?.adapterKind === "codex_app_server"}
              onClose={() => setActionDraft(null)} onPreview={async (request) => {
              const proposal = await createPreview(request, { select: false });
              if (proposal.gate?.kind === "workspace_unavailable") {
                throw new Error(proposal.gate.summary);
              }
              if (isCurrentConversation()) setSelection({ item: proposal, kind: "proposal" });
              return proposal;
            }} /> : null}
            {imageAttachments.length ? <div className="personal-composer-images" aria-label={t("composer.imagesPending")}>{imageAttachments.map((attachment) => (
              <figure key={attachment.id}>
                <>{isTextDocument(attachment.mimeType) ? <DocumentAttachment {...attachment} zh={locale === "zh-CN"}/> : <img alt={attachment.name} src={attachment.dataUrl} />}</>
                <button aria-label={t("composer.sentImageAlt", { name: attachment.name })} onClick={() => setImageAttachments((current) => current.filter((item) => item.id !== attachment.id))} type="button"><X size={13} /></button>
              </figure>
            ))}</div> : null}
            {imageAttachmentError ? <p className="personal-composer-error" role="alert">{imageAttachmentError}</p> : null}
            {!readOnly && !originalSourceUnresolved && (selectedGoal || managerChatOpen) && (runtimeReadiness.kind === "none_available" || runtimeReadiness.kind === "selected_unavailable") ? (
              <p className="personal-composer-status personal-runtime-readiness-line" data-testid="runtime-readiness-line" role="status">
                <span>{runtimeReadiness.kind === "none_available" ? t(agents.some((agent) => agent.adapterKind === "status_projection" && agent.available)
                  ? "readiness.selectedUnavailableReadonly" : "readiness.selectedUnavailableNone") : t("readiness.selectedUnavailable", { label: runtimeReadiness.selected.label })}</span>
                {callbacks.onRecheckRuntimes ? <button disabled={recheckingRuntimes} onClick={recheckRuntimes} type="button">{recheckingRuntimes ? t("readiness.rechecking") : t("readiness.recheck")}</button> : null}
                <a href={runtimeSetupGuideUrl} rel="noreferrer" target="_blank">{t("readiness.guide")}</a>
              </p>
            ) : null}
            {retainedDrafts.length ? <details className="personal-legacy-steering-drafts">
              <summary>{locale === "zh-CN" ? `保留的草稿 · ${retainedDrafts.length}` : `Retained message drafts · ${retainedDrafts.length}`}</summary>
              {retainedDrafts.map(([key, draft]) => <div key={key}><p>{draft.composer}</p>
                <button type="button" disabled={Boolean(composer) || Boolean(imageAttachments.length) || sending || steering || Boolean(retainedSteering)} onClick={() => restoreRetainedDraft(key)}>
                  {locale === "zh-CN" ? "恢复到输入框" : "Restore to composer"}
                </button></div>)}
            </details> : null}
            {legacyDrafts.length ? <details className="personal-legacy-steering-drafts">
            <summary>{locale === "zh-CN" ? `待确认的投递 · ${legacyDrafts.length}` : `Unconfirmed deliveries · ${legacyDrafts.length}`}</summary>
            {legacyDrafts.map(([key, request]) => <div key={key}><p>{request.text}</p>
              <button type="button" disabled={Boolean(composer.trim()) || Boolean(retainedSteering && retainedSteering.id !== request.id)} onClick={() => restoreLegacyDraft(key)}>
                {locale === "zh-CN" ? "恢复到输入框" : "Restore to composer"}
              </button></div>)}
            <small>{locale === "zh-CN" ? "清空输入框后恢复；重试保留原请求。" : "Clear the composer to restore. Retries keep the original request."}</small>
          </details> : null}
          {retainedSteering && retainedSteering.sessionId === conversationSessionId && !retryingSteering && !composer.trim() ? <button type="button"
            onClick={() => { setComposer(retainedSteering.text); if (retainedSteering.delivery === "queue") setImageAttachments(retainedSteering.attachments ?? []); }}>
            {retainedSteering.delivery === "queue" ? (locale === "zh-CN" ? "恢复未确认的消息" : "Restore unconfirmed message")
              : (locale === "zh-CN" ? "恢复未确认的追加指令" : "Restore unconfirmed instructions")}</button> : null}
          {retryingSteering && retryingSteering.turnId !== steeringTurnId ? <p className="personal-composer-status" role="status">{locale === "zh-CN"
            ? "上次投递尚未确认，发送将重试原请求。"
            : "The previous delivery is unconfirmed. Send retries the original request."}</p> : null}
          {conversationSessionId ? <ConversationQueue sessionId={conversationSessionId}
            readReady={conversationQueue.readReady}
            onInputChanged={() => {conversationQueue.retry(); conversationHistoryState?.retry();}}
            targetTurnId={steeringTurnId} turns={conversationQueue.turns} error={conversationQueue.error} onRetry={conversationQueue.retry}/> : null}
            <div
              className="personal-channel-composer"
              onDragOver={(event) => {
                if ([...event.dataTransfer.items].some((item) => item.kind === "file")) {
                  event.preventDefault();
                }
              }}
              onDrop={(event) => {
                const images = [...event.dataTransfer.files];
                if (!images.length) return;
                event.preventDefault();
                void selectImages(images);
              }}
            >
              <input accept="image/png,image/jpeg,image/webp,image/gif,.md,.txt" aria-label={t("composer.imagePicker")} className="personal-composer-file-input" disabled={Boolean(workspaceConversations?.entryGate) || steering || (sending && !queueTurnId) || imageAttachments.length >= maxImageAttachmentCount} multiple onChange={(event) => void selectImages(event.target.files)} ref={imageInputRef} type="file" />
              <textarea
                disabled={Boolean(workspaceConversations?.entryGate)}
                id="personal-conversation-composer"
                aria-label={t("composer.sendMessage")}
                onChange={(event) => setComposer(event.target.value)}
                onCompositionStart={() => { composingRef.current = true; }}
                onCompositionEnd={() => { composingRef.current = false; }}
                onKeyDown={(event) => {
                  const action = composerKeyAction({ ...event, isComposing: event.nativeEvent.isComposing,
                    keyCode: event.nativeEvent.keyCode }, composingRef.current);
                  if (action) {
                    event.preventDefault();
                    void sendMessage(undefined, action);
                  }
                }}
                onPaste={handleComposerPaste}
                placeholder={locale === "zh-CN" ? "输入消息…" : "Write a message…"}
                ref={composerRef}
                autoFocus={overviewComposerOpen && selectedGoalTab !== "chat"}
                rows={1}
                value={composer}
              />
              <div className="personal-composer-toolbar">
                <div className="personal-composer-tool-start">
                  <ComposerActions>
              <button
                aria-label={t("composer.addImage")}
                className="personal-composer-attach"
                disabled={Boolean(workspaceConversations?.entryGate) || steering || (sending && !queueTurnId) || imageAttachments.length >= maxImageAttachmentCount}
                onClick={() => imageInputRef.current?.click()}
                title={t("composer.attachImageHint")}
                type="button"
              >
                <Paperclip size={17} /><span>{t("composer.addImage")}</span>
              </button>
                    {composerSuggestions}
                  </ComposerActions>
            <ContextHelp label={locale === "zh-CN" ? "消息快捷键" : "Message shortcuts"} icon={CircleHelp}><p>{steering
              ? (locale === "zh-CN" ? "正在发送…" : "Sending…")
              : queueTurnId ? (locale === "zh-CN" ? `Enter 排队 · Shift+Enter 换行${steeringTurnId ? " · Command+Enter 调整本轮" : ""}` : `Enter to queue · Shift+Enter for a new line${steeringTurnId ? " · Command+Enter to steer" : ""}`)
              : sending && !steeringTurnId
              ? (locale === "zh-CN" ? "正在回复 · 可以先保留后续消息草稿" : "Reply in progress · you can draft a follow-up message")
              : (locale === "zh-CN" ? "Enter 发送 · Shift+Enter 换行" : "Enter to send · Shift+Enter for a new line")}</p></ContextHelp>
                </div>
            {loopxMode?.session_id === conversationSessionId && loopxMode?.enabled && loopxMode.active_turn_id ? <label className="goal-loopx-message-mode"><select aria-label={locale === "zh-CN" ? "消息处理方式" : "Message delivery mode"} value={loopxDelivery} onChange={event => setLoopxDelivery(event.target.value as typeof loopxDelivery)}><option value="queue">{locale === "zh-CN" ? "下一轮处理" : "Next turn"}</option><option value="inbox">{locale === "zh-CN" ? "放入收件箱" : "Inbox"}</option><option value="steer">{locale === "zh-CN" ? "立即纠偏" : "Steer now"}</option></select></label> : null}
                {(selectedGoal || selectedWorkspaceRef || originalConversation) ? <ComposerRuntimeControls
                  key={`${conversationKey}:${selectedAgentId}`} agents={agents} agentId={selectedAgentId}
                  goalId={selectedWorkspaceRef ? undefined : selectedGoal?.goalId} projectRef={selectedWorkspaceRef ?? undefined}
                  original={Boolean(originalConversation || managedWorkActive)}
                  model={selectedAgentModelId} effort={selectedAgentReasoningEffort} readback={selectedAgentModelReadback}
                  onAgent={selectAgent} onModel={model => saveModelSettings(() => callbacks.onSelectAgentModel?.(selectedAgentId, model))}
                  onEffort={effort => saveModelSettings(() => callbacks.onSelectAgentReasoningEffort?.(selectedAgentId, effort))}
                  onDefaults={selectedGoal && !originalConversation ? () => openSettings({kind: "settings", tab: "conversation"}, true) : undefined}
                /> : null}
              {interruptTurnId && callbacks.onInterruptConversationTurn ? <button className="personal-composer-stop"
                data-turn-id={interruptTurnId}
                aria-label={locale === "zh-CN" ? "停止当前回合" : "Stop current turn"} type="button"
                onClick={() => void callbacks.onInterruptConversationTurn!(conversationKey, interruptTurnId).catch(cause =>
                  setActionFeedback(cause instanceof Error ? cause.message : (locale === "zh-CN" ? "停止失败，请查看当前回合。" : "Stop failed. Check the current turn.")))}>
                <Square size={16}/>
              </button> : null}
              <button className="personal-composer-send" aria-label={t("composer.send")} disabled={modelSettingsSaving[composerDraftKey] || (!composer.trim() && imageAttachments.length === 0) || composerBlocked || workspaceUnavailable || (originalConversation && !originalConversation.session?.resumable) || (workspaceConversations?.managed && !workspaceConversations.managed.session?.resumable) || historyBlocksSend} onClick={() => void sendMessage()} title={t("composer.sendMessageHint")} type="button"><Send size={18} /></button>
              </div>
            </div>

            </> : null}
            </>}
          </div> : null}
        </div>
      )}
      sidebar={(
        <GoalSidebar
          key={`${statusSourceControl?.activeSource.statusUrl ?? "/status.json"}:${rootGoalId ?? ""}`}
          rootGoalId={rootGoalId}
          onChangeGoalRoot={onChangeGoalRoot}
          attentionCount={managerNeedsYouCount}
          goals={workspaceGoals}
          goalArchiveLoadState={goalArchiveLoadState}
          goalLifecycleOperations={callbacks.onExecuteGoalLifecycle ? ["stop", "resume"] : undefined}
          lifecycleBusyGoalIds={lifecycleBusyGoalIds}
          onRequestGoalCreate={readOnly || rootGoalId ? undefined : requestGoalCreate}
          onRequestGoalLifecycle={readOnly && !callbacks.onExecuteGoalLifecycle
            ? undefined
            : (goal, operation) => void requestGoalLifecycle(goal, operation)}
          onRetryGoalArchive={callbacks.onRetryGoalArchive || callbacks.onRefresh
            ? () => void (callbacks.onRetryGoalArchive ?? callbacks.onRefresh)?.()
            : undefined}
          onOpenCommands={() => {setMobileSidebarOpen(false); setPaletteScope(paletteContext);}}
          onOpenSettings={hostReadOnly ? undefined : () => openSettings({ kind: "settings" })}
          onSelectGoal={(goalId) => selectGoal(goalId,
            goalId && selectedGoalId && selectedGoalTab === "research" ? "research" : "overview")}
          selectedGoalId={selectedGoalId}
          statusSourceControl={statusSourceControl}
        />
      )}
    />
    </div>
    {settingsPage}
    </>
  );
}
