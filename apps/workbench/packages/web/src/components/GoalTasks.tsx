import { TodoResumeCondition } from './TodoResumeCondition';
import type { Observation } from '../loopx/acceptance';
import {
  fetchTaskOutcomeIndex,
  taskOutcomeCoverage,
  linkedOutcomesForTodo,
  type TaskLinkedOutcome,
  type TaskOutcomeVerificationLayer,
  type TaskOutcomeIndexState,
  taskOutcomeLayer,
} from '../loopx/task-outcomes';
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  classifyTodoDispatchError,
  createGoalTodoOneClick,
  DEFAULT_BROWSE,
  defaultTodoActorAgent,
  dispatchGoalTodoOneClick,
  executeTodoMutationOneClick,
  fetchCompletedGoalTodos,
  fetchGoalTasks,
  isUserGateTask,
  knownAgents,
  laneTasks,
  monitorTasks,
  nextMorningResumeWhen,
  owners,
  TASK_FILTERS,
  taskAccessDenied,
  taskChannelId,
  TodoApiError,
  type Browse,
  type GateDecisionOutcome,
  taskSessionTarget,
  type GoalTaskSession,
  type GoalTasks as GoalTasksData,
  type Task,
  type TaskDispatchReceipt,
  type TaskFilter,
  type TaskGroup,
  type TaskRole,
  type TaskSessionOpenTarget,
  type TodoActionGate,
  type TodoCreateResult,
  type TodoMutationKind,
} from '../loopx/tasks';
import { getLoopxHostId } from '../loopx/host-url';
import { useGoalTaskActivity } from '../loopx/use-goal-task-activity';
import { failureLabel, loopxFailureOf, type LoopxStatusFailure } from '../loopx/status';
import { goalDisplayTitle } from '../loopx/goal-summary';
import { Popover } from './Popover';
import { IconCheck, IconChevron } from './icons';
import {
  formatMonitorRunFailure,
  formatMonitorRunReceipt,
  GoalTodoInspector,
  outcomeLayerLabel,
  TaskResult,
  localizeTodoMutationError,
  type SharedMonitorRunFailure,
  type SharedMonitorRunOutcome,
  type SharedMonitorRunProps,
  type SharedMonitorRunReceipt,
  type SharedMonitorRunSource,
} from './GoalTodoInspector';
import { DiscussItem } from './GoalItemActions';
import { GoalDeliveryWorkMap } from './GoalDeliveryWorkMap';

const REFRESH_MS = 15000;
const PRIORITIES = ['', 'P0', 'P1', 'P2', 'P3', 'P4'] as const;

type DisplayMode = 'list' | 'map';

const cardActionKey = (goalId: string, todoId: string) => `${goalId}:${todoId}`;

interface InFlightCardMutation {
  token: number;
  kind: TodoMutationKind;
}

interface CardMutationState {
  goalId: string;
  cardKey: string;
  taskKey: string;
  task: Task;
  kind: TodoMutationKind;
  decision?: GateDecisionOutcome;
  agentId: string;
  note: string;
  resumeWhen: string;
  requestToken?: number;
  busy: boolean;
  error: string | null;
  gate: TodoActionGate | null;
}

/** The Goal's task rows, read on their own so a write elsewhere (`refreshKey`) can reload just this. */
function useGoalTasks(token: string | undefined, goalId: string, refreshKey: number) {
  const [state, setState] = useState<{ data: GoalTasksData | null; failure: LoopxStatusFailure | null; loading: boolean }>({ data: null, failure: null, loading: true });
  useEffect(() => {
    let alive = true, timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const once = async () => {
      try {
        const data = await fetchGoalTasks(token, goalId, controller.signal);
        if (alive) setState({ data, failure: null, loading: false });
      } catch (cause) {
        if (!alive || controller.signal.aborted) return;
        // Only transient failures can keep previously readable rows.
        setState(prev => ({ data: taskAccessDenied(cause) ? null : prev.data, failure: loopxFailureOf(cause), loading: false }));
      } finally {
        if (alive) timer = setTimeout(() => void once(), REFRESH_MS);
      }
    };
    setState(prev => ({ data: prev.data && prev.data.goalId === goalId ? prev.data : null, failure: null, loading: true }));
    void once();
    return () => { alive = false; clearTimeout(timer); controller.abort(); };
  }, [token, goalId, refreshKey]);
  return state;
}

const filterLabel = (filter: TaskFilter) => t(`loopx.tasks.filter.${filter}`);

