import { useEffect, useMemo, useRef, useState, useSyncExternalStore, type MutableRefObject } from 'react';
import { DiscussItem, GoalArtifact } from './GoalItemActions';
import { localeTag, t } from '../i18n';
import { recordLoopTaskSeen, type ClassifiedLoopTask } from '../loopx/supervision';
import type { GoalPermission } from '../loopx/launch';
import { Popover } from './Popover';
import type { Api } from '../api';
import { goalTurnFeed, type DisplayTurn, type GateDecision, type GoalTurnFeed } from '../loopx/goal-loop-turn';
import { IconAgents, IconAlertTriangle, IconCheckCircle, IconChevron, IconClock, IconDatabase, IconExternal, IconRefresh, IconCheck, IconShield, IconShieldAlert } from './icons';

export function useGoalTurns(api: Api, goalId: string | null, token: string | undefined,
  agents: string[], stream: MutableRefObject<GoalTurnFeed | null>, refreshTick: number, parentThreadId?: string | null) {
  const feed = useMemo(() => goalTurnFeed(api, goalId ?? '', token, parentThreadId), [api, goalId, token, parentThreadId]);
  const state = useSyncExternalStore(feed.subscribe, feed.getSnapshot);
  const { snapshot, pending, readFailed } = state;
  const directory = agents.join('\0');
  useEffect(() => {
    if (!goalId) return;
    stream.current = feed;
    void feed.load(directory ? directory.split('\0') : []);
    return () => { stream.current = null; };
  }, [feed, goalId, directory, stream]);
  useEffect(() => {
    if (feed.getSnapshot().snapshot?.legacy) void feed.refresh();
  }, [feed, refreshTick]);
  const turns = snapshot?.turns ?? [];
  useEffect(() => {
    if (!state.receipt || turns.some(item => item.gate?.gateId === state.receipt?.gateId && !item.gate?.approvalDeferred)) return;
    const timer = setTimeout(feed.clearReceipt, 4000);
    return () => clearTimeout(timer);
  }, [feed, turns, state.receipt]);
  return { ...state, feed, blocked: !!pending || !!readFailed, turns };
}

export type GoalTurns = ReturnType<typeof useGoalTurns>;

const permissionLevels: GoalPermission[] = ['read_only', 'workspace_auto', 'full_access'];
const permissionLabel = (level: GoalPermission) => level === 'full_access'
  ? t('turns.full_access') : t(`loopx.goal.perm.${level}`);

export function TurnPermission({ control, variant = 'toolbar', openSignal }: {
  control: GoalTurns;
  variant?: 'toolbar' | 'composer';
  openSignal?: number;
}) {
  const [confirm, setConfirm] = useState(false);
  // Ignore a pre-existing shortcut counter value at mount so switching into a Loop chat never pops open unsolicited.
  const initialSignalRef = useRef(openSignal ?? 0);
  const deltaSignal = openSignal !== undefined && openSignal > initialSignalRef.current ? openSignal : undefined;
  const state = control.snapshot?.permissions;
  const level = state?.permission;
  if (!state || !level || !permissionLevels.includes(level)) return null;
  const busy = control.pending === 'permission';
  const disabled = control.blocked || control.permissionUnavailable
    || !state.availablePermissions?.some(p => p !== level && permissionLevels.includes(p));
  const Icon = level === 'full_access' ? IconShieldAlert : IconShield;
  const label = permissionLabel(level);
  const inComposer = variant === 'composer';
  return <Popover
    placement={inComposer ? 'above' : 'below'}
    openSignal={deltaSignal}
    label={t('loopx.goal.permission')}
    triggerLabel={t('loopx.goal.permission') + ' · ' + label}
    triggerClassName={inComposer ? 'tool-btn icon-only composer-permission composer-goal-permission' : 'turn-permission'}
    triggerTestId={inComposer ? 'composer-goal-permission' : undefined}
    panelClassName="turn-permission-panel"
    disabled={disabled}
    triggerBusy={busy}
    onOpen={() => setConfirm(false)}
    trigger={inComposer
      ? <>{busy ? <IconRefresh size={15} /> : <Icon size={16} />}<span className="composer-goal-permission-name">{label}</span></>
      : <>{busy ? <IconRefresh size={14} /> : <Icon size={15} />}{label}</>}
  >
    {close => <>
      {inComposer && <div className="pop-title">{t('loopx.goal.permissionTitle')}</div>}
      {permissionLevels.map(p => {
        const ItemIcon = p === 'full_access' ? IconShieldAlert : IconShield;
        return <button type="button" key={p} className="pop-item" role="menuitemradio"
          aria-checked={level === p} disabled={disabled || !state.availablePermissions?.includes(p)}
          onClick={() => {
            if (level !== p && p === 'full_access') { setConfirm(true); return; }
            close();
            if (level !== p) void control.feed.setPermission(p);
          }}>
          {inComposer && <span className="pop-item-icon"><ItemIcon size={18} /></span>}
          <span className="pop-item-text">
            <span className="pop-item-label">{permissionLabel(p)}</span>
            <span className="pop-item-hint">{t(`turns.limit.${p}`)}</span>
          </span>
          {level === p && <IconCheck size={15} />}
        </button>;
      })}
      {confirm && level !== 'full_access' && <button type="button" className="primary"
        disabled={disabled || !state.availablePermissions?.includes('full_access')}
        onClick={() => { close(); void control.feed.setPermission('full_access'); }}>{t('turns.allowFull')}</button>}
    </>}
  </Popover>;
}

