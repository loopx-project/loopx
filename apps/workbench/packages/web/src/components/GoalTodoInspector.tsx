import { GoalTodoEdit, type TaskEditDraftSlot } from './GoalTodoEdit';
import {
  linkedOutcomesForTodo,
  type TaskLinkedOutcome,
  type TaskOutcomeIndexState,
  type TaskOutcomeVerificationLayer,
} from '../loopx/task-outcomes';
import { getLoopxHostId } from '../loopx/host-url';
import { TaskReturns } from './TaskReturns';
import { TaskHandoffReview } from './TaskHandoffReview';
import { findMessageRefs, splitAtRefs } from '../path-refs';
import { DiscussItem, GoalArtifact, GoalItemActions } from './GoalItemActions';
import { TodoResumeCondition } from './TodoResumeCondition';
import { IconChevron } from './icons';
import { type ReactNode, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  classifyTodoScopeError,
  defaultTodoActorAgent,
  executeTodoMutationOneClick,
  fetchGoalTodoDetail,
  isUserGateTask,
  nextMorningResumeWhen,
  TodoApiError,
  taskSessionTarget,
  type GoalTaskSession,
  type TaskSessionOpenTarget,
  type GateDecisionOutcome,
  type Task,
  type TaskRole,
  type TodoActionGate,
  type TodoActionProposal,
  type TodoDetail,
  type TodoMutationKind,
} from '../loopx/tasks';

/** Map protocol task_class identifiers to owner-language labels for zero-concept onboarding. */
export function formatTaskClassLabel(taskClass: string | null | undefined): string {
  if (!taskClass) return '';
  if (
    taskClass === 'advancement_task'
    || taskClass === 'continuous_monitor'
    || taskClass === 'user_gate'
    || taskClass === 'user_action'
    || taskClass === 'blocker'
  ) {
    return t(`loopx.tasks.classLabel.${taskClass}`);
  }
  return taskClass;
}

/** Summarize machine resume_when expressions in plain owner language while keeping raw tokens in diagnostics. */
export function formatResumeConditionSummary(resumeWhen: string | null | undefined): string | null {
  const trimmed = resumeWhen?.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('todo_done:')) {
    return t('loopx.tasks.resumeSummary.todoDone');
  }
  if (trimmed.startsWith('resume_at:')) {
    const rawTime = trimmed.slice('resume_at:'.length).trim();
    const parsed = Date.parse(rawTime);
    return t('loopx.tasks.resumeSummary.scheduledAt', Number.isFinite(parsed) ? formatDateTime(rawTime) : rawTime);
  }
  if (trimmed.startsWith('monitor_changed:')) {
    return t('loopx.tasks.resumeSummary.monitorChanged');
  }
  return trimmed;
}

/** Format a verified Core `monitor.update` (`run_now`) apply receipt for inline feedback. */
export function formatMonitorRunReceipt(proposal: Pick<TodoActionProposal, 'receiptOutcome' | 'turnId'>): string {
  const shortTurn = proposal.turnId ? proposal.turnId.slice(0, 8) : undefined;
  if (proposal.receiptOutcome === 'monitor_turn_already_exists') {
    return t('loopx.monitors.runAlreadyActive', shortTurn);
  }
  return t('loopx.monitors.runReceipt', shortTurn);
}

/** Format a shared monitor `Run now` error or structured gate into a concise alert line. */
export function formatMonitorRunFailure(failure: { error: string | null; gate: TodoActionGate | null }): string | null {
  if (failure.gate) {
    if (failure.gate.kind === 'monitor_carrier_busy') {
      return failure.gate.summary
        ? `${t('loopx.stewardMonitors.carrierBusy')} · ${failure.gate.summary}`
        : t('loopx.stewardMonitors.carrierBusy');
    }
    const parts = [failure.gate.summary, failure.gate.nextAction].filter((part): part is string => Boolean(part));
    if (parts.length > 0) return parts.join(' ');
  }
  return failure.error;
}

export type SharedMonitorRunSource = 'card' | 'inspector';

export interface SharedMonitorRunReceipt {
  seq: number;
  message: string;
  source: SharedMonitorRunSource;
}

export interface SharedMonitorRunFailure {
  seq: number;
  error: string | null;
  gate: TodoActionGate | null;
  source: SharedMonitorRunSource;
}

export type SharedMonitorRunOutcome =
  | { status: 'applied'; seq: number; message: string }
  | { status: 'stale'; seq: number; error: string }
  | { status: 'failed'; seq: number; error: string }
  | { status: 'error'; seq: number; error: string | null; gate: TodoActionGate | null }
  | { status: 'ignored' };

export interface SharedMonitorRunProps {
  busy: boolean;
  receipt: SharedMonitorRunReceipt | null;
  failure: SharedMonitorRunFailure | null;
  runNow: (params: {
    goalId: string;
    todoId: string;
    role: TaskRole;
    taskClass: string | null;
    agentId: string;
    boundAgent?: string | null;
    owner?: string | null;
  }) => Promise<SharedMonitorRunOutcome>;
}

/** Map raw Core Todo scope/owner rejections into actionable localized guidance naming valid actors. */
export function localizeTodoMutationError(
  message: string | null,
  context: { availableAgents: readonly string[]; boundAgent?: string | null; owner?: string | null },
): string | null {
  if (!message) return null;
  const kind = classifyTodoScopeError(message);
  if (kind === 'actor_scope') {
    return t('loopx.tasks.error.actorScope', context.availableAgents.join(', '), context.boundAgent ?? undefined);
  }
  if (kind === 'owner_mismatch') {
    return t('loopx.tasks.error.ownerMismatch', context.owner ?? undefined);
  }
  if (kind === 'lease_required') {
    return t('loopx.tasks.validation.leaseRequired');
  }
  return message;
}

interface PendingActionState {
  basis: string;
  kind: TodoMutationKind;
  decision?: GateDecisionOutcome;
  agentId: string;
  note: string;
  resumeWhen: string;
  busy: boolean;
  error: string | null;
  gate: TodoActionGate | null;
}

function actionSummary(kind: TodoMutationKind, detail: TodoDetail, decision?: string): string {
  if (kind === 'run_now') return `Run monitor ${detail.todoId} now`;
  if (kind === 'resolve' && decision) return `Resolve user task ${detail.todoId}: ${decision}`;
  return `Update task ${detail.todoId}: ${kind}`;
}

type TaskSummary = Pick<Task, 'text' | 'evidence' | 'note' | 'reviewMaterials' | 'status'>;

// Collapse wire metadata in the existing evidence view. This is display only.
function continuationSummary(value: string) {
  if (!value.trimStart().startsWith('{')) return;
  try {
    const entry = JSON.parse(value);
    if (entry?.kind === 'loopx-explicit-continuation' && typeof entry.work_summary === 'string') {
      return entry.work_summary.trim();
    }
  } catch { /* Free-form notes are displayed verbatim. */ }
}

