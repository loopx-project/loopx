import { useEffect, useState } from 'react';
import { t } from '../i18n';
import {
  applyTodoMutation,
  fetchGoalTodoDetail,
  previewTodoMutation,
  TodoApiError,
  type TaskRole,
  type TodoActionProposal,
  type TodoDetail,
  type TodoMutationKind,
} from '../loopx/tasks';

interface PendingActionState {
  kind: TodoMutationKind;
  decision?: 'approve' | 'reject' | 'cancel' | 'defer';
  agentId: string;
  note: string;
  resumeWhen: string;
  proposal: TodoActionProposal | null;
  busy: boolean;
  error: string | null;
}

function defaultAgent(detail: TodoDetail, availableAgents: string[]): string {
  return detail.owner ?? availableAgents[0] ?? '';
}

function actionSummary(kind: TodoMutationKind, detail: TodoDetail, decision?: string): string {
  if (detail.role === 'user' && decision) return `Resolve user task ${detail.todoId}: ${decision}`;
  return `Update task ${detail.todoId}: ${kind}`;
}

export function GoalTodoInspector({
  token,
  goalId,
  todoId,
  role,
  readOnly = false,
  availableAgents,
  knownTaskIds,
  onClose,
  onMutated,
  onSelectTodo,
}: {
  token: string | undefined;
  goalId: string;
  todoId: string;
  role: TaskRole;
  readOnly?: boolean;
  availableAgents: string[];
  knownTaskIds: string[];
  onClose: () => void;
  onMutated: () => void;
  onSelectTodo?: (nextTodoId: string, nextRole?: TaskRole) => void;
}) {
  const [detail, setDetail] = useState<TodoDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reloadNonce, setReloadNonce] = useState(0);
  const [pending, setPending] = useState<PendingActionState | null>(null);

  useEffect(() => {
    let alive = true;
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setPending(null);
    void fetchGoalTodoDetail(token, goalId, todoId, { role, signal: controller.signal }).then(
      data => {
        if (!alive) return;
        setDetail(data);
        setLoading(false);
      },
      cause => {
        if (!alive || controller.signal.aborted) return;
        setError(cause instanceof Error ? cause.message : String(cause));
        setLoading(false);
      },
    );
    return () => {
      alive = false;
      controller.abort();
    };
  }, [token, goalId, todoId, role, reloadNonce]);

  const startAction = (kind: TodoMutationKind, decision?: 'approve' | 'reject' | 'cancel' | 'defer') => {
    if (!detail) return;
    setPending({
      kind,
      decision,
      agentId: defaultAgent(detail, availableAgents),
      note: '',
      resumeWhen: detail.resumeWhen ?? '',
      proposal: null,
      busy: false,
      error: null,
    });
  };

  const runPreview = async () => {
    if (!detail || !pending) return;
    if (pending.kind === 'claim' && !pending.agentId.trim()) {
      setPending(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.ownerRequired') } : prev));
      return;
    }
    if (pending.kind === 'block' && !pending.note.trim()) {
      setPending(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.reasonRequired') } : prev));
      return;
    }
    if (pending.kind === 'defer' && detail.role === 'agent' && !pending.resumeWhen.trim()) {
      setPending(prev => (prev ? { ...prev, error: t('loopx.tasks.validation.resumeWhenRequired') } : prev));
      return;
    }
    setPending(prev => (prev ? { ...prev, busy: true, error: null } : prev));
    try {
      const proposal = await previewTodoMutation(token, {
        goalId,
        todoId: detail.todoId,
        role: detail.role,
        kind: pending.kind,
        decision: pending.decision,
        summary: actionSummary(pending.kind, detail, pending.decision),
        agentId: pending.agentId.trim() || undefined,
        note: pending.note.trim() || undefined,
        resumeWhen: pending.resumeWhen.trim() || undefined,
      });
      setPending(prev => (prev ? { ...prev, proposal, busy: false, error: proposal.error } : prev));
    } catch (cause) {
      const message = cause instanceof TodoApiError || cause instanceof Error ? cause.message : String(cause);
      setPending(prev => (prev ? { ...prev, busy: false, error: message } : prev));
    }
  };

  const runApply = async () => {
    if (!pending?.proposal) return;
    setPending(prev => (prev ? { ...prev, busy: true, error: null } : prev));
    try {
      const applied = await applyTodoMutation(token, pending.proposal.proposalId);
      if (applied.stale) {
        setPending(prev => (prev ? { ...prev, proposal: null, busy: false, error: t('loopx.tasks.mutation.stale') } : prev));
        return;
      }
      if (applied.error) {
        setPending(prev => (prev ? { ...prev, busy: false, error: applied.error } : prev));
        return;
      }
      setPending(null);
      setReloadNonce(n => n + 1);
      onMutated();
    } catch (cause) {
      const message = cause instanceof TodoApiError || cause instanceof Error ? cause.message : String(cause);
      setPending(prev => (prev ? { ...prev, busy: false, error: message } : prev));
    }
  };

  const stateLabel = detail
    ? (detail.role === 'user' && detail.state === 'open' ? t('loopx.tasks.needsYou') : t(`loopx.tasks.state.${detail.state}`))
    : '';

  return (
    <aside className="goal-todo-inspector" aria-label={t('loopx.tasks.inspector.title')} data-inspector-todo={todoId}>
      <header className="goal-todo-inspector-head">
        <div className="goal-todo-inspector-title">
          <strong>{t('loopx.tasks.inspector.title')}</strong>
          <code>{todoId}</code>
        </div>
        <button type="button" className="goal-task-btn" onClick={onClose}>{t('loopx.tasks.inspector.close')}</button>
      </header>

      {loading && !detail ? <p className="goal-task-empty" role="status">{t('common.loading')}</p> : null}
      {error && !detail ? (
        <div role="alert" className="goal-failure">
          <span>{error}</span>{' '}
          <button type="button" className="goal-task-btn" onClick={() => setReloadNonce(n => n + 1)}>{t('common.retry')}</button>
        </div>
      ) : null}

      {detail ? (
        <div className="goal-todo-inspector-body">
          <div className="goal-todo-inspector-summary">
            <div className="goal-todo-inspector-badges">
              {detail.priority ? <span className={`goal-task-priority is-${detail.priority.toLowerCase()}`}>{detail.priority}</span> : null}
              <span className={`goal-task-state is-${detail.state}`}>{stateLabel}</span>
              <span className="goal-task-chip">{detail.role === 'user' ? t('loopx.tasks.role.user') : t('loopx.tasks.role.agent')}</span>
              {detail.archiveState !== 'active' ? <span className="goal-task-chip">{detail.archiveState}</span> : null}
            </div>
            <h4>{detail.title}</h4>
            {detail.text !== detail.title ? <p className="goal-todo-inspector-text">{detail.text}</p> : null}
          </div>

          <dl className="goal-todo-inspector-meta">
            <div><dt>{t('loopx.tasks.owner')}</dt><dd>{detail.role === 'user' ? t('loopx.tasks.you') : detail.owner ?? t('loopx.tasks.unassigned')}</dd></div>
            {detail.taskClass ? <div><dt>{t('loopx.tasks.class')}</dt><dd>{detail.taskClass}</dd></div> : null}
            {detail.taskDomain ? <div><dt>{t('loopx.tasks.inspector.domain')}</dt><dd>{detail.taskDomain}</dd></div> : null}
            {detail.updatedAt ? <div><dt>{t('loopx.tasks.updated')}</dt><dd>{detail.updatedAt}</dd></div> : null}
            {detail.completedAt ? <div><dt>{t('loopx.tasks.inspector.completedAt')}</dt><dd>{detail.completedAt}</dd></div> : null}
          </dl>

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
              {detail.resumeWhen ? <p><strong>{t('loopx.tasks.inspector.resumeWhen')}:</strong> <code>{detail.resumeWhen}</code></p> : null}
              {detail.resumeCondition ? <p><strong>{t('loopx.tasks.inspector.resumeCondition')}:</strong> {detail.resumeCondition}</p> : null}
              {detail.resumeReady !== null ? <p><strong>{t('loopx.tasks.inspector.resumeReady')}:</strong> {detail.resumeReady ? t('loopx.tasks.yes') : t('loopx.tasks.no')}</p> : null}
            </section>
          ) : null}

          {(detail.evidence || detail.note || detail.completionValidationRequired !== null || detail.completionValidationRevision || detail.completionValidationHistory.length > 0 || detail.reviewMaterials.length > 0) ? (
            <section className="goal-todo-inspector-section">
              <h5>{t('loopx.tasks.inspector.evidence')}</h5>
              {detail.evidence ? <p className="goal-todo-inspector-text">{detail.evidence}</p> : null}
              {detail.note && detail.note !== detail.evidence ? <p className="goal-todo-inspector-text">{detail.note}</p> : null}
              {detail.completionValidationRequired !== null ? (
                <p><strong>{t('loopx.tasks.inspector.validationRequired')}:</strong> {detail.completionValidationRequired ? t('loopx.tasks.yes') : t('loopx.tasks.no')}</p>
              ) : null}
              {detail.completionValidationRevision ? (
                <p><strong>{t('loopx.tasks.inspector.validationRevision')}:</strong> <code>{detail.completionValidationRevision}</code></p>
              ) : null}
              {detail.completionValidationSha256 ? (
                <p><strong>{t('loopx.tasks.inspector.validationSha')}:</strong> <code>{detail.completionValidationSha256.slice(0, 12)}</code></p>
              ) : null}
              {detail.reviewMaterials.length > 0 ? (
                <ul className="goal-todo-inspector-list">
                  {detail.reviewMaterials.map((item, idx) => <li key={`${idx}:${item}`}>{item}</li>)}
                </ul>
              ) : null}
              {detail.completionValidationHistory.length > 0 ? (
                <ul className="goal-todo-inspector-list">
                  {detail.completionValidationHistory.map((entry, idx) => (
                    <li key={`${idx}:${entry.revision ?? entry.sha256 ?? idx}`}>
                      {entry.revision ? <code>{entry.revision}</code> : null}{' '}
                      {entry.status ?? ''}{' '}
                      {entry.at ?? ''}
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
          ) : null}

          {!readOnly ? (
            <section className="goal-todo-inspector-section goal-todo-inspector-actions">
              <h5>{t('loopx.tasks.inspector.actions')}</h5>
              <div className="goal-task-action-row">
                {detail.role === 'agent' && detail.state !== 'done' ? (
                  <>
                    <button type="button" className="goal-task-btn" onClick={() => startAction('claim')}>{t('loopx.tasks.action.claim')}</button>
                    <button type="button" className="goal-task-btn is-primary" onClick={() => startAction('complete')}>{t('loopx.tasks.action.complete')}</button>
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
                {detail.role === 'user' && detail.state !== 'done' ? (
                  <>
                    <button type="button" className="goal-task-btn is-primary" onClick={() => startAction('complete', 'approve')}>{t('loopx.tasks.action.complete')}</button>
                    <button type="button" className="goal-task-btn" onClick={() => startAction('defer', 'defer')}>{t('loopx.tasks.action.defer')}</button>
                  </>
                ) : null}
                {detail.state === 'done' ? (
                  <>
                    {detail.role === 'agent' ? <button type="button" className="goal-task-btn" onClick={() => startAction('reopen')}>{t('loopx.tasks.action.reopen')}</button> : null}
                    {detail.archiveState === 'active' ? <button type="button" className="goal-task-btn" onClick={() => startAction('archive')}>{t('loopx.tasks.action.archive')}</button> : null}
                  </>
                ) : null}
              </div>

              {pending ? (
                <div className="goal-task-inline-confirm" data-inspector-action={pending.kind}>
                  {pending.kind === 'claim' ? (
                    <label className="goal-task-field">
                      <span>{t('loopx.tasks.owner')}</span>
                      <input
                        type="text"
                        value={pending.agentId}
                        list={`goal-agents-${goalId}`}
                        placeholder={t('loopx.tasks.field.ownerPlaceholder')}
                        onChange={e => setPending(prev => (prev ? { ...prev, agentId: e.target.value, proposal: null } : prev))}
                      />
                      <datalist id={`goal-agents-${goalId}`}>
                        {availableAgents.map(agent => <option key={agent} value={agent} />)}
                      </datalist>
                    </label>
                  ) : null}

                  {pending.kind === 'defer' && detail.role === 'agent' ? (
                    <label className="goal-task-field">
                      <span>{t('loopx.tasks.field.resumeWhen')}</span>
                      <input
                        type="text"
                        value={pending.resumeWhen}
                        list={`goal-deps-${goalId}`}
                        placeholder={t('loopx.tasks.field.resumeWhenPlaceholder')}
                        onChange={e => setPending(prev => (prev ? { ...prev, resumeWhen: e.target.value, proposal: null } : prev))}
                      />
                      <datalist id={`goal-deps-${goalId}`}>
                        {knownTaskIds.filter(id => id !== detail.todoId).map(id => <option key={id} value={`todo_done:${id}`} />)}
                      </datalist>
                    </label>
                  ) : null}

                  {(pending.kind === 'block' || pending.kind === 'complete' || pending.kind === 'resume' || pending.kind === 'reopen' || pending.kind === 'defer') ? (
                    <label className="goal-task-field">
                      <span>{pending.kind === 'block' ? t('loopx.tasks.field.blockReason') : t('loopx.tasks.field.noteOptional')}</span>
                      <input
                        type="text"
                        value={pending.note}
                        placeholder={pending.kind === 'block' ? t('loopx.tasks.field.blockReasonPlaceholder') : t('loopx.tasks.field.notePlaceholder')}
                        onChange={e => setPending(prev => (prev ? { ...prev, note: e.target.value, proposal: null } : prev))}
                      />
                    </label>
                  ) : null}

                  {pending.error ? <p role="alert" className="goal-failure">{pending.error}</p> : null}

                  {pending.proposal ? (
                    <div className="goal-task-preview-box">
                      <p><strong>{t('loopx.tasks.preview.ready')}</strong> {pending.proposal.summary}</p>
                      {pending.proposal.evidence.length > 0 ? (
                        <ul className="goal-todo-inspector-list">
                          {pending.proposal.evidence.map((line, i) => <li key={i}>{line}</li>)}
                        </ul>
                      ) : null}
                      <div className="goal-task-action-row">
                        <button type="button" className="goal-task-btn is-primary" disabled={pending.busy} onClick={() => void runApply()}>
                          {pending.busy ? t('common.loading') : t('loopx.tasks.preview.confirm')}
                        </button>
                        <button type="button" className="goal-task-btn" disabled={pending.busy} onClick={() => setPending(null)}>
                          {t('common.cancel')}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div className="goal-task-action-row">
                      <button type="button" className="goal-task-btn is-primary" disabled={pending.busy} onClick={() => void runPreview()}>
                        {pending.busy ? t('common.loading') : t('loopx.tasks.preview.run')}
                      </button>
                      <button type="button" className="goal-task-btn" disabled={pending.busy} onClick={() => setPending(null)}>
                        {t('common.cancel')}
                      </button>
                    </div>
                  )}
                </div>
              ) : null}
            </section>
          ) : null}
        </div>
      ) : null}
    </aside>
  );
}