export function TurnFeedback({ control }: { control: GoalTurns }) {
  const { error, receipt, permissionUnavailable, readFailed, feed } = control;
  if (permissionUnavailable) return <span role="status">{t('turns.permissionLegacy')}</span>;
  if (error) return <span role="alert">{error}</span>;
  if (readFailed && control.turns.length) return <span role="alert">{t('turns.readFailed')} <button type="button" onClick={() => void feed.refresh()}>{t('common.retry')}</button></span>;
  return receipt && <span role="status">{t(receipt.outcome === 'cancelled' ? 'turns.answerCancelled' : `turns.${receipt.outcome}`)}</span>;
}

export interface TurnActions {
  control: GoalTurns;
  onExpand?: () => void;
  onOpenChildThread?: (threadId: string) => void;
  onOpenFile?: (path: string) => Promise<void>;
  onOpenTask?: (id: string) => void;
}

const steps = ['pick', 'code', 'verify', 'decide'] as const;
const phases: Record<string, number> = {
  pick: 0, select: 0, select_todo: 0, pick_todo: 0,
  code: 1, coding: 1, execute: 1, execution: 1,
  verify: 2, verification: 2, validating: 2, decide: 3, decision: 3,
};

function TurnProgress({ phase }: { phase?: string | null }) {
  const current = phase ? phases[phase] : undefined;
  return <span className="turn-progress" role="progressbar" aria-label={t('turns.phase')}
    aria-valuemin={1} aria-valuemax={4} aria-valuenow={current == null ? undefined : current + 1}
    aria-valuetext={current == null ? undefined : t(`turns.${steps[current]}`)}>
    {steps.map((step, i) => <i key={step} data-filled={current != null && i <= current} title={t(`turns.${step}`)} />)}
  </span>;
}

