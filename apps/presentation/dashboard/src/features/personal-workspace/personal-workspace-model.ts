import type { GoalDraft } from "../../../../../../loopx/control_plane/collaboration/goal_draft.js";
import type { TurnStep } from "../../data/turn-steps";
import type { ChatProject, CollaborationReadback, LoopXModeSettings } from "../../data/chat-model";
import type { BoundConversationTarget, ChatSessionSummary, BoundConversationSource, ChatReplyContext, ManagedConversationTarget } from "../../data/chat";
import type { TeamPlanAppliedOutcome } from "./team-plan-preview";
import type { ActionReviewPlan } from "../../../../../../loopx/control_plane/presentation/action_review_plan.js";
import type { GoalAcceptanceObservation } from "../../data/goal-acceptance-observation";
import type { AttentionDetails } from "./attention-details";
import type { WorkspaceLoadError, WorkspaceReadScope } from "../../data/workspace-progressive-status";
import type { GoalArtifactLifecycle, RunRecord, TodoItem } from "../../data/status";
import type { TodoUpdateSourceBasis } from "../../data/action-source-basis";
import { goalWorkKind, type GoalHostThreadActivity, type WorkspaceGoalExecution } from "./goal-activity";
import { receiptRetryReadback } from "./monitor-readback";
import type { DigestAttentionSummary } from "../../../../../../loopx/control_plane/presentation/goal_workspace_digest.js";
export type WorkspaceGoalState =
  | "需修复"
  | "等你"
  | "等待条件"
  | "已安排"
  | "安静运行"
  | "已完成"
  | "已停止";

export type WorkspaceHomeLane =
  | "needs_you"
  | "running"
  | "claimed"
  | "observing"
  | "scheduled"
  | "history"
  | "stopped";

export type WorkspaceAgentTodo = {
  cadence?: string | null;
  nextDueAt?: string | null;
  expiresAt?: string | null;
  lastCheckedAt?: string | null;
  targetKey?: string | null;
  watchOnly?: boolean | null;
  completedAt?: string | null;
  resumeWhen?: string | null;
  resumeReady?: boolean | null;
  resumeMonitorId?: string | null;
  resumeInvalidReason?: string | null;
  resumeReceiptId?: string | null;
  /** Read-only provenance from the Run that owns this temporary retry. */
  retryReadback?: { observedAt: string; dueAt: string; turnId: string } | null;
  blockedReason?: string | null;
  claimedBy?: string | null;
  dependencies?: string[];
  done: boolean;
  evidence?: string | null;
  note?: string | null;
  nextTransition?: string | null;
  priority?: string | null;
  status?: string | null;
  taskClass?: string | null;
  taskDomain?: string | null;
  /** Original request retained when text is shortened for a card. */
  requestText?: string;
  /** The authority id, absent when a legacy projection needs a display-only id. */
  sourceTodoId?: string | null;
  /** Local inspection mode: exact request only, or a previously current item lost from readback. Neither authorizes actions. */
  detailMode?: "request_only" | "missing_current";
  text: string;
  todoId: string;
  validationDigest?: string | null;
  validationRevision?: number | null;
  validationRevisionActor?: string | null;
};

/** Both active status and retained history carry the same inspector facts. */
export function workspaceAgentTodoFromItem(todo: Pick<TodoItem,
  "todo_id" | "text" | "done" | "status" | "claimed_by" | "evidence" | "note" | "reason"
  | "priority" | "task_class" | "task_domain" | "completed_at" | "resume_when"
  | "resume_ready" | "resume_condition" | "completion_validation_sha256"
  | "completion_validation_revision" | "completion_validation_revision_history"
>, fallbackId: string): WorkspaceAgentTodo {
  const receipt = todo.resume_condition?.resume_receipt;
  const receiptId = receipt && typeof receipt === "object" && !Array.isArray(receipt)
    ? (receipt as Record<string, unknown>).receipt_id : null;
  return {
    todoId: todo.todo_id?.trim() || fallbackId,
    sourceTodoId: todo.todo_id?.trim() || null,
    requestText: todo.text,
    text: todo.text,
    done: todo.status === "deferred" ? false : todo.done,
    status: todo.status ?? null,
    blockedReason: todo.status === "blocked" ? todo.reason?.trim() || null : null,
    claimedBy: todo.claimed_by ?? null,
    evidence: todo.evidence ?? null,
    note: todo.note ?? null,
    priority: todo.priority ?? null,
    taskClass: todo.task_class ?? null,
    taskDomain: todo.task_domain ?? null,
    completedAt: todo.completed_at ?? null,
    resumeWhen: todo.resume_when ?? null,
    resumeReady: todo.resume_ready ?? null,
    resumeMonitorId: todo.resume_condition?.kind === "monitor_changed" && typeof todo.resume_condition.target_todo_id === "string"
      ? todo.resume_condition.target_todo_id : null,
    resumeInvalidReason: typeof todo.resume_condition?.invalid_state === "string"
      ? todo.resume_condition.invalid_state : null,
    resumeReceiptId: typeof receiptId === "string" && receiptId.trim() ? receiptId.trim() : null,
    retryReadback: receiptRetryReadback(todo),
    validationDigest: todo.completion_validation_sha256 ?? null,
    validationRevision: todo.completion_validation_revision ?? null,
    validationRevisionActor: todo.completion_validation_revision_history.at(-1)?.actor_agent_id ?? null,
  };
}

