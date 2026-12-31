import { useEffect, useMemo, useRef, useState } from 'react';
import type {
  AgentInfo,
  Api,
  StewardSupervisionGrant,
  StewardSurfaceItem,
  StewardTaskRecord,
  StewardTaskReviewRecord,
  Thread,
} from '../api';
import { useMinWidth } from '../hooks';
import { formatDateTime, t } from '../i18n';
import { fetchGoalDetail, type LoopxGoalDetail } from '../loopx/goal-detail';
import { goalConversation } from '../loopx/goal-navigation';
import type { LoopxAttention, LoopxGoal } from '../loopx/status';
import {
  cleanReadableSummary,
  cleanReviewingSummary,
  formatScopeFolderTail,
  isTaskSupervisable,
  matchesReviewTurn,
  redactRawPathsInText,
} from '../loopx/supervision';
import { formatSupervisionActionsLocalized } from '../loopx/steward-board';
import {
  applyTodoMutation,
  fetchGoalTodoDetail,
  previewTodoMutation,
  type TodoDetail,
} from '../loopx/tasks';
import { EFFORT_LABELS } from '../permissions';
import type { EntityTarget } from './EntityMarkdown';
import { taskPermissionLabel, taskWorkspaceName } from './LoopInlineTaskCards';
import { AgentMark, IconBack, IconCheck, IconClose, IconExternal } from './icons';

export interface EntityDetailDrawerProps {
  target: EntityTarget;
  api: Api;
  token: string | undefined;
  activeGoalId?: string | null;
  agents: readonly AgentInfo[];
  threads: readonly Thread[];
  tasks: readonly StewardTaskRecord[];
  goals: readonly LoopxGoal[];
  attention: readonly LoopxAttention[];
  /** Optional StewardSurfaceItem fallback when opened from StewardBoard. */
  surfaceItem?: StewardSurfaceItem | null;
  /** Whether global steward supervision is currently enabled (for status hint). */
  supervisionEnabled?: boolean;
  /** Optional back button label (e.g. "Back to Steward Board") when opened from StewardBoard. */
  backLabel?: string;
  /** Expand to full width/height on narrow screens (<= 899px) when opened from StewardBoard. */
  fullScreenOnMobile?: boolean;
  onClose: () => void;
  onOpenThread: (threadId: string) => void;
  onOpenGoal?: (goalId: string) => void;
  onChanged?: () => void;
}

function formatWhen(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  return formatDateTime(iso);
}

type TaskStatusKey =
  | 'waiting'
  | 'dispatch_unconfirmed'
  | 'running'
  | 'queued_workspace'
  | 'reviewing'
  | 'idle'
  | 'failed'
  | 'cancelled'
  | 'user_intervened'
  | 'completed';

function taskStatusKey(task: StewardTaskRecord, isReviewing: boolean): TaskStatusKey {
  if (task.status === 'awaiting_approval') return 'waiting';
  if (task.status === 'idle' && isReviewing) return 'reviewing';
  return task.status;
}

