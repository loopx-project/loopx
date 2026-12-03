import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import { originalTaskTurn, type OriginalConversation, type OriginalTaskAttempt } from '../loopx/original-conversations';
import { fetchGoalTasks, type Task } from '../loopx/tasks';

export function OriginalConversationTask({ target, token }: { target: OriginalConversation; token?: string }) {
  const key = JSON.stringify(['loopx.original.task', target.goalId, target.instance, target.agentId, target.sessionId]);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [todo, select] = useState('');
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [turn, setTurn] = useState<Awaited<ReturnType<typeof originalTaskTurn>>>(null);
  const [attempt, setAttempt] = useState<OriginalTaskAttempt | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  async function readOrRun(run: boolean) {
    if (controller.current) return;
    const action = new AbortController();
    controller.current = action;
    setBusy(true);
    setError(false);
    try {
      const raw = sessionStorage.getItem(key);
      let saved: OriginalTaskAttempt | null = raw ? JSON.parse(raw) : null;
      if (raw && (!saved || typeof saved.todo !== 'string' || !saved.todo || typeof saved.operation !== 'string'
        || !/^[\w.:-]{1,100}$/.test(saved.operation))) throw new Error('Invalid original task attempt');
      if (!saved) {
        const data = await fetchGoalTasks(token, target.goalId, action.signal);
        const rows = data.agent.tasks.filter(row => row.owner === target.agentId && row.state === 'open' && !row.archived);
        setTasks(rows);
        if (run && !rows.some(row => row.id === todo)) throw new Error('Task no longer available');
      }
      if (run && !saved) {
        saved = { todo, operation: crypto.randomUUID() };
        sessionStorage.setItem(key, JSON.stringify(saved));
      }
      setAttempt(saved);
      if (saved) {
        select(saved.todo);
        const receipt = await originalTaskTurn(target, token, action.signal, saved, run);
        if (!action.signal.aborted) setTurn(receipt);
      }
    } catch { if (!action.signal.aborted) setError(true); }
    finally { controller.current = null; if (!action.signal.aborted) setBusy(false); }
  }

  function chooseAnother() {
    sessionStorage.removeItem(key);
    setAttempt(null);
    setTurn(null);
    select('');
    void readOrRun(false);
  }
  const status = turn?.validated ? t('loopx.original.validated') : turn?.status === 'queued' ? t('team.queued')
    : turn?.status === 'running' ? t('status.running') : turn?.status === 'failed' ? t('team.failed')
    : turn?.status === 'interrupted' ? t('team.interrupted') : turn?.status;
  const terminal = turn && ['completed', 'failed', 'interrupted', 'timed_out'].includes(turn.status);
  return <details className="original-task" open={open} onToggle={e => {
    const next = e.currentTarget.open;
    setOpen(next);
    if (next) void readOrRun(false);
  }}>
    <summary>{t('loopx.original.task')}</summary>
    {open && <>
      {attempt ? <p>{tasks.find(item => item.id === attempt.todo)?.title ?? attempt.todo}</p> :
        <select aria-label={t('loopx.original.task')} disabled={busy} value={todo} onChange={e => select(e.target.value)}>
          <option value="">{t('loopx.original.chooseTask')}</option>
          {tasks.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>}
      {turn && <p role="status">{status}</p>}
      {error && <p role="alert" className="goal-failure">{t('loopx.original.taskError')}</p>}
      {!turn && <button type="button" className="ghost" disabled={!todo || busy} onClick={() => void readOrRun(true)}>{t('loopx.original.runTask')}</button>}
      <button type="button" className="ghost" disabled={busy} onClick={() => void readOrRun(false)}>{t('loopx.goal.refresh')}</button>
      {terminal && <button type="button" className="ghost" disabled={busy} onClick={chooseAnother}>{t('loopx.original.chooseTask')}</button>}
    </>}
  </details>;
}