/** Host-granted workspaces that can scope the steward conversation without a Goal. */
export type WorkspaceConversationDirectory = {
  /** null until the host's workspace grants have been read. */
  projects: ChatProject[] | null;
  readFailed: boolean;
  selectedRef: string | null;
  /** null returns the conversation to the steward scope. */
  onSelect: (projectRef: string | null) => void;
  onOpenOriginal?: (target: BoundConversationTarget) => void;
  /** Local manager entry discovery blocks sending, never Goal navigation. */
  entryGate?: {unavailable: boolean; ownerLoginUnavailable?: boolean; retry: () => void};
  bound?: { target: BoundConversationTarget; session?: ChatSessionSummary; source?: BoundConversationSource;
    error?: string; retry: () => void };
  managed?: {target: import("../../data/chat").ManagedConversationTarget; session?: import("../../data/chat").ChatSessionSummary; error?: string; retry: () => void};
};

export type WorkspaceTodo = WorkspaceAgentTodo & {
  goalId: string;
  goalTitle: string;
  ownerLabel?: string | null;
};

export type WorkspaceGoalUsage = {
  costUsd7d?: number;
  costUsd24h?: number;
  durationMs7d?: number;
  durationMs24h?: number;
  tokens7d?: number;
  tokens24h?: number;
};

export type WorkspaceRepositoryContext = {
  branch: string;
  identity: string;
  label: string;
  readOnly: true;
};

export type WorkspaceGoalSubagentConfiguration = {
  alignCodexHostCapacity?: boolean;
  codexHostCapacity?: {
    configuredChildren: number | null;
    newSessionRequired: boolean;
    requiredChildren: number;
    status: string;
    writeRequired: boolean;
    written: boolean;
  };
  modelConfig?: { model: string; reasoning_effort?: string } | null;
  executionConfig?: string;
  allowedDomains: string[];
  domainCandidates?: Array<{
    domain: string;
    matchingTodoCount: number;
  }>;
  enabled: boolean;
  maxChildren: number;
};

