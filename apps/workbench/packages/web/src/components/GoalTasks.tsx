import { useEffect, useMemo, useState, type ReactNode } from 'react';
import { formatDateTime, t } from '../i18n';
import {
  applyGoalTodo,
  applyTodoMutation,
  DEFAULT_BROWSE,
  defaultTodoActorAgent,
  dryRunGoalTodo,
  fetchCompletedGoalTodos,
  fetchGoalTasks,
  isUserGateTask,
  knownAgents,
  laneTasks,
  monitorTasks,
  nextMorningResumeWhen,
  owners,
  previewTodoMutation,
  TASK_FILTERS,
  TodoApiError,
  type Browse,
  type GateDecisionOutcome,
  type GoalTasks as GoalTasksData,
  type Task,
  type TaskFilter,
  type TaskGroup,
  type TaskRole,
  type TodoActionGate,
  type TodoActionProposal,
  type TodoCreateResult,
  type TodoMutationKind,
} from '../loopx/tasks';
import { failureLabel, loopxFailureOf, type LoopxStatusFailure } from '../loopx/status';
import { Popover } from './Popover';
import { IconCheck, IconChevron } from './icons';
import { GoalTodoInspector, localizeTodoMutationError } from './GoalTodoInspector';
import { GoalDeliveryWorkMap } from './GoalDeliveryWorkMap';

const REFRESH_MS = 15000;
const PRIORITIES = ['', 'P0', 'P1', 'P2', 'P3', 'P4'] as const;

type DisplayMode = 'list' | 'map';

