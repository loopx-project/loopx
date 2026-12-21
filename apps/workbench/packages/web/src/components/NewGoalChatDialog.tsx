import { useId, useState } from 'react';
import type { AgentInfo, Api, Thread } from '../api';
import type { GoalDirectoryError } from '../loopx/use-status';
import { t } from '../i18n';
import { useGoalJoin, type JoinGoalResult } from '../loopx/join';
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
  const { busy, receipt, open } = useGoalJoin(api, token, goalId, !!directoryError);
  const [error, setError] = useState('');
  const [submitted, setSubmitted] = useState<{ label: string; capability?: GoalAgentCapability }>();
  const workspace = receipt ? receipt.workspace : recent?.loopx?.workspace || recent?.cwd;
  const permission = receipt?.permission;
  const canSubmit = !busy && !directoryError && (!!receipt || !!agent);
  const action = receipt
    ? busy ? 'loopx.newChat.opening' : 'loopx.newChat.retryOpen'
    : busy ? 'loopx.newChat.creating' : 'loopx.newChat.submit';
  const submit = async () => {
    if (!canSubmit) return;
    setError('');
    if (!receipt && agent) setSubmitted({ label: agent.label, capability: capabilities.find(cap => cap.agent === agent.id) });
    try {
      await open({ agent: agent?.id ?? '', text }, onCreated);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    }
  };
  return <DialogSurface labelledBy={titleId} className="new-goal-chat" onClose={onClose} busy={busy}>
    <h2 className="dialog-title" id={titleId}>{t('loopx.newChat.title')}</h2>
    <dl>
      <dt>{t('loopx.newChat.goalLabel')}</dt><dd title={goal.title}>{goal.title || goalId}</dd>
      {workspace && <><dt>{t('loopx.newChat.workspaceLabel')}</dt><dd title={workspace} dir="auto">{workspace}</dd></>}
      {receipt && <><dt>{t('loopx.goal.agent')}</dt><dd>{submitted?.label}</dd></>}
      {receipt && (permission === 'read_only' || permission === 'workspace_auto' || permission === 'full_access') &&
        <><dt>{t('loopx.newChat.initialPermission')}</dt><dd>{permissionCopy(permission, submitted?.capability).label}</dd></>}
    </dl>
    {!receipt && <fieldset disabled={busy}>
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
      <textarea rows={3} value={text} disabled={busy || !!receipt} onChange={e => setText(e.target.value)}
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