export type WorkspaceGoal = {
  sourceAccess?: {namespace: string; label: string; readOnly: true; original_goal_id?: string};
  sourceRunHistory?: {
    total: number | null;
    recent: Pick<RunRecord, "generated_at" | "classification" | "turn_instance_id" | "execution_ref" | "vision_checkpoint" | "agent_vision" | "agent_id">[];
  };
  sourceStrategy?: {recordedAt: string; summary: string; observation?: string};
  /** Registry organization in this status source; not Agent ownership or execution dependency. */
  parentGoalId?: string | null;
  /** Bounded, safe text from this Goal's declared source document. */
  objective?: string | null;
  acceptanceObservation?: GoalAcceptanceObservation | null;
  artifactLifecycle?: GoalArtifactLifecycle | null;
  /** Driver readback only; it never changes Goal activation or grants work. */
  workerObservations?: {
    read_status: "read" | "stale" | "unreadable";
    rows: Array<{
      agent_id: string; status: "replan_paused" | "replan_outcome_unknown";
      obligation_id: string; turn_instance_id: string | null; observed_at: string;
    }>;
  } | null;
  loadState?: "loading" | "error";
  loadError?: WorkspaceLoadError;
  activationState: "active" | "stopped";
  agentId: string;
  agentLanes?: Array<{
    agentId: string;
    label: string;
    lastActivityAt?: string | null;
    state?: string | null;
    hostSurfaces?: string[];
  }>;
  /** Canonical registered identities; discovered task claimants do not grant binding authority. */
  registeredAgentIds?: string[];
  /** Host-compatible registered IDs from the canonical backend; absence grants no controls. */
  zcodeGoalEligibleAgentIds?: string[];
  agentLaneCount?: number;
  agentLabel?: string;
  agentSentence: string;
  agentTodos: WorkspaceAgentTodo[];
  /** Host surfaces of threads bound to this Goal; binding proves ownership, never execution. */
  boundHostSurfaces?: string[];
  /** Completed agent Todo count from the status payload; item lists only carry open Todos. */
  doneTodoCount?: number;
  /** Open agent Todo count projected beside a possibly bounded item list. */
  openTodoCount?: number;
  execution?: WorkspaceGoalExecution;
  goalId: string;
  /** Bound host threads as observed from the host's own records. */
  hostThreadActivity?: GoalHostThreadActivity;
  latestActivity?: string;
  needsYou?: string | null;
  needsYouBlocking?: boolean;
  /** Exact full-source capability-action count and bounded display rows. */
  reportReviewAttention?: WorkspaceAttention[];
  reportReviewCount?: number;
  attentionSummary?: DigestAttentionSummary;
  nextSentence: string;
  repository?: WorkspaceRepositoryContext;
  state: WorkspaceGoalState;
  subagentExecution?: WorkspaceGoalSubagentConfiguration;
  nativeChildActivity?: {
    turn_instance_id: string;
    observation: "unknown" | "coordinator_reported" | "host_observed" | "mixed";
    host_attested: boolean;
    launched_count: number;
    skipped_count: number;
    capacity_rejected_count: number;
    host_failed_count: number;
    parent_accepted_count: number;
  } | null;
  title: string;
  usage?: WorkspaceGoalUsage | null;
};

export type WorkspaceAttention = {
  details?: AttentionDetails;
  /** A run-level operator gate has no User Todo to record a decision on. */
  decisionSource?: "todo" | "run_operator_gate";
  sourceId?: string;
  blocking: boolean;
  evidence?: string | null;
  explanation?: string | null;
  goalId: string;
  goalTitle?: string;
  priority?: "high" | "medium" | "low";
  text: string;
  todoId: string;
  updatedAt?: string | null;
};

export type WorkspaceSessionMessage = {
  createdAt?: string;
  messageId: string;
  role: "user" | "assistant" | "error";
  text: string;
};

export type WorkspaceRun = {
  agentId: string;
  agentLabel: string;
  canInterrupt?: boolean;
  completedSteps: number;
  goalId: string;
  goalTitle: string;
  latestActivity: string;
  resumable?: boolean;
  runId: string;
  sessionId?: string;
  sessionMessages?: WorkspaceSessionMessage[];
  sessionStatus?: string;
  todoId?: string;
  status: "queued" | "running" | "waiting" | "completed" | "failed" | "interrupted";
  title: string;
  totalSteps: number;
  turnId?: string;
  outputs?: Array<Pick<WorkspaceOutput, "outputId" | "title" | "kind" | "createdAt">>;
};

export type WorkspaceOutput = {
  agentId?: string;
  agentLabel?: string;
  createdAt?: string;
  goalId: string;
  goalTitle?: string;
  kind?: "document" | "code" | "report" | "evidence";
  outputId: string;
  runId?: string;
  safePreview?: string;
  summary?: string;
  title: string;
  todoId?: string;
  report?: {
    addedCount: number;
    changedCount: number;
    deliveredAt: string;
    generationId: string;
    items: Array<{
      changeKind: "added" | "changed";
      previousStatus?: string;
      sourceRef: string;
      status: string;
      summary: string;
      title: string;
    }>;
    periodEndAt: string;
    periodStartAt: string;
    predecessorPublicationId?: string | null;
    publicationId: string;
  };
};

export type WorkspaceChannel = "manager" | "attention" | "running" | "outputs";
export type WorkspaceGoalTab = "overview" | "chat" | "tasks" | "research" | "files";

export type WorkspaceScheduleKind = "heartbeat" | "monitor";

