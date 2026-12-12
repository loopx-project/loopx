import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { copyText } from '../clipboard';
import { formatNumber, t } from '../i18n';
import type { AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { homeBasis, goalHome, type Direction, type HomeDestination, type HomeTarget } from '../loopx/goal-home';
import { goalStatusInfo } from '../loopx/goal-summary';
import { readObjectiveRevision, type GoalObjectiveRevision } from '../loopx/governance';
import type { LoopxGoal } from '../loopx/status';
import { DialogSurface } from './Dialog';
import { GoalLandscape, IdeaArt } from './GoalHomeArt';
import { GoalSurfaceCanvas } from './GoalSurfaceCatalog';
import { IconArrowLeft, IconArrowRight, IconChevronRight, IconClose, IconCornerUpLeft, IconHand, IconList, IconSearch, IconRefresh, IconSliders, IconSparkle, IconTarget } from './icons';

const openLabel = (row?: Direction) => row?.task ? t('entity.openTask')
  : row?.destination === 'draft' || row?.destination === 'files' ? t('loopx.home.draft')
  : row?.destination === 'acceptance' ? t('loopx.home.acceptance') : t('loopx.home.tasks');

function HomeDialog({ title, children, tools, onClose }: { title: string; children: ReactNode; tools?: ReactNode; onClose: () => void }) {
  const headingId = useId();
  const sheet = <DialogSurface labelledBy={headingId} className="goal-home-dialog" onClose={onClose}>
    <div className="goal-home-row">
      <h2 id={headingId}>{title}</h2>
      {tools}
      <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={onClose}><IconClose /></button>
    </div>
    {children}
  </DialogSurface>;
  return typeof document !== 'undefined' && document.body ? createPortal(sheet, document.body) : sheet;
}

function Basis({ data, expanded = false }: { data: NonNullable<Direction['basis']>; expanded?: boolean }) {
  return <div className="gs goal-home-basis">
    <GoalSurfaceCanvas surface={homeBasis(data, expanded)}
      ctx={{ data, writable: false, busy: false, busyAction: null, run: () => {} }}
      fallback={<p role="alert">{t('a2ui.rejected.title')}</p>} />
  </div>;
}

function draftQuestion({ objective, title, reason, source, evidence, basis }: Direction) {
  let question = t('loopx.home.question', objective || '', title, reason);
  if (evidence && !question.includes(evidence)) question += '\n\n' + source + '\n' + evidence;
  const finding = basis?.evidence?.[0];
  if (finding) {
    const context = [finding.source, finding.title, finding.detail].filter(part => part && !question.includes(part));
    if (context.length) question += '\n\n' + context.join('\n');
  }
  const metric = basis?.metric;
  if (metric && metric.current != null) {
    question += '\n\n' + [metric.label, metric.current, metric.unit, metric.freshness === 'stale' && t('a2ui.metric.stale'),
      metric.observedAt].filter(value => value || value === 0).join(' ');
  }
  return question;
}

export function ExplorationDraft({ direction, objective, initialEdit, onClose }: {
  direction: Direction; objective?: string | null; initialEdit?: string; onClose: (edit?: string) => void;
}) {
  const [edit, setEdit] = useState(initialEdit);
  const text = edit ?? draftQuestion(direction);
  const [copied, setCopied] = useState<boolean>();
  return <HomeDialog title={t('loopx.home.draft')} onClose={() => onClose(edit)}>
    <textarea rows={7} aria-label={t('loopx.home.draft')} value={text} onChange={event => {
      setEdit(event.target.value);
      setCopied(undefined);
    }} />
    <p className="goal-home-note">{t('loopx.home.draftHint')}</p>
    {direction.objective !== objective ? <p role="status">{t('loopx.home.changed')}</p>
      : direction.outdated && <p role="status">{t('loopx.home.basisChanged')}</p>}
    <button type="button" className="goal-home-primary" disabled={!text.trim()} onClick={async () => setCopied(await copyText(text))}>
      {copied ? t('common.copied') : t('common.copy')}
    </button>
    {copied === false && <p role="alert">{t('view.copyFailed')}</p>}
  </HomeDialog>;
}

function GoalSource({ token, goalId, summary }: { token?: string; goalId: string; summary?: string | null }) {
  const [read, setRead] = useState<{ revision?: GoalObjectiveRevision | null; error?: boolean }>({});
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setRead({});
    void readObjectiveRevision(token, goalId, controller.signal).then(
      revision => { if (!controller.signal.aborted) setRead({ revision }); },
      () => { if (!controller.signal.aborted) setRead({ error: true }); },
    );
    return () => controller.abort();
  }, [token, goalId, attempt]);
  const { revision } = read;
  if (revision) return <>
    <p>{revision.objective}</p>
    {revision.originalObjective !== revision.objective &&
      <blockquote><b>{t('loopx.home.original')}</b>{revision.originalObjective}</blockquote>}
  </>;
  return <>
    {summary && <blockquote><b>{t('loopx.home.summary')}</b>{summary}</blockquote>}
    {read.error
      ? <p role="alert">{t('loopx.governance.objective.unavailable')} <button type="button" className="ghost" onClick={() => setAttempt(value => value + 1)}>{t('common.retry')}</button></p>
      : <p role="status">{t(revision === null ? 'loopx.home.missing' : 'common.loading')}</p>}
  </>;
}

