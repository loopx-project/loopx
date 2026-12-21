import { useEffect, useId, useRef, useState } from 'react';
import type { AgentInfo, Api, MemberDefault, ModelOption, Thread, WorkdirsConfig } from '../api';
import { useGoalCapabilities, type GoalDirectoryError } from '../loopx/use-status';
import { t } from '../i18n';
import { useGoalJoin, type JoinGoalResult } from '../loopx/join';
import { LoopxError, permissionCopy, type GoalAgentCapability, type GoalPermission } from '../loopx/launch';
import { failureLabel, type LoopxGoal } from '../loopx/status';
import { Composer } from './Composer';
import { SendCancelled } from '../drafts';
import { usePageDraft } from './PageNavigation';
import { AgentMark, IconCheck } from './icons';
import { GoalPermissionPicker } from './LoopxGoal';
import { MemberModel, offeredAgents, imagesBlocked } from './Pickers';

export function GoalChatCanvas({ api, token, goal, recent, agents, capabilities, modelsByAgent, onNeedModels, directoryError, onWorkdirAdded, onCreated, onClose }: {
  api: Pick<Api, 'thread'> & Partial<Pick<Api, 'host' | 'demo' | 'uploadVideo' | 'startTurn' | 'addWorkdir'>>;
  modelsByAgent?: Record<string, ModelOption[]>;
  onNeedModels?: (agent: string, refresh?: boolean) => void;
  token?: string;
  goal: Pick<LoopxGoal, 'goalId' | 'title' | 'registeredAgents'>;
  directoryError?: GoalDirectoryError;
  recent: Thread | null;
  agents: AgentInfo[];
  capabilities: GoalAgentCapability[];
  onWorkdirAdded?: (config: WorkdirsConfig) => void;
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
  const [selection, setSelection] = useState<MemberDefault>({ model: null, effort: null });
  const [access, setAccess] = useState<GoalPermission>();
  const { busy, receipt, open } = useGoalJoin(api, token, goalId, !!directoryError);
  const release = usePageDraft(false, busy);
  const [error, setError] = useState('');
  const [submitBlockedWorkspace, setSubmitBlockedWorkspace] = useState<string | null>(null);
  const [allowingWorkspace, setAllowingWorkspace] = useState(false);
  const allowOpRef = useRef<object | null>(null);
  const [submitted, setSubmitted] = useState<{ label: string; capability?: GoalAgentCapability }>();
  const options = useGoalCapabilities(token, api.host ?? null, goalId);
  useEffect(() => {
    allowOpRef.current = null;
    setAllowingWorkspace(false);
    setSubmitBlockedWorkspace(null);
    return () => { allowOpRef.current = null; };
  }, [api, token, goalId]);
  useEffect(() => {
    if (options.workspace && !options.workspaceNotAllowed) setSubmitBlockedWorkspace(null);
  }, [options.workspace, options.workspaceNotAllowed]);
  const blockedWorkspace = !receipt && !directoryError ? (options.workspaceNotAllowed ?? submitBlockedWorkspace ?? undefined) : undefined;
  const canAllowWorkspace = Boolean(api.addWorkdir) && !api.demo;
  const allowBlockedWorkspace = async (dir: string) => {
    if (!canAllowWorkspace || !api.addWorkdir || allowOpRef.current) return;
    const op = {};
    allowOpRef.current = op;
    setAllowingWorkspace(true);
    setError('');
    try {
      const updated = await api.addWorkdir(dir);
      if (allowOpRef.current !== op) return;
      onWorkdirAdded?.(updated);
      setSubmitBlockedWorkspace(null);
      options.retry();
    } catch (cause) {
      if (allowOpRef.current === op) setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      if (allowOpRef.current === op) {
        allowOpRef.current = null;
        setAllowingWorkspace(false);
      }
    }
  };
  const capability = options.agents.find(cap => cap.agent === agent?.id && cap.available);
  const requested = access ?? capability?.permissions.find(p => p.isDefault)?.id;
  const allowed = capability?.permissions.some(p => p.id === requested && p.available);
  const workspace = receipt ? receipt.workspace : options.workspace ?? (recent?.loopx?.workspace || recent?.cwd);
  const permission = receipt?.permission;
  const canSubmit = !busy && !allowingWorkspace && !blockedWorkspace && !directoryError && (!!receipt || (!!agent && !options.failed && !options.pending
    && (!options.workspace || allowed)));
  const action = receipt
    ? busy ? 'loopx.newChat.opening' : 'loopx.newChat.retryOpen'
    : busy ? 'loopx.newChat.creating' : 'loopx.newChat.submit';
  const models = modelsByAgent?.[choice ?? ''] ?? [];
  const key = (api.host ? 'host:' + api.host + ':' : '') + 'new:goal:' + goalId;
  const submit: React.ComponentProps<typeof Composer>['onSend'] = async (text, images, _mentions, videos = []) => {
    const media = images.length > 0 || videos.length > 0;
    if (!canSubmit) throw new SendCancelled();
    setError('');
    if (!receipt && agent) setSubmitted({ label: agent.label, capability: capability ?? capabilities.find(cap => cap.agent === agent.id) });
    try {
      const opened = await open({ agent: agent?.id ?? '', text: media ? undefined : text, ...(options.workspace && {
        cwd: options.workspace, permission: requested, model: selection.model ?? undefined, effort: selection.effort ?? undefined,
      }) }, (thread, joined) => {
        release();
        onCreated(thread, joined);
      }, media ? async (thread, current) => {
        // Uploads require a verified thread. The join carries no prompt in this case.
        if (!api.startTurn || (videos.length && !api.uploadVideo)) throw new Error(t('loopx.goal.stateUnavailable'));
        const ids = await Promise.all(videos.map(async video => (await api.uploadVideo!(thread.id, video.file)).id));
        if (!current()) throw new SendCancelled();
        await api.startTurn(thread.id, text, images.map(({ data, mimeType }) => ({ data, mimeType })), { videos: ids });
      } : undefined);
      if (!opened) throw new SendCancelled();
    } catch (cause) {
      if (!(cause instanceof SendCancelled)) {
        if (cause instanceof LoopxError && cause.code === 'workspace_not_allowed' && cause.workspace) {
          setSubmitBlockedWorkspace(cause.workspace);
          setError('');
        } else {
          setError(cause instanceof Error ? cause.message : String(cause));
        }
      }
      throw cause;
    }
  };
  const controls = !receipt && agent && !directoryError && !!capability && !!requested;
  const close = () => { if (!busy) onClose(); };
  return <section className="bound-goal-canvas" aria-labelledby={titleId} data-bound-canvas>
    <header className="topbar">
      <button className="ghost" disabled={busy} onClick={close}>{t('common.cancel')}</button>
      <span className="topbar-title" id={titleId}>{t('loopx.newChat.title')}</span>
    </header>
    <div className="bound-goal-body">
    <dl>
      <dt>{t('loopx.newChat.goalLabel')}</dt><dd title={goal.title}>{goal.title || goalId}</dd>
      {workspace && <><dt>{t('loopx.newChat.workspaceLabel')}</dt><dd title={workspace} dir="auto">{workspace.split(/[\\/]/).filter(Boolean).at(-1) || workspace}</dd></>}
      {receipt && <><dt>{t('loopx.goal.agent')}</dt><dd>{submitted?.label}</dd></>}
      {receipt && (permission === 'read_only' || permission === 'workspace_auto' || permission === 'full_access') &&
        <><dt>{t('loopx.newChat.initialPermission')}</dt><dd>{permissionCopy(permission, submitted?.capability).label}</dd></>}
    </dl>
    {!receipt && <fieldset className="join-agents" disabled={busy}>
      <legend>{t('loopx.newChat.agentLabel')}</legend>
      {offered.map(item => {
        const id = eligible.get(item.id);
        return <button key={item.id} type="button" aria-pressed={item.id === agent?.id} onClick={() => {
          if (item.id === choice) return;
          setChoice(item.id);
          setSelection({ model: null, effort: null });
          setAccess(undefined);
          setError('');
        }}>
          {item.icon && <AgentMark path={item.icon} size={15} />}<span>{item.label}</span>
          {id && registeredAgents?.includes(id) && <small>{t('loopx.newChat.registered')}</small>}
          {item.id === agent?.id && <IconCheck size={14} />}
        </button>;
      })}
      {!agent && <p role="alert">{t(offered.length ? 'loopx.newChat.agentChanged' : 'loopx.newChat.noAgent')}</p>}
    </fieldset>}
    {!receipt && agent && !directoryError && <>
      {options.pending && <span role="status">{t('common.loading')}</span>}
      {options.failed && !blockedWorkspace && <p className="goal-failure" role="alert">{t('loopx.goal.stateUnavailable')}{' '}
        <button type="button" className="ghost" onClick={options.retry}>{t('common.retry')}</button>
      </p>}
      {blockedWorkspace && <p className="goal-failure" role="alert">
        <span>{t('loopx.overview.workspaceNotAllowed', blockedWorkspace)}</span>{' '}
        {canAllowWorkspace && (
          <button
            type="button"
            className="ghost"
            data-testid="goal-chat-allow-workdir"
            disabled={allowingWorkspace}
            aria-busy={allowingWorkspace}
            onClick={() => void allowBlockedWorkspace(blockedWorkspace)}
          >
            {t(allowingWorkspace ? 'loopx.overview.allowingWorkspace' : 'loopx.overview.allowWorkspaceAndContinue')}
          </button>
        )}
      </p>}
      {options.workspace && !allowed && <p role="alert">{t(requested === 'read_only'
        ? 'loopx.goal.perm.read_only.unavailable' : 'loopx.newChat.agentChanged')}</p>}
    </>}
    {directoryError && <p className="goal-failure" role="alert">
      {failureLabel(directoryError.failure)} <button className="ghost" onClick={directoryError.retry}>{t('loopx.goal.refreshState')}</button>
    </p>}
    {error && <p className="goal-failure" role="alert">{error}</p>}
    </div>
    <Composer draftKey={key} running={false} allowEmptySend directAttach autoFocus
      placeholder={t('loopx.newChat.promptPlaceholder')} sendLabel={() => t(action)}
      disabled={busy} inputLocked={!!receipt} sendDisabled={!canSubmit} onEscape={close}
      onSend={submit} onStop={() => {}} onError={setError}
      header={null} note={null} restore={null}
      left={controls && <GoalPermissionPicker capability={capability} value={requested} onChange={setAccess} disabled={busy} />}
      right={controls && onNeedModels && <MemberModel key={agent.id} agent={agent} part="model" models={models}
        value={selection} onChange={setSelection} onNeed={onNeedModels} />}
      commands={[]} actions={[]} hiddenCommands={['goal']} onAction={() => {}}
      attachBlocked={!agent?.capabilities?.images ? t('app.noImages', agent?.label ?? '') : imagesBlocked(models, selection.model)}
      queued={[]} onRemoveQueued={() => {}} onEditQueued={async () => ({ text: '', images: [] })} onSendQueuedNow={() => {}} />
  </section>;
}