export type WorkspaceSchedule = {
  agentId?: string;
  expiresAt?: string;
  watchOnly?: boolean;
  executionHistory?: Array<{
    label: string;
    runId?: string;
    status: "completed" | "failed" | "interrupted" | "running";
    timestamp: string;
  }>;
  goalId: string;
  label: string;
  nextRunAt?: string;
  notificationRule?: string;
  previousRunAt?: string;
  schedule?: string;
  scheduleId?: string;
  scheduleKind: WorkspaceScheduleKind;
  sessionId?: string;
  status?: "active" | "paused" | "draft" | "error";
  stopCondition?: string;
  target?: string;
  timezone?: string;
};

export type WorkspaceActionPreview = {
  /** Exact Todo target from the stored action, used only for display joins. */
  todoId?: string;
  /** Stored Todo operation for result wording; never grants execution authority. */
  todoOperation?: string;
  reviewPlan?: ActionReviewPlan;
  /** Creation receipt address; unavailable identity never falls back to a new Goal Session. */
  createdManagedSession?: {target?: ManagedConversationTarget; invalid?: true};
  actionKind:
    | "goal.create"
    | "goal.update"
    | "goal.lifecycle"
    | "goal.acceptance.check"
    | "todo.create"
    | "todo.update"
    | "agent.bind"
    | "heartbeat.bind"
    | "monitor.create"
    | "monitor.update"
    | "gate.resolve"
    | "run.correct"
    | "operation.execute"
    | "team.plan";
  agentLabel?: string;
  fields: Array<{ key: string; label: string; value: string }>;
  goalId?: string;
  lifecycleOperation?: "stop" | "resume" | "delete";
  impact: string;
  gate?: {
    kind: string;
    nextAction?: string;
    summary: string;
  };
  // The stored typed action's own times. The workspace restores the list in
  // `ChatActionStore.list` order, which is (`updated_at`, `proposal_id`)
  // newest first, while a draft created in this session is appended last; a
  // reader that needs the newest draft compares these instead of the position.
  // See proposal-recency.ts.
  createdAt?: string;
  previewId: string;
  /** False for a refused preview held only in this page; no stored action exists to read back. */
  persisted?: boolean;
  regeneratedFrom?: string | null;
  primaryLabel?: string;
  errorMessage?: string;
  status: "draft" | "ready" | "applying" | "applied" | "gated" | "stale" | "error" | "rejected" | "deferred";
  // The lanes a confirmed team plan left unstaffed, read from the apply
  // receipt so the card can name them after the confirmation, not only in the
  // preview that the confirmation replaced.
  teamPlanOutcome?: TeamPlanAppliedOutcome;
  teamPlanAssignments?: Array<{ laneId: string; agentId: string; task: string }>;
  teamPlanGapLanes?: Array<{ laneId: string; agentId: string; reasonCode: string; task?: string }>;
  teamPlanTodoIds?: string[];
  title: string;
  sourceRequest?: WorkspaceActionPreviewRequest;
  updatedAt?: string;
  workspaceCandidates?: Array<{ label: string; workspaceRef: string }>;
};

export type WorkspaceMessage = {
  queueInputCancelled?: true;
  /** A native queue receipt, not an assistant answer or active execution. */
  queued?: boolean;
  replyContext?: ChatReplyContext;
  createdAt?: string;
  goalDraft?: GoalDraft | null;
  activity?: string[];
  steps?: TurnStep[];
  collaboration?: CollaborationReadback;
  collaborations?: CollaborationReadback[];
  agentLabel?: string;
  attachments?: WorkspaceImageAttachment[];
  id: string;
  pending?: boolean;
  preparing?: boolean;
  /** Observed request/turn times, independent of component mount or view changes. */
  startedAt?: number;
  updatedAt?: number;
  endedAt?: number;
  returnDelivery?: WorkspaceReturnDelivery;
  role: "assistant" | "user" | "system";
  sourceTurnId?: string;
  sourceMessageId?: string;
  sourceSessionId?: string;
  text: string;
  time?: string;
};

export type WorkspaceReturnDelivery = {
  error?: string | null;
  status: string;
  verification?: "reconciled_after_restart";
  request_revision?: number | null;
};

// Existing attachment wire shape; MIME distinguishes images and UTF-8 documents.
export type WorkspaceImageAttachment = {
  dataUrl: string;
  id: string;
  mimeType: string;
  name: string;
  size: number;
};