function CreateTodoPanel({
  token,
  goalId,
  availableAgents,
  knownTasks,
  signal,
  isCurrentGoal,
  onCreated,
  onOpenTaskSession,
  onCancel,
}: {
  token: string | undefined;
  goalId: string;
  availableAgents: string[];
  knownTasks: Task[];
  signal?: AbortSignal;
  isCurrentGoal: () => boolean;
  onCreated: (keepOpen?: boolean) => void;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState('');
  const [role, setRole] = useState<TaskRole>('agent');
  const [priority, setPriority] = useState<string>('');
  const [claimedBy, setClaimedBy] = useState('');
  const [prereqId, setPrereqId] = useState('');
  const [startExecution, setStartExecution] = useState(true);
  const [existingNotice, setExistingNotice] = useState<TodoCreateResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [gate, setGate] = useState<TodoActionGate | null>(null);
  const [dispatchNotice, setDispatchNotice] = useState<{ title: string; agent: string; receipt: TaskDispatchReceipt } | null>(null);
  const draftRevision = useRef(0);
  const owner = claimedBy.trim();
  const canStart = role === 'agent' && Boolean(owner);
  const startBlockedByDependency = Boolean(prereqId);
  const willStart = canStart && startExecution && !startBlockedByDependency;

  const resetPreview = () => {
    setExistingNotice(null);
    setError(null);
    setGate(null);
  };
  const editDraft = () => {
    draftRevision.current++;
    resetPreview();
  };

  const draftInput = () => ({
    goalId,
    text: text.trim(),
    role,
    priority: priority || undefined,
    claimedBy: role === 'agent' && owner ? owner : undefined,
    resumeWhen: prereqId ? `todo_done:${prereqId}` : undefined,
  });

  const handleSubmit = async () => {
    if (!text.trim()) {
      setError(t('loopx.tasks.validation.textRequired'));
      return;
    }
    setBusy(true);
    setError(null);
    setGate(null);
    setExistingNotice(null);
    setDispatchNotice(null);
    const taskTitle = text.trim();
    const submittedRevision = draftRevision.current;
    try {
      if (willStart) {
        const result = await dispatchGoalTodoOneClick(token, {
          goalId,
          text: taskTitle,
          agentId: owner,
          priority: priority || null,
        }, { signal, isCurrentGoal });
        if (result.receipt) {
          setDispatchNotice({ title: taskTitle, agent: owner, receipt: result.receipt });
          // A delayed receipt belongs to submission A. Preserve any B drafted in
          // the meantime instead of clearing its text, priority and dependency.
          if (draftRevision.current === submittedRevision) {
            setText('');
            setPriority('');
            setPrereqId('');
          }
          setExistingNotice(null);
          onCreated(true);
          return;
        }
        if (result.proposal.stale) {
          setError(t('loopx.tasks.create.stale'));
        } else if (result.proposal.gate) {
          setGate(result.proposal.gate);
        } else {
          setError(result.proposal.error || t('loopx.tasks.create.quotaOrLease'));
        }
        // A failed launch can still have committed the Todo. Refresh the exact Goal
        // while keeping the draft/form open instead of hiding that work.
        if (isCurrentGoal()) onCreated(true);
        return;
      }
      const result = await createGoalTodoOneClick(token, draftInput(), signal);
      if (result.alreadyExists) {
        setExistingNotice(result);
        return;
      }
      const editedWhileSubmitting = draftRevision.current !== submittedRevision;
      if (!editedWhileSubmitting) {
        setText('');
        setPriority('');
        setClaimedBy('');
        setPrereqId('');
      }
      setExistingNotice(null);
      // Keep the composer open when the user drafted B while A was in flight.
      onCreated(editedWhileSubmitting);
    } catch (cause) {
      const kind = classifyTodoDispatchError(cause);
      if (willStart && (kind === 'quota' || kind === 'lease')) setError(t('loopx.tasks.create.quotaOrLease'));
      else if (willStart && kind === 'goal_stopped') setError(t('loopx.tasks.create.goalStopped'));
      else if (willStart && (kind === 'host_changed' || kind === 'goal_changed' || kind === 'cancelled')) setError(t('loopx.tasks.create.scopeChanged'));
      else if (kind === 'stale' || (cause instanceof TodoApiError && cause.status === 409)) setError(t('loopx.tasks.create.stale'));
      else if (cause instanceof TodoApiError && cause.gate) setGate(cause.gate);
      else if (willStart && kind === 'agent_scope') {
        setError(localizeTodoMutationError(cause instanceof Error ? cause.message : String(cause), { availableAgents }));
      } else setError(cause instanceof Error ? cause.message : String(cause));
      if (willStart && isCurrentGoal() && kind !== 'host_changed' && kind !== 'goal_changed' && kind !== 'cancelled') {
        onCreated(true);
      }
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="goal-task-create" data-testid="goal-task-create">
      <div className="goal-task-create-grid">
        <label className="goal-task-field is-wide">
          <span>{t('loopx.tasks.create.textLabel')}</span>
          <textarea
            rows={2}
            value={text}
            placeholder={t('loopx.tasks.create.textPlaceholder')}
            onChange={e => { setText(e.target.value); editDraft(); }}
          />
        </label>

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.roleLabel')}</span>
          <select value={role} onChange={e => { setRole(e.target.value === 'user' ? 'user' : 'agent'); editDraft(); }}>
            <option value="agent">{t('loopx.tasks.role.agent')}</option>
            <option value="user">{t('loopx.tasks.role.user')}</option>
          </select>
        </label>

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.priorityLabel')}</span>
          <select value={priority} onChange={e => { setPriority(e.target.value); editDraft(); }}>
            {PRIORITIES.map(level => (
              <option key={level || 'none'} value={level}>{level || t('loopx.tasks.create.priorityNone')}</option>
            ))}
          </select>
        </label>

        {role === 'agent' ? (
          <label className="goal-task-field">
            <span>{t('loopx.tasks.create.ownerLabel')}</span>
            <input
              type="text"
              value={claimedBy}
              list={`create-agents-${goalId}`}
              placeholder={t('loopx.tasks.field.ownerPlaceholder')}
              onChange={e => { setClaimedBy(e.target.value); editDraft(); }}
            />
            <datalist id={`create-agents-${goalId}`}>
              {availableAgents.map(agent => <option key={agent} value={agent} />)}
            </datalist>
          </label>
        ) : null}

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.dependsOnLabel')}</span>
          <select value={prereqId} onChange={e => { setPrereqId(e.target.value); editDraft(); }}>
            <option value="">{t('loopx.tasks.create.dependsOnNone')}</option>
            {knownTasks.map(item => (
              <option key={`${item.role}:${item.id}`} value={item.id}>{goalDisplayTitle(item.title)} ({item.id})</option>
            ))}
          </select>
        </label>
      </div>

      {canStart ? <div className="goal-task-start-option">
        <label>
          <input
            type="checkbox"
            data-testid="goal-task-start-execution"
            checked={startExecution && !startBlockedByDependency}
            disabled={startBlockedByDependency || busy}
            onChange={e => { setStartExecution(e.target.checked); editDraft(); }}
          />
          <span>{t('loopx.tasks.create.startExecution')}</span>
        </label>
        {startBlockedByDependency ? <small>{t('loopx.tasks.create.startDependency')}</small> : null}
      </div> : null}

      {gate ? <div role="alert" className="goal-task-gate" data-gate-kind={gate.kind ?? 'protected_action'}>
        {gate.summary ? <p><strong>{gate.summary}</strong></p> : null}
        {gate.nextAction ? <p className="goal-task-gate-next">{gate.nextAction}</p> : null}
      </div> : null}
      {error ? <p role="alert" className="goal-failure">{error}</p> : null}

      {dispatchNotice ? <div className="goal-task-dispatch-receipt" role="status" data-testid="goal-task-dispatch-receipt" data-todo-id={dispatchNotice.receipt.todoId}>
        <p>{t('loopx.tasks.create.dispatched', dispatchNotice.agent)}</p>
        {onOpenTaskSession ? <button type="button" className="goal-task-btn" onClick={() => onOpenTaskSession({
          goalId,
          todoId: dispatchNotice.receipt.todoId,
          sessionId: dispatchNotice.receipt.sessionId,
          title: dispatchNotice.title,
          agentId: dispatchNotice.agent,
        })}>{t('loopx.tasks.create.openTaskConversation')}</button> : null}
      </div> : null}

      {existingNotice ? (
        <div className="goal-task-preview-box" data-testid="goal-task-create-preview" role="status">
          <p>
            <strong>{t('loopx.tasks.create.alreadyExists')}</strong>{' '}
            {existingNotice.todo ? `${existingNotice.todo.text} (${existingNotice.todo.todoId})` : text.trim()}
          </p>
        </div>
      ) : null}

      <div className="goal-task-action-row">
        <button type="button" className="goal-task-btn is-primary" disabled={busy} onClick={() => void handleSubmit()}>
          {busy ? (willStart ? t('loopx.tasks.create.dispatchBusy') : t('common.loading'))
            : willStart ? t('loopx.tasks.create.dispatchConfirm') : t('loopx.tasks.create.confirm')}
        </button>
        <button type="button" className="goal-task-btn" disabled={busy} onClick={onCancel}>
          {t('common.cancel')}
        </button>
      </div>
    </div>
  );
}

function CompletedHistoryPanel({
  token,
  goalId,
  agentFilter,
  hiddenDone,
  refreshKey,
  onInspect,
}: {
  token: string | undefined;
  goalId: string;
  agentFilter: string;
  hiddenDone: number;
  refreshKey: number;
  onInspect: (todoId: string, role: TaskRole) => void;
}) {
  const [open, setOpen] = useState(false);
  const [draftQuery, setDraftQuery] = useState('');
  const [activeQuery, setActiveQuery] = useState('');
  const [items, setItems] = useState<Task[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expired, setExpired] = useState(false);
  const [epoch, setEpoch] = useState(0);
  const historyRead = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    historyRead.current = controller;
    setItems([]);
    setTotal(null);
    setNextCursor(null);
    setLoading(true);
    setError(null);
    setExpired(false);
    void fetchCompletedGoalTodos(token, goalId, {
      query: activeQuery,
      agentId: agentFilter && agentFilter !== 'all' ? agentFilter : undefined,
      signal: controller.signal,
    }).then(
      page => {
        if (controller.signal.aborted) return;
        setItems(page.items);
        setTotal(page.total);
        setNextCursor(page.nextCursor);
        setLoading(false);
      },
      cause => {
        if (controller.signal.aborted) return;
        setExpired(cause instanceof TodoApiError && cause.status === 409);
        setError(cause instanceof Error ? cause.message : String(cause));
        setLoading(false);
      },
    );
    return () => {
      historyRead.current = null;
      controller.abort();
    };
  }, [open, token, goalId, agentFilter, activeQuery, refreshKey, epoch]);

  const loadMore = async () => {
    const signal = historyRead.current?.signal;
    if (!nextCursor || loading || !signal) return;
    setLoading(true);
    setError(null);
    setExpired(false);
    try {
      const page = await fetchCompletedGoalTodos(token, goalId, {
        query: activeQuery,
        agentId: agentFilter && agentFilter !== 'all' ? agentFilter : undefined,
        cursor: nextCursor, signal,
      });
      if (signal.aborted) return;
      setItems(prev => [...prev, ...page.items.filter(next => !prev.some(existing => existing.id === next.id))]);
      setTotal(page.total);
      setNextCursor(page.nextCursor);
    } catch (cause) {
      if (signal.aborted) return;
      setExpired(cause instanceof TodoApiError && cause.status === 409);
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      if (!signal.aborted) setLoading(false);
    }
  };

  return (
    <div className="goal-task-history" data-testid="goal-task-history">
      <button
        type="button"
        className="goal-task-history-toggle"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        {open ? t('loopx.tasks.history.hide') : (hiddenDone > 0 ? t('loopx.tasks.history.openWithHidden', hiddenDone) : t('loopx.tasks.history.open'))}
      </button>

      {open ? (
        <div className="goal-task-history-body">
          <form
            className="goal-task-history-search"
            role="search"
            onSubmit={e => {
              e.preventDefault();
              setActiveQuery(draftQuery.trim());
            }}
          >
            <input
              type="search"
              maxLength={256}
              value={draftQuery}
              aria-label={t('loopx.tasks.history.searchLabel')}
              placeholder={t('loopx.tasks.history.searchPlaceholder')}
              onChange={e => setDraftQuery(e.target.value)}
            />
            <button type="submit" className="goal-task-btn">{t('loopx.tasks.history.searchSubmit')}</button>
            {activeQuery ? (
              <button type="button" className="goal-task-btn" onClick={() => { setDraftQuery(''); setActiveQuery(''); }}>
                {t('loopx.tasks.clear')}
              </button>
            ) : null}
          </form>

          {total !== null ? <p className="goal-task-history-count">{t('loopx.tasks.history.total', total)}</p> : null}

          {error ? (
            <p role="alert" className="goal-failure">
              {expired ? t('loopx.tasks.history.expired') : error}{' '}
              <button type="button" className="goal-task-btn" onClick={() => setEpoch(n => n + 1)}>
                {t('common.retry')}
              </button>
            </p>
          ) : null}

          {items.length > 0 ? (
            <ul className="goal-task-history-list">
              {items.map(item => (
                <li key={item.id}>
                  <button
                    type="button"
                    className="goal-task-history-row"
                    data-history-todo={item.id}
                    onClick={() => onInspect(item.id, item.role)}
                  >
                    <strong>{goalDisplayTitle(item.title)}</strong>
                    <small>
                      {item.priority ? <span className={`goal-task-priority is-${item.priority.toLowerCase()}`}>{item.priority}</span> : null}
                      <span>{item.owner ?? t('loopx.tasks.unassigned')}</span>
                      {item.completedAt ? <span>{item.completedAt}</span> : null}
                    </small>
                  </button>
                  <DiscussItem task={item} />
                </li>
              ))}
            </ul>
          ) : !loading && !error ? (
            <p className="goal-task-empty">{t('loopx.tasks.history.empty')}</p>
          ) : null}

          <div className="goal-task-history-foot">
            {loading ? <span role="status">{t('common.loading')}</span> : null}
            {!loading && !error && nextCursor ? (
              <button type="button" className="goal-task-btn" onClick={() => void loadMore()}>
                {t('loopx.tasks.history.loadMore')}
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}

function formatMonitorTime(iso: string | null | undefined): string {
  if (!iso || !Number.isFinite(Date.parse(iso))) return t('loopx.monitors.unscheduled');
  if (Date.parse(iso) <= Date.now()) return `${t('loopx.monitors.dueNow')} · ${formatDateTime(iso)}`;
  return formatDateTime(iso);
}

function taskSessionState(task: Task, session: GoalTaskSession): 'running' | 'waiting' | 'completed' | 'failed' | 'paused' {
  if (session.activeTurnId) return 'running';
  const status = (session.status ?? '').toLowerCase();
  if (['failed', 'error', 'cancelled', 'canceled', 'closed'].includes(status)) return 'failed';
  if (task.state === 'done') return 'completed';
  if (task.state === 'blocked' || task.state === 'deferred') return 'paused';
  return 'waiting';
}

interface TaskSessionReadState {
  enabled: boolean;
  loaded: boolean;
  failed: boolean;
}

function TaskSessionAction({ task, session, read, onOpen }: {
  task: Task;
  session?: GoalTaskSession | null;
  read: TaskSessionReadState;
  onOpen?: (target: TaskSessionOpenTarget) => void;
}) {
  if (task.role !== 'agent') return null;
  if (!session) {
    if (task.state === 'done' || !task.owner || !read.enabled) return null;
    if (read.failed) {
      return <span className="goal-task-session is-paused">{t('loopx.tasks.session.stale')}</span>;
    }
    // Never confuse an unread/failed session index with a successful empty list.
    if (!read.loaded) return null;
    return <span className="goal-task-session is-unstarted">{t('loopx.tasks.session.unstarted')}</span>;
  }
  const state = taskSessionState(task, session);
  const label = session.stale ? t('loopx.tasks.session.stale') : t(`loopx.tasks.session.${state}`);
  const actor = session.agentId === task.owner && task.owner ? '' : (session.agentId ?? t('common.unknown')) + ' · ';
  const visualState = session.stale ? 'paused' : state;
  const dot = <span className={`goal-task-session-dot is-${visualState}`} aria-hidden="true" />;
  if (!onOpen) return <span className={`goal-task-session is-${visualState}`}>{dot}{actor}{label}</span>;
  return <button type="button" className={`goal-task-btn goal-task-session is-${visualState}`}
    data-task-session={task.id} data-session-id={session.sessionId}
    title={t('loopx.tasks.session.channel') + ': ' + taskChannelId(task.id)}
    onClick={() => onOpen(taskSessionTarget(session, task.title))}>{dot}{actor}{label}</button>;
}

function TaskCard({
  task,
  expanded,
  readOnly,
  allowMonitorRunNow,
  availableAgents,
  knownTaskIds,
  activeMutation,
  inFlightMutation,
  runReceipt,
  runFailure,
  linkedOutcomes,
  pendingLayer,
  taskSessions = [],
  sessionRead,
  onOpenTaskSession,
  onToggle,
  onInspect,
  onStartMutation,
  onUpdateMutation,
  onSubmitMutation,
  onCancelMutation,
  renderActions,
}: {
  task: Task;
  expanded: boolean;
  readOnly: boolean;
  allowMonitorRunNow: boolean;
  availableAgents: string[];
  knownTaskIds: string[];
  activeMutation: CardMutationState | null;
  inFlightMutation?: InFlightCardMutation | null;
  runReceipt?: string | null;
  runFailure?: string | null;
  linkedOutcomes?: readonly TaskLinkedOutcome[];
  pendingLayer?: TaskOutcomeVerificationLayer | null;
  taskSessions?: readonly GoalTaskSession[];
  sessionRead: TaskSessionReadState;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
  onToggle: () => void;
  onInspect: () => void;
  onStartMutation: (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => void;
  onUpdateMutation: (patch: Partial<CardMutationState>) => void;
  onSubmitMutation: () => void;
  onCancelMutation: () => void;
  renderActions?: (task: Task) => ReactNode;
}) {
  const reason = task.state === 'blocked' ? task.blockedReason : task.state === 'deferred' ? task.resumeWhen : null;
  const taskKey = `${task.role}:${task.id}`;
  const editingHere = activeMutation && activeMutation.taskKey === taskKey ? activeMutation : null;
  const isOpenMonitor = task.role === 'agent' && task.taskClass === 'continuous_monitor' && task.state === 'open';
  const canRunMonitorNow = (!readOnly || allowMonitorRunNow) && isOpenMonitor;
  const isRunningNow = inFlightMutation?.kind === 'run_now';
  const isCardBusy = Boolean(inFlightMutation);
  const taskSession = task.role === 'agent' && taskSessions.length === 1 ? taskSessions[0] : null;
  const isEditorBusy = Boolean(editingHere?.busy || isCardBusy);
  const showInlineEditor = Boolean(editingHere && !(editingHere.kind === 'run_now' && isRunningNow && Boolean(task.owner)));

  return <div className={`goal-task is-${task.state}${expanded ? ' is-expanded' : ''}`} data-task-id={task.id} data-role={task.role}>
    <button type="button" className="goal-task-main" aria-expanded={expanded} onClick={onToggle}>
      <strong>{goalDisplayTitle(task.title)}</strong>
      <small>
        {task.priority ? <span className={`goal-task-priority is-${task.priority.toLowerCase()}`}>{task.priority}</span> : null}
        <span className={`goal-task-state is-${task.state}`}>{task.role === 'user' && task.state === 'open' ? t('loopx.tasks.needsYou') : t(`loopx.tasks.state.${task.state}`)}</span>
        <span>{task.role === 'user' ? t('loopx.tasks.you') : task.owner ?? t('loopx.tasks.unassigned')}</span>
        {task.taskClass === 'continuous_monitor' && task.cadence ? <span className="goal-task-chip">{t('loopx.monitors.cadence')}: {task.cadence}</span> : null}
        {task.taskClass === 'continuous_monitor' ? <span className="goal-task-chip">{t('loopx.monitors.nextWakeup')}: {formatMonitorTime(task.nextDueAt)}</span> : null}
        {task.taskClass === 'continuous_monitor' && task.watchOnly ? <span className="goal-task-chip">{t('loopx.monitors.watchOnly')}</span> : null}
        {task.dependsOn.length > 0 ? <span className="goal-task-dep-pill">{t('loopx.tasks.dependsCount', task.dependsOn.length)}</span> : null}
        {task.blocks.length > 0 ? <span className="goal-task-dep-pill">{t('loopx.tasks.blocksCount', task.blocks.length)}</span> : null}
        {pendingLayer !== undefined ? (
          <span className="goal-task-outcome-pill" data-testid="task-linked-outcomes-pill"
            data-layer={pendingLayer ?? undefined} aria-busy={true}>
            {t('common.loading')}
          </span>
        ) : linkedOutcomes && linkedOutcomes.length > 0 ? (() => {
          const priorityLayer = taskOutcomeLayer(linkedOutcomes.map(outcome => outcome.primaryLayer));
          return (
            <span
              className="goal-task-outcome-pill"
              data-testid="task-linked-outcomes-pill"
              data-layer={priorityLayer}
            >
              {t('loopx.tasks.outcomes.pill', linkedOutcomes.length, outcomeLayerLabel(priorityLayer))}
            </span>
          );
        })() : null}
      </small>
      {reason ? <span className="goal-task-reason">{goalDisplayTitle(reason)}</span> : null}
    </button>

    <div className="goal-task-actions" data-slot="task-actions">
      {canRunMonitorNow ? (
        <button
          type="button"
          className="goal-task-btn is-primary"
          data-monitor-run-now={task.id}
          disabled={isCardBusy}
          onClick={() => onStartMutation(task, 'run_now')}
        >
          {isRunningNow ? t('loopx.stewardMonitors.triggering') : t('loopx.monitors.runNow')}
        </button>
      ) : null}
      {task.role === 'agent' && taskSessions.length > 1 ? (
        <button type="button" className="goal-task-btn goal-task-session" data-task-sessions={task.id} onClick={onInspect}>
          {sessionRead.failed ? t('loopx.tasks.session.stale') : t('loopx.tasks.session.open')} · {taskSessions.length}
        </button>
      ) : <TaskSessionAction task={task} session={taskSession} read={sessionRead} onOpen={onOpenTaskSession} />}
      <button type="button" className="goal-task-btn" onClick={onInspect}>{t('loopx.tasks.action.inspect')}</button>
      <DiscussItem task={task} />
      {!readOnly && task.role === 'agent' && task.state !== 'done' ? (
        <>
          {!task.owner ? <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'claim')}>{t('loopx.tasks.action.claim')}</button> : null}
          <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'complete')}>{t('loopx.tasks.action.complete')}</button>
          {task.state === 'open' ? (
            <>
              <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'block')}>{t('loopx.tasks.action.block')}</button>
              <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'defer')}>{t('loopx.tasks.action.defer')}</button>
            </>
          ) : (
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resume')}>{t('loopx.tasks.action.resume')}</button>
          )}
        </>
      ) : null}
      {!readOnly && task.role === 'user' && task.state !== 'done' ? (
        isUserGateTask(task.taskClass) ? (
          <>
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resolve', 'approve')}>{t('loopx.tasks.action.approve')}</button>
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resolve', 'reject')}>{t('loopx.tasks.action.reject')}</button>
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
          </>
        ) : (
          <>
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'complete')}>{t('loopx.tasks.action.complete')}</button>
            {task.state === 'deferred' ? (
              <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resume')}>{t('loopx.tasks.action.resume')}</button>
            ) : (
              <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'defer')}>{t('loopx.tasks.action.defer')}</button>
            )}
            <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
          </>
        )
      ) : null}
      {!readOnly && task.state === 'done' && !task.archived ? (
        <button type="button" className="goal-task-btn" disabled={isCardBusy} onClick={() => onStartMutation(task, 'archive')}>{t('loopx.tasks.action.archive')}</button>
      ) : null}
      {renderActions ? renderActions(task) : null}
    </div>

    {runReceipt && !showInlineEditor ? (
      <p className="goal-task-run-receipt" role="status" data-monitor-run-receipt={task.id}>{runReceipt}</p>
    ) : null}

    {runFailure && !showInlineEditor ? (
      <p className="goal-failure" role="alert" data-monitor-run-error={task.id}>{runFailure}</p>
    ) : null}

    {showInlineEditor && editingHere ? (
      <div className="goal-task-inline-confirm" data-card-mutation={editingHere.kind} data-card-decision={editingHere.decision ?? undefined}>
        {(editingHere.kind === 'claim' || (editingHere.kind === 'run_now' && !task.owner) || (task.role === 'user' && editingHere.kind !== 'archive')) ? (
          <label className="goal-task-field">
            <span>{editingHere.kind === 'claim' || editingHere.kind === 'run_now' ? t('loopx.tasks.owner') : t('loopx.tasks.field.actorLabel')}</span>
            <input
              type="text"
              value={editingHere.agentId}
              list={`card-agents-${task.id}`}
              placeholder={t('loopx.tasks.field.ownerPlaceholder')}
              onChange={e => onUpdateMutation({ agentId: e.target.value, error: null, gate: null })}
            />
            <datalist id={`card-agents-${task.id}`}>
              {availableAgents.map(agent => <option key={agent} value={agent} />)}
            </datalist>
          </label>
        ) : null}

        {editingHere.kind === 'defer' && task.role === 'user' ? (
          <TodoResumeCondition key={task.id} value={editingHere.resumeWhen} disabled={isEditorBusy}
            taskIds={knownTaskIds.filter(id => id !== task.id)}
            onChange={resumeWhen => onUpdateMutation({ resumeWhen, error: null, gate: null })} />
        ) : editingHere.kind === 'defer' ? (
          <label className="goal-task-field">
            <span>{t('loopx.tasks.field.resumeWhen')}</span>
            <input
              type="text"
              value={editingHere.resumeWhen}
              list={`card-deps-${task.id}`}
              placeholder={t('loopx.tasks.field.resumeWhenPlaceholder')}
              onChange={e => onUpdateMutation({ resumeWhen: e.target.value, error: null, gate: null })}
            />
            <datalist id={`card-deps-${task.id}`}>
              {knownTaskIds.filter(id => id !== task.id).map(id => <option key={id} value={`todo_done:${id}`} />)}
            </datalist>
          </label>
        ) : null}

        {(editingHere.kind === 'block' || editingHere.kind === 'complete' || editingHere.kind === 'resume' || editingHere.kind === 'defer' || editingHere.kind === 'resolve') ? (
          <label className="goal-task-field">
            <span>{editingHere.kind === 'block' ? t('loopx.tasks.field.blockReason') : t('loopx.tasks.field.noteOptional')}</span>
            <input
              type="text"
              value={editingHere.note}
              placeholder={editingHere.kind === 'block' ? t('loopx.tasks.field.blockReasonPlaceholder') : t('loopx.tasks.field.notePlaceholder')}
              onChange={e => onUpdateMutation({ note: e.target.value, error: null, gate: null })}
            />
          </label>
        ) : null}

        {editingHere.gate ? (
          <div role="alert" className="goal-task-gate" data-gate-kind={editingHere.gate.kind ?? 'protected_action'}>
            {editingHere.gate.kind === 'monitor_carrier_busy' ? (
              <>
                <p><strong>{t('loopx.stewardMonitors.carrierBusy')}</strong></p>
                {editingHere.gate.summary ? <p className="goal-task-gate-next">{editingHere.gate.summary}</p> : null}
              </>
            ) : (
              <>
                {editingHere.gate.summary ? <p><strong>{editingHere.gate.summary}</strong></p> : null}
                {editingHere.gate.nextAction ? <p className="goal-task-gate-next">{editingHere.gate.nextAction}</p> : null}
              </>
            )}
          </div>
        ) : editingHere.error ? <p role="alert" className="goal-failure">{editingHere.error}</p> : null}

        <div className="goal-task-action-row">
          <button type="button" className="goal-task-btn is-primary" disabled={isEditorBusy} onClick={onSubmitMutation}>
            {isEditorBusy ? t('common.loading') : (editingHere.kind === 'run_now' ? t('loopx.monitors.runNow') : t('loopx.tasks.preview.confirm'))}
          </button>
          <button type="button" className="goal-task-btn" disabled={isEditorBusy} onClick={onCancelMutation}>
            {t('common.cancel')}
          </button>
        </div>
      </div>
    ) : null}

    {expanded && task.state === 'done' && <TaskResult task={task} />}
    {expanded ? <dl className="goal-task-details">
      <div><dt>{t('loopx.tasks.id')}</dt><dd><code>{task.id}</code></dd></div>
      {task.role === 'agent' ? <div><dt>{t('loopx.tasks.session.channel')}</dt><dd><code>{taskChannelId(task.id)}</code></dd></div> : null}
      {taskSession ? <div><dt>{t('loopx.tasks.session.open')}</dt><dd><code>{taskSession.sessionId}</code></dd></div> : null}
      {task.taskClass ? <div><dt>{t('loopx.tasks.class')}</dt><dd>{task.taskClass}</dd></div> : null}
      {task.cadence ? <div><dt>{t('loopx.monitors.cadence')}</dt><dd>{task.cadence}</dd></div> : null}
      {task.nextDueAt ? <div><dt>{t('loopx.monitors.nextWakeup')}</dt><dd>{formatMonitorTime(task.nextDueAt)}</dd></div> : null}
      {task.lastCheckedAt && Number.isFinite(Date.parse(task.lastCheckedAt)) ? <div><dt>{t('loopx.monitors.lastChecked')}</dt><dd>{formatDateTime(task.lastCheckedAt)}</dd></div> : null}
      {task.dependsOn.length > 0 ? <div><dt>{t('loopx.tasks.inspector.dependsOn')}</dt><dd>{task.dependsOn.join(', ')}</dd></div> : null}
      {task.blocks.length > 0 ? <div><dt>{t('loopx.tasks.inspector.blocks')}</dt><dd>{task.blocks.join(', ')}</dd></div> : null}
      {task.updatedAt && Number.isFinite(Date.parse(task.updatedAt)) ? <div><dt>{t('loopx.tasks.updated')}</dt><dd>{new Date(task.updatedAt).toLocaleString()}</dd></div> : null}
    </dl> : null}
  </div>;
}

