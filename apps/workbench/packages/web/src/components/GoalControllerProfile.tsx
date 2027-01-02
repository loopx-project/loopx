import { useEffect, useRef, useState } from 'react';
import { t } from '../i18n';
import {
  fetchControllerLaunch, LoopxError, previewControllerProfile, startControllerLaunch,
  type ControllerLaunch, type ControllerProfilePreview,
} from '../loopx/launch';
import { fetchGoalTasks, isWork, type Task } from '../loopx/tasks';
import { Popover } from './Popover';

export function GoalControllerProfile({ token, goalId, threadId, writable }: { token?: string; goalId: string; threadId: string; writable: boolean }) {
  const [workspace, setWorkspace] = useState('');
  const [deadline, setDeadline] = useState('');
  const [task, setTask] = useState<Task | null>(null);
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const [taskReadFailed, setTaskReadFailed] = useState(false);
  const [result, setResult] = useState<ControllerProfilePreview | null>(null);
  const [error, setError] = useState<'invalid' | 'unavailable' | 'automaticContext' | null>(null);
  const [busy, setBusy] = useState(false);
  const storageKey = `loopx-controller-launch:${threadId}`;
  const [launchId, setLaunchId] = useState<string | null>(() => {
    try { return localStorage.getItem(storageKey); } catch { return null; }
  });
  const [launch, setLaunch] = useState<ControllerLaunch | null>(null);
  const [refresh, setRefresh] = useState(0);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => { pending.current?.abort(); }, []);
  useEffect(() => {
    if (!launchId || !writable || busy) return;
    const check = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      try {
        const status = await fetchControllerLaunch(token, threadId, launchId, check.signal);
        if (check.signal.aborted) return;
        setLaunch(status);
        if (status.status === 'pending') timer = setTimeout(() => void read(), 1500);
      } catch {
        if (!check.signal.aborted) setLaunch({ launchId, status: 'unconfirmed' });
      }
    };
    void read();
    return () => { check.abort(); clearTimeout(timer); };
  }, [token, threadId, launchId, refresh, writable, busy]);

  const reset = () => { setResult(null); setError(null); };
  const seconds = Number(deadline);
  const running = launch?.status === 'pending' || launch?.status === 'in_progress';
  const locked = busy || running || Boolean(launchId && !launch);
  const valid = workspace.trim() && task && Number.isSafeInteger(seconds) && seconds > 0;
  if (!writable) return <p className="goal-empty">{t('loopx.controller.profile.readOnly')}</p>;

  function selectTasks() {
    setTaskReadFailed(false);
    void fetchGoalTasks(token, goalId).then(data => setTasks(data.agent.tasks.filter(row => row.state === 'open' && isWork(row))),
      () => setTaskReadFailed(true));
  }

  function check(contextStrategy?: 'off') {
    if (!valid || !task || pending.current || running) return;
    const action = new AbortController();
    pending.current = action;
    reset();
    setBusy(true);
    void previewControllerProfile(token, threadId, { workspace, todoId: task.id, deadline: seconds, contextStrategy }, action.signal)
      .then(
        value => { if (!action.signal.aborted) setResult(value); },
        cause => {
          if (action.signal.aborted) return;
          const code = cause instanceof LoopxError ? cause.code : undefined;
          if (code === 'codex_role_context_strategy_incompatible') setError('automaticContext');
          else setError(code === 'controller_profile_invalid' ? 'invalid' : 'unavailable');
        },
      ).finally(() => {
        if (pending.current === action) pending.current = null;
        if (!action.signal.aborted) setBusy(false);
      });
  }

  function start(id: string) {
    if (pending.current || running) return;
    const action = new AbortController();
    pending.current = action;
    setBusy(true);
    setLaunchId(id);
    setLaunch({ launchId: id, status: 'pending' });
    try { localStorage.setItem(storageKey, id); } catch { /* The current pane can still read this launch. */ }
    void startControllerLaunch(token, threadId, id, action.signal).then(status => {
      if (!action.signal.aborted) setLaunch(status);
    }, () => {
      if (!action.signal.aborted) setLaunch({ launchId: id, status: 'unconfirmed' });
    }).finally(() => {
      if (pending.current === action) pending.current = null;
      if (action.signal.aborted) return;
      setResult(null);
      setBusy(false);
    });
  }

  const reviewed = result?.launchId;
  return <form className="goal-confirm-fields goal-controller-profile" onSubmit={event => {
    event.preventDefault();
    if (!reviewed) check();
  }}>
    {launchId && <div className="goal-controller-profile-status">
      <p className="goal-confirm-note" role="status">
        {launch ? t(`loopx.controller.profile.launch.${launch.status}`) : t('loopx.controller.profile.launch.reading')}
      </p>
      {(launch?.status === 'unconfirmed' || launch?.status === 'in_progress') &&
        <button className="ghost" type="button" disabled={busy} onClick={() => setRefresh(value => value + 1)}>
          {t('loopx.controller.profile.launch.refresh')}
        </button>}
    </div>}
    {!reviewed && <>
      <div className="goal-confirm-field">
        <span>{t('loopx.controller.profile.task')}</span>
        <Popover label={t('loopx.controller.profile.task')} triggerClassName="ghost" disabled={locked}
          trigger={task?.title ?? t('loopx.controller.profile.chooseTask')} onOpen={selectTasks}>
          {close => taskReadFailed ? <p role="alert">{t('loopx.controller.profile.unavailable')}</p>
            : tasks === null ? <p role="status">{t('common.loading')}</p>
            : tasks.length === 0 ? <p>{t('loopx.controller.profile.noWork')}</p>
            : tasks.map(row => <button className="ghost" key={row.id} type="button"
              onClick={() => { setTask(row); reset(); close(); }}>{row.title}</button>)}
        </Popover>
      </div>
      <div className="goal-controller-profile-fields">
        <label className="goal-confirm-field">
          <span>{t('loopx.controller.profile.workspace')}</span>
          <input value={workspace} disabled={locked} onChange={e => { setWorkspace(e.target.value); reset(); }} />
        </label>
        <label className="goal-confirm-field">
          <span>{t('loopx.controller.profile.deadline')}</span>
          <input inputMode="numeric" value={deadline} disabled={locked} onChange={e => { setDeadline(e.target.value); reset(); }} />
        </label>
      </div>
    </>}
    {error && error !== 'automaticContext' && <p className="goal-confirm-error" role="alert">{t(`loopx.controller.profile.${error}`)}</p>}
    {result && !result.workSelected && <p className="goal-confirm-note" role="status">{t('loopx.controller.profile.noWork')}</p>}
    {reviewed && result && <dl className="goal-confirm-facts goal-controller-profile-facts" aria-label={t('loopx.controller.profile.effective')}>
      <dt>{t('loopx.controller.profile.task')}</dt>
      <dd>{task?.title}</dd>
      <dt>{t('loopx.controller.profile.runMode')}</dt>
      <dd>{t('loopx.controller.profile.isolatedHeadless', seconds)}</dd>
      <dt>{t('loopx.controller.profile.roles')}</dt>
      <dd>{t('loopx.controller.profile.controllerWorker')} · {t(result.operatorInput
        ? 'loopx.controller.profile.followUpsOn' : 'loopx.controller.profile.followUpsOff')}</dd>
      <dt>{t('loopx.controller.profile.context')}</dt>
      <dd>{t('loopx.controller.profile.contextOff')}</dd>
      <dt>{t('loopx.controller.profile.writeAccess')}</dt>
      <dd>{t('loopx.controller.profile.scopedRoleWrites', result.workerWorkspace)}</dd>
      <dt>{t('loopx.controller.profile.recovery')}</dt>
      <dd>{t('loopx.controller.profile.freshSessions')}</dd>
      {result.effectiveLaunchConfig && <>
        <dt>{t('loopx.controller.profile.fold')}</dt>
        <dd data-testid="controller-effective-fold">
          {result.effectiveLaunchConfig.fold.effectiveMode === 'high_watermark'
            ? t('loopx.controller.profile.foldHighWatermark', result.effectiveLaunchConfig.fold.hostTier ?? '')
            : result.effectiveLaunchConfig.fold.fallbackReason === 'host_unsupported'
              ? t('loopx.controller.profile.foldKeepRawHostUnsupported', result.effectiveLaunchConfig.fold.hostTier ?? '')
              : t('loopx.controller.profile.foldKeepRawDisabled', result.effectiveLaunchConfig.fold.hostTier ?? '')}
        </dd>
        <dt>{t('loopx.controller.profile.workspaceIsolation')}</dt>
        <dd
          data-testid="controller-workspace-isolation"
          className={result.effectiveLaunchConfig.workspaceIsolation.nonGitDegraded ? 'goal-controller-profile-degraded' : undefined}
        >
          {result.effectiveLaunchConfig.workspaceIsolation.rollbackSafe
            ? t('loopx.controller.profile.isolationGitSafe')
            : t('loopx.controller.profile.isolationNonGitDegraded')}
        </dd>
        {result.effectiveLaunchConfig.startupFingerprintShort && <>
          <dt>{t('loopx.controller.profile.fingerprint')}</dt>
          <dd data-testid="controller-startup-fingerprint">
            {result.effectiveLaunchConfig.startupFingerprint
              ? <details className="goal-controller-profile-fingerprint">
                <summary><code>{result.effectiveLaunchConfig.startupFingerprintShort}</code></summary>
                <code className="goal-controller-profile-fingerprint-full">{result.effectiveLaunchConfig.startupFingerprint}</code>
              </details>
              : <code>{result.effectiveLaunchConfig.startupFingerprintShort}</code>}
          </dd>
        </>}
      </>}
    </dl>}
    <div className="goal-controller-profile-action">
      {reviewed
        ? <>
          <button className="primary" type="button" disabled={locked} onClick={() => start(reviewed)}>
            {t('loopx.controller.profile.start')}
          </button>
          <button className="ghost" type="button" disabled={locked} onClick={reset}>
            {t('loopx.controller.profile.edit')}
          </button>
        </>
        : <button className="ghost" type="submit" disabled={!valid || locked}>
          {t(busy ? 'common.loading' : 'loopx.controller.profile.check')}
        </button>}
    </div>
    {error === 'automaticContext' && <div className="goal-confirm-error">
      <p role="alert">{t('loopx.controller.profile.automaticContext')}</p>
      <button className="ghost" type="button" onClick={() => check('off')}>
        {t('loopx.controller.profile.retryWithoutAutomaticContext')}
      </button>
    </div>}
  </form>;
}