export type WorkspaceTimelineItem =
  | { id: string; kind: "message"; message: WorkspaceMessage }
  | { attention: WorkspaceAttention; id: string; kind: "attention" }
  | { id: string; kind: "run"; run: WorkspaceRun }
  | { id: string; kind: "schedule"; schedule: WorkspaceSchedule }
  | { id: string; kind: "output"; output: WorkspaceOutput }
  | { id: string; kind: "proposal"; proposal: WorkspaceActionPreview };

export type WorkspaceWorker = {
  agentId: string;
  currentTodoGoalId?: string | null;
  currentTodoText?: string | null;
  lastActivityAt?: string | null;
  state?: string | null;
};

export type WorkspaceGoalNotification = {
  goalId: string;
  configured: boolean;
  enabled: boolean;
  humanGateAutoNotifyEnabled: boolean;
  stewardNoticeDelivery?: { pending_count: number; failed_count: number };
  blockedNoticeAutoNotifyEnabled?: boolean;
  blockedNoticeDelivery?: { deliveredCount: number; unverifiedCount: number; resolvedCount: number };
  lastNotifiedAt?: string | null;
  receiptCount: number;
  targetRef?: string | null;
};

export type WorkspaceSystemHealth = {
  /** Status-source contract lines for a collapsed disclosure; never primary copy. */
  diagnostics?: string[];
  freshnessWarning?: string | null;
  issues: string[];
  ok: boolean;
  /** The current read of the source failed; a retry can clear it. */
  retryable?: boolean;
  summary: string;
};

/** Outcome of a workspace refresh; a failed read never rejects, it reports. */
export type WorkspaceRefreshResult = { ok: true } | { ok: false; error: string };

/**
 * Typed first-Goal classification of the manager home. `no_goals` means the
 * status source reports zero registered Goals and no execution history, so
 * the home shows its first-Goal state instead of empty lanes. `diagnostics`
 * carries the status source's own contract lines for a collapsed disclosure;
 * it is never primary copy.
 */
export type WorkspaceHomeOnboarding = {
  kind: "no_goals";
  diagnostics: string[];
};

export type WorkspaceModel = {
  blockingTodoCount: number;
  goalNotifications?: WorkspaceGoalNotification[];
  goals: WorkspaceGoal[];
  openUserTodoCount: number;
  periodicReports?: {
    error?: string | null;
    loading: boolean;
  };
  onboarding?: WorkspaceHomeOnboarding;
  systemHealth?: WorkspaceSystemHealth;
  timeline?: WorkspaceTimelineItem[];
  attentionHistory?: WorkspaceAttention[];
  userTodos: WorkspaceAttention[];
  workers?: WorkspaceWorker[];
};

export type WorkspaceAgentOption = {
  adapterKind?: string;
  agentId: string;
  available: boolean;
  capability?: string;
  /** Service-reported readiness for an unavailable runtime; see runtime-readiness.ts. */
  unavailableReason?: string | null;
  executable?: string | null;
  environmentVariable?: string | null;
  interrupt?: boolean;
  label: string;
  location?: string;
  resume?: boolean;
  source?: string;
  streaming?: boolean;
  toolCalls?: boolean;
  trustScope?: string;
  workspaceCompatibility?: string;
};

export type WorkspaceDrawerSelection =
  | { item: WorkspaceAttention; kind: "attention" }
  | { item: WorkspaceGoal; kind: "goal"; openingControl?: HTMLButtonElement }
  | { item: WorkspaceTodo; kind: "todo" }
  | { item: WorkspaceRun; kind: "run" }
  | { item: WorkspaceOutput; kind: "output" }
  | { item: WorkspaceActionPreview; kind: "proposal" }
  | { goalId?: string; kind: "settings"; scope?: "machine" | "goal"; tab?: "appearance" | "capabilities" | "language" | "lark" | "machine" | "provider" | "steward" | "conversation" | "cadence" | "ownership" | "background" }
  | {
      item: WorkspaceSchedule;
      kind: "schedule";
    };

export type PersonalHomeCompatibleModel = {
  blockingTodoCount: number;
  goalNotifications?: WorkspaceGoalNotification[];
  goals: WorkspaceGoal[];
  openUserTodoCount: number;
  onboarding?: WorkspaceHomeOnboarding;
  systemHealth?: WorkspaceSystemHealth;
  attentionHistory?: WorkspaceAttention[];
  userTodos: WorkspaceAttention[];
  workers?: WorkspaceWorker[];
};