function Lane({
  goalId,
  label,
  tone,
  tasks,
  hidden,
  expanded,
  readOnly,
  allowMonitorRunNow,
  availableAgents,
  knownTaskIds,
  activeMutation,
  inFlightByCard,
  runReceipts,
  runFailures,
  outcomeIndex,
  sessionsByTodo,
  sessionRead,
  onOpenTaskSession,
  onToggle,
  onInspect,
  onStartMutation,
  onUpdateMutation,
  onSubmitMutation,
  onCancelMutation,
  renderActions,
  empty,
  footer,
}: {
  goalId: string;
  label: string;
  tone: 'attention' | 'progress' | 'done';
  tasks: Task[];
  hidden: number;
  expanded: string | null;
  readOnly: boolean;
  allowMonitorRunNow: boolean;
  availableAgents: string[];
  knownTaskIds: string[];
  activeMutation: CardMutationState | null;
  inFlightByCard?: Record<string, InFlightCardMutation>;
  runReceipts?: Record<string, SharedMonitorRunReceipt>;
  runFailures?: Record<string, SharedMonitorRunFailure>;
  outcomeIndex?: TaskOutcomeIndexState | null;
  sessionsByTodo?: ReadonlyMap<string, readonly GoalTaskSession[]>;
  sessionRead: TaskSessionReadState;
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
  onToggle: (id: string) => void;
  onInspect: (task: Task) => void;
  onStartMutation: (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => void;
  onUpdateMutation: (patch: Partial<CardMutationState>) => void;
  onSubmitMutation: () => void;
  onCancelMutation: () => void;
  renderActions?: (task: Task) => ReactNode;
  empty: string;
  footer?: ReactNode;
}) {
  const body = <>
    {tasks.map(task => {
      const cardKey = cardActionKey(goalId, task.id);
      const failure = runFailures?.[cardKey];
      return (
        <TaskCard
          key={`${task.role}:${task.id}`}
          task={task}
          expanded={expanded === task.id}
          readOnly={readOnly}
          allowMonitorRunNow={allowMonitorRunNow}
          availableAgents={availableAgents}
          knownTaskIds={knownTaskIds}
          activeMutation={activeMutation}
          inFlightMutation={inFlightByCard?.[cardKey]}
          runReceipt={runReceipts?.[cardKey]?.message}
          runFailure={failure ? formatMonitorRunFailure(failure) : null}
          linkedOutcomes={linkedOutcomesForTodo(outcomeIndex, task.id)}
          pendingLayer={outcomeIndex?.status === 'loading' ? outcomeIndex.previouslyLinked?.get(task.id) : undefined}
          taskSessions={sessionsByTodo?.get(task.id)}
          sessionRead={sessionRead}
          onOpenTaskSession={onOpenTaskSession}
          onToggle={() => onToggle(task.id)}
          onInspect={() => onInspect(task)}
          onStartMutation={onStartMutation}
          onUpdateMutation={onUpdateMutation}
          onSubmitMutation={onSubmitMutation}
          onCancelMutation={onCancelMutation}
          renderActions={renderActions}
        />
      );
    })}
    {!tasks.length ? <p className="goal-task-empty">{empty}</p> : null}
    {hidden > 0 ? <p className="goal-task-more" role="status">{t('loopx.tasks.more', hidden)}</p> : null}
    {footer}
  </>;
  return <details className={`goal-task-group tone-${tone}`} open><summary><strong>{label}</strong><span>{tasks.length}</span></summary><div className="goal-task-rows">{body}</div></details>;
}

const sumHidden = (g: TaskGroup, kind: 'open' | 'done') => (kind === 'open' ? g.hiddenOpen : g.hiddenDone);

/**
 * The Goal's Tasks surface: grouped list or dependency work map, reviewed todo creation,
 * per-card lifecycle mutations, on-demand canonical detail inspector and paginated completed history search.
 */
interface GoalTasksProps {
  token: string | undefined;
  goalId: string;
  focusTask?: { todoId: string; role?: TaskRole; outcomeId?: string };
  /** Bump to reload the rows after a write. */
  refreshKey?: number;
  /** Existing writable binding for the explicit description/priority editor. */
  editContext?: string | null;
  /** Read-only Goals hide all creation and mutation controls. */
  readOnly?: boolean;
  /** Allow explicit preview/confirm `Run now` on open continuous_monitor items even when readOnly (e.g. unbound Core Steward Goals). */
  allowMonitorRunNow?: boolean;
  /** Optional Core acceptance observation for partial-coverage disclosure and task -> outcome reverse lookup. */
  acceptanceObservation?: Observation | null;
  /** Navigate from a task's linked outcome directly to the Acceptance surface. */
  onOpenAcceptanceOutcome?: (target: { todoId: string; outcomeId?: string }) => void;
  /** Optional extra per-card action buttons. */
  renderActions?: (task: Task) => ReactNode;
  /** Open a periodic report review inside GoalReports. */
  onOpenReport?: (todoId: string) => void;
  /** Open the exact Core `task.<todo_id>` conversation. */
  onOpenTaskSession?: (target: TaskSessionOpenTarget) => void;
  /** Called after any todo creation or mutation succeeds so parent summaries refresh. */
  onChanged?: () => void;
}

// Reset all task, inspector and draft state together on an identity change.
// The key is local to this component and never contains the credential.
export function GoalTasks(props: GoalTasksProps) {
  const host = getLoopxHostId();
  const [viewer, setViewer] = useState({ host, token: props.token, epoch: 0 });
  if (viewer.host !== host || viewer.token !== props.token) {
    setViewer({ host, token: props.token, epoch: viewer.epoch + 1 });
  }
  return <ViewerTasks key={viewer.epoch} {...props} />;
}

function ViewerTasks({ token, goalId, focusTask, refreshKey = 0, readOnly = false, editContext = null, allowMonitorRunNow = false, acceptanceObservation, onOpenAcceptanceOutcome, renderActions, onOpenReport, onOpenTaskSession, onChanged }: GoalTasksProps) {
  const [localRefresh, setLocalRefresh] = useState(0);
  const [outcomeReloadNonce, setOutcomeReloadNonce] = useState(0);
  const effectiveRefresh = refreshKey + localRefresh;
  const { data, failure, loading } = useGoalTasks(token, goalId, effectiveRefresh);
  const showOutcomeLinks = acceptanceObservation !== undefined || onOpenAcceptanceOutcome !== undefined;
  // A directory observation invalidates the full read but cannot supply task links.
  const observed = acceptanceObservation?.goalId === goalId ? acceptanceObservation.contract : null;
  const signature = useMemo(() => JSON.stringify([observed?.checks, observed?.outcomes]), [observed]);
  const taskScope = JSON.stringify([goalId, refreshKey, localRefresh, outcomeReloadNonce]);
  // Returning to an earlier signature still needs a new read (A -> B -> A).
  const outcomeScopeKey = useMemo(() => ({ taskScope, signature }), [taskScope, signature]);
  const [outcomeRead, setOutcomeRead] = useState<{ key: typeof outcomeScopeKey; index: TaskOutcomeIndexState } | null>(null);
  const outcomesRequestedKeyRef = useRef<typeof outcomeScopeKey | null>(null);
  const taskActivity = useGoalTaskActivity({
    token, goalId, enabled: Boolean(onOpenTaskSession), refreshNonce: effectiveRefresh, includeTasks: false,
  });
  const sessionsByTodo = useMemo(() => {
    const groups = new Map<string, GoalTaskSession[]>();
    for (const session of taskActivity.sessions) {
      const group = groups.get(session.todoId);
      if (group) group.push(session);
      else groups.set(session.todoId, [session]);
    }
    return groups;
  }, [taskActivity.sessions]);
  const sessionRead = useMemo<TaskSessionReadState>(() => ({
    enabled: Boolean(onOpenTaskSession),
    loaded: taskActivity.sessionsLoaded,
    failed: taskActivity.sessionsError,
  }), [onOpenTaskSession, taskActivity.sessionsLoaded, taskActivity.sessionsError]);
  const [browse, setBrowse] = useState<Browse>(() => ({ ...DEFAULT_BROWSE, view: 'list' }));
  const [mode, setMode] = useState<DisplayMode>('list');
  const laneRenderActions = (onOpenReport || renderActions)
    ? (task: Task): ReactNode => (
      <>
        {task.role === 'user' && task.actionKind === 'review_periodic_report' && onOpenReport ? (
          <button
            type="button"
            className="goal-task-btn"
            data-open-report={task.id}
            onClick={() => onOpenReport(task.id)}
          >
            {t('loopx.reports.openHtml')}
          </button>
        ) : null}
        {renderActions ? renderActions(task) : null}
      </>
    )
    : undefined;
  const [expanded, setExpanded] = useState<string | null>(null);
  const [createOpen, setCreateOpen] = useState(false);
  const [inspectionPath, setInspectionPath] = useState<{ todoId: string; role?: TaskRole }[]>([]);
  const inspected = inspectionPath.at(-1);
  const hasInspected = Boolean(inspected);
  const outcomeIndex = useMemo<TaskOutcomeIndexState | null>(() => {
    if (!showOutcomeLinks) return null;
    const index = outcomeRead?.index;
    if (outcomeRead?.key !== outcomeScopeKey || !index || index.goalId !== goalId) {
      if (!hasInspected) return null;
      if (!outcomeRead || index?.status !== 'ready' || index.goalId !== goalId) return { status: 'loading', goalId };
      // Only the list keeps its last layer during an observation-only refresh.
      // Busy pills have neutral styling and text. The inspector receives no prior evidence.
      const sameTasks = outcomeRead.key.taskScope === outcomeScopeKey.taskScope;
      const previouslyLinked = new Map<string, TaskOutcomeVerificationLayer | null>();
      for (const [id, links] of index.byTodoId) {
        previouslyLinked.set(id, sameTasks ? taskOutcomeLayer(links.map(row => row.primaryLayer)) : null);
      }
      return { status: 'loading', goalId, previouslyLinked };
    }
    return index.status === 'ready'
      ? { ...index, ...taskOutcomeCoverage(goalId, acceptanceObservation, index.partial) }
      : index;
  }, [showOutcomeLinks, outcomeRead, outcomeScopeKey, goalId, hasInspected, acceptanceObservation]);
  useEffect(() => {
    setOutcomeRead(null);
    outcomesRequestedKeyRef.current = null;
  }, [goalId]);
  useEffect(() => {
    if (!showOutcomeLinks) {
      setOutcomeRead(null);
      outcomesRequestedKeyRef.current = null;
      return;
    }
    // Keep the Tasks tab strictly list-only until an inspector is opened (or already loaded for this scope).
    if (!hasInspected && outcomesRequestedKeyRef.current !== outcomeScopeKey) {
      setOutcomeRead(null);
      outcomesRequestedKeyRef.current = null;
      return;
    }
    if (outcomesRequestedKeyRef.current === outcomeScopeKey) return;
    const controller = new AbortController();
    const requestGoalId = goalId;
    let settled = false;
    outcomesRequestedKeyRef.current = outcomeScopeKey;
    void fetchTaskOutcomeIndex(token, requestGoalId, controller.signal)
      .then(result => {
        if (controller.signal.aborted || activeGoalIdRef.current !== requestGoalId) return;
        settled = true;
        setOutcomeRead({ key: outcomeScopeKey, index: result });
      })
      .catch(err => {
        if (controller.signal.aborted || (err instanceof DOMException && err.name === 'AbortError')) return;
        if (activeGoalIdRef.current !== requestGoalId) return;
        settled = true;
        setOutcomeRead({ key: outcomeScopeKey, index: { status: 'unavailable', goalId: requestGoalId, detail: err instanceof Error ? err.message : null } });
      });
    return () => {
      controller.abort();
      if (!settled && outcomesRequestedKeyRef.current === outcomeScopeKey) {
        outcomesRequestedKeyRef.current = null;
      }
    };
  }, [showOutcomeLinks, hasInspected, token, goalId, outcomeScopeKey]);
  const section = useRef<HTMLElement>(null);
  const [cardMutation, setCardMutation] = useState<CardMutationState | null>(null);
  const [inFlightByCard, setInFlightByCard] = useState<Record<string, InFlightCardMutation>>({});
  const [runReceipts, setRunReceipts] = useState<Record<string, SharedMonitorRunReceipt>>({});
  const [runFailures, setRunFailures] = useState<Record<string, SharedMonitorRunFailure>>({});
  const inFlightRef = useRef<Map<string, number>>(new Map());
  const requestSeqRef = useRef(0);
  const runOutcomeSeqRef = useRef(0);
  const activeGoalIdRef = useRef(goalId);
  const mountedRef = useRef(true);
  const mountAbortRef = useRef<AbortController | null>(null);
  activeGoalIdRef.current = goalId;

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
    setBrowse(b => ({ ...b, query: '', filter: 'all', owner: 'all' }));
    setExpanded(null);
    setCreateOpen(false);
    setInspectionPath([]);
    setCardMutation(null);
    setRunReceipts({});
    setRunFailures({});
    setMode('list');
  }, [goalId]);

  useEffect(() => {
    if (focusTask) setInspectionPath([focusTask]);
  }, [focusTask]);
  const focusReady = Boolean(data && inspected);
  useEffect(() => {
    if (!focusReady) return;
    const inspector = section.current?.querySelector<HTMLElement>('.goal-todo-inspector');
    inspector?.querySelector<HTMLButtonElement>('.goal-todo-inspector-head button')?.focus({ preventScroll: true });
    inspector?.scrollIntoView({ block: 'start' });
  }, [inspected, focusReady]);

  const change = (patch: Partial<Browse>) => {
    setBrowse(b => ({ ...b, ...patch }));
  };
  const lanes = useMemo(() => data ? laneTasks(data, browse) : null, [data, browse]);
  const allMonitors = useMemo(() => (data ? monitorTasks(data) : []), [data]);
  const monitors = useMemo(
    () => (data && (browse.filter === 'all' || browse.filter === 'open' || browse.filter === 'monitors')
      ? allMonitors.filter(task =>
          (browse.owner === 'all' || (task.owner ?? '') === browse.owner) &&
          (!browse.query.trim() || task.title.toLocaleLowerCase().includes(browse.query.trim().toLocaleLowerCase()) || task.id.toLocaleLowerCase().includes(browse.query.trim().toLocaleLowerCase())))
      : []),
    [data, allMonitors, browse],
  );
  const who = useMemo(() => data ? owners(data) : { ids: [], unassigned: false }, [data]);
  const actorAgents = useMemo(() => data ? knownAgents(data) : [], [data]);
  const allTasks = useMemo(() => data ? [...data.user.tasks, ...data.agent.tasks] : [], [data]);
  const knownTaskIds = useMemo(() => [...new Set(allTasks.map(item => item.id))], [allTasks]);
  const filtered = browse.query.trim() !== '' || browse.filter !== 'all' || browse.owner !== 'all';
  const toggle = (id: string) => setExpanded(current => current === id ? null : id);
  // "N more" only when nothing narrows the view: a filter hides rows on purpose, and the note would blame the core.
  const more = (g: TaskGroup, kind: 'open' | 'done') => filtered ? 0 : sumHidden(g, kind);

  const triggerReload = () => {
    setLocalRefresh(n => n + 1);
    onChanged?.();
  };

  const noRegisteredAgents = data?.registeredAgents !== undefined && data.registeredAgents.length === 0;

  const clearMonitorOutcomeForCard = (cardKey: string) => {
    setRunReceipts(prev => {
      if (!(cardKey in prev)) return prev;
      const next = { ...prev };
      delete next[cardKey];
      return next;
    });
    setRunFailures(prev => {
      if (!(cardKey in prev)) return prev;
      const next = { ...prev };
      delete next[cardKey];
      return next;
    });
  };

  const executeSharedMonitorRunNow = async (params: {
    requestGoalId: string;
    todoId: string;
    role: TaskRole;
    taskClass: string | null;
    agentId: string;
    boundAgent?: string | null;
    owner?: string | null;
    source: SharedMonitorRunSource;
    cardTarget?: CardMutationState;
    directCard?: boolean;
  }): Promise<SharedMonitorRunOutcome> => {
    const { requestGoalId, todoId, role, taskClass, agentId, boundAgent, owner, source, cardTarget, directCard } = params;
    const cardKey = cardActionKey(requestGoalId, todoId);
    if (inFlightRef.current.has(cardKey)) return { status: 'ignored' };
    const requestToken = ++requestSeqRef.current;
    inFlightRef.current.set(cardKey, requestToken);
    setInFlightByCard(prev => ({ ...prev, [cardKey]: { token: requestToken, kind: 'run_now' } }));
    clearMonitorOutcomeForCard(cardKey);
    if (source === 'card' && cardTarget && !directCard) {
      setCardMutation({ ...cardTarget, requestToken, busy: true, error: null, gate: null });
    } else {
      setCardMutation(prev => (prev && prev.cardKey === cardKey ? null : prev));
    }
    const errorCtx = { availableAgents: actorAgents, boundAgent: boundAgent ?? null, owner: owner ?? null };
    try {
      const result = await executeTodoMutationOneClick(token, {
        goalId: requestGoalId,
        todoId,
        role,
        taskClass,
        kind: 'run_now',
        summary: `Run monitor ${todoId} now`,
        agentId: agentId.trim() || undefined,
      }, mountAbortRef.current?.signal);
      if (!mountedRef.current || inFlightRef.current.get(cardKey) !== requestToken) return { status: 'ignored' };
      if (activeGoalIdRef.current !== requestGoalId) return { status: 'ignored' };
      const outcomeSeq = ++runOutcomeSeqRef.current;
      if (result.stale) {
        const error = t('loopx.tasks.mutation.stale');
        setRunFailures(prev => ({ ...prev, [cardKey]: { seq: outcomeSeq, error, gate: null, source } }));
        if (source === 'card' && cardTarget) {
          setCardMutation({ ...cardTarget, requestToken, busy: false, error, gate: null });
        }
        return { status: 'stale', seq: outcomeSeq, error };
      }
      if (result.error || result.status === 'failed') {
        const error = localizeTodoMutationError(result.error, errorCtx) ?? result.status;
        setRunFailures(prev => ({ ...prev, [cardKey]: { seq: outcomeSeq, error, gate: null, source } }));
        if (source === 'card' && cardTarget) {
          setCardMutation({ ...cardTarget, requestToken, busy: false, error, gate: null });
        }
        return { status: 'failed', seq: outcomeSeq, error };
      }
      const message = formatMonitorRunReceipt(result);
      setRunReceipts(prev => ({ ...prev, [cardKey]: { seq: outcomeSeq, message, source } }));
      setCardMutation(prev => (
        prev && prev.cardKey === cardKey && (prev.requestToken === undefined || prev.requestToken === requestToken)
          ? null
          : prev
      ));
      triggerReload();
      return { status: 'applied', seq: outcomeSeq, message };
    } catch (cause) {
      if (!mountedRef.current || inFlightRef.current.get(cardKey) !== requestToken) return { status: 'ignored' };
      if (activeGoalIdRef.current !== requestGoalId) return { status: 'ignored' };
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return { status: 'ignored' };
      const outcomeSeq = ++runOutcomeSeqRef.current;
      if (cause instanceof TodoApiError && cause.code === 'action_stale') {
        const error = t('loopx.tasks.mutation.stale');
        setRunFailures(prev => ({ ...prev, [cardKey]: { seq: outcomeSeq, error, gate: null, source } }));
        if (source === 'card' && cardTarget) {
          setCardMutation({ ...cardTarget, requestToken, busy: false, error, gate: null });
        }
        return { status: 'stale', seq: outcomeSeq, error };
      }
      const gate = cause instanceof TodoApiError ? cause.gate : null;
      const raw = cause instanceof Error ? cause.message : String(cause);
      const error = gate ? null : localizeTodoMutationError(raw, errorCtx);
      setRunFailures(prev => ({ ...prev, [cardKey]: { seq: outcomeSeq, error, gate, source } }));
      if (source === 'card' && cardTarget) {
        setCardMutation({ ...cardTarget, requestToken, busy: false, error, gate });
      }
      return { status: 'error', seq: outcomeSeq, error, gate };
    } finally {
      if (inFlightRef.current.get(cardKey) === requestToken) {
        inFlightRef.current.delete(cardKey);
      }
      if (mountedRef.current) {
        setInFlightByCard(prev => {
          if (prev[cardKey]?.token !== requestToken) return prev;
          const next = { ...prev };
          delete next[cardKey];
          return next;
        });
      }
    }
  };

  const submitCardMutation = async (
    target: CardMutationState | null = cardMutation,
    options?: { direct?: boolean },
  ) => {
    if (!target) return;
    const { goalId: requestGoalId, cardKey, task, kind, decision, agentId, note, resumeWhen } = target;
    if (inFlightRef.current.has(cardKey)) return;
    if ((kind === 'claim' || kind === 'run_now') && noRegisteredAgents && !agentId.trim()) {
      setCardMutation({ ...target, busy: false, error: t('loopx.tasks.validation.noRegisteredAgents'), gate: null });
      return;
    }
    if ((kind === 'claim' || kind === 'run_now') && !agentId.trim()) {
      setCardMutation({ ...target, busy: false, error: t('loopx.tasks.validation.ownerRequired'), gate: null });
      return;
    }
    if (task.role === 'user' && kind !== 'archive' && !agentId.trim()) {
      setCardMutation({ ...target, busy: false, error: noRegisteredAgents ? t('loopx.tasks.validation.noRegisteredAgents') : t('loopx.tasks.validation.actorRequired'), gate: null });
      return;
    }
    if (kind === 'block' && !note.trim()) {
      setCardMutation({ ...target, busy: false, error: t('loopx.tasks.validation.reasonRequired'), gate: null });
      return;
    }
    if (kind === 'defer' && !resumeWhen.trim()) {
      setCardMutation({ ...target, busy: false, error: t('loopx.tasks.validation.resumeWhenRequired'), gate: null });
      return;
    }
    if (kind === 'run_now') {
      await executeSharedMonitorRunNow({
        requestGoalId,
        todoId: task.id,
        role: task.role,
        taskClass: task.taskClass,
        agentId,
        boundAgent: task.boundAgent,
        owner: task.owner,
        source: 'card',
        cardTarget: target,
        directCard: options?.direct,
      });
      return;
    }
    const requestToken = ++requestSeqRef.current;
    inFlightRef.current.set(cardKey, requestToken);
    setInFlightByCard(prev => ({ ...prev, [cardKey]: { token: requestToken, kind } }));
    if (options?.direct) {
      setCardMutation(prev => (prev && prev.cardKey === cardKey ? null : prev));
    } else {
      setCardMutation({ ...target, requestToken, busy: true, error: null, gate: null });
    }
    const errorCtx = { availableAgents: actorAgents, boundAgent: task.boundAgent, owner: task.owner };
    try {
      const result = await executeTodoMutationOneClick(token, {
        goalId: requestGoalId,
        todoId: task.id,
        role: task.role,
        taskClass: task.taskClass,
        kind,
        decision,
        summary: kind === 'resolve' && decision
          ? `Resolve user task ${task.id}: ${decision}`
          : `Update task ${task.id}: ${kind}`,
        agentId: agentId.trim() || undefined,
        note: note.trim() || undefined,
        resumeWhen: resumeWhen.trim() || undefined,
      }, mountAbortRef.current?.signal);
      if (!mountedRef.current || inFlightRef.current.get(cardKey) !== requestToken) return;
      if (activeGoalIdRef.current !== requestGoalId) return;
      if (result.stale) {
        setCardMutation({ ...target, requestToken, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null });
        return;
      }
      if (result.error || result.status === 'failed') {
        setCardMutation({ ...target, requestToken, busy: false, error: localizeTodoMutationError(result.error, errorCtx) ?? result.status, gate: null });
        return;
      }
      setCardMutation(prev => (
        prev && prev.cardKey === cardKey && (prev.requestToken === undefined || prev.requestToken === requestToken)
          ? null
          : prev
      ));
      triggerReload();
    } catch (cause) {
      if (!mountedRef.current || inFlightRef.current.get(cardKey) !== requestToken) return;
      if (activeGoalIdRef.current !== requestGoalId) return;
      if (cause instanceof TodoApiError && cause.code === 'action_cancelled') return;
      if (cause instanceof TodoApiError && cause.code === 'action_stale') {
        setCardMutation({ ...target, requestToken, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null });
        return;
      }
      const gate = cause instanceof TodoApiError ? cause.gate : null;
      const raw = cause instanceof Error ? cause.message : String(cause);
      setCardMutation({ ...target, requestToken, busy: false, error: gate ? null : localizeTodoMutationError(raw, errorCtx), gate });
    } finally {
      if (inFlightRef.current.get(cardKey) === requestToken) {
        inFlightRef.current.delete(cardKey);
      }
      if (mountedRef.current) {
        setInFlightByCard(prev => {
          if (prev[cardKey]?.token !== requestToken) return prev;
          const next = { ...prev };
          delete next[cardKey];
          return next;
        });
      }
    }
  };

  const startCardMutation = (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => {
    const cardKey = cardActionKey(goalId, task.id);
    if (inFlightRef.current.has(cardKey)) return;
    const next: CardMutationState = {
      goalId,
      cardKey,
      taskKey: `${task.role}:${task.id}`,
      task,
      kind,
      decision,
      agentId: defaultTodoActorAgent(task, actorAgents, data?.registeredAgents !== undefined),
      note: '',
      resumeWhen: kind === 'defer' && !task.resumeWhen && task.role === 'user' ? nextMorningResumeWhen() : (task.resumeWhen ?? ''),
      busy: false,
      error: null,
      gate: null,
    };
    if (kind === 'archive' || (kind === 'run_now' && Boolean(task.owner))) {
      void submitCardMutation(next, { direct: true });
      return;
    }
    setCardMutation(next);
  };

  if (loading && !data) return <div className="loading-note">{t('common.loading')}</div>;
  const readFailure = <p role="alert" className="goal-failure">{failureLabel(failure)}{' '}
    <button type="button" className="goal-task-btn" onClick={() => setLocalRefresh(n => n + 1)}>{t('common.retry')}</button>
  </p>;
  if (!data || !lanes) return readFailure;

  const showUser = browse.filter === 'all' || browse.filter === 'needsYou';
  const showTodo = browse.filter !== 'needsYou' && browse.filter !== 'done' && browse.filter !== 'monitors';
  const showMonitors = monitors.length > 0 || browse.filter === 'monitors';
  const showDone = browse.filter === 'all' || browse.filter === 'done';
  const visibleFilters = allMonitors.length > 0 || browse.filter === 'monitors'
    ? TASK_FILTERS
    : TASK_FILTERS.filter(filter => filter !== 'monitors');
  const total = lanes.needsYou.length + lanes.todo.length + monitors.length + lanes.done.length;
  const hiddenDone = more(data.agent, 'done') + more(data.user, 'done');
  const ownerOptions = [
    { id: 'all', label: t('loopx.tasks.allOwners', who.ids.length) },
    ...(who.unassigned ? [{ id: '', label: t('loopx.tasks.unassigned') }] : []),
    ...who.ids.map(id => ({ id, label: id })),
  ];

  const openInspectorById = (todoId: string, preferredRole?: TaskRole, followLink = false) => {
    const matched = allTasks.find(item => item.id === todoId);
    const target = { todoId, role: preferredRole ?? matched?.role };
    setInspectionPath(path => {
      if (!followLink) return [target];
      const index = path.findIndex(item => item.todoId === todoId);
      return index < 0 ? [...path, target] : path.slice(0, index + 1);
    });
  };

  return <section ref={section} className={`goal-tasks is-${mode}`} aria-label={t('loopx.tasks.title')}>
    {failure && readFailure}

    <header className="goal-tasks-toolbar">
      <div className="goal-tasks-view-toggle" role="group" aria-label={t('loopx.tasks.view')}>
        <button type="button" aria-pressed={mode === 'list'} onClick={() => setMode('list')}>{t('loopx.tasks.list')}</button>
        <button type="button" aria-pressed={mode === 'map'} onClick={() => setMode('map')}>{t('loopx.tasks.map.tab')}</button>
      </div>
      {!readOnly ? (
        <button
          type="button"
          className="goal-task-btn is-primary"
          aria-expanded={createOpen}
          onClick={() => setCreateOpen(open => !open)}
        >
          {createOpen ? t('loopx.tasks.create.close') : t('loopx.tasks.create.open')}
        </button>
      ) : null}
    </header>

    {!readOnly && createOpen ? (
      <CreateTodoPanel
        token={token}
        goalId={goalId}
        availableAgents={actorAgents}
        knownTasks={allTasks}
        signal={mountAbortRef.current?.signal}
        isCurrentGoal={() => activeGoalIdRef.current === goalId && mountedRef.current}
        onOpenTaskSession={onOpenTaskSession}
        onCreated={(keepOpen) => {
          if (!keepOpen) setCreateOpen(false);
          triggerReload();
        }}
        onCancel={() => setCreateOpen(false)}
      />
    ) : null}

    {mode === 'map' ? (
      <GoalDeliveryWorkMap
        token={token}
        goal={data}
        selectedTodoId={inspected?.todoId ?? null}
        onSelectTodo={(todoId, role) => openInspectorById(todoId, role)}
      />
    ) : (
      <>
        <div className="goal-tasks-controls">
          <input type="search" maxLength={256} value={browse.query} aria-label={t('loopx.tasks.search')} placeholder={t('loopx.tasks.search')} onChange={e => change({ query: e.target.value })} />
          <div className="goal-tasks-filters" role="group" aria-label={t('loopx.tasks.filterLabel')}>
            {visibleFilters.map(filter => <button key={filter} type="button" aria-pressed={browse.filter === filter} onClick={() => change({ filter })}>{filterLabel(filter)}</button>)}
            {filtered ? <button type="button" onClick={() => change({ query: '', filter: 'all', owner: 'all' })}>{t('loopx.tasks.clear')}</button> : null}
          </div>
          {who.ids.length + (who.unassigned ? 1 : 0) > 1 || browse.owner !== 'all' ? <Popover label={t('loopx.tasks.owner')} triggerClassName="goal-tasks-owner"
            trigger={<><span>{ownerOptions.find(option => option.id === browse.owner)?.label ?? browse.owner}</span><IconChevron size={12} open={false} /></>}>
            {close => ownerOptions.map(option => <button key={option.id} type="button" role="menuitemradio" className="pop-item" aria-checked={browse.owner === option.id}
              onClick={() => { change({ owner: option.id }); close(); }}><span className="pop-item-label">{option.label}</span>{browse.owner === option.id && <IconCheck size={14} />}</button>)}
          </Popover> : null}
        </div>
        <div className="goal-tasks-grouped">
          {showUser ? (
            <Lane
              goalId={goalId}
              label={t('loopx.tasks.lane.needsYou')}
              tone="attention"
              tasks={lanes.needsYou}
              hidden={more(data.user, 'open')}
              expanded={expanded}
              readOnly={readOnly}
              allowMonitorRunNow={allowMonitorRunNow}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              inFlightByCard={inFlightByCard}
              outcomeIndex={outcomeIndex}
              sessionsByTodo={sessionsByTodo}
              sessionRead={sessionRead}
              onOpenTaskSession={onOpenTaskSession}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onSubmitMutation={() => void submitCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={laneRenderActions}
              empty={t('loopx.tasks.empty.needsYou')}
            />
          ) : null}
          {showTodo ? (
            <Lane
              goalId={goalId}
              label={t('loopx.tasks.lane.todo')}
              tone="progress"
              tasks={lanes.todo}
              hidden={more(data.agent, 'open')}
              expanded={expanded}
              readOnly={readOnly}
              allowMonitorRunNow={allowMonitorRunNow}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              inFlightByCard={inFlightByCard}
              outcomeIndex={outcomeIndex}
              sessionsByTodo={sessionsByTodo}
              sessionRead={sessionRead}
              onOpenTaskSession={onOpenTaskSession}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onSubmitMutation={() => void submitCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={laneRenderActions}
              empty={t('loopx.tasks.empty.todo')}
            />
          ) : null}
          {showMonitors ? (
            <Lane
              goalId={goalId}
              label={t('loopx.monitors.lane')}
              tone="progress"
              tasks={monitors}
              hidden={0}
              expanded={expanded}
              readOnly={readOnly}
              allowMonitorRunNow={allowMonitorRunNow}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              inFlightByCard={inFlightByCard}
              runReceipts={runReceipts}
              runFailures={runFailures}
              outcomeIndex={outcomeIndex}
              sessionsByTodo={sessionsByTodo}
              sessionRead={sessionRead}
              onOpenTaskSession={onOpenTaskSession}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onSubmitMutation={() => void submitCardMutation()}
              onCancelMutation={() => {
                if (cardMutation?.kind === 'run_now') clearMonitorOutcomeForCard(cardMutation.cardKey);
                setCardMutation(null);
              }}
              renderActions={renderActions}
              empty={t('loopx.monitors.empty')}
            />
          ) : null}
          {showDone ? (
            <Lane
              goalId={goalId}
              label={t('loopx.tasks.lane.done')}
              tone="done"
              tasks={lanes.done}
              hidden={hiddenDone}
              expanded={expanded}
              readOnly={readOnly}
              allowMonitorRunNow={allowMonitorRunNow}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              inFlightByCard={inFlightByCard}
              outcomeIndex={outcomeIndex}
              sessionsByTodo={sessionsByTodo}
              sessionRead={sessionRead}
              onOpenTaskSession={onOpenTaskSession}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onSubmitMutation={() => void submitCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={laneRenderActions}
              empty={t('loopx.tasks.empty.done')}
              footer={
                <CompletedHistoryPanel
                  token={token}
                  goalId={goalId}
                  agentFilter={browse.owner}
                  hiddenDone={hiddenDone}
                  refreshKey={effectiveRefresh}
                  onInspect={(todoId, role) => openInspectorById(todoId, role)}
                />
              }
            />
          ) : null}
        </div>
        {total === 0 && filtered ? <p className="goal-task-empty" role="status">{t('loopx.tasks.noMatch')}</p> : null}
      </>
    )}

    {inspected ? (
      <GoalTodoInspector
        token={token}
        refreshKey={refreshKey}
        goalId={goalId}
        todoId={inspected.todoId}
        role={inspected.role}
        editContext={editContext}
        readOnly={readOnly}
        allowMonitorRunNow={allowMonitorRunNow}
        availableAgents={actorAgents}
        hasExplicitRegisteredAgents={data?.registeredAgents !== undefined}
        knownTaskIds={knownTaskIds}
        sessions={sessionsByTodo.get(inspected.todoId)}
        sessionsFailed={sessionRead.failed}
        onOpenTaskSession={onOpenTaskSession}
        sourceOutcomeId={inspected === focusTask ? focusTask?.outcomeId : undefined}
        outcomeIndex={outcomeIndex}
        onRetryOutcomes={() => setOutcomeReloadNonce(n => n + 1)}
        onOpenAcceptanceOutcome={onOpenAcceptanceOutcome}
        sharedMonitorRun={{
          busy: Boolean(inFlightByCard[cardActionKey(goalId, inspected.todoId)]),
          receipt: runReceipts[cardActionKey(goalId, inspected.todoId)] ?? null,
          failure: runFailures[cardActionKey(goalId, inspected.todoId)] ?? null,
          runNow: params => executeSharedMonitorRunNow({
            requestGoalId: params.goalId,
            todoId: params.todoId,
            role: params.role,
            taskClass: params.taskClass,
            agentId: params.agentId,
            boundAgent: params.boundAgent,
            owner: params.owner,
            source: 'inspector',
          }),
        }}
        onClose={() => setInspectionPath([])}
        onMutated={triggerReload}
        onSelectTodo={(nextId, nextRole) => openInspectorById(nextId, nextRole, true)}
        navigation={inspectionPath.length > 1 && (
          <nav className="goal-task-trail" aria-label={t('loopx.tasks.inspector.trail')}>
            <span>{t('loopx.tasks.inspector.returnTo')}</span>
            {inspectionPath.slice(0, -1).map(({ todoId, role }, index) => {
              const task = allTasks.find(item => item.id === todoId && (!role || item.role === role));
              const label = task ? goalDisplayTitle(task.title) : todoId;
              return (
                <button
                  type="button"
                  key={todoId}
                  title={task ? `${label} (${todoId})` : todoId}
                  onClick={() => setInspectionPath(path => path.slice(0, index + 1))}
                >
                  {label}
                </button>
              );
            })}
          </nav>
        )}
      />
    ) : null}
  </section>;
}