function TurnCard({ item, actions, task }: { item: DisplayTurn; actions: TurnActions; task?: ClassifiedLoopTask }) {
  const { control, onOpenChildThread, onOpenTask, onOpenFile } = actions;
  const auto = item.source === 'auto_turn';
  const recovered = auto && item.status === 'idle' && item.progressRecovered === true;
  const restoredWrite = recovered && item.progressRecoveryPhase === 'durable_writeback';
  const recovery = recovered && (restoredWrite ? t('turns.progressRecovered')
    : item.progressRecoveryPhase === 'scheduler_apply' ? t('turns.scheduleRecovered')
    : item.progressRecoveryPhase === 'quota_spend' ? t('turns.spendRecovered') : t('turns.recovered'));
  const checkedFailure = useRef<string>();
  const finished = item.status === 'verified' || item.status === 'completed';
  const running = item.status === 'running';
  const [expanded, setExpanded] = useState(false);
  const idleLabel = task?.stateKey === 'unseen_done' ? 'mainConv.dock.status.unseen_done' : 'view.childTaskReportStatus.idle';
  const number = item.turnNumber;
  const thread = item.threadId || task?.task.threadId;
  const phase = item.phase;
  const unconfirmed = !auto && item.status === 'paused' && phase === 'dispatch_unconfirmed';
  const step = phase && steps[phases[phase]];
  const evidence = expanded && <>
    {(restoredWrite || item.evidenceSummary) && <div><dt>{t('turns.evidenceSummary')}</dt>
      <dd>{restoredWrite && <div>{t('turns.initialWriteback')}</div>}{item.evidenceSummary}</dd></div>}
    {item.verifyNodeLabel && <div><dt>{t('turns.verifyNodeLabel')}</dt><dd>{item.verifyNodeLabel}</dd></div>}
    {!!item.artifacts?.length && <div><dt>{t('turns.outputs')}</dt><dd className="goal-artifacts">
      {item.artifacts.map((artifact, i) => <GoalArtifact key={i} item={artifact} onOpenFile={onOpenFile} />)}
    </dd></div>}
  </>;
  return <article className="inline-turn" data-source={item.source} data-status={item.status} data-turn-id={item.id}>
    <div className="turn-frame">
      <button type="button" className="turn-summary" aria-expanded={expanded} onClick={() => {
        if (!expanded) {
          actions.onExpand?.();
          // A later settlement can be recorded without a new message or update event.
          const revision = item.id + '\0' + item.updatedAt;
          if (auto && item.status === 'failed' && checkedFailure.current !== revision) {
            checkedFailure.current = revision;
            void control.feed.refresh();
          }
        }
        setExpanded(!expanded);
      }}>
        <span className="turn-mark">{auto ? <IconRefresh size={18} /> : <IconAgents size={18} />}</span>
        <span className="turn-copy">
          <span className="turn-title">
            {number > 0 && <span>#{number}</span>}<strong>{item.title}</strong>
            <span className="turn-status">
              {item.status === 'verified' && <IconCheckCircle size={13} />}
              {item.status === 'needs_user' && <IconAlertTriangle size={13} />}
              {recovery || t(unconfirmed ? 'mainConv.dock.status.dispatch_unconfirmed'
                : item.status === 'idle' ? idleLabel
                : item.status === 'user_intervened' ? 'mainConv.dock.status.user_intervened'
                : `turns.${item.status}`)}
            </span>
          </span>
          <span className="turn-meta">
            <span>{t(auto ? 'turns.automatic' : 'turns.dispatch')}</span>
            {item.elapsedMs != null && <span><IconClock size={12} />{t('duration.seconds', (item.elapsedMs / 1000).toFixed(1))}</span>}
            {item.tokensUsed != null && <span><IconDatabase size={12} />{t('turns.usage', item.tokensUsed.toLocaleString(localeTag()))}</span>}
            {running && step && <span>{t(`turns.${step}`)}</span>}
          </span>
        </span>
        <IconChevron open={expanded} size={16} />
        {running && auto && <TurnProgress phase={phase} />}
      </button>
      {expanded && <div className="turn-detail">
        <dl>
          {finished && evidence}
          <div><dt>{t('turns.objective')}</dt><dd>{item.objective || item.title}</dd></div>
          {item.rationale && <div><dt>{t('turns.rationale')}</dt><dd>{item.rationale}</dd></div>}
          {!finished && evidence}
          {item.executorLabel && <div><dt>{t('turns.executorLabel')}</dt><dd>{item.executorLabel}</dd></div>}
        </dl>
        {running && auto && <div className="turn-steps">{steps.map(s =>
          <span key={s} aria-current={step === s ? 'step' : undefined}>{t(`turns.${s}`)}</span>)}</div>}
        <div className="turn-links">
          <DiscussItem turn={item} />
          {thread && onOpenChildThread && <button type="button" onClick={() => {
            if (task) recordLoopTaskSeen({ taskId: task.task.id, threadId: thread, settledAt: task.task.settledAt || task.task.updatedAt });
            onOpenChildThread(thread);
          }}>{t('turns.child')}<IconExternal size={13} /></button>}
          {task && onOpenTask && <button type="button" onClick={() => onOpenTask(task.task.id)}>{t('turns.task')}</button>}
        </div>
      </div>}
    </div>
    {item.status === 'needs_user' && item.gate && <TurnGate key={item.gate.gateId} item={item} control={control} onOpenChildThread={onOpenChildThread} />}
  </article>;
}

export function TurnGate({ item, control, onOpenChildThread }: {
  item: DisplayTurn; control: GoalTurns; onOpenChildThread?: TurnActions['onOpenChildThread'];
}) {
  const [answer, setAnswer] = useState('');
  const gate = item.gate;
  if (!gate || control.receipt?.gateId === gate.gateId) return null;
  const summary = gate.reasonSummary?.trim();
  const reason = gate.reasonCode && t(`turns.reason.${gate.reasonCode}`);
  const pending = control.gateId === gate.gateId && control.pending;
  const disabled = control.blocked;
  // Older daemons overload "defer". Only the original task plan actually preserves the request.
  const plan = gate.kind === 'task_plan' || gate.kind === 'task';
  const tool = gate.kind === 'tool_approval' || gate.kind === 'approval';
  const proposal = gate.kind === 'core_proposal' || gate.kind === 'core_action';
  const input = gate.kind === 'input_request';
  const actions: GateDecision[] = gate.supportedActions ?? (gate.kind === 'task' ? ['approve', 'defer']
    : gate.kind === 'approval' || gate.kind === 'core_action' ? ['approve'] : []);
  const question = input && gate.questions?.length === 1 ? gate.questions[0] : undefined;
  const simple = question && !question.multiple && !question.customFieldId && actions.includes('answer')
    && (question.options.length || question.freeText) ? question : undefined;
  const original = !simple && (input || !actions.length || !gate.supportedActions && !plan);
  const submit = (value: string) => simple && void control.feed.resolve(gate.gateId, 'answer', { [simple.id]: [value] });
  const action = (decision: GateDecision, label: string, primary = false) => actions.includes(decision) &&
    <button type="button" className={primary ? 'turn-primary' : 'turn-secondary'}
      disabled={disabled}
      onClick={() => void control.feed.resolve(gate.gateId, decision)}>
      {pending === decision ? t('turns.submitting') : label}
    </button>;
  return <section tabIndex={-1} className="turn-gate" aria-busy={!!pending}>
    <strong>{t('turns.confirm', item.turnNumber)}</strong>
    <div className="turn-reason">
      <span>{t('turns.trigger', reason || summary || t('turns.reason.user_decision'))}</span>
      {reason && summary && summary !== reason && summary !== gate.prompt && <span>{summary}</span>}
    </div>
    <p>{gate.prompt}</p>
    {simple && simple.question !== gate.prompt && <p>{simple.question}</p>}
    <div>
      {plan && action('approve', t('turns.startPlan'), true)}
      {tool && action('approve', t('turns.allowOnce'), true)}
      {proposal && action('approve', t('turns.apply'), true)}
      {(plan || proposal) && action('defer', t('turns.defer'))}
      {tool && action('reject', t('turns.rejectOnce'))}
      {simple?.options.map(option => <button key={option.value} type="button" className="turn-secondary"
        disabled={disabled} onClick={() => submit(option.value)}>
        {option.label}{option.description && <small>{option.description}</small>}
      </button>)}
      {simple?.freeText && <>
        <input aria-label={simple.question} maxLength={8000} value={answer} disabled={disabled}
          onChange={event => setAnswer(event.target.value)} />
        <button type="button" className="turn-primary" disabled={disabled || !answer.trim()}
          onClick={() => submit(answer)}>{pending === 'answer' ? t('turns.submitting') : t('turns.answer')}</button>
      </>}
      {original && item.threadId && onOpenChildThread && <button type="button" className="turn-primary"
        onClick={() => onOpenChildThread(item.threadId!)}>{t('turns.original')}<IconExternal size={13} /></button>}
      {input && action('cancel', t('turns.cancelAnswer'))}
    </div>
  </section>;
}

export function GoalInlineTurns({ items, actions }: {
  items: { turn: DisplayTurn; task?: ClassifiedLoopTask }[]; actions: TurnActions;
}) {
  const [showEarlier, setShowEarlier] = useState(false);
  const earlier = items.length > 5 ? items.length - 3 : 0;
  if (!items.length) return null;
  return <div className="turn-stack">
    {earlier > 0 && <button type="button" className="turn-earlier" aria-expanded={showEarlier}
      onClick={() => setShowEarlier(!showEarlier)}><IconChevron open={showEarlier} size={14} />{t(showEarlier ? 'turns.collapse' : 'turns.earlier', earlier)}</button>}
    {items.slice(showEarlier ? 0 : earlier).map(({ turn, task }) => <TurnCard key={turn.id} item={turn} actions={actions} task={task} />)}
  </div>;
}