export type WorkspaceGoalArchiveLoadState =
  | { phase: "idle" | "loading" | "ready"; error: null }
  | { phase: "error"; error: string };

export type PersonalWorkspaceCallbacks = {
  onSaveTodoRequirements?: (todo: WorkspaceTodo, text: string, basis: TodoUpdateSourceBasis, retry?: WorkspaceActionPreview) => Promise<WorkspaceActionPreview>;
  onApplyProposal?: (proposal: WorkspaceActionPreview) => void | Promise<void>;
  onApplyAttention?: (attention: WorkspaceAttention) => void;
  onCancelProposal?: (proposal: WorkspaceActionPreview) => void;
  onTransitionProposal?: (proposal: WorkspaceActionPreview, transition: "regenerate" | "reject" | "defer") => void | Promise<void>;
  onSelectWorkspaceCandidate?: (proposal: WorkspaceActionPreview, workspaceRef: string) => void | Promise<void>;
  onCorrectRun?: (run: WorkspaceRun, message: string) => void | Promise<void>;
  onCloseRunSession?: (run: WorkspaceRun) => void | Promise<void>;
  onExplainDecision?: (attention: WorkspaceAttention) => void | Promise<void>;
  /** Open the item's Goal conversation with an editable draft; never sends. */
  onReplyToAttention?: (attention: WorkspaceAttention, intent: "reply" | "explain") => void;
  onExportOutput?: (output: WorkspaceOutput) => void | Promise<void>;
  onInterruptRun?: (run: WorkspaceRun) => void | Promise<void>;
  onCancelConversationPreparation?: (contextId: string) => void;
  onInterruptConversationTurn?: (contextId: string, turnId: string) => Promise<void>;
  onSteerConversationTurn?: (contextId: string, turnId: string, message: string, ingressId: string) => Promise<void>;
  onQueueConversationTurn?: (contextId: string, sessionId: string, message: string, ingressId: string, attachments?: WorkspaceImageAttachment[]) => Promise<void>;
  onObserveConversationQueue?: (contextId: string, sessionId: string) => Promise<void>;
  onOpenGoal?: (goalId: string, managedSession?: ManagedConversationTarget) => void | Promise<void>;
  onOpenGoalView?: (tab: WorkspaceGoalTab) => void;
  onOpenRunSession?: (run: WorkspaceRun) => void | Promise<void>;
  onOpenOutput?: (output: WorkspaceOutput) => void;
  onPreviewGoalSubagentConfiguration?: (
    request: WorkspaceGoalSubagentConfiguration & { goalId: string },
  ) => Promise<{
    changed: boolean;
    configuration: WorkspaceGoalSubagentConfiguration;
    previewId: string;
  regeneratedFrom?: string | null;
  }>;
  onApplyGoalSubagentConfiguration?: (
    request: WorkspaceGoalSubagentConfiguration & { goalId: string; previewId: string },
  ) => Promise<WorkspaceGoalSubagentConfiguration>;
  onGoalActivationStateChange?: (goalId: string, activationState: "active" | "stopped") => void;
  onExecuteGoalLifecycle?: (request: {
    goalId: string;
    operation: "stop" | "resume";
    reason: string;
  }) => Promise<{
    activationState: "active" | "stopped";
    projectionVerified: boolean;
  }>;
  onGoalDeleted?: (goalId: string) => void;
  /** Re-read the workspace projection after an applied action. `invalidateGoalIds`
   * names the Goals the action touched, so a peer's snapshot is not re-read for it. */
  onReconcileStatus?: (options?: { invalidateGoalIds?: string[] }) => void | Promise<void>;
  /** Full refresh by default; error recovery can explicitly read missing Goals only. */
  onRefresh?: (scope?: WorkspaceReadScope) => void | WorkspaceRefreshResult | Promise<void | WorkspaceRefreshResult>;
  /** Re-read the Chat service's runtime catalog after the owner repaired something. */
  onRecheckRuntimes?: () => void;
  /** Re-read the workspace without a loading state; used by background freshness such as notifications. */
  onBackgroundRefresh?: () => void | Promise<void>;
  onRetryGoalArchive?: () => void | Promise<void>;
  onPreviewAction?: (request: WorkspaceActionPreviewRequest) => WorkspaceActionPreview | Promise<WorkspaceActionPreview>;
  onRequestGoalCreate?: () => WorkspaceActionPreview | Promise<WorkspaceActionPreview | void> | void;
  onRequestScheduleConfig?: (kind: WorkspaceScheduleKind, goalId: string | null) => WorkspaceActionPreview | Promise<WorkspaceActionPreview | void> | void;
  onRetryResumeRun?: (run: WorkspaceRun) => void | Promise<void>;
  onStartNewRunSession?: (run: WorkspaceRun) => void | Promise<void>;
  onUpdateSchedule?: (schedule: WorkspaceSchedule, operation: "edit" | "pause" | "resume" | "run_now" | "stop") => void | Promise<void>;
  onSendMessage?: (
    message: string,
    agentId: string,
    contextId: string,
    attachments?: WorkspaceImageAttachment[],
  ) => void | WorkspaceSendPreviews | Promise<void | WorkspaceSendPreviews>;
  onPrepareLoopX?: (agentId: string, goalId: string) => Promise<string>;
  onStartLoopX?: (operation: "start" | "resume", agentId: string, goalId: string,
    settings?: LoopXModeSettings) => void;
  onSelectAgent?: (agentId: string) => void;
  onSelectAgentModel?: (agentId: string, modelId: string) => void | Promise<void>;
  onSelectAgentReasoningEffort?: (agentId: string, effort: string) => void | Promise<void>;
  onSelectChannel?: (channel: WorkspaceChannel) => void;
  onSelectGoal?: (goalId: string | null, view: WorkspaceGoalTab, managedSession?: ManagedConversationTarget) => void;
  onSelectTodo?: (todoId: string | null) => void;
  onSelectView?: (view: WorkspaceGoalTab) => void;
  onSelectWorkAgent?: (agentId: string | null, sessionId?: string) => void;
  onSelectWorkSession?: (sessionId: string, replace?: boolean) => void;
  onOpenNotificationSettings?: (goalId?: string) => void;
  onFetchNotificationTargets?: () => Promise<Array<{ enabled: boolean; provider: string; target_name: string }>>;
  onSetupGoalChannel?: (options: { execute: boolean; goalId: string; target: string }) => Promise<{ ok: boolean; blocker?: string; public_summary?: string; status?: string }>;
  onToggleGoalAutoNotify?: (options: { autoNotify: boolean; goalId: string; kind?: "human_gate" | "blocked_notice" }) => Promise<{ ok: boolean; blocker?: string; public_summary?: string; status?: string }>;
};

