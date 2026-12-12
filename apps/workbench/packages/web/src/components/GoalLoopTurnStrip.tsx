import { useEffect, useMemo, useState, useSyncExternalStore, type MutableRefObject } from 'react';
import type { Api } from '../api';
import { t } from '../i18n';
import { goalTurnFeed, isDraining, tokenPercent, type GoalExecutionMode, type GoalTurnFeed } from '../loopx/goal-loop-turn';
import { IconAgents, IconAlertTriangle, IconPlay, IconRefresh } from './icons';
import { ManagedExecutorPicker, useManagedExecutors } from './ManagedExecutorPicker';

export function useGoalTurns(api: Api, goalId: string | null, token: string | undefined,
  agents: string[], stream: MutableRefObject<GoalTurnFeed | null>, refreshTick: number) {
  const feed = useMemo(() => goalTurnFeed(api, goalId ?? '', token), [api, goalId, token]);
  const state = useSyncExternalStore(feed.subscribe, feed.getSnapshot);
  const { snapshot, pending, readFailed, handoff } = state;
  const execution = snapshot?.execution;
  const directory = agents.join('\0');
  useEffect(() => {
    if (!goalId) return;
    stream.current = feed;
    void feed.load(directory ? directory.split('\0') : []);
    return () => { stream.current = null; };
  }, [feed, goalId, directory, stream]);
  useEffect(() => {
    if (feed.getSnapshot().snapshot?.execution === null) void feed.refresh();
  }, [feed, refreshTick]);
  const auto = execution?.mode === 'autonomous';
  const draining = !!execution && isDraining(execution);
  const running = !!execution?.activeAutoTurnId || !!snapshot?.turns.some(row => row.source === 'auto_turn' && row.status === 'running');
  const picker = useManagedExecutors(!!execution && !draining && (!auto || !execution.coreExecutor), token, api.host, feed.goalId);
  const executor = (auto && execution?.coreExecutor) || picker.choice || execution?.coreExecutor || undefined;
  const turns = snapshot?.turns ?? [];
  useEffect(() => {
    if (!state.receipt || turns.some(item => item.gate?.gateId === state.receipt?.gateId)) return;
    const timer = setTimeout(feed.clearReceipt, 4000);
    return () => clearTimeout(timer);
  }, [feed, turns, state.receipt]);
  const gate = turns.find(item => item.status === 'needs_user' && item.gate && item.gate.gateId !== state.receipt?.gateId);
  const blocked = !!pending || !!readFailed;
  const canRun = auto && !blocked && !draining && !running && !gate && !execution.activeCoCreateTasks.length;
  const dispatchBlocked = !!goalId && (blocked || !snapshot || draining || auto || execution?.leaseOwner === 'core_turn' || !!handoff);
  return { ...state, feed, auto, draining, running, blocked, dispatchBlocked, turns, gate, picker, executor,
    run: canRun ? () => feed.run(executor) : undefined };
}

export type GoalTurns = ReturnType<typeof useGoalTurns>;

export function GoalModeSwitch({ mode, onChange, disabled }: {
  mode: GoalExecutionMode; onChange: (mode: GoalExecutionMode) => void; disabled: boolean;
}) {
  return <div className="turn-switch" role="group" aria-label={t('turns.mode')}>
    {(['co_create', 'autonomous'] as const).map(value => <button type="button" key={value}
      aria-pressed={mode === value} disabled={disabled || mode === value} onClick={() => onChange(value)}>
      {value === 'co_create' ? <IconAgents size={15} /> : <IconRefresh size={15} />}{t(`turns.${value}`)}
    </button>)}
  </div>;
}

