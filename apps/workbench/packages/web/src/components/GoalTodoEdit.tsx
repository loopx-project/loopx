import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { getLoopxHostId } from '../loopx/host-url';
import { applyTodoMutation, editableTaskText, fetchGoalTodoDetail, previewTodoMutation, type TodoActionProposal, type TodoDetail } from '../loopx/tasks';
import { DialogSurface } from './Dialog';

// Only outstanding confirmed operations survive an editor remount. No persisted data or
// cross-window coordination: a new instance waits, then reads its own canonical detail.
const pendingWrites = new Map<string, Promise<unknown>>();
const priorities = ['', 'P0', 'P1', 'P2', 'P3', 'P4'];
export interface TaskEditDraftSlot { current: { scope: string; text: string; priority: string } | null }
interface Props { contextId: string; token?: string; goalId: string; detail: TodoDetail; agentId: string; disabled: boolean; draft: TaskEditDraftSlot; onSaved: () => void }

export function GoalTodoEdit(props: Props) {
  const hostId = getLoopxHostId();
  const scope = JSON.stringify([props.token, hostId, props.goalId, props.detail.todoId, props.agentId, props.contextId]);
  const [opened, setOpened] = useState<string | null>(null);
  const [changed, setChanged] = useState(false);
  useEffect(() => { setOpened(null); setChanged(false); }, [scope]);
  if (!props.agentId || !priorities.includes(props.detail.priority ?? '')) return null;
  const close = () => { props.draft.current = null; setOpened(null); if (changed) { setChanged(false); props.onSaved(); } };
  return <>
    <button type="button" className="ghost" disabled={props.disabled} onClick={() => setOpened(scope)}>{t(props.draft.current?.scope === scope ? 'loopx.tasks.edit.resumeDraft' : 'loopx.tasks.edit.open')}</button>
    {opened === scope && <TaskEditor key={scope} {...props} hostId={hostId} scope={scope} onChanged={() => setChanged(true)} onClose={close} />}
  </>;
}