// What one send hands back for review: at most one decision the owner reviews
// now (it opens the drawer) plus candidate cards left in the conversation, such
// as an Agent's Todo proposals. One answer may carry both.
export type WorkspaceSendPreviews = {
  candidates?: WorkspaceActionPreviewRequest[];
  decision?: WorkspaceActionPreviewRequest;
};

export type WorkspaceActionPreviewRequest = {
  actionKind: WorkspaceActionPreview["actionKind"];
  context: Record<string, unknown>;
  idempotencyKey: string;
  normalizedParameters: Record<string, unknown>;
  summary: string;
};

export function normalizePersonalHomeModel(model: PersonalHomeCompatibleModel): WorkspaceModel {
  return {
    blockingTodoCount: model.blockingTodoCount,
    goalNotifications: model.goalNotifications,
    goals: model.goals,
    openUserTodoCount: model.openUserTodoCount,
    onboarding: model.onboarding,
    systemHealth: model.systemHealth,
    attentionHistory: model.attentionHistory,
    userTodos: model.userTodos,
    workers: model.workers,
  };
}

export function goalTitleFor(model: WorkspaceModel, goalId: string) {
  return model.goals.find((goal) => goal.goalId === goalId)?.title ?? goalId;
}

export function workspaceSessionStatusLabel(status?: string): string {
  if (!status) return "状态未知";
  return ({
    busy: "执行中",
    completed: "已完成",
    failed: "需检查",
    queued: "已安排",
    ready: "可继续",
    resume_failed: "恢复失败",
    running: "执行中",
    waiting: "等待条件",
  } as Record<string, string>)[status] ?? status;
}