interface CardMutationState {
  taskKey: string;
  task: Task;
  kind: TodoMutationKind;
  decision?: GateDecisionOutcome;
  agentId: string;
  note: string;
  resumeWhen: string;
  proposal: TodoActionProposal | null;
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
        // A failed refresh keeps the rows already on screen; the failure is shown beside them.
        setState(prev => ({ data: prev.data, failure: loopxFailureOf(cause), loading: false }));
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
  onCreated,
  onCancel,
}: {
  token: string | undefined;
  goalId: string;
  availableAgents: string[];
  knownTasks: Task[];
  onCreated: () => void;
  onCancel: () => void;
}) {
  const [text, setText] = useState('');
  const [role, setRole] = useState<TaskRole>('agent');
  const [priority, setPriority] = useState<string>('');
  const [claimedBy, setClaimedBy] = useState('');
  const [prereqId, setPrereqId] = useState('');
  const [preview, setPreview] = useState<TodoCreateResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const resetPreview = () => {
    setPreview(null);
    setError(null);
  };

  const draftInput = () => ({
    goalId,
    text: text.trim(),
    role,
    priority: priority || undefined,
    claimedBy: role === 'agent' && claimedBy.trim() ? claimedBy.trim() : undefined,
    resumeWhen: prereqId ? `todo_done:${prereqId}` : undefined,
  });

  const handleDryRun = async () => {
    if (!text.trim()) {
      setError(t('loopx.tasks.validation.textRequired'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await dryRunGoalTodo(token, draftInput());
      setPreview(result);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setBusy(false);
    }
  };

  const handleApply = async () => {
    if (!preview?.previewId) return;
    setBusy(true);
    setError(null);
    try {
      await applyGoalTodo(token, { ...draftInput(), previewId: preview.previewId });
      setText('');
      setPriority('');
      setClaimedBy('');
      setPrereqId('');
      setPreview(null);
      onCreated();
    } catch (cause) {
      const message = cause instanceof TodoApiError && cause.status === 409
        ? t('loopx.tasks.create.stale')
        : (cause instanceof Error ? cause.message : String(cause));
      setPreview(null);
      setError(message);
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
            onChange={e => { setText(e.target.value); resetPreview(); }}
          />
        </label>

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.roleLabel')}</span>
          <select value={role} onChange={e => { setRole(e.target.value === 'user' ? 'user' : 'agent'); resetPreview(); }}>
            <option value="agent">{t('loopx.tasks.role.agent')}</option>
            <option value="user">{t('loopx.tasks.role.user')}</option>
          </select>
        </label>

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.priorityLabel')}</span>
          <select value={priority} onChange={e => { setPriority(e.target.value); resetPreview(); }}>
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
              onChange={e => { setClaimedBy(e.target.value); resetPreview(); }}
            />
            <datalist id={`create-agents-${goalId}`}>
              {availableAgents.map(agent => <option key={agent} value={agent} />)}
            </datalist>
          </label>
        ) : null}

        <label className="goal-task-field">
          <span>{t('loopx.tasks.create.dependsOnLabel')}</span>
          <select value={prereqId} onChange={e => { setPrereqId(e.target.value); resetPreview(); }}>
            <option value="">{t('loopx.tasks.create.dependsOnNone')}</option>
            {knownTasks.map(item => (
              <option key={`${item.role}:${item.id}`} value={item.id}>{item.title} ({item.id})</option>
            ))}
          </select>
        </label>
      </div>

      {error ? <p role="alert" className="goal-failure">{error}</p> : null}

      {preview ? (
        <div className="goal-task-preview-box" data-testid="goal-task-create-preview">
          <p>
            <strong>{preview.alreadyExists ? t('loopx.tasks.create.alreadyExists') : t('loopx.tasks.preview.ready')}</strong>{' '}
            {preview.todo ? `${preview.todo.text} (${preview.todo.todoId})` : text.trim()}
          </p>
          <div className="goal-task-action-row">
            {!preview.alreadyExists && preview.previewId ? (
              <button type="button" className="goal-task-btn is-primary" disabled={busy} onClick={() => void handleApply()}>
                {busy ? t('common.loading') : t('loopx.tasks.create.confirm')}
              </button>
            ) : null}
            <button type="button" className="goal-task-btn" disabled={busy} onClick={() => setPreview(null)}>
              {t('common.cancel')}
            </button>
          </div>
        </div>
      ) : (
        <div className="goal-task-action-row">
          <button type="button" className="goal-task-btn is-primary" disabled={busy} onClick={() => void handleDryRun()}>
            {busy ? t('common.loading') : t('loopx.tasks.create.preview')}
          </button>
          <button type="button" className="goal-task-btn" disabled={busy} onClick={onCancel}>
            {t('common.cancel')}
          </button>
        </div>
      )}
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

  useEffect(() => {
    setItems([]);
    setTotal(null);
    setNextCursor(null);
    setError(null);
    setExpired(false);
  }, [goalId, agentFilter, refreshKey]);

  useEffect(() => {
    if (!open) return;
    let alive = true;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setExpired(false);
    void fetchCompletedGoalTodos(token, goalId, {
      query: activeQuery,
      agentId: agentFilter && agentFilter !== 'all' ? agentFilter : undefined,
      signal: controller.signal,
    }).then(
      page => {
        if (!alive) return;
        setItems(page.items);
        setTotal(page.total);
        setNextCursor(page.nextCursor);
        setLoading(false);
      },
      cause => {
        if (!alive || controller.signal.aborted) return;
        setExpired(cause instanceof TodoApiError && cause.status === 409);
        setError(cause instanceof Error ? cause.message : String(cause));
        setLoading(false);
      },
    );
    return () => {
      alive = false;
      controller.abort();
    };
  }, [open, token, goalId, agentFilter, activeQuery, refreshKey, epoch]);

  const loadMore = async () => {
    if (!nextCursor || loading) return;
    setLoading(true);
    setError(null);
    setExpired(false);
    try {
      const page = await fetchCompletedGoalTodos(token, goalId, {
        query: activeQuery,
        agentId: agentFilter && agentFilter !== 'all' ? agentFilter : undefined,
        cursor: nextCursor,
      });
      setItems(prev => [...prev, ...page.items.filter(next => !prev.some(existing => existing.id === next.id))]);
      setTotal(page.total);
      setNextCursor(page.nextCursor);
    } catch (cause) {
      setExpired(cause instanceof TodoApiError && cause.status === 409);
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setLoading(false);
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
                    <strong>{item.title}</strong>
                    <small>
                      {item.priority ? <span className={`goal-task-priority is-${item.priority.toLowerCase()}`}>{item.priority}</span> : null}
                      <span>{item.owner ?? t('loopx.tasks.unassigned')}</span>
                      {item.completedAt ? <span>{item.completedAt}</span> : null}
                    </small>
                  </button>
                </li>
              ))}
            </ul>
          ) : !loading && !error ? (
            <p className="goal-task-empty">{t('loopx.tasks.history.empty')}</p>
          ) : null}

          <div className="goal-task-history-foot">
            {loading ? <span role="status">{t('common.loading')}</span> : null}
            {!loading && nextCursor ? (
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

function TaskCard({
  task,
  expanded,
  readOnly,
  availableAgents,
  knownTaskIds,
  activeMutation,
  onToggle,
  onInspect,
  onStartMutation,
  onUpdateMutation,
  onPreviewMutation,
  onApplyMutation,
  onCancelMutation,
  renderActions,
}: {
  task: Task;
  expanded: boolean;
  readOnly: boolean;
  availableAgents: string[];
  knownTaskIds: string[];
  activeMutation: CardMutationState | null;
  onToggle: () => void;
  onInspect: () => void;
  onStartMutation: (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => void;
  onUpdateMutation: (patch: Partial<CardMutationState>) => void;
  onPreviewMutation: () => void;
  onApplyMutation: () => void;
  onCancelMutation: () => void;
  renderActions?: (task: Task) => ReactNode;
}) {
  const reason = task.state === 'blocked' ? task.blockedReason : task.state === 'deferred' ? task.resumeWhen : null;
  const taskKey = `${task.role}:${task.id}`;
  const editingHere = activeMutation && activeMutation.taskKey === taskKey ? activeMutation : null;

  return <div className={`goal-task is-${task.state}${expanded ? ' is-expanded' : ''}`} data-task-id={task.id} data-role={task.role}>
    <button type="button" className="goal-task-main" aria-expanded={expanded} onClick={onToggle}>
      <strong>{task.title}</strong>
      <small>
        {task.priority ? <span className={`goal-task-priority is-${task.priority.toLowerCase()}`}>{task.priority}</span> : null}
        <span className={`goal-task-state is-${task.state}`}>{task.role === 'user' && task.state === 'open' ? t('loopx.tasks.needsYou') : t(`loopx.tasks.state.${task.state}`)}</span>
        <span>{task.role === 'user' ? t('loopx.tasks.you') : task.owner ?? t('loopx.tasks.unassigned')}</span>
        {task.taskClass === 'continuous_monitor' && task.cadence ? <span className="goal-task-chip">{t('loopx.monitors.cadence')}: {task.cadence}</span> : null}
        {task.taskClass === 'continuous_monitor' ? <span className="goal-task-chip">{t('loopx.monitors.nextWakeup')}: {formatMonitorTime(task.nextDueAt)}</span> : null}
        {task.taskClass === 'continuous_monitor' && task.watchOnly ? <span className="goal-task-chip">{t('loopx.monitors.watchOnly')}</span> : null}
        {task.dependsOn.length > 0 ? <span className="goal-task-dep-pill">{t('loopx.tasks.dependsCount', task.dependsOn.length)}</span> : null}
        {task.blocks.length > 0 ? <span className="goal-task-dep-pill">{t('loopx.tasks.blocksCount', task.blocks.length)}</span> : null}
      </small>
      {reason ? <span className="goal-task-reason">{reason}</span> : null}
    </button>

    <div className="goal-task-actions" data-slot="task-actions">
      <button type="button" className="goal-task-btn" onClick={onInspect}>{t('loopx.tasks.action.inspect')}</button>
      {!readOnly && task.role === 'agent' && task.state !== 'done' ? (
        <>
          {!task.owner ? <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'claim')}>{t('loopx.tasks.action.claim')}</button> : null}
          <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'complete')}>{t('loopx.tasks.action.complete')}</button>
          {task.state === 'open' ? (
            <>
              <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'block')}>{t('loopx.tasks.action.block')}</button>
              <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'defer')}>{t('loopx.tasks.action.defer')}</button>
            </>
          ) : (
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resume')}>{t('loopx.tasks.action.resume')}</button>
          )}
        </>
      ) : null}
      {!readOnly && task.role === 'user' && task.state !== 'done' ? (
        isUserGateTask(task.taskClass) ? (
          <>
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resolve', 'approve')}>{t('loopx.tasks.action.approve')}</button>
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resolve', 'reject')}>{t('loopx.tasks.action.reject')}</button>
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
          </>
        ) : (
          <>
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'complete')}>{t('loopx.tasks.action.complete')}</button>
            {task.state === 'deferred' ? (
              <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resume')}>{t('loopx.tasks.action.resume')}</button>
            ) : (
              <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'defer')}>{t('loopx.tasks.action.defer')}</button>
            )}
            <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'resolve', 'cancel')}>{t('loopx.tasks.action.cancel')}</button>
          </>
        )
      ) : null}
      {!readOnly && task.state === 'done' && !task.archived ? (
        <button type="button" className="goal-task-btn" onClick={() => onStartMutation(task, 'archive')}>{t('loopx.tasks.action.archive')}</button>
      ) : null}
      {renderActions ? renderActions(task) : null}
    </div>

    {editingHere ? (
      <div className="goal-task-inline-confirm" data-card-mutation={editingHere.kind} data-card-decision={editingHere.decision ?? undefined}>
        {(editingHere.kind === 'claim' || (task.role === 'user' && editingHere.kind !== 'archive')) ? (
          <label className="goal-task-field">
            <span>{editingHere.kind === 'claim' ? t('loopx.tasks.owner') : t('loopx.tasks.field.actorLabel')}</span>
            <input
              type="text"
              value={editingHere.agentId}
              list={`card-agents-${task.id}`}
              placeholder={t('loopx.tasks.field.ownerPlaceholder')}
              onChange={e => onUpdateMutation({ agentId: e.target.value, proposal: null, error: null, gate: null })}
            />
            <datalist id={`card-agents-${task.id}`}>
              {availableAgents.map(agent => <option key={agent} value={agent} />)}
            </datalist>
          </label>
        ) : null}

        {editingHere.kind === 'defer' ? (
          <label className="goal-task-field">
            <span>{t('loopx.tasks.field.resumeWhen')}</span>
            <input
              type="text"
              value={editingHere.resumeWhen}
              list={`card-deps-${task.id}`}
              placeholder={t('loopx.tasks.field.resumeWhenPlaceholder')}
              onChange={e => onUpdateMutation({ resumeWhen: e.target.value, proposal: null, error: null, gate: null })}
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
              onChange={e => onUpdateMutation({ note: e.target.value, proposal: null, error: null, gate: null })}
            />
          </label>
        ) : null}

        {editingHere.gate ? (
          <div role="alert" className="goal-task-gate" data-gate-kind={editingHere.gate.kind ?? 'protected_action'}>
            {editingHere.gate.summary ? <p><strong>{editingHere.gate.summary}</strong></p> : null}
            {editingHere.gate.nextAction ? <p className="goal-task-gate-next">{editingHere.gate.nextAction}</p> : null}
          </div>
        ) : editingHere.error ? <p role="alert" className="goal-failure">{editingHere.error}</p> : null}

        {editingHere.proposal ? (
          <div className="goal-task-preview-box">
            <p><strong>{t('loopx.tasks.preview.ready')}</strong> {editingHere.proposal.summary}</p>
            <div className="goal-task-action-row">
              <button type="button" className="goal-task-btn is-primary" disabled={editingHere.busy} onClick={onApplyMutation}>
                {editingHere.busy ? t('common.loading') : t('loopx.tasks.preview.confirm')}
              </button>
              <button type="button" className="goal-task-btn" disabled={editingHere.busy} onClick={onCancelMutation}>
                {t('common.cancel')}
              </button>
            </div>
          </div>
        ) : (
          <div className="goal-task-action-row">
            <button type="button" className="goal-task-btn is-primary" disabled={editingHere.busy} onClick={onPreviewMutation}>
              {editingHere.busy ? t('common.loading') : t('loopx.tasks.preview.run')}
            </button>
            <button type="button" className="goal-task-btn" disabled={editingHere.busy} onClick={onCancelMutation}>
              {t('common.cancel')}
            </button>
          </div>
        )}
      </div>
    ) : null}

    {expanded ? <dl className="goal-task-details">
      <div><dt>{t('loopx.tasks.id')}</dt><dd><code>{task.id}</code></dd></div>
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
  label,
  tone,
  tasks,
  hidden,
  expanded,
  readOnly,
  availableAgents,
  knownTaskIds,
  activeMutation,
  onToggle,
  onInspect,
  onStartMutation,
  onUpdateMutation,
  onPreviewMutation,
  onApplyMutation,
  onCancelMutation,
  renderActions,
  empty,
  footer,
}: {
  label: string;
  tone: 'attention' | 'progress' | 'done';
  tasks: Task[];
  hidden: number;
  expanded: string | null;
  readOnly: boolean;
  availableAgents: string[];
  knownTaskIds: string[];
  activeMutation: CardMutationState | null;
  onToggle: (id: string) => void;
  onInspect: (task: Task) => void;
  onStartMutation: (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => void;
  onUpdateMutation: (patch: Partial<CardMutationState>) => void;
  onPreviewMutation: () => void;
  onApplyMutation: () => void;
  onCancelMutation: () => void;
  renderActions?: (task: Task) => ReactNode;
  empty: string;
  footer?: ReactNode;
}) {
  const body = <>
    {tasks.map(task => (
      <TaskCard
        key={`${task.role}:${task.id}`}
        task={task}
        expanded={expanded === task.id}
        readOnly={readOnly}
        availableAgents={availableAgents}
        knownTaskIds={knownTaskIds}
        activeMutation={activeMutation}
        onToggle={() => onToggle(task.id)}
        onInspect={() => onInspect(task)}
        onStartMutation={onStartMutation}
        onUpdateMutation={onUpdateMutation}
        onPreviewMutation={onPreviewMutation}
        onApplyMutation={onApplyMutation}
        onCancelMutation={onCancelMutation}
        renderActions={renderActions}
      />
    ))}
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
export function GoalTasks({ token, goalId, refreshKey = 0, readOnly = false, allowMonitorRunNow = false, renderActions, onOpenReport, onChanged }: {
  token: string | undefined;
  goalId: string;
  /** Bump to reload the rows after a write. */
  refreshKey?: number;
  /** Read-only Goals hide all creation and mutation controls. */
  readOnly?: boolean;
  /** Allow explicit preview/confirm `Run now` on open continuous_monitor items even when readOnly (e.g. unbound Core Steward Goals). */
  allowMonitorRunNow?: boolean;
  /** Optional extra per-card action buttons. */
  renderActions?: (task: Task) => ReactNode;
  /** Open a periodic report review inside GoalReports. */
  onOpenReport?: (todoId: string) => void;
  /** Called after any todo creation or mutation succeeds so parent summaries refresh. */
  onChanged?: () => void;
}) {
  const [localRefresh, setLocalRefresh] = useState(0);
  const effectiveRefresh = refreshKey + localRefresh;
  const { data, failure, loading } = useGoalTasks(token, goalId, effectiveRefresh);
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
  const [inspected, setInspected] = useState<{ todoId: string; role?: TaskRole } | null>(null);
  const [cardMutation, setCardMutation] = useState<CardMutationState | null>(null);

  useEffect(() => {
    setBrowse(b => ({ ...b, query: '', filter: 'all', owner: 'all' }));
    setExpanded(null);
    setCreateOpen(false);
    setInspected(null);
    setCardMutation(null);
    setMode('list');
  }, [goalId]);

  const change = (patch: Partial<Browse>) => {
    setBrowse(b => ({ ...b, ...patch }));
  };
  const lanes = useMemo(() => data ? laneTasks(data, browse) : null, [data, browse]);
  const monitors = useMemo(
    () => (data && (browse.filter === 'all' || browse.filter === 'open')
      ? monitorTasks(data).filter(task =>
          (browse.owner === 'all' || (task.owner ?? '') === browse.owner) &&
          (!browse.query.trim() || task.title.toLocaleLowerCase().includes(browse.query.trim().toLocaleLowerCase()) || task.id.toLocaleLowerCase().includes(browse.query.trim().toLocaleLowerCase())))
      : []),
    [data, browse],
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

  const startCardMutation = (task: Task, kind: TodoMutationKind, decision?: GateDecisionOutcome) => {
    setCardMutation({
      taskKey: `${task.role}:${task.id}`,
      task,
      kind,
      decision,
      agentId: defaultTodoActorAgent(task, actorAgents, data?.registeredAgents !== undefined),
      note: '',
      resumeWhen: kind === 'defer' && !task.resumeWhen && task.role === 'user' ? nextMorningResumeWhen() : (task.resumeWhen ?? ''),
      proposal: null,
      busy: false,
      error: null,
      gate: null,
    });
  };

  const noRegisteredAgents = data?.registeredAgents !== undefined && data.registeredAgents.length === 0;

  const previewCardMutation = async () => {
    if (!cardMutation) return;
    const { task, kind, decision, agentId, note, resumeWhen } = cardMutation;
    if (kind === 'claim' && noRegisteredAgents && !agentId.trim()) {
      setCardMutation(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.noRegisteredAgents'), gate: null } : prev));
      return;
    }
    if (kind === 'claim' && !agentId.trim()) {
      setCardMutation(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.ownerRequired'), gate: null } : prev));
      return;
    }
    if (task.role === 'user' && kind !== 'archive' && !agentId.trim()) {
      setCardMutation(prev => (prev ? { ...prev, error: noRegisteredAgents ? t('loopx.tasks.validation.noRegisteredAgents') : t('loopx.tasks.validation.actorRequired'), gate: null } : prev));
      return;
    }
    if (kind === 'block' && !note.trim()) {
      setCardMutation(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.reasonRequired'), gate: null } : prev));
      return;
    }
    if (kind === 'defer' && !resumeWhen.trim()) {
      setCardMutation(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.resumeWhenRequired'), gate: null } : prev));
      return;
    }
    setCardMutation(prev => (prev ? { ...prev, busy: true, error: null, gate: null } : prev));
    const errorCtx = { availableAgents: actorAgents, boundAgent: task.boundAgent, owner: task.owner };
    try {
      const proposal = await previewTodoMutation(token, {
        goalId,
        todoId: task.id,
        role: task.role,
        taskClass: task.taskClass,
        kind,
        decision,
        summary: kind === 'resolve' && decision ? `Resolve user task ${task.id}: ${decision}` : `Update task ${task.id}: ${kind}`,
        agentId: agentId.trim() || undefined,
        note: note.trim() || undefined,
        resumeWhen: resumeWhen.trim() || undefined,
      });
      const failed = Boolean(proposal.error) || proposal.status === 'failed';
      setCardMutation(prev => (prev ? {
        ...prev,
        proposal: failed ? null : proposal,
        busy: false,
        error: localizeTodoMutationError(proposal.error, errorCtx),
        gate: null,
      } : prev));
    } catch (cause) {
      const gate = cause instanceof TodoApiError ? cause.gate : null;
      const raw = cause instanceof Error ? cause.message : String(cause);
      setCardMutation(prev => (prev ? { ...prev, busy: false, error: gate ? null : localizeTodoMutationError(raw, errorCtx), gate } : prev));
    }
  };

  const applyCardMutation = async () => {
    if (!cardMutation?.proposal) return;
    setCardMutation(prev => (prev ? { ...prev, busy: true, error: null, gate: null } : prev));
    try {
      const result = await applyTodoMutation(token, cardMutation.proposal.proposalId);
      if (result.stale) {
        setCardMutation(prev => (prev ? { ...prev, proposal: null, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null } : prev));
        return;
      }
      if (result.error) {
        setCardMutation(prev => (prev ? { ...prev, busy: false, error: result.error, gate: null } : prev));
        return;
      }
      setCardMutation(null);
      triggerReload();
    } catch (cause) {
      if (cause instanceof TodoApiError && cause.code === 'action_stale') {
        setCardMutation(prev => (prev ? { ...prev, proposal: null, busy: false, error: t('loopx.tasks.mutation.stale'), gate: null } : prev));
        return;
      }
      const gate = cause instanceof TodoApiError ? cause.gate : null;
      const message = cause instanceof Error ? cause.message : String(cause);
      setCardMutation(prev => (prev ? { ...prev, proposal: gate ? null : prev.proposal, busy: false, error: gate ? null : message, gate } : prev));
    }
  };

  if (loading && !data) return <div className="loading-note">{t('common.loading')}</div>;
  if (!data || !lanes) return <p role="alert" className="goal-failure">{failureLabel(failure)}</p>;

  const showUser = browse.filter === 'all' || browse.filter === 'needsYou';
  const showTodo = browse.filter !== 'needsYou' && browse.filter !== 'done';
  const showDone = browse.filter === 'all' || browse.filter === 'done';
  const total = lanes.needsYou.length + lanes.todo.length + lanes.done.length;
  const hiddenDone = more(data.agent, 'done') + more(data.user, 'done');
  const ownerOptions = [
    { id: 'all', label: t('loopx.tasks.allOwners', who.ids.length) },
    ...(who.unassigned ? [{ id: '', label: t('loopx.tasks.unassigned') }] : []),
    ...who.ids.map(id => ({ id, label: id })),
  ];

  const openInspectorById = (todoId: string, preferredRole?: TaskRole) => {
    const matched = allTasks.find(item => item.id === todoId);
    setInspected({ todoId, role: preferredRole ?? matched?.role });
  };

  return <section className={`goal-tasks is-${mode}`} aria-label={t('loopx.tasks.title')}>
    {failure ? <p role="alert" className="goal-failure">{failureLabel(failure)}</p> : null}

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
        onCreated={() => {
          setCreateOpen(false);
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
            {TASK_FILTERS.map(filter => <button key={filter} type="button" aria-pressed={browse.filter === filter} onClick={() => change({ filter })}>{filterLabel(filter)}</button>)}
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
              label={t('loopx.tasks.lane.needsYou')}
              tone="attention"
              tasks={lanes.needsYou}
              hidden={more(data.user, 'open')}
              expanded={expanded}
              readOnly={readOnly}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onPreviewMutation={() => void previewCardMutation()}
              onApplyMutation={() => void applyCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={laneRenderActions}
              empty={t('loopx.tasks.empty.needsYou')}
            />
          ) : null}
          {showTodo ? (
            <Lane
              label={t('loopx.tasks.lane.todo')}
              tone="progress"
              tasks={lanes.todo}
              hidden={more(data.agent, 'open')}
              expanded={expanded}
              readOnly={readOnly}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onPreviewMutation={() => void previewCardMutation()}
              onApplyMutation={() => void applyCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={laneRenderActions}
              empty={t('loopx.tasks.empty.todo')}
            />
          ) : null}
          {monitors.length > 0 ? (
            <Lane
              label={t('loopx.monitors.lane')}
              tone="progress"
              tasks={monitors}
              hidden={0}
              expanded={expanded}
              readOnly={readOnly}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onPreviewMutation={() => void previewCardMutation()}
              onApplyMutation={() => void applyCardMutation()}
              onCancelMutation={() => setCardMutation(null)}
              renderActions={renderActions}
              empty={t('loopx.monitors.empty')}
            />
          ) : null}
          {showDone ? (
            <Lane
              label={t('loopx.tasks.lane.done')}
              tone="done"
              tasks={lanes.done}
              hidden={hiddenDone}
              expanded={expanded}
              readOnly={readOnly}
              availableAgents={actorAgents}
              knownTaskIds={knownTaskIds}
              activeMutation={cardMutation}
              onToggle={toggle}
              onInspect={task => openInspectorById(task.id, task.role)}
              onStartMutation={startCardMutation}
              onUpdateMutation={patch => setCardMutation(prev => (prev ? { ...prev, ...patch } : prev))}
              onPreviewMutation={() => void previewCardMutation()}
              onApplyMutation={() => void applyCardMutation()}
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
        goalId={goalId}
        todoId={inspected.todoId}
        role={inspected.role}
        readOnly={readOnly}
        allowMonitorRunNow={allowMonitorRunNow}
        availableAgents={actorAgents}
        hasExplicitRegisteredAgents={data?.registeredAgents !== undefined}
        knownTaskIds={knownTaskIds}
        onClose={() => setInspected(null)}
        onMutated={triggerReload}
        onSelectTodo={(nextId, nextRole) => openInspectorById(nextId, nextRole)}
      />
    ) : null}
  </section>;
}