function TaskEditor({ token, goalId, detail, agentId, hostId, scope, draft, onChanged, onClose }: Props & {
  hostId: string | null; scope: string; onChanged: () => void; onClose: () => void;
}) {
  const [basis, setBasis] = useState<TodoDetail | null>(null);
  const [text, setText] = useState('');
  const [priority, setPriority] = useState('');
  const hasPriorityPrefix = text !== editableTaskText(text);
  const [plan, setPlan] = useState<TodoActionProposal | null>(null);
  const [restorable, setRestorable] = useState(() => draft.current?.scope === scope ? draft.current : null);
  // Only local input is retained. Preview/confirmation state is never restored.
  useEffect(() => { if (plan) { draft.current = null; setRestorable(null); } }, [plan, draft]);
  const editDraft = (nextText: string, nextPriority: string) => {
    draft.current = { scope, text: nextText, priority: nextPriority };
    setText(nextText); setPriority(nextPriority); setRestorable(null);
  };
  const [busy, setBusy] = useState(true);
  const [writing, setWriting] = useState(false);
  const [needsRead, setNeedsRead] = useState(false);
  const [error, setError] = useState('');
  const [saved, setSaved] = useState(false);
  const alive = useRef(true);
  const held = useRef(false);
  const field = useRef<HTMLTextAreaElement>(null);
  const confirmation = useRef<HTMLHeadingElement>(null);
  const current = () => alive.current && getLoopxHostId() === hostId;
  const focusStep = useRef<{ source: Element | null; target: 'confirm' | 'edit' } | null>(null);
  useEffect(() => {
    const cancel = () => { focusStep.current = null; };
    const moved = (event: Event) => {
      if (focusStep.current && event.target !== focusStep.current.source
        && (event.type === 'pointerdown' || event.target !== document.body)) cancel();
    };
    document.addEventListener('focusin', moved);
    document.addEventListener('pointerdown', moved);
    window.addEventListener('blur', cancel);
    return () => {
      cancel(); document.removeEventListener('focusin', moved);
      document.removeEventListener('pointerdown', moved); window.removeEventListener('blur', cancel);
    };
  }, []);
  useLayoutEffect(() => {
    const step = focusStep.current;
    if (!step || busy) return;
    focusStep.current = null;
    if (!current() || !document.hasFocus() || (document.activeElement !== step.source && document.activeElement !== document.body)) return;
    (step.target === 'confirm' ? confirmation.current : field.current)?.focus();
  }, [plan, busy]);
  const read = async () => {
    const row = await fetchGoalTodoDetail(token, goalId, detail.todoId, { role: 'agent', hostId });
    if (!current()) throw new Error(t('loopx.tasks.edit.reload'));
    if (row.goalId !== goalId || row.todoId !== detail.todoId || row.role !== 'agent'
      || row.taskClass !== 'advancement_task' || row.archiveState !== 'active' || row.state === 'done'
      || !row.reviewBasis || !priorities.includes(row.priority ?? '')) throw new Error(t('loopx.tasks.edit.reload'));
    return row;
  };
  const accept = (row: TodoDetail) => { setBasis(row); setText(editableTaskText(row.text)); setPriority(row.priority ?? ''); };
  const reload = async () => {
    if (held.current) return;
    held.current = true; setBusy(true); setError(''); setPlan(null);
    try {
      await pendingWrites.get(scope)?.catch(() => undefined);
      if (!current()) return;
      accept(await read()); setNeedsRead(false); setSaved(false);
    } catch (e) { if (current()) { setNeedsRead(true); setError(String(e instanceof Error ? e.message : e)); } }
    finally { held.current = false; if (current()) setBusy(false); }
  };
  useEffect(() => { alive.current = true; void reload(); return () => { alive.current = false; }; }, []);
  const act = async () => {
    if (!current() || held.current || needsRead || !basis) return;
    if (!plan && hasPriorityPrefix) { field.current?.focus(); return; }
    held.current = true; setBusy(true); setError('');
    focusStep.current = !plan && document.hasFocus() ? { source: document.activeElement, target: 'confirm' } : null;
    try {
      if (!plan) {
        const fresh = await read();
        if (JSON.stringify(fresh) !== JSON.stringify(basis)) throw new Error(t('loopx.tasks.edit.reload'));
        const next = await previewTodoMutation(token, { goalId, todoId: detail.todoId, role: 'agent',
          kind: 'edit', summary: t('loopx.tasks.edit.open'), agentId, text, priority: priority || null, reviewBasis: basis.reviewBasis }, undefined, hostId);
        if (!current()) return;
        if (next.status !== 'preview_ready') throw new Error(next.error || next.status);
        setPlan(next);

      } else {
        // No automatic re-preview, retry, or abort-to-cancel inference after confirmation.
        setWriting(true);
        onChanged();
        const operation = applyTodoMutation(token, plan.proposalId, undefined, hostId);
        pendingWrites.set(scope, operation);
        let result: TodoActionProposal;
        try { result = await operation; } finally { if (pendingWrites.get(scope) === operation) pendingWrites.delete(scope); }
        if (!current()) return;
        setPlan(null); setNeedsRead(true); onChanged();
        if (result.status !== 'applied') throw new Error(result.error || result.status);
        const row = await read();
        if ((row.priority ?? '') !== priority || editableTaskText(row.text).trim().replace(/\s+/g, ' ') !== text.trim().replace(/\s+/g, ' ')) throw new Error(t('loopx.tasks.edit.reload'));
        accept(row); setSaved(true);
      }
    } catch (e) { if (current()) { setPlan(null); setNeedsRead(true); setError(String(e instanceof Error ? e.message : e)); } }
    finally { held.current = false; if (current()) { setBusy(false); setWriting(false); } }
  };
  const unchanged = basis && text === editableTaskText(basis.text) && priority === (basis.priority ?? '');
  return <DialogSurface className="goal-task-edit" labelledBy="task-edit-title" onClose={onClose} busy={writing}>
    <h2 id="task-edit-title" className="dialog-title">{t('loopx.tasks.edit.open')}</h2>
    {error && <p role="alert">{error}</p>}
    {saved ? <p role="status">{t('loopx.tasks.edit.saved')}</p> : <>
      <fieldset disabled={busy || !!plan || needsRead}>
        {restorable && <div><p role="status">{t('loopx.tasks.edit.draftHint')}</p>
          <button type="button" className="ghost" onClick={() => { editDraft(restorable.text, restorable.priority); field.current?.focus(); }}>{t('loopx.tasks.edit.useDraft')}</button></div>}
        <label className="dialog-field"><span>{t('loopx.tasks.edit.text')}</span><textarea aria-label={t('loopx.tasks.edit.text')} aria-invalid={hasPriorityPrefix || undefined} aria-describedby={hasPriorityPrefix ? 'task-edit-priority-hint' : undefined} ref={field} rows={6} value={text} onChange={e => editDraft(e.target.value, priority)} /></label>
        {hasPriorityPrefix && <p id="task-edit-priority-hint" role="alert">{t('loopx.tasks.edit.priorityPrefix')}</p>}
        <div role="radiogroup" aria-label={t('loopx.tasks.create.priorityLabel')} className="goal-task-edit-priorities">
          {priorities.map(value => <label key={value}><input type="radio" name="task-edit-priority" value={value} checked={priority === value} onChange={() => editDraft(text, value)} />{value || t('loopx.tasks.create.priorityNone')}</label>)}
        </div>
      </fieldset>
      {plan && <><h3 tabIndex={-1} ref={confirmation}>{t('loopx.tasks.edit.confirmHint')}</h3>
        <button className="ghost" disabled={busy} onClick={event => { focusStep.current = document.activeElement === event.currentTarget && document.hasFocus() ? { source: event.currentTarget, target: 'edit' } : null; setPlan(null); }}>{t('loopx.tasks.edit.continue')}</button></>}
      {needsRead && <p>{t('loopx.tasks.edit.reload')}</p>}
    </>}
    <div className="dialog-actions">
      <button className="ghost" disabled={writing} onClick={onClose}>{t(saved ? 'common.close' : 'common.cancel')}</button>
      {!saved && (needsRead ? <button disabled={busy} onClick={() => void reload()}>{t('loopx.tasks.edit.read')}</button>
        : <button className="primary" disabled={busy || !basis || !text.trim() || !!unchanged || (!plan && hasPriorityPrefix)} onClick={() => void act()}>{t(plan ? 'loopx.tasks.edit.confirm' : 'loopx.tasks.edit.preview')}</button>)}
    </div>
  </DialogSurface>;
}