export function EntityDetailDrawer({
  target,
  api,
  token,
  activeGoalId,
  agents,
  threads,
  tasks,
  goals,
  attention,
  surfaceItem = null,
  supervisionEnabled,
  backLabel,
  fullScreenOnMobile = false,
  onClose,
  onOpenThread,
  onOpenGoal,
  onChanged,
}: EntityDetailDrawerProps) {
  const desktop = useMinWidth(900);
  const panelRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  const [reloadNonce, setReloadNonce] = useState(0);
  const [actionBusy, setActionBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  // Task state
  const localTask = useMemo(
    () => (target.kind === 'task' ? tasks.find((item) => item.id === target.id) ?? null : null),
    [target, tasks],
  );
  const [fetchedTask, setFetchedTask] = useState<StewardTaskRecord | null>(null);
  const [taskLoading, setTaskLoading] = useState(false);
  const [taskError, setTaskError] = useState<string | null>(null);
  const [taskMissing, setTaskMissing] = useState(false);

  // Task verification review evidence (GET /api/steward/tasks/:id/reviews?limit=1)
  const [loadedReview, setReviewRecord] = useState<StewardTaskReviewRecord | null>(null);
  const [reviewLoading, setReviewLoading] = useState(false);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [reviewLoaded, setReviewLoaded] = useState(false);

  // Task supervision grant readback & mutation state
  const [fetchedGrant, setFetchedGrant] = useState<StewardSupervisionGrant | null | undefined>(undefined);
  const [supervisionBusy, setSupervisionBusy] = useState(false);
  const [supervisionError, setSupervisionError] = useState<string | null>(null);
  const [supervisionNotice, setSupervisionNotice] = useState<string | null>(null);

  // Todo state
  const resolvedTodoGoalId = target.kind === 'todo' ? (target.goalId ?? activeGoalId ?? null) : null;
  const [todoDetail, setTodoDetail] = useState<TodoDetail | null>(null);
  const [todoLoading, setTodoLoading] = useState(false);
  const [todoError, setTodoError] = useState<string | null>(null);

  // Goal state
  const cachedGoal = useMemo(
    () => (target.kind === 'goal' ? goals.find((g) => g.goalId === target.id) ?? null : null),
    [target, goals],
  );
  const cachedAttention = useMemo(
    () => (target.kind === 'goal' ? attention.find((a) => a.goalId === target.id) ?? null : null),
    [target, attention],
  );
  const [goalDetail, setGoalDetail] = useState<LoopxGoalDetail | null>(null);
  const [goalLoading, setGoalLoading] = useState(false);
  const [goalError, setGoalError] = useState<string | null>(null);

  useEffect(() => {
    setActionBusy(false);
    setActionError(null);
    setActionNotice(null);
    setSupervisionBusy(false);
    setSupervisionError(null);
    setSupervisionNotice(null);
    setFetchedGrant(undefined);
    setReviewRecord(null);
    setReviewError(null);
    setReviewLoaded(false);
  }, [target.kind, target.id]);

  // Escape closes drawer without disturbing conversation scroll.
  useEffect(() => {
    panelRef.current?.focus({ preventScroll: true });
    if (typeof window === 'undefined') return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !e.isComposing) {
        e.preventDefault();
        e.stopPropagation();
        onCloseRef.current();
      }
    };
    window.addEventListener('keydown', onKeyDown, true);
    return () => window.removeEventListener('keydown', onKeyDown, true);
  }, []);

  // Load task when not in local loop cache.
  useEffect(() => {
    if (target.kind !== 'task') return;
    if (localTask) {
      setFetchedTask(null);
      setTaskLoading(false);
      setTaskError(null);
      setTaskMissing(false);
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    setTaskLoading(true);
    setTaskError(null);
    setTaskMissing(false);
    api
      .stewardTasks({ limit: 100 }, ctrl.signal)
      .then((res) => {
        if (!alive) return;
        const found = res.tasks.find((item) => item.id === target.id) ?? null;
        setFetchedTask(found);
        setTaskMissing(!found);
        setTaskLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setTaskError(err instanceof Error ? err.message : String(err));
        setTaskLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [api, localTask, target.kind, target.id, reloadNonce]);

  // Load canonical todo detail via LoopX typed owner.
  useEffect(() => {
    if (target.kind !== 'todo') return;
    if (!resolvedTodoGoalId) {
      setTodoDetail(null);
      setTodoLoading(false);
      setTodoError(t('entity.drawer.missingGoalContext'));
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    setTodoLoading(true);
    setTodoError(null);
    fetchGoalTodoDetail(token, resolvedTodoGoalId, target.id, { signal: ctrl.signal })
      .then((data) => {
        if (!alive) return;
        setTodoDetail(data);
        setTodoLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setTodoDetail(null);
        setTodoError(err instanceof Error ? err.message : String(err));
        setTodoLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [token, resolvedTodoGoalId, target.kind, target.id, reloadNonce]);

  // Load canonical goal detail via LoopX typed owner.
  useEffect(() => {
    if (target.kind !== 'goal') return;
    let alive = true;
    const ctrl = new AbortController();
    setGoalLoading(true);
    setGoalError(null);
    fetchGoalDetail(token, target.id, { signal: ctrl.signal })
      .then((data) => {
        if (!alive) return;
        setGoalDetail(data);
        setGoalLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setGoalDetail(null);
        setGoalError(err instanceof Error ? err.message : String(err));
        setGoalLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [token, target.kind, target.id, reloadNonce]);

  const task = target.kind === 'task' ? (localTask ?? fetchedTask) : null;
  const surfaceRow =
    target.kind === 'task' && surfaceItem && (surfaceItem.taskId === target.id || surfaceItem.id === target.id)
      ? surfaceItem
      : null;
  const matchedSurfaceItem = task && surfaceRow?.status === 'steward_reviewing' &&
    !matchesReviewTurn(surfaceRow, task) ? null : surfaceRow;
  const isTaskReviewing = Boolean(
    matchedSurfaceItem?.status === 'steward_reviewing' && matchedSurfaceItem.taskId === target.id &&
      matchedSurfaceItem.threadId && matchedSurfaceItem.turnId && (!task || task.status === 'idle'),
  );
  const expectedLastTurnId = task ? task.lastTurnId : matchedSurfaceItem?.turnId;
  const reviewRecord = loadedReview?.taskId === target.id &&
    (expectedLastTurnId === undefined || loadedReview.turnId === expectedLastTurnId) ? loadedReview : null;
  const shouldLoadReviews = Boolean(
    target.kind === 'task' &&
      !api.demo &&
      typeof api.stewardTaskReviews === 'function' &&
      (isTaskReviewing || task?.status === 'idle' || task?.status === 'completed'),
  );

  // Load latest verification review evidence for pending-review or settled tasks.
  useEffect(() => {
    if (!shouldLoadReviews) {
      setReviewLoading(false);
      return;
    }
    let alive = true;
    const ctrl = new AbortController();
    setReviewLoading(true);
    setReviewError(null);
    api
      .stewardTaskReviews(target.id, 1, ctrl.signal)
      .then((res) => {
        if (!alive) return;
        setReviewRecord(res.reviews[0] ?? null);
        setReviewLoaded(true);
        setReviewLoading(false);
      })
      .catch((err) => {
        if (!alive || ctrl.signal.aborted) return;
        setReviewRecord(null);
        setReviewError(err instanceof Error ? err.message : String(err));
        setReviewLoaded(true);
        setReviewLoading(false);
      });
    return () => {
      alive = false;
      ctrl.abort();
    };
  }, [api, shouldLoadReviews, target.id, expectedLastTurnId, reloadNonce]);

  // Load per-task supervision grant so the collapsed work-details section always shows current truth.
  useEffect(() => {
    if (
      target.kind !== 'task' ||
      api.demo ||
      typeof api.stewardSupervisionGrants !== 'function'
    ) {
      return;
    }
    let alive = true;
    api
      .stewardSupervisionGrants(false, target.id)
      .then((res) => {
        if (!alive) return;
        const found = res.grants.find((g) => g.taskId === target.id) ?? null;
        setFetchedGrant(found);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [api, target.kind, target.id, reloadNonce]);

  const runAction = async (fn: () => Promise<void>, successMessage: string) => {
    if (actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await fn();
      setActionNotice(successMessage);
      setReloadNonce((n) => n + 1);
      onChanged?.();
    } catch (err) {
      setActionError(err instanceof Error ? err.message : String(err));
    } finally {
      setActionBusy(false);
    }
  };

  const kindLabel =
    target.kind === 'task'
      ? t('entity.kind.task')
      : target.kind === 'todo'
        ? t('entity.kind.todo')
        : t('entity.kind.goal');

  const headerTitle =
    target.kind === 'task'
      ? redactRawPathsInText(task?.title ?? matchedSurfaceItem?.title ?? target.id)
      : target.kind === 'todo'
        ? (todoDetail?.title ?? target.id)
        : (goalDetail?.title ?? cachedGoal?.title ?? target.id);

  const renderTaskBody = () => {
    if (taskLoading && !matchedSurfaceItem) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (taskError && !matchedSurfaceItem) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{taskError}</p>
          <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      );
    }
    if ((!task || taskMissing) && !matchedSurfaceItem) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const effectiveTaskId = task?.id ?? matchedSurfaceItem?.taskId ?? target.id;
    const effectiveThreadId = task?.threadId ?? matchedSurfaceItem?.threadId ?? null;
    const effectiveRawCwd = task?.resolvedCwd || task?.sourceCwd || matchedSurfaceItem?.cwd || '';
    const workspaceShort =
      formatScopeFolderTail(effectiveRawCwd) ||
      (task ? taskWorkspaceName(task) : null) ||
      '';
    const agentInfo = task ? agents.find((a) => a.id === task.agent) : undefined;
    const permLabel = task ? taskPermissionLabel(task) : null;
    const effortLabel = task?.effort ? (EFFORT_LABELS[task.effort] ?? task.effort) : null;
    const statusKey: TaskStatusKey = task
      ? taskStatusKey(task, isTaskReviewing)
      : isTaskReviewing
        ? 'reviewing'
        : 'running';
    const result = cleanReviewingSummary(task?.resultSummary ?? matchedSurfaceItem?.summary);
    const errorMsg = task ? (cleanReadableSummary(task.errorMessage) || task.errorMessage) : null;
    const summary = result === errorMsg ? null : result;
    const canReview = isTaskReviewing && !api.demo && typeof api.stewardReviewTask === 'function';
    const canInterrupt = Boolean(task?.status === 'running' && effectiveThreadId && !api.demo);
    const isReadOnlySurface = !canReview && !canInterrupt;
    const doneWhenItems = task?.doneWhen ?? [];

    const effectiveGrant: StewardSupervisionGrant | null =
      fetchedGrant !== undefined ? fetchedGrant : (matchedSurfaceItem?.supervisionGrant ?? null);
    const activeGrant = effectiveGrant && effectiveGrant.revokedAt === null ? effectiveGrant : null;
    const taskAllowsGrant = task ? isTaskSupervisable(task) : true;
    const canGrantSupervision = Boolean(
      !api.demo && supervisionEnabled === true && !activeGrant && taskAllowsGrant && typeof api.stewardGrantTaskSupervision === 'function',
    );
    const canRevokeSupervision = Boolean(
      !api.demo && activeGrant && typeof api.stewardRevokeTaskSupervision === 'function',
    );
    const grantScopeShort = formatScopeFolderTail(activeGrant?.scopeCwd || effectiveRawCwd) || workspaceShort;

    const runSupervisionMutation = async (fn: () => Promise<unknown>) => {
      if (supervisionBusy) return;
      setSupervisionBusy(true);
      setSupervisionError(null);
      setSupervisionNotice(null);
      try {
        await fn();
        setSupervisionNotice(t('entity.drawer.supervisionUpdated'));
        setReloadNonce((n) => n + 1);
        onChanged?.();
      } catch (err) {
        setSupervisionError(err instanceof Error ? err.message : String(err));
      } finally {
        setSupervisionBusy(false);
      }
    };

    const closeout = reviewRecord?.closeout ?? null;
    const reviewFindings = reviewRecord?.findings ?? [];
    const gitEvidenceText = reviewRecord?.gitEvidence
      ? redactRawPathsInText(reviewRecord.gitEvidence.trim())
      : null;
    const showEvidenceBlock = Boolean(
      isTaskReviewing || reviewLoading || reviewError || reviewRecord || doneWhenItems.length > 0,
    );

    return (
      <>
        <div className="entity-drawer-badges">
          <span className={`entity-drawer-pill is-${statusKey}`}>
            {t(`mainConv.dock.status.${statusKey}`)}
          </span>
          {(task?.createdAt || matchedSurfaceItem?.updatedAt) && (
            <span className="entity-drawer-time">
              {formatWhen(task?.createdAt ?? matchedSurfaceItem?.updatedAt) ??
                (task?.createdAt ?? matchedSurfaceItem?.updatedAt)}
            </span>
          )}
          {isReadOnlySurface && (
            <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
          )}
        </div>

        {task?.objective && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{redactRawPathsInText(task.objective)}</p>
          </section>
        )}

        {showEvidenceBlock && (
          <section
            className="entity-drawer-section entity-drawer-evidence"
            data-testid="entity-drawer-review-evidence"
          >
            <h3>{t('entity.drawer.reviewSection')}</h3>

            {doneWhenItems.length > 0 && (
              <div className="entity-drawer-subblock" data-testid="entity-drawer-done-when">
                <h4>{t('entity.drawer.doneWhen')}</h4>
                <ul className="entity-drawer-list">
                  {doneWhenItems.map((item, idx) => (
                    <li key={idx}>{redactRawPathsInText(item)}</li>
                  ))}
                </ul>
              </div>
            )}

            {reviewLoading ? (
              <p className="entity-drawer-status is-inline" role="status">
                {t('entity.drawer.reviewLoading')}
              </p>
            ) : null}

            {reviewError ? (
              <div className="entity-drawer-evidence-warn" role="status">
                <p>{t('entity.drawer.reviewLoadFailed')}</p>
                <button
                  type="button"
                  className="ghost"
                  onClick={() => setReloadNonce((n) => n + 1)}
                >
                  {t('common.retry')}
                </button>
              </div>
            ) : null}

            {closeout ? (
              <div className="entity-drawer-closeout" data-testid="entity-drawer-closeout">
                <div className="entity-drawer-closeout-head">
                  <h4>{t('entity.drawer.closeoutHeading')}</h4>
                  <span className="entity-drawer-chip">{t('entity.drawer.closeoutSelfReportTag')}</span>
                </div>
                {closeout.did.length > 0 && (
                  <div className="entity-drawer-closeout-group">
                    <span className="entity-drawer-closeout-label">{t('entity.drawer.closeoutDid')}</span>
                    <ul className="entity-drawer-list">
                      {closeout.did.map((line, idx) => (
                        <li key={idx}>{redactRawPathsInText(line)}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {closeout.verified && (
                  <p className="entity-drawer-prose">
                    <strong>{t('entity.drawer.closeoutVerified')}</strong>: {redactRawPathsInText(closeout.verified)}
                  </p>
                )}
                {closeout.missing && (
                  <p className="entity-drawer-prose is-warn">
                    <strong>{t('entity.drawer.closeoutMissing')}</strong>: {redactRawPathsInText(closeout.missing)}
                  </p>
                )}
                {closeout.waiting && (
                  <p className="entity-drawer-prose">
                    <strong>{t('entity.drawer.closeoutWaiting')}</strong>: {redactRawPathsInText(closeout.waiting)}
                  </p>
                )}
                {closeout.artifacts.length > 0 && (
                  <div className="entity-drawer-closeout-group">
                    <span className="entity-drawer-closeout-label">{t('entity.drawer.closeoutArtifacts')}</span>
                    <ul className="entity-drawer-list">
                      {closeout.artifacts.map((art, idx) => (
                        <li key={idx}>
                          {art.kind ? `${art.kind}: ` : ''}
                          {redactRawPathsInText(art.ref)}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : !reviewLoading && reviewLoaded && !reviewError && !reviewRecord && isTaskReviewing ? (
              <p className="entity-drawer-evidence-note">{t('entity.drawer.reviewNoRecord')}</p>
            ) : null}

            {reviewFindings.length > 0 && (
              <div className="entity-drawer-subblock" data-testid="entity-drawer-findings">
                <h4>{t('entity.drawer.reviewFindings')}</h4>
                <ul className="entity-drawer-findings-list">
                  {reviewFindings.map((finding, idx) => (
                    <li key={idx} className={`entity-drawer-finding is-${finding.severity}`}>
                      <span className={`entity-drawer-finding-tag is-${finding.severity}`}>
                        {finding.severity === 'blocking'
                          ? t('entity.drawer.findingBlocking')
                          : t('entity.drawer.findingAdvisory')}
                      </span>
                      <span className="entity-drawer-finding-body">
                        <strong>{redactRawPathsInText(finding.criterion)}</strong>
                        {finding.detail ? ` — ${redactRawPathsInText(finding.detail)}` : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {gitEvidenceText && (
              <div className="entity-drawer-subblock" data-testid="entity-drawer-git-evidence">
                <h4>{t('entity.drawer.gitEvidence')}</h4>
                <pre className="entity-drawer-code">{gitEvidenceText}</pre>
              </div>
            )}

            {summary && !closeout && (
              <div className="entity-drawer-subblock">
                <h4>{t('entity.drawer.summary')}</h4>
                <p className="entity-drawer-prose">{summary}</p>
              </div>
            )}

            {canReview && (
              <div className="entity-drawer-review-actions" data-testid="entity-drawer-review-actions">
                <button
                  type="button"
                  className="primary entity-drawer-primary"
                  data-testid="entity-drawer-accept"
                  disabled={actionBusy}
                  onClick={() =>
                    void runAction(
                      async () => {
                        await api.stewardReviewTask(effectiveTaskId, { expectedLastTurnId, action: 'accept' });
                      },
                      t('entity.drawer.reviewAccepted'),
                    )
                  }
                >
                  <IconCheck size={14} />
                  <span>{t('mainConv.dock.acceptReview')}</span>
                </button>
                <button
                  type="button"
                  className="ghost"
                  data-testid="entity-drawer-rework"
                  disabled={actionBusy}
                  onClick={() =>
                    void runAction(
                      async () => {
                        await api.stewardReviewTask(effectiveTaskId, { expectedLastTurnId, action: 'rework' });
                      },
                      t('entity.drawer.reviewReworkRequested'),
                    )
                  }
                >
                  {t('mainConv.dock.reworkReview')}
                </button>
              </div>
            )}
          </section>
        )}

        {summary && !showEvidenceBlock && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.summary')}</h3>
            <p className="entity-drawer-prose">{summary}</p>
          </section>
        )}

        {errorMsg && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.failureReason')}</h3>
            <p className="entity-drawer-prose is-error" role="alert">
              {redactRawPathsInText(errorMsg)}
            </p>
          </section>
        )}

        {actionNotice && <p className="entity-drawer-notice" role="status">{actionNotice}</p>}
        {actionError && <p className="entity-drawer-action-error" role="alert">{actionError}</p>}

        <details className="entity-drawer-details" data-testid="entity-drawer-work-details">
          <summary className="entity-drawer-details-summary">
            {t('entity.drawer.workDetails')}
          </summary>
          <div className="entity-drawer-details-body">
            <dl className="entity-drawer-meta">
              {task && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.agent')}</dt>
                  <dd className="entity-drawer-agent">
                    {agentInfo?.icon && <AgentMark path={agentInfo.icon} size={13} />}
                    <span>{agentInfo?.label ?? task.agent}</span>
                  </dd>
                </div>
              )}
              {task?.model && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.model')}</dt>
                  <dd>{task.model}</dd>
                </div>
              )}
              {effortLabel && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.effort')}</dt>
                  <dd>{effortLabel}</dd>
                </div>
              )}
              {permLabel && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.permission')}</dt>
                  <dd>{permLabel}</dd>
                </div>
              )}
              {workspaceShort && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.workspace')}</dt>
                  <dd title={effectiveRawCwd || undefined}>
                    {workspaceShort}
                    {task?.workspaceResolved?.worktree?.branch
                      ? ` (${task.workspaceResolved.worktree.branch})`
                      : ''}
                  </dd>
                </div>
              )}
              {task?.settledAt && (
                <div className="entity-drawer-meta-row">
                  <dt>{t('entity.drawer.settledAt')}</dt>
                  <dd>{formatWhen(task.settledAt)}</dd>
                </div>
              )}
            </dl>

            {(canGrantSupervision || activeGrant || supervisionNotice || supervisionError) && (
              <div className="entity-drawer-supervision" data-testid="entity-drawer-supervision">
                <div className="entity-drawer-supervision-head">
                  <span className="entity-drawer-supervision-title">
                    {t('entity.drawer.supervisionHeading')}
                  </span>
                </div>
                <p className="entity-drawer-supervision-status">
                  {activeGrant
                    ? t(
                        'loopx.stewardSupervision.granted',
                        formatSupervisionActionsLocalized(activeGrant.actions),
                        grantScopeShort,
                      )
                    : effectiveGrant?.revokedAt
                      ? t('loopx.stewardSupervision.revoked', grantScopeShort)
                      : t('loopx.stewardSupervision.notGranted', grantScopeShort)}
                  {supervisionEnabled === false ? ` · ${t('loopx.stewardSupervision.globalOff')}` : ''}
                </p>
                <div className="entity-drawer-supervision-actions">
                  {canRevokeSupervision && (
                    <button
                      type="button"
                      className="ghost"
                      data-supervision-action="revoke"
                      disabled={supervisionBusy}
                      onClick={() =>
                        void runSupervisionMutation(async () => {
                          await api.stewardRevokeTaskSupervision(effectiveTaskId);
                          setFetchedGrant(null);
                        })
                      }
                    >
                      {supervisionBusy ? t('common.loading') : t('loopx.stewardSupervision.revoke')}
                    </button>
                  )}
                  {canGrantSupervision && (
                    <button
                      type="button"
                      className="ghost"
                      data-supervision-action="grant"
                      disabled={supervisionBusy}
                      onClick={() =>
                        void runSupervisionMutation(async () => {
                          const granted = await api.stewardGrantTaskSupervision(effectiveTaskId, { scopeCwd: effectiveRawCwd || undefined });
                          setFetchedGrant(granted);
                        })
                      }
                    >
                      {supervisionBusy ? t('common.loading') : t('loopx.stewardSupervision.grant')}
                    </button>
                  )}
                </div>
                {supervisionNotice && (
                  <p className="entity-drawer-notice" role="status">
                    {supervisionNotice}
                  </p>
                )}
                {supervisionError && (
                  <p className="entity-drawer-action-error" role="alert">
                    {supervisionError}
                  </p>
                )}
              </div>
            )}
          </div>
        </details>

        <footer className="entity-drawer-footer">
          {effectiveThreadId && (
            <button
              type="button"
              className={canReview ? 'ghost entity-drawer-primary' : 'primary entity-drawer-primary'}
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(effectiveThreadId);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {canInterrupt && effectiveThreadId && (
            <button
              type="button"
              className="ghost is-danger"
              disabled={actionBusy}
              onClick={() =>
                void runAction(
                  async () => {
                    await api.stewardInterruptAgent(effectiveThreadId);
                  },
                  t('entity.drawer.actionDone'),
                )
              }
            >
              {t('entity.drawer.interruptTask')}
            </button>
          )}
        </footer>
      </>
    );
  };

  const renderTodoBody = () => {
    if (todoLoading) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (todoError) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{todoError}</p>
          {resolvedTodoGoalId && (
            <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
              {t('common.retry')}
            </button>
          )}
        </div>
      );
    }
    if (!todoDetail) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const boundThread = goalConversation(todoDetail.goalId, [...threads]);
    const canToggleDone = Boolean(token) && !api.demo && todoDetail.archiveState === 'active';
    const nextKind = todoDetail.state === 'done' ? 'resume' : 'complete';

    return (
      <>
        <div className="entity-drawer-badges">
          <span className={`entity-drawer-pill is-${todoDetail.state}`}>{todoDetail.status}</span>
          {todoDetail.priority && <span className="entity-drawer-chip">{todoDetail.priority}</span>}
          {todoDetail.updatedAt && (
            <span className="entity-drawer-time">{formatWhen(todoDetail.updatedAt) ?? todoDetail.updatedAt}</span>
          )}
          {!canToggleDone && (
            <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
          )}
        </div>

        <dl className="entity-drawer-meta">
          <div className="entity-drawer-meta-row">
            <dt>{t('entity.drawer.role')}</dt>
            <dd>{todoDetail.role}</dd>
          </div>
          {(todoDetail.owner || todoDetail.boundAgent) && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.owner')}</dt>
              <dd>{todoDetail.owner ?? todoDetail.boundAgent}</dd>
            </div>
          )}
          {todoDetail.completedAt && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.settledAt')}</dt>
              <dd>{formatWhen(todoDetail.completedAt)}</dd>
            </div>
          )}
        </dl>

        {todoDetail.text && todoDetail.text !== todoDetail.title && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{todoDetail.text}</p>
          </section>
        )}

        {todoDetail.blockedReason && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.blockedReason')}</h3>
            <p className="entity-drawer-prose is-warn">{todoDetail.blockedReason}</p>
          </section>
        )}

        {todoDetail.note && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.note')}</h3>
            <p className="entity-drawer-prose">{todoDetail.note}</p>
          </section>
        )}

        {todoDetail.evidence && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.evidence')}</h3>
            <p className="entity-drawer-prose">{todoDetail.evidence}</p>
          </section>
        )}

        {actionNotice && <p className="entity-drawer-notice" role="status">{actionNotice}</p>}
        {actionError && <p className="entity-drawer-action-error" role="alert">{actionError}</p>}

        <footer className="entity-drawer-footer">
          {boundThread && (
            <button
              type="button"
              className="primary entity-drawer-primary"
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(boundThread.id);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {onOpenGoal && (
            <button
              type="button"
              className="ghost"
              onClick={() => {
                onClose();
                onOpenGoal(todoDetail.goalId);
              }}
            >
              {t('entity.drawer.openGoal')}
            </button>
          )}
          {canToggleDone && (
            <button
              type="button"
              className="ghost"
              disabled={actionBusy}
              onClick={() =>
                void runAction(
                  async () => {
                    const proposal = await previewTodoMutation(token, {
                      goalId: todoDetail.goalId,
                      todoId: todoDetail.todoId,
                      role: todoDetail.role,
                      kind: nextKind,
                      summary: `Update todo ${todoDetail.todoId}: ${nextKind}`,
                    });
                    if (proposal.error) throw new Error(proposal.error);
                    await applyTodoMutation(token, proposal.proposalId);
                  },
                  t('entity.drawer.actionDone'),
                )
              }
            >
              {nextKind === 'complete' ? t('entity.drawer.markDone') : t('entity.drawer.reopenTodo')}
            </button>
          )}
        </footer>
      </>
    );
  };

  const renderGoalBody = () => {
    if (goalLoading && !cachedGoal) {
      return <p className="entity-drawer-status" role="status">{t('common.loading')}</p>;
    }
    if (goalError && !cachedGoal && !goalDetail) {
      return (
        <div className="entity-drawer-error" role="alert">
          <p>{goalError}</p>
          <button type="button" className="ghost" onClick={() => setReloadNonce((n) => n + 1)}>
            {t('common.retry')}
          </button>
        </div>
      );
    }
    if (!cachedGoal && !goalDetail) {
      return <p className="entity-drawer-empty">{t('entity.drawer.notFound')}</p>;
    }

    const boundThread = goalConversation(target.id, [...threads]);
    const statusText = goalDetail?.status ?? cachedGoal?.status ?? cachedGoal?.activationState ?? '';
    const updatedAt = cachedGoal?.updatedAt ?? null;
    const objective = cachedGoal?.objective ?? null;
    const nextAction = goalDetail?.recommendedAction ?? cachedAttention?.recommendedAction ?? cachedAttention?.nextAction ?? null;
    const userCounts = goalDetail?.userTodos ?? cachedAttention?.userTodos ?? null;
    const agentCounts = goalDetail?.agentTodos ?? cachedAttention?.agentTodos ?? null;
    const goalAgents = cachedGoal?.agents ?? [];

    return (
      <>
        <div className="entity-drawer-badges">
          {statusText && <span className="entity-drawer-pill is-running">{statusText}</span>}
          {updatedAt && <span className="entity-drawer-time">{formatWhen(updatedAt) ?? updatedAt}</span>}
          <span className="entity-drawer-readonly">{t('entity.drawer.readOnly')}</span>
        </div>

        <dl className="entity-drawer-meta">
          {goalAgents.length > 0 && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.agent')}</dt>
              <dd>{goalAgents.join(', ')}</dd>
            </div>
          )}
          {userCounts && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.userTodos')}</dt>
              <dd>{t('entity.drawer.todoCountSummary', userCounts.open, userCounts.done)}</dd>
            </div>
          )}
          {agentCounts && (
            <div className="entity-drawer-meta-row">
              <dt>{t('entity.drawer.agentTodos')}</dt>
              <dd>{t('entity.drawer.todoCountSummary', agentCounts.open, agentCounts.done)}</dd>
            </div>
          )}
        </dl>

        {objective && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.objective')}</h3>
            <p className="entity-drawer-prose">{objective}</p>
          </section>
        )}

        {nextAction && (
          <section className="entity-drawer-section">
            <h3>{t('entity.drawer.summary')}</h3>
            <p className="entity-drawer-prose">{nextAction}</p>
          </section>
        )}

        {goalError && (
          <p className="entity-drawer-action-error" role="status">{goalError}</p>
        )}

        <footer className="entity-drawer-footer">
          {boundThread && (
            <button
              type="button"
              className="primary entity-drawer-primary"
              data-testid="entity-drawer-open-thread"
              onClick={() => {
                onClose();
                onOpenThread(boundThread.id);
              }}
            >
              <span>{t('entity.drawer.openThread')}</span>
              <IconExternal size={13} />
            </button>
          )}
          {onOpenGoal && (
            <button
              type="button"
              className={boundThread ? 'ghost' : 'primary entity-drawer-primary'}
              data-testid="entity-drawer-open-goal"
              onClick={() => {
                onClose();
                onOpenGoal(target.id);
              }}
            >
              <span>{t('entity.drawer.openGoal')}</span>
              <IconExternal size={13} />
            </button>
          )}
        </footer>
      </>
    );
  };

  const isFullMobile = !desktop && fullScreenOnMobile;
  const drawerNode = (
    <aside
      ref={panelRef}
      tabIndex={-1}
      role="dialog"
      aria-modal={!desktop}
      aria-label={`${kindLabel}: ${headerTitle}`}
      className={`entity-drawer${desktop ? ' is-desktop' : isFullMobile ? ' is-sheet is-fullscreen' : ' is-sheet'}`}
      data-testid="entity-detail-drawer"
      data-entity-kind={target.kind}
      data-entity-id={target.id}
      onClick={(e) => e.stopPropagation()}
    >
      {!desktop && !isFullMobile && <div className="entity-drawer-handle" aria-hidden="true" />}
      {backLabel && (
        <div className="entity-drawer-backbar">
          <button
            type="button"
            className="entity-drawer-back-btn"
            data-testid="entity-drawer-back"
            onClick={onClose}
          >
            <IconBack size={15} />
            <span>{backLabel}</span>
          </button>
        </div>
      )}
      <header className="entity-drawer-head">
        <div className="entity-drawer-heading">
          <span className="entity-drawer-kind">{kindLabel}</span>
          <h2 className="entity-drawer-title" title={headerTitle}>{headerTitle}</h2>
        </div>
        <button
          type="button"
          className="icon-btn entity-drawer-close"
          data-testid="entity-drawer-close"
          aria-label={t('common.close')}
          title={t('common.close')}
          onClick={onClose}
        >
          <IconClose size={15} />
        </button>
      </header>
      <div className="entity-drawer-body">
        {target.kind === 'task'
          ? renderTaskBody()
          : target.kind === 'todo'
            ? renderTodoBody()
            : renderGoalBody()}
      </div>
    </aside>
  );

  if (desktop || isFullMobile) return drawerNode;
  return (
    <div
      className="entity-drawer-scrim"
      data-testid="entity-detail-scrim"
      onClick={onClose}
    >
      {drawerNode}
    </div>
  );
}
