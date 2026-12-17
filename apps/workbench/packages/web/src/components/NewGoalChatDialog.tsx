import { useId, useLayoutEffect, useRef, useState } from 'react';
import type { AgentInfo, Api, Thread } from '../api';
import type { GoalDirectoryError } from '../loopx/use-status';
import { t } from '../i18n';
import { joinGoalConversation, readJoinedThread, type JoinGoalResult } from '../loopx/join';
import { permissionCopy, type GoalAgentCapability } from '../loopx/launch';
import { failureLabel, type LoopxGoal } from '../loopx/status';
import { DialogSurface } from './Dialog';
import { AgentMark, IconCheck } from './icons';
import { offeredAgents } from './Pickers';

export function NewGoalChatDialog({ api, token, goal, recent, agents, capabilities, directoryError, onCreated, onClose }: {
  api: Pick<Api, 'thread'>;
  token?: string;
  goal: Pick<LoopxGoal, 'goalId' | 'title' | 'registeredAgents'>;
  directoryError?: GoalDirectoryError;
  recent: Thread | null;
  agents: AgentInfo[];
  capabilities: GoalAgentCapability[];
  onCreated: (thread: Thread, joined: JoinGoalResult) => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const { goalId, registeredAgents } = goal;
  const eligible = new Map(capabilities.filter(cap => cap.available).map(cap => [cap.agent, cap.goalAgentId]));
  const offered = offeredAgents(agents, agent => eligible.has(agent.id));
  // Only an initial suggestion may fall back. Never reroute a retry to a different agent.
  const [choice, setChoice] = useState(() => (offered.find(item => item.id === recent?.agent) ?? offered[0])?.id);
  const agent = offered.find(item => item.id === choice);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  // Retry a failed readback without creating another thread or sending the first message twice.
  const [created, setCreated] = useState<{ result: JoinGoalResult; label: string; capability?: GoalAgentCapability }>();
  const workspace = created ? created.result.workspace : recent?.loopx?.workspace || recent?.cwd;
  const permission = created?.result.permission;
  const canSubmit = !busy && !directoryError && (!!created || !!agent);
  const action = created
    ? busy ? 'loopx.newChat.opening' : 'loopx.newChat.retryOpen'
    : busy ? 'loopx.newChat.creating' : 'loopx.newChat.submit';
  // A lost POST response leaves no thread ID. Keep the same intent until the draft changes or the dialog closes.
  const attempt = useRef<{ goalId: string; agent: string; text: string; clientRequestId: string }>();
  // A directory outage invalidates navigation, even if it clears before the response arrives.
  // Do not cancel a submitted join: a paused dialog still needs its receipt for a read-only retry.
  const opening = useRef(false);
  const paused = !!directoryError;
  useLayoutEffect(() => () => { opening.current = false; }, [goalId, token, paused]);
  const submit = async () => {
    if (!canSubmit || opening.current) return;
    opening.current = true;
    setBusy(true);
    setError('');
    let signal: AbortSignal | undefined;
    let joined = created?.result;
    try {
      if (!joined && agent) {
        const prompt = text.trim();
        if (!attempt.current || attempt.current.goalId !== goalId || attempt.current.agent !== agent.id || attempt.current.text !== prompt) {
          const clientRequestId = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
          attempt.current = { goalId, agent: agent.id, text: prompt, clientRequestId };
        }
        // Bound each fetch through body consumption. Giving up the wait cannot undo a submitted join.
        signal = AbortSignal.timeout(60_000);
        joined = await joinGoalConversation(token, attempt.current, signal);
        setCreated({ result: joined, label: agent.label, capability: capabilities.find(cap => cap.agent === agent.id) });
      }
      if (!joined || !opening.current) return;
      signal = AbortSignal.timeout(20_000);
      const thread = await readJoinedThread(api, goalId, joined, signal);
      if (opening.current) onCreated(thread, joined);
    } catch (cause) {
      if (signal?.aborted) setError(t(joined ? 'loopx.newChat.readTimeout' : 'loopx.newChat.joinTimeout'));
      else setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      opening.current = false;
      setBusy(false);
    }
  };
  return <DialogSurface labelledBy={titleId} className="new-goal-chat" onClose={onClose} busy={busy}>
    <h2 className="dialog-title" id={titleId}>{t('loopx.newChat.title')}</h2>
    <dl>
      <dt>{t('loopx.newChat.goalLabel')}</dt><dd title={goal.title}>{goal.title || goalId}</dd>
      {workspace && <><dt>{t('loopx.newChat.workspaceLabel')}</dt><dd title={workspace} dir="auto">{workspace}</dd></>}
      {created && <><dt>{t('loopx.goal.agent')}</dt><dd>{created.label}</dd></>}
      {created && (permission === 'read_only' || permission === 'workspace_auto' || permission === 'full_access') &&
        <><dt>{t('loopx.newChat.initialPermission')}</dt><dd>{permissionCopy(permission, created.capability).label}</dd></>}
    </dl>
    {!created && <fieldset disabled={busy}>
      <legend>{t('loopx.newChat.agentLabel')}</legend>
      {offered.map(item => {
        const id = eligible.get(item.id);
        return <button key={item.id} type="button" aria-pressed={item.id === agent?.id} onClick={() => setChoice(item.id)}>
          {item.icon && <AgentMark path={item.icon} size={15} />}<span>{item.label}</span>
          {id && registeredAgents?.includes(id) && <small>{t('loopx.newChat.registered')}</small>}
          {item.id === agent?.id && <IconCheck size={14} />}
        </button>;
      })}
      {!agent && <p role="alert">{t(offered.length ? 'loopx.newChat.agentChanged' : 'loopx.newChat.noAgent')}</p>}
    </fieldset>}
    <label className="dialog-field">{t('loopx.newChat.promptLabel')}
      <textarea rows={3} value={text} disabled={busy || !!created} onChange={e => setText(e.target.value)}
        placeholder={t('loopx.newChat.promptPlaceholder')} />
    </label>
    {directoryError && <p className="goal-failure" role="alert">
      {failureLabel(directoryError.failure)} <button className="ghost" onClick={directoryError.retry}>{t('loopx.goal.refreshState')}</button>
    </p>}
    {error && <p className="goal-failure" role="alert">{error}</p>}
    <div className="dialog-actions">
      <button type="button" className="ghost" disabled={busy} onClick={onClose}>{t('common.cancel')}</button>
      <button type="button" className="primary" disabled={!canSubmit} onClick={submit}>
        {t(action)}
      </button>
    </div>
  </DialogSurface>;
}