function Evidence({ task }: { task: TaskSummary }) {
  const actions = useContext(GoalItemActions);
  const materials = task.reviewMaterials ?? [];
  const summary = task.note && continuationSummary(task.note);
  return <>
    {[...new Set([task.evidence, task.note])].map(value => value?.trim() && (
      summary && value === task.note ? <details key={value} className="goal-todo-inspector-text">
        <summary>{summary}</summary>
        <p>{value}</p>
      </details> : <p key={value} className="goal-todo-inspector-text">
      {splitAtRefs(value, findMessageRefs(value), ref => !!ref.url || !!actions).map((part, i) =>
        typeof part === 'string' ? part : <GoalArtifact key={i} onOpenFile={actions?.openFile}
          item={{ label: part.text, href: part.url ?? part.text, kind: part.url ? 'link' : 'file' }} />)}
    </p>))}
    {materials.length > 0 && <div className="goal-artifacts">
      {materials.map((item, i) => <GoalArtifact key={i} item={item} onOpenFile={actions?.openFile} />)}
    </div>}
  </>;
}

export function TaskResult({ task }: { task: TaskSummary }) {
  const [open, setOpen] = useState(false);
  return <section className="goal-result">
    <div className="goal-result-head">
      <strong>{t('loopx.tasks.result')}</strong>
      <span className="goal-task-state is-done">{t(task.status === 'verified' ? 'turns.verified' : 'loopx.tasks.state.done')}</span>
    </div>
    <Evidence task={task} />
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
      {t('loopx.tasks.original')}<IconChevron size={14} open={open} />
    </button>
    {open && <p className="goal-todo-inspector-text">{task.text}</p>}
  </section>;
}

function outcomeLayerTone(layer: TaskOutcomeVerificationLayer): 'positive' | 'warn' | 'failed' | 'neutral' {
  if (layer === 'failed') return 'failed';
  if (layer === 'stale' || layer === 'agent_self_review' || layer === 'held' || layer === 'partial') return 'warn';
  if (layer === 'user_accepted' || layer === 'real_usage' || layer === 'formal_verified') return 'positive';
  return 'neutral';
}

export function outcomeLayerLabel(layer: TaskOutcomeVerificationLayer): string {
  if (layer === 'partial' || layer === 'held') return t(`loopx.accept.status.${layer}`);
  return t(`loopx.tasks.outcomes.layer.${layer}`);
}

function TaskOutcomeRequirements({ outcome }: { outcome: TaskLinkedOutcome }) {
  const [expanded, setExpanded] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const hasRequirements = outcome.requirements.length > 0;
  useLayoutEffect(() => {
    const button = toggle.current;
    return () => {
      // The detail and its links can disappear independently. Keep keyboard navigation
      // in the inspector without transferring focus to a newly loaded outcome.
      if (button && button.ownerDocument.activeElement === button) {
        button.closest<HTMLElement>('aside[data-inspector-todo]')?.focus({ preventScroll: true });
      }
    };
  }, [hasRequirements]);
  if (!hasRequirements) return null;
  return <div className="goal-todo-outcome-evidence">
    <button ref={toggle} type="button" aria-expanded={expanded} data-testid={`outcome-evidence-${outcome.id}`}
      onClick={() => setExpanded(value => !value)}>
      {t('loopx.tasks.outcomes.requirements', outcome.requirements.length)}
      <IconChevron size={14} open={expanded} />
    </button>
    {expanded && <ul>{outcome.requirements.map((req, index) => (
      <li key={req.id || index} data-requirement-id={req.id}>
        <span className="goal-todo-outcome-badge" data-tone={outcomeLayerTone(req.layer)}>
          {outcomeLayerLabel(req.layer)}
        </span>{' '}{req.description}
        {req.evidenceRefs.length > 0 && <div className="goal-todo-review-refs">
          <span>{req.basisCurrent === false ? t('loopx.tasks.outcomes.staleReview')
            : req.basisCurrent ? t('loopx.tasks.outcomes.reviewRefs') : t('loopx.tasks.outcomes.unknownReview')}
            {req.recordedForAgentId && ` · ${req.recordedForAgentId}`}</span>
          {[...new Set(req.evidenceRefs)].map(ref => <code key={ref}>{ref}</code>)}
        </div>}
      </li>
    ))}</ul>}
  </div>;
}