export function GoalLoopTurnStrip({ control, onOpenTurn }: {
  control: GoalTurns; onOpenTurn?: (id: string) => void;
}) {
  const { feed, snapshot, pending, blocked, draining, running, auto, turns, error, handoff,
    readFailed, receipt, picker, executor, run, gate } = control;
  const [details, setDetails] = useState(false);
  const state = snapshot?.execution;
  const budget = snapshot?.budget;
  const percent = budget && tokenPercent(budget);
  const stops = budget?.stopConditions ?? [];
  const recent = onOpenTurn && turns.slice(-3).reverse();
  if (!state && snapshot && !turns.length && budget?.totalTodos == null && !readFailed) return null;
  return <section className="turn-strip" aria-label={t('turns.mode')} aria-busy={!!pending}>
    <div className="turn-strip-line">
      {!snapshot && !readFailed && <span className="turn-skeleton" role="status" aria-label={t('common.loading')} />}
      {state ? <>
        <GoalModeSwitch mode={state.mode} disabled={blocked || draining || !!handoff}
          onChange={mode => void feed.switchMode(mode === 'autonomous' ? { mode, strategy: 'check', executor } : { mode })} />
        {!auto && !draining && picker.options.length > 0 &&
          <ManagedExecutorPicker {...picker} selected={executor} disabled={blocked || !!handoff} />}
        {draining ? <><span className="turn-wait" role="status">{t('turns.draining')}</span>
          <button type="button" disabled={blocked} onClick={() => void feed.switchMode({ mode: 'co_create' })}>{t('common.cancel')}</button></>
          : auto && <div className="turn-auto-actions">
            <span className={gate ? 'turn-wait' : running ? 'turn-live' : 'turn-ready'} role="status">
              {t(gate ? 'turns.needs_user' : running ? 'turns.active' : 'turns.ready')}
            </span>
            {!state.coreExecutor && picker.options.length > 0 && !running && <ManagedExecutorPicker {...picker} selected={executor} disabled={blocked} />}
            <button type="button" className="turn-primary" disabled={!run} onClick={run}>
              <IconPlay size={13} />{t(pending === 'run' ? 'turns.starting' : 'turns.run')}
            </button>
          </div>}
      </> : snapshot && <span>{t('turns.legacy')}</span>}
      {budget && budget.totalTodos != null && <button type="button" className="turn-budget" aria-expanded={details}
        aria-label={t('turns.budget')} onClick={() => setDetails(!details)}>
        {budget.completedTodos != null && <span>{t('turns.todos', budget.completedTodos, budget.totalTodos)}</span>}
        {budget.autoTurnCount != null && budget.coCreateRoundCount != null &&
          <span>{t('turns.counts', budget.autoTurnCount, budget.coCreateRoundCount)}</span>}
        {percent != null ? <span className="turn-meter"><i><i style={{ width: Math.min(percent, 100) + '%' }} /></i>{percent}%</span>
          : stops.length > 0 && <span className="turn-stop">{stops[0]}</span>}
      </button>}
    </div>
    {details && budget && <div className="turn-budget-detail">
      {percent != null ? t('turns.tokens', budget.tokensUsed!, budget.tokenBudget!) : t('turns.noBudget')}
      {stops.map((stop, i) => <div key={i}>{stop}</div>)}
    </div>}
    {state && handoff && <div className="turn-handoff" role="group" aria-label={t('turns.handoff')}>
      <strong><IconAlertTriangle size={15} />{t('turns.parallel', state.activeCoCreateTasks.length)}</strong>
      <button type="button" disabled={blocked} className="turn-primary"
        onClick={() => void feed.switchMode({ ...handoff, strategy: 'drain' })}>{t('turns.drain')}</button>
      <button type="button" disabled={blocked} className="turn-secondary"
        onClick={() => void feed.switchMode({ ...handoff, strategy: 'pause_and_switch' })}>{t('turns.pauseSwitch')}</button>
      <button type="button" disabled={!!pending} onClick={feed.cancel}>{t('common.cancel')}</button>
    </div>}
    {recent && recent.length > 0 && <div className="turn-recent">{recent.map(item =>
      <button key={item.id} type="button" onClick={() => onOpenTurn?.(item.id)}>
        {item.turnNumber > 0 && <b>#{item.turnNumber}</b>}<span>{item.title}</span>
      </button>)}</div>}
    {readFailed && <div role="alert">{t('turns.readFailed')} <button type="button" onClick={() => void feed.refresh()}>{t('common.retry')}</button></div>}
    {error && <div role="alert">{error}</div>}
    {receipt && <div role="status">{t(receipt.decision === 'approve' ? 'turns.approved' : 'turns.deferred')}</div>}
  </section>;
}
