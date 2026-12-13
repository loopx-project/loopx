import { useEffect, useRef, useState, type RefObject } from 'react';
import { DiscussItem, GoalArtifact } from './GoalItemActions';
import { localeTag, t } from '../i18n';
import type { DisplayTurn, GateDecision } from '../loopx/goal-loop-turn';
import { recordLoopTaskSeen, type ClassifiedLoopTask } from '../loopx/supervision';
import type { GoalTurns } from './GoalLoopTurnStrip';
import { IconAgents, IconAlertTriangle, IconCheckCircle, IconChevron, IconClock, IconDatabase, IconExternal, IconRefresh } from './icons';

export interface TurnActions {
  control: GoalTurns;
  onExpand?: () => void;
  focus?: { id: string; consumed: () => void };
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

function useTurnFocus(row: RefObject<HTMLElement>, id: string, focus?: TurnActions['focus'], expand?: (open: boolean) => void) {
  useEffect(() => {
    if (focus?.id !== id || !row.current) return;
    expand?.(true);
    const animation = requestAnimationFrame(() => {
      row.current?.focus({ preventScroll: true });
      row.current?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block: 'center' });
      focus.consumed();
    });
    return () => cancelAnimationFrame(animation);
  }, [row, id, focus, expand]);
}

function TurnCard({ item, actions, task }: { item: DisplayTurn; actions: TurnActions; task?: ClassifiedLoopTask }) {
  const { control, focus, onOpenChildThread, onOpenTask, onOpenFile } = actions;
  const auto = item.source === 'auto_turn';
  const finished = item.status === 'verified' || item.status === 'completed';
  const running = item.status === 'running';
  const [expanded, setExpanded] = useState(false);
  const row = useRef<HTMLButtonElement>(null);
  useTurnFocus(row, item.id, focus, setExpanded);
  const number = item.turnNumber;
  const thread = item.threadId || task?.task.threadId;
  const execution = control.snapshot?.execution;
  const active = execution?.activeAutoTurnId;
  const phase = item.phase ?? (active && (item.id === active || item.id === 'auto_turn:' + active) ? execution.activeAutoPhase : null);
  const step = phase && steps[phases[phase]];
  const evidence = expanded && <>
    {item.evidenceSummary && <div><dt>{t('turns.evidenceSummary')}</dt><dd>{item.evidenceSummary}</dd></div>}
    {item.verifyNodeLabel && <div><dt>{t('turns.verifyNodeLabel')}</dt><dd>{item.verifyNodeLabel}</dd></div>}
    {!!item.artifacts?.length && <div><dt>{t('turns.outputs')}</dt><dd className="goal-artifacts">
      {item.artifacts.map((artifact, i) => <GoalArtifact key={i} item={artifact} onOpenFile={onOpenFile} />)}
    </dd></div>}
  </>;
  return <article className="inline-turn" data-source={item.source} data-status={item.status} data-turn-id={item.id}>
    <div className="turn-frame">
      <button ref={row} type="button" className="turn-summary" aria-expanded={expanded} onClick={() => {
        if (!expanded) actions.onExpand?.();
        setExpanded(!expanded);
      }}>
        <span className="turn-mark">{auto ? <IconRefresh size={18} /> : <IconAgents size={18} />}</span>
        <span className="turn-copy">
          <span className="turn-title">
            {number > 0 && <span>#{number}</span>}<strong>{item.title}</strong>
            <span className={running ? 'turn-live turn-status' : 'turn-status'}>
              {item.status === 'verified' && <IconCheckCircle size={13} />}
              {item.status === 'needs_user' && <IconAlertTriangle size={13} />}{t(item.status === 'idle'
                ? 'view.childTaskReportStatus.idle' : item.status === 'user_intervened'
                  ? 'mainConv.dock.status.user_intervened' : `turns.${item.status}`)}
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
          {auto && !running && control.run && <button type="button" onClick={control.run}><IconRefresh size={13} />{t('turns.rerun')}</button>}
        </div>
      </div>}
    </div>
    {item.status === 'needs_user' && item.gate && <TurnGate key={item.gate.gateId} item={item} control={control} onOpenChildThread={onOpenChildThread} />}
  </article>;
}

export function TurnGate({ item, control, focus, onOpenChildThread }: {
  item: DisplayTurn; control: GoalTurns; focus?: TurnActions['focus']; onOpenChildThread?: TurnActions['onOpenChildThread'];
}) {
  const row = useRef<HTMLElement>(null);
  const [answer, setAnswer] = useState('');
  useTurnFocus(row, item.id, focus);
  const gate = item.gate;
  if (!gate || control.receipt?.gateId === gate.gateId) return null;
  const summary = gate.reasonSummary?.trim();
  const reason = gate.reasonCode && t(`turns.reason.${gate.reasonCode}`);
  const pending = control.gateId === gate.gateId && control.pending;
  const disabled = control.blocked || !!control.handoff;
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
      disabled={disabled || decision === 'approve' && gate.kind === 'task' && control.dispatchBlocked}
      onClick={() => void control.feed.resolve(gate.gateId, decision)}>
      {pending === decision ? t('turns.submitting') : label}
    </button>;
  return <section ref={row} tabIndex={-1} className="turn-gate" aria-busy={!!pending}>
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
  const target = actions.focus?.id;
  useEffect(() => {
    if (target && earlier && items.slice(0, earlier).some(item => item.turn.id === target)) setShowEarlier(true);
  }, [target, earlier, items]);
  return <div className="turn-stack">
    {earlier > 0 && <button type="button" className="turn-earlier" aria-expanded={showEarlier}
      onClick={() => setShowEarlier(!showEarlier)}><IconChevron open={showEarlier} size={14} />{t(showEarlier ? 'turns.collapse' : 'turns.earlier', earlier)}</button>}
    {items.slice(showEarlier ? 0 : earlier).map(({ turn, task }) => <TurnCard key={turn.id} item={turn} actions={actions} task={task} />)}
  </div>;
}