export function TaskLinkedOutcomesSection({
  todoId,
  sourceOutcomeId,
  outcomeIndex,
  onRetry,
  onOpenAcceptanceOutcome,
}: {
  todoId: string;
  sourceOutcomeId?: string;
  outcomeIndex: TaskOutcomeIndexState;
  onRetry?: () => void;
  onOpenAcceptanceOutcome?: (target: { todoId: string; outcomeId?: string }) => void;
}) {
  const linked: TaskLinkedOutcome[] = linkedOutcomesForTodo(outcomeIndex, todoId);
  // Only move a card already linked to this task. Never reorder the shared index.
  const source = linked.length > 1 ? linked.find(row => row.id === sourceOutcomeId) : undefined;
  const cards = source ? [source, ...linked.filter(row => row !== source)] : linked;
  const gateScope = outcomeIndex.status === 'ready' ? outcomeIndex.gateScope : null;

  return (
    <section
      className="goal-todo-inspector-section goal-todo-outcomes"
      data-inspector-section="outcomes"
      data-testid="todo-linked-outcomes"
      data-outcome-state={outcomeIndex.status}
    >
      <h5>{t('loopx.tasks.outcomes.title')}</h5>

      {outcomeIndex.status === 'loading' ? (
        <p className="goal-todo-outcome-notice" role="status">{t('loopx.tasks.outcomes.loading')}</p>
      ) : outcomeIndex.status === 'permission_restricted' ? (
        <div className="goal-todo-outcome-notice" data-tone="warn" role="status" data-testid="todo-outcomes-permission-restricted">
          <span>{t('loopx.tasks.outcomes.permissionRestricted')}</span>
        </div>
      ) : outcomeIndex.status === 'unavailable' ? (
        <div className="goal-todo-outcome-notice" data-tone="warn" role="status" data-testid="todo-outcomes-unavailable">
          <span>{t('loopx.tasks.outcomes.unavailable')}</span>
          {onRetry ? (
            <button type="button" className="goal-task-btn" onClick={onRetry}>{t('common.retry')}</button>
          ) : null}
        </div>
      ) : (
        <>
          {outcomeIndex.partial ? (
            <p className="goal-todo-outcome-notice" data-tone="warn" role="status" data-testid="todo-outcomes-partial">
              {t('loopx.tasks.outcomes.partialNotice', outcomeIndex.missingSources.join(', '))}
            </p>
          ) : null}

          {gateScope && gateScope.passed > 0 ? (
            <p
              className="goal-todo-outcome-notice"
              data-tone={gateScope.hasBasisMismatch ? 'warn' : undefined}
              data-testid="todo-outcomes-candidate-scope"
            >
              {gateScope.missingCandidate || gateScope.candidateRefs.length !== 1
                ? t('loopx.tasks.outcomes.candidateRange', gateScope.missingCandidate, gateScope.hasBasisMismatch)
                : t('loopx.tasks.outcomes.candidateNote', gateScope.candidateRefs[0].slice(0, 12),
                    !gateScope.missingDate && gateScope.verifiedDates.length === 1 ? gateScope.verifiedDates[0] : '',
                    gateScope.hasBasisMismatch)}
            </p>
          ) : null}

          {linked.length === 0 ? (
            <p className="goal-todo-outcome-notice" data-testid="todo-no-linked-outcomes">
              {outcomeIndex.partial ? t('loopx.tasks.outcomes.noneVisible') : t('loopx.tasks.outcomes.none')}
            </p>
          ) : (
            <div className="goal-todo-outcome-list">
              {cards.map(outcome => {
                const verifiedCount =
                  outcome.counts.userAccepted + outcome.counts.realUsage + outcome.counts.formalVerified;
                const owner = outcome.ownerAgentId;
                const origin = outcome.declarationOwnerAgentId;
                return (
                  <article
                    key={outcome.id}
                    className="goal-todo-outcome-card"
                    aria-current={outcome === source ? 'location' : undefined}
                    data-outcome-id={outcome.id}
                    data-layer={outcome.primaryLayer}
                  >
                    <div className="goal-todo-outcome-head">
                      <span className="goal-todo-outcome-title">{outcome.objective}</span>
                      <span
                        className="goal-todo-outcome-badge"
                        data-tone={outcomeLayerTone(outcome.primaryLayer)}
                        data-testid={`outcome-layer-${outcome.id}`}
                      >
                        {outcomeLayerLabel(outcome.primaryLayer)}
                      </span>
                    </div>
                    <div className="goal-todo-outcome-badges">
                      {outcome === source && <span className="goal-todo-outcome-badge">{t('loopx.tasks.outcomes.source')}</span>}
                      <span className="goal-todo-outcome-owner" data-tone={outcome.ownerRegistrationMissing ? 'warn' : undefined}>
                        {!owner ? t('loopx.tasks.outcomes.unknownOwner')
                          : outcome.ownerRegistrationMissing ? t('loopx.tasks.outcomes.missingOwner', owner)
                          : t('loopx.tasks.outcomes.owner', owner)}
                        {origin && origin !== owner && <> · {t('loopx.tasks.outcomes.origin', origin)}</>}
                      </span>
                      {outcome.counts.total > 0 ? (
                        <span className="goal-todo-outcome-badge">
                          {t('loopx.tasks.outcomes.reqSummary', verifiedCount, outcome.counts.total)}
                        </span>
                      ) : null}
                      {outcome.counts.agentSelfReview > 0 ? (
                        <span className="goal-todo-outcome-badge" data-tone="warn">
                          {t('loopx.tasks.outcomes.selfReviewCount', outcome.counts.agentSelfReview)}
                        </span>
                      ) : null}
                      {outcome.counts.stale > 0 ? (
                        <span className="goal-todo-outcome-badge" data-tone="warn">
                          {t('loopx.tasks.outcomes.staleCount', outcome.counts.stale)}
                        </span>
                      ) : null}
                      {outcome.counts.failed > 0 ? (
                        <span className="goal-todo-outcome-badge" data-tone="failed">
                          {t('loopx.tasks.outcomes.failedCount', outcome.counts.failed)}
                        </span>
                      ) : null}
                      {(['held', 'partial'] as const).map(state => outcome.counts[state] > 0 ? (
                        <span key={state} className="goal-todo-outcome-badge" data-tone="warn">
                          {outcomeLayerLabel(state)} ({outcome.counts[state]})
                        </span>
                      ) : null)}
                      {outcome.counts.unverified > 0 ? (
                        <span className="goal-todo-outcome-badge">
                          {t('loopx.tasks.outcomes.unverifiedCount', outcome.counts.unverified)}
                        </span>
                      ) : null}
                    </div>
                    <TaskOutcomeRequirements outcome={outcome} />
                    {onOpenAcceptanceOutcome ? (
                      <div className="goal-todo-outcome-foot">
                        <button
                          type="button"
                          className="goal-todo-outcome-jump"
                          data-testid={`open-outcome-in-acceptance-${outcome.id}`}
                          onClick={() => onOpenAcceptanceOutcome({ todoId, outcomeId: outcome.id })}
                        >
                          {t('loopx.tasks.outcomes.openAcceptance')} →
                        </button>
                      </div>
                    ) : null}
                  </article>
                );
              })}
            </div>
          )}
        </>
      )}
    </section>
  );
}