export function GoalHome({ token, goalId, detail, goal, tree, observations, previous, choice, draftEdits, failed, refreshKey, onChoose, onOpen, onDraft }: {
  token?: string;
  goalId: string;
  refreshKey: number;
  detail: LoopxGoalDetail | null;
  goal?: LoopxGoal;
  tree: AcceptanceTreeView | null;
  observations?: Direction['basis'];
  previous?: Direction['basis'];
  choice?: string;
  draftEdits: Record<string, string>;
  failed?: boolean;
  onChoose: (choice?: string) => void;
  onDraft: React.Dispatch<React.SetStateAction<Direction | undefined>>;
  onOpen: (section: HomeDestination, row?: HomeTarget) => void;
}) {
  const { heading, title, objective, directions, scene, reading, hasMetric, completed } = useMemo(
    () => goalHome(detail, goal, tree, observations), [detail, goal, tree, observations],
  );
  const status = goalStatusInfo({ goal: goal && detail ? {
    ...goal, status: detail.status ?? goal.status,
    activationState: detail.activationState === 'unknown' ? goal.activationState : detail.activationState,
  } : goal });
  const [dialog, setDialog] = useState<string | null>(null);
  const [batch, setBatch] = useState(0);
  const [history, setHistory] = useState(false);
  const step = useRef<HTMLButtonElement>(null);
  const focusNext = useRef(false);
  const options = useMemo(() => directions.flatMap(row => [row, ...(row.trials ?? [])]), [directions]);
  const chosen = options.find(row => row.id === choice);
  const preview = options.find(row => row.id === dialog);
  useEffect(() => {
    if (dialog && dialog !== 'source' && (!detail || dialog !== 'adjust' && !preview)) setDialog(null);
    if (!detail) return;
    if (choice && !chosen) onChoose();
    onDraft(draft => {
      if (!draft || draft.outdated || options.some(row => row.id === draft.id)) return draft;
      return { ...draft, outdated: true };
    });
  }, [detail, dialog, preview, choice, chosen, onChoose, options, onDraft]);
  useEffect(() => {
    if (!focusNext.current) return;
    focusNext.current = false;
    step.current?.focus({ preventScroll: true });
    step.current?.closest('section')?.scrollIntoView({ block: 'nearest' });
  }, [choice]);
  const current = chosen ?? directions[0];
  const ideas = directions.filter(row => row !== current);
  const offset = ideas.length ? batch * 3 % ideas.length : 0;
  const visible = [...ideas.slice(offset), ...ideas.slice(0, offset)].slice(0, 3);
  const pair = preview && (ideas.find(row => row.trials?.includes(preview)) ?? preview);
  const previewIndex = pair ? ideas.indexOf(pair) : -1;
  const choose = (direction?: Direction) => {
    focusNext.current = true;
    onChoose(direction?.id);
    setDialog(null);
    setBatch(0);
  };
  const open = (row: Direction) => {
    setDialog(null);
    if (row.destination === 'draft' || row.destination === 'files') onDraft(row);
    else onOpen(row.destination, { task: row.task, acceptance: row.acceptance });
  };
  const trialButtons = (comparison: Direction, selected: Direction, pick: (row: Direction) => void) =>
    comparison.trials && <div className="goal-home-trials">
      {comparison.trials.map(trial => <button type="button" key={trial.id} aria-pressed={trial === selected}
        onClick={() => pick(trial === selected ? comparison : trial)}>{trial.title}</button>)}
    </div>;
  const label = (row: Direction) => draftEdits[row.id] !== undefined ? t('loopx.home.saved') : openLabel(row);
  const sheet = (dialog === 'source' || dialog === 'adjust' || preview) && <HomeDialog
    title={dialog === 'source' ? t('loopx.home.current') : dialog === 'adjust' ? t('loopx.home.adjust') : t('loopx.home.preview')}
    tools={previewIndex >= 0 && ideas.length > 1 && <div className="goal-home-cycle">
      <button type="button" aria-label={t('loopx.home.previousIdea')} onClick={() => setDialog(ideas[(previewIndex + ideas.length - 1) % ideas.length].id)}><IconArrowLeft /></button>
      <button type="button" aria-label={t('loopx.home.nextIdea')} onClick={() => setDialog(ideas[(previewIndex + 1) % ideas.length].id)}><IconArrowRight /></button>
    </div>}
    onClose={() => setDialog(null)}>
    {dialog === 'source' ? <>
      {title && title !== objective && <h3>{title}</h3>}
      <GoalSource key={refreshKey} token={token} goalId={goalId} summary={objective} />
    </> : dialog === 'adjust' ? ideas.map(row =>
      <button className="goal-home-option" type="button" key={row.id} onClick={() => setDialog(row.id)}>
        {row.title}<IconChevronRight size={16} />
      </button>) : preview && <>
        <h3 key={preview.id} aria-live="polite">{preview.title}</h3>
        {(preview.basis || preview.reason !== preview.evidence) && <p>{preview.reason}</p>}
        {pair && trialButtons(pair, preview, row => setDialog(row.id))}
        {preview.basis ? <Basis key={'basis-' + pair?.id} data={preview.basis} expanded />
          : <blockquote><b>{preview.source}</b>{preview.evidence}</blockquote>}
        <p className="goal-home-note">{t('loopx.home.local')}</p>
        <button type="button" className="goal-home-primary" onClick={() => choose(preview)}>
          {t('loopx.home.adopt')}<IconArrowRight />
        </button>
        <button type="button" className="ghost" onClick={() => open(preview)}>{label(preview)}</button>
      </>}
  </HomeDialog>;

  const past = history && previous?.goal.id === goalId ? previous : undefined;
  const landmark = failed ? 'unavailable' : scene ?? 'start';
  const StepIcon = current?.task?.role === 'user' || tree?.pendingOwnerGate ? IconHand
    : current?.task ? IconList : current?.basis?.evidence?.length ? IconSearch : IconArrowRight;
  const gap = current?.acceptance && 'gap' in current.acceptance ? current.acceptance.gap : null;
  return <div className="goal-home" data-scene={landmark} data-failed={tree?.gates.some(gate => gate.verdict === 'failed') || undefined}>
    <header className="goal-home-hero">
      <GoalLandscape key={landmark} scene={landmark} />
      <div className="goal-home-heading">
        <button type="button" aria-label={t('loopx.home.read')} aria-haspopup="dialog" onClick={() => setDialog('source')}>
          <IconTarget size={16} />{t('loopx.home.read')}<IconChevronRight size={14} />
        </button>
        {status && (status.tone === 'paused' || status.tone === 'issue' || status.tone === 'attention') &&
          <span className={`loopx-status-pill is-${status.tone}`}>{status.tone === 'attention' && detail && detail.userTodos.open > 1
            ? t('loopx.distance.blocker.userTodos', detail.userTodos.open) : status.label}</span>}
      </div>
      {heading && <h2>{heading}</h2>}
      {!objective ? <p>{t('loopx.home.missing')}</p> : heading !== objective && <p>{objective}</p>}
    </header>
    {detail && <div className="goal-home-body">
      <section className="goal-home-focus">
        <div className="goal-home-row">
          <h2><StepIcon size={18} />{past ? t('loopx.home.previous') : t('loopx.accept.next')}</h2>
          {past ? <button type="button" onClick={() => setHistory(false)}><IconArrowRight size={16} />{t('loopx.home.latest')}</button>
            : chosen
              ? <button type="button" onClick={() => choose()}><IconCornerUpLeft size={16} />{t('loopx.home.undo')}</button>
              : ideas.length > 0 && <button type="button" aria-haspopup="dialog" onClick={() => setDialog('adjust')}><IconSliders size={16} />{t('loopx.home.adjust')}</button>}
        </div>
        {past ? <Basis data={past} expanded /> : <>
          <div className="goal-home-step" aria-live="polite">
            <div key={current?.id} className="goal-home-summary">
              <h3>{current?.title || t('loopx.home.noNext')}</h3>
              {current && <p>{current.reason}</p>}
              {gap?.evidenceRequired && <p className="goal-home-required"><strong>{t('loopx.accept.required')}</strong> {gap.evidenceRequired}</p>}
              {chosen && <small>{t('loopx.home.chosen')}</small>}
            </div>
            {hasMetric && <div className="goal-home-reading" data-state={reading?.freshness ?? 'unavailable'}>
              {reading && reading.current != null ? <>
                <span>{reading.label}</span>
                <strong>{formatNumber(reading.current, { maximumSignificantDigits: 15 })} {reading.unit}</strong>
                {reading.freshness === 'stale' ? <span>{t('a2ui.metric.stale')}</span> : reading.delta && <span>{reading.delta}</span>}
              </> : <>— {t('a2ui.metric.noReading')}</>}
            </div>}
            {current?.trials && trialButtons(current, current, choose)}
            {current && <button type="button" ref={step} className="goal-home-primary" onClick={() => open(current)}>
              {label(current)}<IconArrowRight />
            </button>}
          </div>
          {completed && current?.task?.role === 'agent' && <button type="button" className="goal-home-done"
            onClick={() => onOpen('tasks', { task: { todoId: completed.id, role: 'agent' } })}>
            <span>{t('loopx.tasks.state.done')}</span><b>{completed.text}</b><IconChevronRight size={14} />
          </button>}
          <div className="goal-home-links">
            {current?.basis && <Basis key={current.id} data={current.basis} />}
            {previous && <button type="button" onClick={() => setHistory(true)}>{t('loopx.home.previous')}</button>}
            {(current?.destination === 'files' || completed && current?.task?.role === 'agent') &&
              <button type="button" className="goal-home-files" onClick={() => onOpen('files')}>{t('loopx.home.files')}</button>}
          </div>
        </>}
      </section>
      {!past && ideas.length > 0 && <section className="goal-home-explore">
        <div className="goal-home-row">
          <h2><IconSparkle size={18} />{t('loopx.home.explore')}</h2>
          {ideas.length > 3 && <div className="goal-home-cycle">
            {offset !== 0 && <button type="button" aria-label={t('loopx.home.resetBatch')} onClick={() => setBatch(0)}><IconCornerUpLeft size={16} /></button>}
            <button type="button" onClick={() => setBatch(value => value + 1)}>
              <IconRefresh size={16} />{t('loopx.home.more')}
            </button>
          </div>}
        </div>
        <div className="goal-home-ideas" aria-live="polite">
          {visible.map(row => <button key={row.id} type="button" aria-haspopup="dialog" onClick={() => setDialog(row.id)}>
            <IdeaArt row={row} />
            <span><b>{row.title}</b><small>{draftEdits[row.id] !== undefined ? t('loopx.home.saved') : row.reason}</small></span><IconChevronRight size={16} />
          </button>)}
        </div>
      </section>}
    </div>}
    {sheet}
  </div>;
}