/** A quiet persistent conversation must not masquerade as waiting work. */
export function goalHasExecutionSummary(goal: Pick<WorkspaceGoal, "state">): boolean {
  return ["已安排", "需修复", "等待条件"].includes(goal.state);
}

/**
 * Project the detailed Goal lifecycle onto the manager-home buckets. Execution
 * is read through the shared claim/execution rule, so a host claim gets its own
 * lane instead of borrowing the running one. The home shows populated active
 * lanes and collapses terminal work into history.
 */
export function workspaceHomeLaneForGoal(goal: WorkspaceGoal): WorkspaceHomeLane {
  if (goal.activationState === "stopped" || goal.state === "已停止") return "stopped";
  if (goal.state === "已完成") return "history";
  if (goal.needsYou || goal.state === "等你") return "needs_you";
  const work = goalWorkKind(goal);
  if (work === "executing") return "running";
  if (work === "claimed") return "claimed";
  if (goal.state === "安静运行") return "observing";
  return "scheduled";
}

/** Human-readable waiting time for an open attention item; null when under an hour or unknown. */
export function attentionAgeLabel(updatedAt?: string | null): string | null {
  if (!updatedAt) return null;
  const then = new Date(updatedAt).getTime();
  if (Number.isNaN(then)) return null;
  const diff = Date.now() - then;
  if (diff < 3_600_000) return null;
  const days = Math.floor(diff / 86_400_000);
  if (days >= 1) return `${days} 天`;
  return `${Math.floor(diff / 3_600_000)} 小时`;
}

export function formatTokenCount(value: number): string {
  const n = value;
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

export function formatCostUsd(value: number): string {
  return `$${value.toFixed(2)}`;
}

export function formatDurationMs(value: number): string {
  const ms = value;
  if (ms >= 3_600_000) return `${(ms / 3_600_000).toFixed(1)}h`;
  if (ms >= 60_000) return `${(ms / 60_000).toFixed(1)}m`;
  if (ms >= 1_000) return `${Math.round(ms / 1_000)}s`;
  return `${ms}ms`;
}

export function formatUsageValue(
  value: number | null | undefined,
  notMeasured: string,
  format: (value: number) => string,
): string {
  return value === undefined || value === null ? notMeasured : format(value);
}

/** True when a goal has at least one observed usage metric. A measured zero is still usage data. */
export function hasGoalUsage(usage?: WorkspaceGoalUsage | null): usage is WorkspaceGoalUsage {
  return Boolean(usage && [
    usage.tokens24h,
    usage.tokens7d,
    usage.costUsd24h,
    usage.costUsd7d,
    usage.durationMs24h,
    usage.durationMs7d,
  ].some((value) => value !== undefined && value !== null));
}

/** Compact header chip; null when no metric has been observed. */
export function goalUsageLabel(
  usage: WorkspaceGoalUsage | null | undefined,
  labels: { cost: string; duration: string; period24h: string; period7d: string; tokens: string },
): string | null {
  if (!hasGoalUsage(usage)) return null;
  const windowLabel = (
    period: string,
    tokens: number | null | undefined,
    cost: number | null | undefined,
    duration: number | null | undefined,
  ) => {
    const measurements = [
      tokens === undefined || tokens === null ? null : `${formatTokenCount(tokens)} ${labels.tokens}`,
      cost === undefined || cost === null ? null : `${labels.cost}: ${formatCostUsd(cost)}`,
      duration === undefined || duration === null ? null : `${labels.duration}: ${formatDurationMs(duration)}`,
    ].filter((value): value is string => value !== null);
    return measurements.length ? `${period} ${measurements.join(" · ")}` : null;
  };
  return windowLabel(labels.period7d, usage.tokens7d, usage.costUsd7d, usage.durationMs7d)
    ?? windowLabel(labels.period24h, usage.tokens24h, usage.costUsd24h, usage.durationMs24h);
}

export function workerStateLabel(state?: string | null): string {
  if (state === "running") return "执行中";
  if (state === "monitoring") return "监控中";
  if (state === "blocked") return "受阻";
  return "待命";
}

/** Bounded card copy; the owning item retains its complete detail text. */
export function compactWorkspaceText(value?: string | null, limit = 132) {
  const text = (value ?? "").replace(/\s+/g, " ").trim();
  return text.length <= limit ? text : `${text.slice(0, Math.max(0, limit - 1))}…`;
}
