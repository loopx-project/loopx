import { useEffect, useId, useMemo, useRef, useState } from 'react';
import type { AgentInfo, Api, MemberDefault, ModelOption, Thread, WorkdirsConfig } from '../api';
import { useGoalCapabilities, type GoalDirectoryError } from '../loopx/use-status';
import { t } from '../i18n';
import { useGoalJoin, type JoinGoalResult } from '../loopx/join';
import {
  canLaunchManagedGoal,
  defaultGoalPermission,
  launchGoalCapability,
  permissionCopy,
  uploadLaunchFiles,
  type GoalAgentCapability,
  type GoalPermission,
} from '../loopx/launch';
import { failureLabel, type LoopxGoal } from '../loopx/status';
import { Composer } from './Composer';
import { SendCancelled } from '../drafts';
import { usePageDraft } from './PageNavigation';
import { AgentMark } from './icons';
import { LoopCycleIcon } from './LoopCycleIcon';
import { GoalPermissionPicker, type GoalWorkspaceAccessOption } from './LoopxGoal';
import { MemberModel, offeredAgents, imagesBlocked } from './Pickers';

export function GoalChatCanvas({
  api,
  token,
  goal,
  recent,
  agents,
  capabilities,
  modelsByAgent,
  onNeedModels,
  directoryError,
  ownerView = false,
  readOnlySession = false,
  onWorkdirAdded,
  onCreated,
  onClose,
}: {
  api: Pick<Api, 'thread'> & Partial<Pick<Api, 'host' | 'uploadVideo' | 'startTurn' | 'addWorkdir' | 'demo'>>;
  modelsByAgent?: Record<string, ModelOption[]>;
  onNeedModels?: (agent: string, refresh?: boolean) => void;
  token?: string;
  goal: Pick<LoopxGoal, 'goalId' | 'title' | 'registeredAgents'>;
  directoryError?: GoalDirectoryError;
  ownerView?: boolean;
  readOnlySession?: boolean;
  recent: Thread | null;
  agents: AgentInfo[];
  capabilities: GoalAgentCapability[];
  onWorkdirAdded?: (config: WorkdirsConfig) => void;
  onCreated: (thread: Thread, joined: JoinGoalResult) => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const { goalId } = goal;
  const eligible = new Map(capabilities.filter(cap => cap.available).map(cap => [cap.agent, cap]));
  const offered = offeredAgents(agents, agent => eligible.has(agent.id));
  const managedCapFor = (id: string | undefined) => (
    ownerView && !api.host && id ? capabilities.find(cap => cap.agent === id && canLaunchManagedGoal(cap)) : undefined
  );
  // Only an initial suggestion may fall back. Never reroute a retry to a different agent.
  const [choice, setChoice] = useState(() => {
    if (ownerView && !api.host) {
      const recentManaged = offered.find(item => item.id === recent?.agent && canLaunchManagedGoal(eligible.get(item.id)));
      const firstManaged = offered.find(item => canLaunchManagedGoal(eligible.get(item.id)));
      if (recentManaged || firstManaged) return (recentManaged ?? firstManaged)?.id;
    }
    return (offered.find(item => item.id === recent?.agent) ?? offered[0])?.id;
  });
  const agent = offered.find(item => item.id === choice);
  const managedCap = managedCapFor(agent?.id);
  const managedMode = Boolean(managedCap);
  const [continueGoal, setContinueGoal] = useState(true);
  const [selection, setSelection] = useState<MemberDefault>({ model: null, effort: null });
  const [access, setAccess] = useState<GoalPermission>();
  const { busy, receipt, open } = useGoalJoin(api, token, goalId, !!directoryError);
  const release = usePageDraft(false, busy);
  const [error, setError] = useState('');
  const [allowingWorkspace, setAllowingWorkspace] = useState(false);
  const [authorizeError, setAuthorizeError] = useState('');
  const [authorizedWorkspace, setAuthorizedWorkspace] = useState<string>();
  const allowingWorkspaceRef = useRef(false);
  const mountedRef = useRef(true);
  const allowGenRef = useRef(0);
  const scope = useMemo(() => ({ api, token, goalId }), [api, token, goalId]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      allowGenRef.current += 1;
      allowingWorkspaceRef.current = false;
    };
  }, []);
  useEffect(() => {
    allowGenRef.current += 1;
    allowingWorkspaceRef.current = false;
    setAllowingWorkspace(false);
    setAuthorizeError('');
    setAuthorizedWorkspace(undefined);
    return () => {
      allowGenRef.current += 1;
      allowingWorkspaceRef.current = false;
    };
  }, [scope]);
  const [submitted, setSubmitted] = useState<{ label: string; capability?: GoalAgentCapability; managed?: boolean }>();
  const options = useGoalCapabilities(token, api.host ?? null, goalId);
  const localCapability = options.agents.find(cap => cap.agent === agent?.id && cap.available);
  const managedCapability = managedMode ? launchGoalCapability(managedCap) : undefined;
  const capability = managedMode ? managedCapability : localCapability;
  const requested = access ?? (managedMode
    ? defaultGoalPermission(capability)
    : capability?.permissions.find(p => p.isDefault)?.id);
  const allowed = capability?.permissions.some(p => p.id === requested && p.available);
  const blockedWorkspace = !receipt && options.failed ? options.workspaceNotAllowed : undefined;
  const canAuthorizeWorkspace = Boolean(blockedWorkspace && api.addWorkdir && !api.demo && !readOnlySession);
  const workspace = receipt
    ? receipt.workspace
    : options.workspace ?? blockedWorkspace ?? authorizedWorkspace ?? (recent?.loopx?.workspace || recent?.cwd);
  const workspaceName = workspace ? workspace.split(/[\\/]/).filter(Boolean).at(-1) || workspace : '';
  const permission = receipt?.permission;
  const canSubmit = !busy && !allowingWorkspace && !blockedWorkspace && !directoryError && (!!receipt || (!!agent && !options.failed && !options.pending
    && (!options.workspace || allowed)));
  const action = receipt
    ? busy ? 'loopx.newChat.opening' : 'loopx.newChat.retryOpen'
    : busy ? 'loopx.newChat.creating' : 'loopx.newChat.submit';
  const models = modelsByAgent?.[choice ?? ''] ?? [];
  const key = (api.host ? 'host:' + api.host + ':' : '') + 'new:goal:' + goalId;
  const allowBlockedWorkspace = async (dir: string) => {
    if (!api.addWorkdir || api.demo || readOnlySession || allowingWorkspaceRef.current) return;
    const opScope = scopeRef.current;
    const opGen = ++allowGenRef.current;
    const isCurrent = () => mountedRef.current && allowGenRef.current === opGen && scopeRef.current === opScope;
    allowingWorkspaceRef.current = true;
    setAllowingWorkspace(true);
    setAuthorizeError('');
    try {
      const next = await api.addWorkdir(dir);
      if (!isCurrent()) return;
      setAuthorizedWorkspace(dir);
      onWorkdirAdded?.(next);
      options.retry();
    } catch (cause) {
      if (isCurrent()) {
        setAuthorizeError(cause instanceof Error ? cause.message : String(cause));
      }
    } finally {
      if (isCurrent()) {
        allowingWorkspaceRef.current = false;
        setAllowingWorkspace(false);
      }
    }
  };
  const submit: React.ComponentProps<typeof Composer>['onSend'] = async (text, images, _mentions, videos = []) => {
    const media = images.length > 0 || videos.length > 0;
    if (!canSubmit) throw new SendCancelled();
    setError('');
    if (!receipt && agent) {
      setSubmitted({
        label: agent.label,
        capability: capability ?? capabilities.find(cap => cap.agent === agent.id),
        managed: managedMode,
      });
    }
    try {
      if (managedMode && !receipt) {
        const stagedUploads = videos.length
          ? await uploadLaunchFiles(token, videos.map(video => video.file))
          : undefined;
        const launchImages = images.length
          ? images.map(({ name, data, mimeType }) => ({ ...(name ? { name } : {}), data, mimeType }))
          : undefined;
        const opened = await open({
          agent: agent?.id ?? '',
          text: text.trim() || undefined,
          managed: true,
          continueGoal,
          ...(managedCap?.reviewedLaunch ? { unrestrictedExecutor: managedCap.reviewedLaunch.executorId } : {}),
          ...(launchImages ? { images: launchImages } : {}),
          ...(stagedUploads ? { stagedUploads } : {}),
          ...(options.workspace ? { cwd: options.workspace } : {}),
          ...(requested ? { permission: requested } : {}),
          model: selection.model ?? undefined,
          effort: selection.effort ?? undefined,
        }, (thread, joined) => {
          release();
          onCreated(thread, joined);
        });
        if (!opened) throw new SendCancelled();
        return;
      }
      const opened = await open({
        agent: agent?.id ?? '',
        text: media ? undefined : text,
        ...(options.workspace && {
          cwd: options.workspace,
          permission: requested,
          model: selection.model ?? undefined,
          effort: selection.effort ?? undefined,
        }),
      }, (thread, joined) => {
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
      if (!(cause instanceof SendCancelled)) setError(cause instanceof Error ? cause.message : String(cause));
      throw cause;
    }
  };
  const controls = !receipt && agent && !directoryError && !!capability && !!requested && !options.pending && (managedMode || Boolean(options.workspace));
  const workspaceAccess: GoalWorkspaceAccessOption | undefined = !receipt && !directoryError
    && (blockedWorkspace || (authorizedWorkspace && workspace === authorizedWorkspace))
    ? {
        path: blockedWorkspace ?? authorizedWorkspace!,
        allowed: !blockedWorkspace,
        busy: allowingWorkspace,
        canAuthorize: canAuthorizeWorkspace,
        error: authorizeError || undefined,
        onAuthorize: () => (blockedWorkspace ? allowBlockedWorkspace(blockedWorkspace) : undefined),
      }
    : undefined;
  const showPermissionPicker = Boolean(controls || workspaceAccess);
  const close = () => { if (!busy) onClose(); };
  const permissionLabel = (permission === 'read_only' || permission === 'workspace_auto' || permission === 'full_access')
    ? permissionCopy(permission, submitted?.capability).label
    : '';
  const modeMeta = receipt
    ? [submitted?.label, permissionLabel].filter(Boolean).join(' · ')
    : managedMode
      ? t(continueGoal ? 'loopx.newChat.managedAuto' : 'loopx.newChat.managedManual')
      : '';
  return <section className="bound-goal-canvas" aria-labelledby={titleId} data-bound-canvas data-managed-mode={managedMode ? 'true' : undefined}>
    <header className="topbar">
      <button className="ghost" disabled={busy} onClick={close}>{t('common.cancel')}</button>
      <span className="topbar-title" id={titleId}>{t(managedMode ? 'loopx.newChat.managedTitle' : 'loopx.newChat.title')}</span>
    </header>
    <div className="bound-goal-body">
      <div className="bound-goal-hero">
        {managedMode && (
          <span className="empty-main-mark" aria-hidden="true">
            <LoopCycleIcon state={continueGoal ? 'running' : 'idle'} size={36} />
          </span>
        )}
        <h2 className="bound-goal-title" title={goal.title || goalId}>{goal.title || goalId}</h2>
        {(workspaceName || modeMeta) && (
          <div className="bound-goal-meta">
            {workspaceName && <span title={workspace} dir="auto">{workspaceName}</span>}
            {workspaceName && modeMeta && <span className="bound-goal-meta-sep" aria-hidden="true">·</span>}
            {modeMeta && <span>{modeMeta}</span>}
          </div>
        )}
      </div>
      {!receipt && (
        <div className="join-agents" role="group" aria-label={t('loopx.newChat.agentLabel')}>
          {offered.map(item => (
            <button key={item.id} type="button" disabled={busy} aria-pressed={item.id === agent?.id} onClick={() => {
              if (item.id === choice) return;
              setChoice(item.id);
              setSelection({ model: null, effort: null });
              setAccess(undefined);
              setError('');
            }}>
              {item.icon && <AgentMark path={item.icon} size={15} />}
              <span>{item.label}</span>
            </button>
          ))}
          {!agent && <p role="alert">{t(offered.length ? 'loopx.newChat.agentChanged' : 'loopx.newChat.noAgent')}</p>}
        </div>
      )}
      {!receipt && agent && !directoryError && <>
        {options.pending && <span className="bound-goal-status" role="status">{t('common.loading')}</span>}
        {options.failed && !blockedWorkspace && <p className="goal-failure" role="alert">{t('loopx.goal.stateUnavailable')}{' '}
          <button type="button" className="ghost" onClick={options.retry}>{t('common.retry')}</button>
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
      placeholder={blockedWorkspace ? t('loopx.goal.workspaceUnauthorizedPlaceholder') : t(managedMode ? 'loopx.newChat.managedPlaceholder' : 'loopx.newChat.promptPlaceholder')} sendLabel={() => t(action)}
      disabled={busy} inputLocked={!!receipt} sendDisabled={!canSubmit} onEscape={close}
      onSend={submit} onStop={() => {}} onError={setError}
      header={null} note={null} restore={null}
      left={showPermissionPicker && <GoalPermissionPicker
        capability={capability}
        value={requested ?? 'read_only'}
        onChange={setAccess}
        disabled={busy}
        workspaceAccess={workspaceAccess}
        autoContinue={managedMode ? {
          checked: continueGoal,
          available: true,
          reviewed: Boolean(managedCap?.reviewedLaunch),
          onChange: () => setContinueGoal(value => !value),
        } : undefined}
      />}
      right={controls && onNeedModels && <MemberModel key={agent.id} agent={agent} part="model" models={models}
        value={selection} onChange={setSelection} onNeed={onNeedModels} />}
      commands={[]} actions={[]} hiddenCommands={['goal']} onAction={() => {}}
      attachBlocked={!agent?.capabilities?.images ? t('app.noImages', agent?.label ?? '') : imagesBlocked(models, selection.model)}
      queued={[]} onRemoveQueued={() => {}} onEditQueued={async () => ({ text: '', images: [] })} onSendQueuedNow={() => {}} />
  </section>;
}