export function GoalTodoInspector({
  token,
  refreshKey = 0,
  goalId,
  todoId,
  role,
  readOnly = false,
  editContext = null,
  allowMonitorRunNow = false,
  availableAgents,
  hasExplicitRegisteredAgents = false,
  knownTaskIds,
  sharedMonitorRun,
  sourceOutcomeId,
  sessions = [],
  sessionsFailed,
  onOpenTaskSession,
  outcomeIndex = null,
  onRetryOutcomes,
  onOpenAcceptanceOutcome,
  onClose,
  onMutated,
  navigation,
  onSelectTodo,
}: {
  token: string | undefined;
  refreshKey?: number;
  goalId: string;
  todoId: string;
  role?: TaskRole;
  readOnly?: boolean;
  editContext?: string | null;
  allowMonitorRunNow?: boolean;
  availableAgents: string[];
  hasExplicitRegisteredAgents?: boolean;
  knownTaskIds: string[];
  sharedMonitorRun?: SharedMonitorRunProps;
  sourceOutcomeId?: string;
  sessions?: readonly GoalTaskSession[];
  sessionsFailed?: boolean;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
  outcomeIndex?: TaskOutcomeIndexState | null;
  onRetryOutcomes?: () => void;
  onOpenAcceptanceOutcome?: (target: { todoId: string; outcomeId?: string }) => void;
  onClose: () => void;
  onMutated: () => void;
  navigation?: ReactNode;
  onSelectTodo?: (nextTodoId: string, nextRole?: TaskRole) => void;
}) {
  const scopeKey = `${goalId}:${todoId}:${role ?? ''}`;
  const scopeKeyRef = useRef(scopeKey);
  const selectionEpochRef = useRef(1);
  const currentSharedOutcomeSeq = Math.max(
    sharedMonitorRun?.receipt?.seq ?? 0,
    sharedMonitorRun?.failure?.seq ?? 0,
  );
  const sharedOutcomeBaselineRef = useRef(currentSharedOutcomeSeq);
  if (scopeKeyRef.current !== scopeKey) {
    scopeKeyRef.current = scopeKey;
    selectionEpochRef.current += 1;
    sharedOutcomeBaselineRef.current = currentSharedOutcomeSeq;
  }
  const selectionEpoch = selectionEpochRef.current;
  const draftHost = getLoopxHostId();
  // The selected inspector owns plain input across transient editor unmounts, never across selections.
  const draftKey = JSON.stringify([token, draftHost, scopeKey, selectionEpoch, editContext, readOnly]);
  const draftOwner = useRef({ key: draftKey, slot: { current: null } as TaskEditDraftSlot });
  if (draftOwner.current.key !== draftKey) draftOwner.current = { key: draftKey, slot: { current: null } };
  const editDraft = draftOwner.current.slot;
  const actionTokenRef = useRef(0);
  const mountedRef = useRef(true);
  const mountAbortRef = useRef<AbortController | null>(null);

  const [detailState, setDetailState] = useState<{ scopeKey: string; selectionEpoch: number; data: TodoDetail; refreshKey: number } | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorState, setErrorState] = useState<{ scopeKey: string; selectionEpoch: number; message: string } | null>(null);
  const [transfer, setTransfer] = useState<{ epoch: number; busy: boolean; owner?: string; preparedBy?: string }>();
  const [reloadNonce, setReloadNonce] = useState(0);
  const [pendingState, setPendingState] = useState<{ scopeKey: string; selectionEpoch: number; action: PendingActionState } | null>(null);
  const [runReceipt, setRunReceipt] = useState<{ scopeKey: string; selectionEpoch: number; seq: number; message: string } | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    const controller = new AbortController();
    mountAbortRef.current = controller;
    return () => {
      mountedRef.current = false;
      controller.abort();
    };
  }, []);

  useEffect(() => {
    setDetailState(prev => (prev && prev.scopeKey === scopeKey && prev.selectionEpoch === selectionEpoch ? prev : null));
    setErrorState(prev => (prev && prev.scopeKey === scopeKey && prev.selectionEpoch === selectionEpoch ? prev : null));
    setPendingState(prev => (prev && prev.scopeKey === scopeKey && prev.selectionEpoch === selectionEpoch ? prev : null));
    setRunReceipt(prev => (prev && prev.scopeKey === scopeKey && prev.selectionEpoch === selectionEpoch ? prev : null));
  }, [scopeKey, selectionEpoch]);

  useEffect(() => {
    if (!sharedMonitorRun?.busy) return;
    setPendingState(prev => (
      prev
      && prev.scopeKey === scopeKey
      && prev.selectionEpoch === selectionEpoch
      && prev.action.kind === 'run_now'
      && !prev.action.busy
        ? null
        : prev
    ));
  }, [sharedMonitorRun?.busy, scopeKey, selectionEpoch]);

  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    const requestScopeKey = scopeKey;
    const requestEpoch = selectionEpoch;
    setLoading(true);
    setErrorState(prev => (prev && prev.scopeKey === requestScopeKey && prev.selectionEpoch === requestEpoch ? null : prev));
    void fetchGoalTodoDetail(token, goalId, todoId, { role, signal: controller.signal }).then(
      data => {
        if (!alive || scopeKeyRef.current !== requestScopeKey || selectionEpochRef.current !== requestEpoch) return;
        setDetailState({ scopeKey: requestScopeKey, selectionEpoch: requestEpoch, data, refreshKey });
        setErrorState(null);
        setLoading(false);
      },
      cause => {
        if (!alive || controller.signal.aborted || scopeKeyRef.current !== requestScopeKey || selectionEpochRef.current !== requestEpoch) return;
        setErrorState({
          scopeKey: requestScopeKey,
          selectionEpoch: requestEpoch,
          message: cause instanceof Error ? cause.message : String(cause),
        });
        setLoading(false);
      },
    );
    return () => {
      alive = false;
      controller.abort();
    };
  }, [token, goalId, todoId, role, scopeKey, selectionEpoch, reloadNonce, refreshKey]);

  const setPendingForSession = (
    targetScopeKey: string,
    targetEpoch: number,
    next: PendingActionState | null | ((prev: PendingActionState | null) => PendingActionState | null),
  ) => {
    setPendingState(prev => {
      const current = prev && prev.scopeKey === targetScopeKey && prev.selectionEpoch === targetEpoch
        ? prev.action
        : null;
      const resolved = typeof next === 'function' ? next(current) : next;
      return resolved ? { scopeKey: targetScopeKey, selectionEpoch: targetEpoch, action: resolved } : null;
    });
  };

  const received = detailState?.scopeKey === scopeKey && detailState.selectionEpoch === selectionEpoch
    ? detailState.data : null;
  // A link without a role relies on Core to resolve the task in this Goal.
  const requireGoal = !role || Boolean(received?.goalId);
  const mismatch = received && (received.todoId !== todoId || (role && received.role !== role)
    || (requireGoal && received.goalId !== goalId));
  const detail = mismatch ? null : received;
  const error = errorState?.scopeKey === scopeKey && errorState.selectionEpoch === selectionEpoch
    ? errorState.message
    : mismatch ? t('loopx.outcomes.taskMismatch') : null;
  const pending = pendingState
    && pendingState.scopeKey === scopeKey
    && pendingState.selectionEpoch === selectionEpoch
    ? pendingState.action
    : null;

  const noRegisteredAgents = hasExplicitRegisteredAgents && availableAgents.length === 0;
  const refreshing = loading || !!error || detailState?.refreshKey !== refreshKey;
  // Preserve the note for copying, but never apply an older confirmation to a changed task.
  const changed = pending && pending.basis !== JSON.stringify(detail);

  const submitAction = async (target: PendingActionState) => {
    if (refreshing || !detail || detail.todoId !== todoId || target.basis !== JSON.stringify(detail)) return;
    const targetDetail = detail;
    const actionGoalId = goalId;
    const actionScopeKey = scopeKey;
    const actionSelectionEpoch = selectionEpoch;

    if ((target.kind === 'claim' || target.kind === 'run_now') && noRegisteredAgents && !target.agentId.trim()) {
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.validation.noRegisteredAgents'), gate: null });
      return;
    }
    if ((target.kind === 'claim' || target.kind === 'run_now') && !target.agentId.trim()) {
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.validation.ownerRequired'), gate: null });
      return;
    }
    if (targetDetail.role === 'user' && target.kind !== 'archive' && !target.agentId.trim()) {
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: noRegisteredAgents ? t('loopx.tasks.validation.noRegisteredAgents') : t('loopx.tasks.validation.actorRequired'), gate: null });
      return;
    }
    if (target.kind === 'block' && !target.note.trim()) {
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.validation.reasonRequired'), gate: null });
      return;
    }
    if (target.kind === 'defer' && !target.resumeWhen.trim()) {
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.validation.resumeWhenRequired'), gate: null });
      return;
    }
    if (target.kind === 'run_now' && sharedMonitorRun) {
      if (sharedMonitorRun.busy) return;
      const actionToken = ++actionTokenRef.current;
      const isCurrentAction = () =>
        mountedRef.current
        && scopeKeyRef.current === actionScopeKey
        && selectionEpochRef.current === actionSelectionEpoch
        && actionTokenRef.current === actionToken;
      setRunReceipt(prev => (prev && prev.scopeKey === actionScopeKey && prev.selectionEpoch === actionSelectionEpoch ? null : prev));
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: true, error: null, gate: null });
      const outcome = await sharedMonitorRun.runNow({
        goalId: actionGoalId,
        todoId: targetDetail.todoId,
        role: targetDetail.role,
        taskClass: targetDetail.taskClass,
        agentId: target.agentId.trim(),
        boundAgent: targetDetail.boundAgent,
        owner: targetDetail.owner,
      });
      if (!isCurrentAction()) return;
      if (outcome.status === 'ignored') {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, prev => (
          prev && prev.kind === 'run_now' && prev.busy ? null : prev
        ));
        return;
      }
      if (outcome.status === 'applied') {
        setRunReceipt({ scopeKey: actionScopeKey, selectionEpoch: actionSelectionEpoch, seq: outcome.seq, message: outcome.message });
        setPendingForSession(actionScopeKey, actionSelectionEpoch, null);
        setReloadNonce(n => n + 1);
        return;
      }
      if (outcome.status === 'stale' || outcome.status === 'failed') {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: outcome.error, gate: null });
        return;
      }
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: outcome.error, gate: outcome.gate });
      return;
    }

    const actionToken = ++actionTokenRef.current;
    const isCurrentAction = () =>
      mountedRef.current
      && scopeKeyRef.current === actionScopeKey
      && selectionEpochRef.current === actionSelectionEpoch
      && actionTokenRef.current === actionToken;
    setRunReceipt(prev => (prev && prev.scopeKey === actionScopeKey && prev.selectionEpoch === actionSelectionEpoch ? null : prev));
    setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: true, error: null, gate: null });
    const errorCtx = { availableAgents, boundAgent: targetDetail.boundAgent, owner: targetDetail.owner };
    try {
      const applied = await executeTodoMutationOneClick(token, {
        goalId: actionGoalId,
        todoId: targetDetail.todoId,
        role: targetDetail.role,
        taskClass: targetDetail.taskClass,
        kind: target.kind,
        decision: target.decision,
        summary: actionSummary(target.kind, targetDetail, target.decision),
        agentId: target.agentId.trim() || undefined,
        note: target.note.trim() || undefined,
        resumeWhen: target.resumeWhen.trim() || undefined,
      }, mountAbortRef.current?.signal);
      if (!isCurrentAction()) {
        if (!applied.stale && !applied.error && applied.status !== 'failed') {
          onMutated();
        }
        return;
      }
      if (applied.stale) {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null });
        return;
      }
      if (applied.error || applied.status === 'failed') {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: localizeTodoMutationError(applied.error, errorCtx) ?? applied.status, gate: null });
        return;
      }
      if (target.kind === 'run_now') {
        setRunReceipt({ scopeKey: actionScopeKey, selectionEpoch: actionSelectionEpoch, seq: actionToken, message: formatMonitorRunReceipt(applied) });
      }
      setPendingForSession(actionScopeKey, actionSelectionEpoch, null);
      setReloadNonce(n => n + 1);
      onMutated();
    } catch (cause) {
      if (!isCurrentAction()) return;
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, null);
        return;
      }
      if (cause instanceof TodoApiError && cause.code === 'action_stale') {
        setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null });
        return;
      }
      const gate = cause instanceof TodoApiError ? cause.gate : null;
      const raw = cause instanceof TodoApiError || cause instanceof Error ? cause.message : String(cause);
      setPendingForSession(actionScopeKey, actionSelectionEpoch, { ...target, busy: false, error: gate ? null : localizeTodoMutationError(raw, errorCtx), gate });
    }
  };

  const startAction = (kind: TodoMutationKind, decision?: GateDecisionOutcome) => {
    if (refreshing || !detail || detail.todoId !== todoId || pending?.busy) return;
    if (kind === 'run_now' && sharedMonitorRun?.busy) return;
    const next: PendingActionState = {
      basis: JSON.stringify(detail),
      kind,
      decision,
      agentId: defaultTodoActorAgent(detail, availableAgents, hasExplicitRegisteredAgents),
      note: '',
      resumeWhen: kind === 'defer' && !detail.resumeWhen && detail.role === 'user' ? nextMorningResumeWhen() : (detail.resumeWhen ?? ''),
      busy: false,
      error: null,
      gate: null,
    };
    const isDirectOneClick = kind === 'archive' || (kind === 'run_now' && Boolean(detail.owner));
    if (isDirectOneClick) {
      void submitAction(next);
      return;
    }
    setPendingForSession(scopeKey, selectionEpoch, next);
  };

  const handleClose = () => {
    selectionEpochRef.current += 1;
    sharedOutcomeBaselineRef.current = currentSharedOutcomeSeq;
    setPendingState(null);
    setRunReceipt(null);
    onClose();
  };

  const stateLabel = detail
    ? (detail.role === 'user' && detail.state === 'open' ? t('loopx.tasks.needsYou') : t(`loopx.tasks.state.${detail.state}`))
    : '';

  const isOpenMonitor = Boolean(
    detail && detail.role === 'agent' && detail.taskClass === 'continuous_monitor' && detail.state === 'open',
  );
  const isRunNowBusy = Boolean((pending?.kind === 'run_now' && pending.busy) || sharedMonitorRun?.busy);
  const localRunReceipt = runReceipt
    && runReceipt.scopeKey === scopeKey
    && runReceipt.selectionEpoch === selectionEpoch
    && detail?.todoId === todoId
    ? runReceipt
    : null;
  const sharedCardReceipt = sharedMonitorRun?.receipt
    && sharedMonitorRun.receipt.source === 'card'
    && sharedMonitorRun.receipt.seq > sharedOutcomeBaselineRef.current
    && detail?.todoId === todoId
    ? sharedMonitorRun.receipt
    : null;
  const sharedCardFailure = sharedMonitorRun?.failure
    && sharedMonitorRun.failure.source === 'card'
    && sharedMonitorRun.failure.seq > sharedOutcomeBaselineRef.current
    && detail?.todoId === todoId
    ? sharedMonitorRun.failure
    : null;
  const showSharedCardFailure = Boolean(
    !isRunNowBusy
    && sharedCardFailure
    && sharedCardFailure.seq > (localRunReceipt?.seq ?? 0)
    && sharedCardFailure.seq > (sharedCardReceipt?.seq ?? 0),
  );
  const activeSharedRunError = showSharedCardFailure && sharedCardFailure
    ? formatMonitorRunFailure(sharedCardFailure)
    : null;
  const activeRunReceipt = isRunNowBusy || showSharedCardFailure
    ? null
    : (sharedCardReceipt && sharedCardReceipt.seq >= (localRunReceipt?.seq ?? 0)
        ? sharedCardReceipt.message
        : localRunReceipt?.message ?? null);
  const canRunMonitorNow = (!readOnly || allowMonitorRunNow) && isOpenMonitor;
  const showActions = !readOnly || canRunMonitorNow || Boolean(activeRunReceipt) || Boolean(activeSharedRunError);
  const showLoading = !error && (!detail || (refreshing && !pending));

  const inspectorRef = useRef<HTMLElement>(null);
  const located = useRef<number>();
  useEffect(() => {
    // The loading shell may be too short to scroll. Align the populated inspector
    // once, without moving someone who already left it or rereading on refresh.
    const node = inspectorRef.current;
    if (!node || !detail || showLoading || located.current === selectionEpoch) return;
    located.current = selectionEpoch;
    if (node.querySelector('.goal-todo-inspector-head button:focus')) {
      node.scrollIntoView({ block: 'start' });
    }
  }, [detail, selectionEpoch, showLoading]);

  return (
    <aside ref={inspectorRef} tabIndex={-1} className="goal-todo-inspector" aria-label={t('loopx.tasks.inspector.title')} data-inspector-todo={todoId}>
      <header className="goal-todo-inspector-head">
        <div className="goal-todo-inspector-title">
          {detail?.state === 'done' ? <h4>{detail.title}</h4> : <strong>{t('loopx.tasks.inspector.title')}</strong>}
        </div>
        {detail && <DiscussItem task={detail} />}
        <button type="button" className="goal-task-btn" onClick={handleClose}>{t('loopx.tasks.inspector.close')}</button>
      </header>

      {navigation}
      {showLoading ? <p className="goal-task-empty" role="status">{t('common.loading')}</p> : null}
      {activeRunReceipt && !pending && (
        <p className="goal-task-run-receipt" role="status" data-monitor-run-receipt={detail?.todoId}>
          {activeRunReceipt}
        </p>
      )}
      {error ? (
        <div role="alert" className="goal-failure">
          <span>{error}</span>{' '}
          <button type="button" className="goal-task-btn" onClick={() => setReloadNonce(n => n + 1)}>{t('common.retry')}</button>
        </div>
      ) : null}

      {detail && (!refreshing || pending) ? (
        <div className="goal-todo-inspector-body">
          {detail.state === 'done' && <TaskResult key={scopeKey} task={detail} />}
          <div className="goal-todo-inspector-summary">
            <div className="goal-todo-inspector-badges">
              {detail.priority ? <span className={`goal-task-priority is-${detail.priority.toLowerCase()}`}>{detail.priority}</span> : null}
              {detail.state !== 'done' && <span className={`goal-task-state is-${detail.state}`}>{stateLabel}</span>}
              <span className="goal-task-chip">{detail.role === 'user' ? t('loopx.tasks.role.user') : t('loopx.tasks.role.agent')}</span>
              {detail.archiveState !== 'active' ? (
                <span className="goal-task-chip">
                  {detail.archiveState === 'archive' ? t('activity.archived') : detail.archiveState}
                </span>
              ) : null}
            </div>
            {detail.state !== 'done' && <>
              <h4>{detail.title}</h4>
              {detail.text !== detail.title && <p className="goal-todo-inspector-text">{detail.text}</p>}
            </>}
          </div>

          {token && !refreshing && !pending && detail.goalId === goalId && detail.todoId === todoId &&
            <TaskReturns task={detail} token={token} onRefresh={() => setReloadNonce(n => n + 1)} />}

          <dl className="goal-todo-inspector-meta">
            <div><dt>{t('loopx.tasks.owner')}</dt><dd>{detail.role === 'user' ? t('loopx.tasks.you') : detail.owner ?? t('loopx.tasks.unassigned')}</dd></div>
            {detail.taskClass ? <div><dt>{t('loopx.tasks.class')}</dt><dd>{formatTaskClassLabel(detail.taskClass)}</dd></div> : null}
            {detail.taskDomain ? <div><dt>{t('loopx.tasks.inspector.domain')}</dt><dd>{detail.taskDomain}</dd></div> : null}
            {detail.updatedAt ? <div><dt>{t('loopx.tasks.updated')}</dt><dd>{detail.updatedAt}</dd></div> : null}
            {detail.completedAt ? <div><dt>{t('loopx.tasks.inspector.completedAt')}</dt><dd>{detail.completedAt}</dd></div> : null}
          </dl>

          {transfer?.epoch === selectionEpoch && transfer.preparedBy && detail.owner === transfer.preparedBy &&
            <p className="goal-task-run-receipt" role="status">{t('loopx.handoff.noteSaved', transfer.preparedBy)}</p>}
          {transfer?.epoch === selectionEpoch && transfer.owner && detail.owner === transfer.owner &&
            <p className="goal-task-run-receipt" role="status">{t('loopx.handoff.sentTask', transfer.owner)}</p>}
          {!readOnly && !pending && token && hasExplicitRegisteredAgents && detail.goalId === goalId &&
            <TaskHandoffReview detail={detail} agents={availableAgents} token={token}
              onRefresh={() => setReloadNonce(n => n + 1)} onTransfer={(busy, target, preparedBy) => {
                if (mountedRef.current && selectionEpochRef.current === selectionEpoch && scopeKeyRef.current === scopeKey) {
                  setTransfer({ epoch: selectionEpoch, busy, owner: target, preparedBy });
                  if (target || preparedBy) setReloadNonce(n => n + 1);
                }
                if (target || preparedBy) onMutated();
              }} />}

          {(detail.taskClass === 'continuous_monitor' || detail.cadence || detail.nextDueAt || detail.lastCheckedAt || detail.targetKey) ? (
            <section className="goal-todo-inspector-section" data-inspector-section="monitor">
              <h5>{t('loopx.monitors.lane')}</h5>
              {detail.cadence ? <p><strong>{t('loopx.monitors.cadence')}:</strong> <code>{detail.cadence}</code></p> : null}
              <p>
                <strong>{t('loopx.monitors.nextWakeup')}:</strong>{' '}
                {detail.nextDueAt && Number.isFinite(Date.parse(detail.nextDueAt))
                  ? (Date.parse(detail.nextDueAt) <= Date.now()
                      ? `${t('loopx.monitors.dueNow')} · ${formatDateTime(detail.nextDueAt)}`
                      : formatDateTime(detail.nextDueAt))
                  : t('loopx.monitors.unscheduled')}
              </p>
              {detail.lastCheckedAt && Number.isFinite(Date.parse(detail.lastCheckedAt)) ? (
                <p><strong>{t('loopx.monitors.lastChecked')}:</strong> {formatDateTime(detail.lastCheckedAt)}</p>
              ) : null}
              {detail.expiresAt && Number.isFinite(Date.parse(detail.expiresAt)) ? (
                <p><strong>{t('loopx.monitors.expiresAt')}:</strong> {formatDateTime(detail.expiresAt)}</p>
              ) : null}
              {detail.watchOnly !== null && detail.watchOnly !== undefined ? (
                <p><strong>{t('loopx.monitors.watchOnly')}:</strong> {detail.watchOnly ? t('loopx.tasks.yes') : t('loopx.tasks.no')}</p>
              ) : null}
              {detail.consecutiveNoChange !== null && detail.consecutiveNoChange !== undefined ? (
                <p><strong>{t('loopx.monitors.noChangeCount')}:</strong> {detail.consecutiveNoChange}</p>
              ) : null}
              {detail.targetKey ? (
                <details className="goal-protocol-diagnostics">
                  <summary>{t('loopx.tasks.inspector.protocolDiagnostics')}</summary>
                  <p><strong>{t('loopx.monitors.targetKey')}:</strong> <code>{detail.targetKey}</code></p>
                </details>
              ) : null}
            </section>
          ) : null}

          {detail.role === 'agent' && onOpenTaskSession && (sessions.length > 0 || sessionsFailed) ? (
            <section className="goal-todo-inspector-section" data-inspector-section="sessions">
              <h5>{t('loopx.tasks.session.open')}</h5>
              {sessionsFailed && <p>{t('loopx.tasks.session.stale')}</p>}
              {sessions.map(session => (
                <button key={session.sessionId} type="button" className="goal-task-btn goal-session-choice"
                  data-session-id={session.sessionId} onClick={() => onOpenTaskSession(taskSessionTarget(session, detail.title))}>
                  <bdi>{session.agentId ?? t('common.unknown')}</bdi>
                  {session.updatedAt && Number.isFinite(Date.parse(session.updatedAt)) && (
                    <time dateTime={session.updatedAt}>{formatDateTime(session.updatedAt)}</time>
                  )}
                  {session.activeTurnId && !session.stale && <span>{t('status.running')}</span>}
                  <code>{session.sessionId}</code>
                </button>
              ))}
            </section>
          ) : null}

          {outcomeIndex ? (
            <TaskLinkedOutcomesSection
              todoId={todoId}
              sourceOutcomeId={sourceOutcomeId}
              outcomeIndex={outcomeIndex}
              onRetry={onRetryOutcomes}
              onOpenAcceptanceOutcome={onOpenAcceptanceOutcome}
            />
          ) : null}

          {(detail.dependsOn.length > 0 || detail.blocks.length > 0 || detail.supersededBy) ? (
            <section className="goal-todo-inspector-section">
              <h5>{t('loopx.tasks.inspector.dependencies')}</h5>
              {detail.dependsOn.length > 0 ? (
                <div className="goal-todo-inspector-links">
                  <span>{t('loopx.tasks.inspector.dependsOn')}</span>
                  {detail.dependsOn.map(depId => (
                    <button key={depId} type="button" className="goal-task-link-chip" onClick={() => onSelectTodo?.(depId)}>
                      <code>{depId}</code>
                    </button>
                  ))}
                </div>
              ) : null}
              {detail.blocks.length > 0 ? (
                <div className="goal-todo-inspector-links">
                  <span>{t('loopx.tasks.inspector.blocks')}</span>
                  {detail.blocks.map(nextId => (
                    <button key={nextId} type="button" className="goal-task-link-chip" onClick={() => onSelectTodo?.(nextId)}>
                      <code>{nextId}</code>
                    </button>
                  ))}
                </div>
              ) : null}
              {detail.supersededBy ? (
                <div className="goal-todo-inspector-links">
                  <span>{t('loopx.tasks.inspector.supersededBy')}</span>
                  <button type="button" className="goal-task-link-chip" onClick={() => onSelectTodo?.(detail.supersededBy!)}>
                    <code>{detail.supersededBy}</code>
                  </button>
                </div>
              ) : null}
            </section>
          ) : null}

          {(detail.blockedReason || detail.reason || detail.resumeWhen || detail.resumeCondition) ? (
            <section className="goal-todo-inspector-section">
              <h5>{t('loopx.tasks.inspector.blockResume')}</h5>
              {detail.blockedReason ? <p><strong>{t('loopx.tasks.inspector.blockReason')}:</strong> {detail.blockedReason}</p> : null}
              {detail.reason && detail.reason !== detail.blockedReason ? <p><strong>{t('loopx.tasks.inspector.reason')}:</strong> {detail.reason}</p> : null}
              {detail.resumeCondition ? (
                <p><strong>{t('loopx.tasks.inspector.resumeCondition')}:</strong> {detail.resumeCondition}</p>
              ) : detail.resumeWhen ? (
                <p><strong>{t('loopx.tasks.inspector.resumeWhen')}:</strong> {formatResumeConditionSummary(detail.resumeWhen)}</p>
              ) : null}
              {detail.resumeReady !== null ? <p><strong>{t('loopx.tasks.inspector.resumeReady')}:</strong> {detail.resumeReady ? t('loopx.tasks.yes') : t('loopx.tasks.no')}</p> : null}
            </section>
          ) : null}

          {detail.state !== 'done' && (detail.evidence || detail.note || detail.reviewMaterials.length > 0) ? (
            <section className="goal-todo-inspector-section">
              <h5>{t('loopx.tasks.inspector.evidence')}</h5>
              <Evidence task={detail} />
            </section>
          ) : null}

          <details className="goal-protocol-diagnostics" data-testid="todo-protocol-diagnostics">
            <summary>{t('loopx.tasks.inspector.protocolDiagnostics')}</summary>
            <dl>
              <div><dt>{t('loopx.tasks.inspector.taskIdLabel')}</dt><dd><code>{todoId}</code></dd></div>
              {detail.taskClass ? <div><dt>{t('loopx.tasks.inspector.rawClassLabel')}</dt><dd><code>{detail.taskClass}</code></dd></div> : null}
              {detail.resumeWhen ? <div><dt>{t('loopx.tasks.inspector.resumeWhen')}</dt><dd><code>{detail.resumeWhen}</code></dd></div> : null}
              {detail.completionValidationRequired !== null ? (
                <div><dt>{t('loopx.tasks.inspector.validationRequired')}</dt><dd>{detail.completionValidationRequired ? t('loopx.tasks.yes') : t('loopx.tasks.no')}</dd></div>
              ) : null}
              {detail.completionValidationRevision ? (
                <div><dt>{t('loopx.tasks.inspector.validationRevision')}</dt><dd><code>{detail.completionValidationRevision}</code></dd></div>
              ) : null}
              {detail.completionValidationSha256 ? (
                <div><dt>{t('loopx.tasks.inspector.validationSha')}</dt><dd><code>{detail.completionValidationSha256.slice(0, 12)}</code></dd></div>
              ) : null}
              {detail.completionValidationHistory.map((entry, idx) => (
                <div key={idx}>
                  <dt>{t('loopx.tasks.inspector.ruleChange')} <code>{entry.revision ?? t('common.unknown')}</code></dt>
                  {entry.actorAgentId ? <dd>{t('loopx.tasks.inspector.ruleEditedBy', entry.actorAgentId)}</dd> : null}
                  {entry.at ? <dd>{Number.isFinite(Date.parse(entry.at)) ? formatDateTime(entry.at) : entry.at}</dd> : null}
                  {entry.sha256 && entry.sha256 !== detail.completionValidationSha256 ? (
                    <dd><code>{entry.sha256.slice(0, 12)}</code></dd>
                  ) : null}
                </div>
              ))}
            </dl>
          </details>

          {showActions ? (
            <section className="goal-todo-inspector-section goal-todo-inspector-actions"
              ref={node => { if (node) node.inert = transfer?.epoch === selectionEpoch && transfer.busy; }}>
              <h5>{t('loopx.tasks.inspector.actions')}</h5>
              <div className="goal-task-action-row">
                {editContext && !readOnly && !refreshing && detail.role === 'agent' && detail.taskClass === 'advancement_task'
                  && detail.state !== 'done' && detail.archiveState === 'active' && <GoalTodoEdit
                    key={`${token}:${scopeKey}:${selectionEpoch}:${editContext}`} contextId={editContext} token={token} goalId={goalId} detail={detail}
                    draft={editDraft}
                    agentId={defaultTodoActorAgent(detail, availableAgents, hasExplicitRegisteredAgents)}
                    disabled={Boolean(pending || sharedMonitorRun?.busy) || noRegisteredAgents}
                    onSaved={() => { setReloadNonce(n => n + 1); onMutated(); }} />}
                {canRunMonitorNow ? (
                  <button
                    type="button"
                    className="goal-task-btn is-primary"
                    disabled={isRunNowBusy}
                    onClick={() => startAction('run_now')}
                  >
                    {isRunNowBusy ? t('loopx.stewardMonitors.triggering') : t('loopx.monitors.runNow')}
                  </button>
                ) : null}
                {!readOnly && detail.role === 'agent' && detail.state !== 'done' ? (
                  <>
                    {!detail.owner ? <button type="button" className="goal-task-btn" onClick={() => startAction('claim')}>{t('loopx.tasks.action.claim')}</button> : null}
                    <button
                      type="button"
                      className={isOpenMonitor ? 'goal-task-btn' : 'goal-task-btn is-primary'}
                      onClick={() => startAction('complete')}
                    >
                      {t('loopx.tasks.action.complete')}
                    </button>
                    {detail.state === 'open' ? (
                      <>
                        <button type="button" className="goal-task-btn" onClick={() => startAction('block')}>{t('loopx.tasks.action.block')}</button>
                        <button type="button" className="goal-task-btn" onClick={() => startAction('defer')}>{t('loopx.tasks.action.defer')}</button>
                      </>
                    ) : (
                      <button type="button" className="goal-task-btn" onClick={() => startAction('resume')}>{t('loopx.tasks.action.resume')}</button>
                    )}
                  </>
                ) : null}
                {!readOnly && detail.role === 'user' && detail.state !== 'done' ? (
                  isUserGateTask(detail.taskClass) ? (
                    <>
                      <button type="button" className="goal-task-btn is-primary" onClick={() => startAction('resolve', 'approve')}>{t('loopx.tasks.action.approve')}</button>
                      <button type="button" className="goal-task-btn" onClick={() => startAction('resolve', 'reject')}>{t('loopx.tasks.action.reject')}</button>
                      <button type="button" className="goal-task-btn" onClick={() => startAction('resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
                    </>
                  ) : (
                    <>
                      <button type="button" className="goal-task-btn is-primary" onClick={() => startAction('complete')}>{t('loopx.tasks.action.complete')}</button>
                      {detail.state === 'deferred' ? (
                        <button type="button" className="goal-task-btn" onClick={() => startAction('resume')}>{t('loopx.tasks.action.resume')}</button>
                      ) : (
                        <button type="button" className="goal-task-btn" onClick={() => startAction('defer')}>{t('loopx.tasks.action.defer')}</button>
                      )}
                      <button type="button" className="goal-task-btn" onClick={() => startAction('resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
                    </>
                  )
                ) : null}
                {!readOnly && detail.state === 'done' && detail.archiveState === 'active' ? (
                  <button type="button" className="goal-task-btn" onClick={() => startAction('archive')}>{t('loopx.tasks.action.archive')}</button>
                ) : null}
              </div>

              {activeSharedRunError && !pending ? (
                <p className="goal-failure" role="alert" data-monitor-run-error={detail.todoId}>
                  {activeSharedRunError}
                </p>
              ) : null}

              {pending && !(pending.kind === 'run_now' && pending.busy && Boolean(detail.owner)) ? (
                <div className="goal-task-inline-confirm" data-inspector-action={pending.kind} data-inspector-decision={pending.decision ?? undefined}>
                  {(pending.kind === 'claim' || (pending.kind === 'run_now' && !detail.owner) || (detail.role === 'user' && pending.kind !== 'archive')) ? (
                    <label className="goal-task-field">
                      <span>{pending.kind === 'claim' || pending.kind === 'run_now' ? t('loopx.tasks.owner') : t('loopx.tasks.field.actorLabel')}</span>
                      <input
                        type="text"
                        value={pending.agentId}
                        list={`goal-agents-${goalId}`}
                        placeholder={t('loopx.tasks.field.ownerPlaceholder')}
                        onChange={e => setPendingForSession(scopeKey, selectionEpoch, prev => (prev ? { ...prev, agentId: e.target.value, error: null, gate: null } : prev))}
                      />
                      <datalist id={`goal-agents-${goalId}`}>
                        {availableAgents.map(agent => <option key={agent} value={agent} />)}
                      </datalist>
                    </label>
                  ) : null}

                  {pending.kind === 'defer' && detail.role === 'user' ? (
                    <TodoResumeCondition key={scopeKey} value={pending.resumeWhen} disabled={pending.busy}
                      taskIds={knownTaskIds.filter(id => id !== detail.todoId)}
                      onChange={resumeWhen => setPendingForSession(scopeKey, selectionEpoch, prev => (prev ? { ...prev, resumeWhen, error: null, gate: null } : prev))} />
                  ) : pending.kind === 'defer' ? (
                    <label className="goal-task-field">
                      <span>{t('loopx.tasks.field.resumeWhen')}</span>
                      <input
                        type="text"
                        value={pending.resumeWhen}
                        list={`goal-deps-${goalId}`}
                        placeholder={t('loopx.tasks.field.resumeWhenPlaceholder')}
                        onChange={e => setPendingForSession(scopeKey, selectionEpoch, prev => (prev ? { ...prev, resumeWhen: e.target.value, error: null, gate: null } : prev))}
                      />
                      <datalist id={`goal-deps-${goalId}`}>
                        {knownTaskIds.filter(id => id !== detail.todoId).map(id => <option key={id} value={`todo_done:${id}`} />)}
                      </datalist>
                    </label>
                  ) : null}

                  {(pending.kind === 'block' || pending.kind === 'complete' || pending.kind === 'resume' || pending.kind === 'defer' || pending.kind === 'resolve') ? (
                    <label className="goal-task-field">
                      <span>{pending.kind === 'block' ? t('loopx.tasks.field.blockReason') : t('loopx.tasks.field.noteOptional')}</span>
                      <input
                        type="text"
                        value={pending.note}
                        placeholder={pending.kind === 'block' ? t('loopx.tasks.field.blockReasonPlaceholder') : t('loopx.tasks.field.notePlaceholder')}
                        onChange={e => setPendingForSession(scopeKey, selectionEpoch, prev => (prev ? { ...prev, note: e.target.value, error: null, gate: null } : prev))}
                      />
                    </label>
                  ) : null}

                  {changed ? <p role="alert" className="goal-failure">{t('loopx.tasks.mutation.stale')}</p> : pending.gate ? (
                    <div role="alert" className="goal-task-gate" data-gate-kind={pending.gate.kind ?? 'protected_action'}>
                      {pending.gate.kind === 'monitor_carrier_busy' ? (
                        <>
                          <p><strong>{t('loopx.stewardMonitors.carrierBusy')}</strong></p>
                          {pending.gate.summary ? <p className="goal-task-gate-next">{pending.gate.summary}</p> : null}
                        </>
                      ) : (
                        <>
                          {pending.gate.summary ? <p><strong>{pending.gate.summary}</strong></p> : null}
                          {pending.gate.nextAction ? <p className="goal-task-gate-next">{pending.gate.nextAction}</p> : null}
                        </>
                      )}
                    </div>
                  ) : pending.error ? <p role="alert" className="goal-failure">{pending.error}</p> : null}

                  <div className="goal-task-action-row">
                    <button
                      type="button"
                      className="goal-task-btn is-primary"
                      disabled={refreshing || !!changed || pending.busy || (pending.kind === 'run_now' && Boolean(sharedMonitorRun?.busy))}
                      onClick={() => void submitAction(pending)}
                    >
                      {pending.busy || (pending.kind === 'run_now' && Boolean(sharedMonitorRun?.busy))
                        ? t('common.loading')
                        : (pending.kind === 'run_now' ? t('loopx.monitors.runNow') : t('loopx.tasks.preview.confirm'))}
                    </button>
                    <button type="button" className="goal-task-btn" disabled={pending.busy} onClick={() => setPendingForSession(scopeKey, selectionEpoch, null)}>
                      {t('common.cancel')}
                    </button>
                  </div>
                </div>
              ) : null}
            </section>
          ) : null}
        </div>
      ) : null}
    </aside>
  );
}
