import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { metricChange } from '../a2ui/goal-surface';
import { useIsNarrow } from '../hooks';
import { copyText } from '../clipboard';
import { formatDateTime, formatNumber, t } from '../i18n';
import type { AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { homeBasis, goalHome, type Direction, type HomeDestination, type HomeScene, type HomeTarget } from '../loopx/goal-home';
import { compactGoalText, executionSummary, goalDisplayTitle, goalStatusInfo } from '../loopx/goal-summary';
import { readObjectiveRevision, type GoalObjectiveRevision } from '../loopx/governance';
import type { LoopxGoal } from '../loopx/status';
import { DialogSurface } from './Dialog';
import { DiscussItem } from './GoalItemActions';
import { GoalLandscape, IdeaArt } from './GoalHomeArt';
import { GoalVerification } from './GoalAcceptance';
import { GoalSurfaceCanvas, Sparkline } from './GoalSurfaceCatalog';
import { IconArrowLeft, IconArrowRight, IconChevronRight, IconClose, IconCornerUpLeft, IconHand, IconList, IconSearch, IconRefresh, IconSliders, IconSparkle, IconTarget } from './icons';

export function GoalMemberRecords({ goal, detail, onOpen }: {
  goal: LoopxGoal;
  detail: LoopxGoalDetail;
  onOpen: (section: HomeDestination, target?: HomeTarget) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const limit = useIsNarrow() ? 1 : 3;
  const rows = detail.memberDeliveries?.filter(row => goal.registeredAgents?.includes(row.agentId));
  if (detail.goalId !== goal.goalId || !rows?.length || goal.acceptance?.coverage === 'unavailable') return null;
  return <section className="goal-member-records">
    <header>
      <h3 className="gs-title">{t('loopx.home.memberRecords')}</h3>
      {rows.length > limit && <button type="button" className="ghost" aria-expanded={expanded}
        onClick={() => setExpanded(!expanded)}>{expanded ? t('overview.showLess') : t('overview.showAll', rows.length)}</button>}
    </header>
    {(expanded ? rows : rows.slice(0, limit)).map(row =>
      <button type="button" key={row.agentId} className="ghost goal-member-record"
        onClick={() => onOpen('tasks', { task: { todoId: row.todoId, role: 'agent' } })}>
        <strong>{row.agentId}</strong>
        <span>{goalDisplayTitle(row.title)}</span>
        <small>{t('loopx.home.recordRefs', row.evidenceCount)}</small>
        <time dateTime={row.recordedAt}>{formatDateTime(row.recordedAt, { dateStyle: 'short', timeStyle: 'short' })}</time>
        <IconChevronRight size={14} />
      </button>)}
  </section>;
}

const openLabel = (row?: Direction) => row?.task ? t('entity.openTask')
  : row?.destination === 'draft' || row?.destination === 'files' ? t('loopx.home.draft')
  : row?.destination === 'acceptance' ? t('loopx.home.acceptance') : t('loopx.home.tasks');

/** Monotonically pick the newest AcceptanceTree revision across live and cached readbacks. */
export function selectNewestAcceptanceTree(
  primary: AcceptanceTreeView | null | undefined,
  fallback: AcceptanceTreeView | null | undefined,
): AcceptanceTreeView | null {
  if (!primary) return fallback ?? null;
  if (!fallback) return primary;
  return fallback.revision > primary.revision ? fallback : primary;
}

type Theme = { scene: HomeScene; failed?: boolean };
export type HomeDraft = Direction & Theme;

function HomeDialog({ title, children, tools, footer, theme, bodyKey, onClose }: {
  title: string; children: ReactNode; tools?: ReactNode; footer?: ReactNode; theme: Theme; onClose: () => void;
  bodyKey?: string;
}) {
  const headingId = useId();
  const sheet = <DialogSurface labelledBy={headingId} className="goal-home-dialog" onClose={onClose}
    data-scene={theme.scene} data-failed={theme.failed}>
    <header className="goal-home-row">
      <h2 id={headingId}>{title}</h2>
      {tools}
      <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={onClose}><IconClose /></button>
    </header>
    <div key={bodyKey} className="goal-home-dialog-body">{children}</div>
    {footer && <footer className="goal-home-dialog-footer">{footer}</footer>}
  </DialogSurface>;
  return typeof document !== 'undefined' && document.body ? createPortal(sheet, document.body) : sheet;
}

function Basis({ data, expanded = false, trialId }: { data: NonNullable<Direction['basis']>; expanded?: boolean; trialId?: string }) {
  return <div className="gs goal-home-basis">
    <GoalSurfaceCanvas surface={homeBasis(data, expanded)}
      ctx={{ data, trialId, writable: false, busy: false, busyAction: null, run: () => {} }}
      fallback={<p role="alert">{t('a2ui.rejected.title')}</p>} />
  </div>;
}

function SolutionLines({ comparison, trialId }: { comparison: Direction; trialId?: string }) {
  return <span className="goal-home-solutions">{comparison.basis?.solutions?.map(option => {
    const tag = option.id === comparison.basis?.selectedSolutionId ? t('a2ui.solution.selected')
      : option.recommended ? t('a2ui.solution.recommended') : null;
    return <span key={option.id} data-trying={trialId === option.id || undefined}>
      {tag && <em>{tag}</em>}<strong>{option.title}</strong> {option.summary}
    </span>;
  })}</span>;
}

const metricNumber = (value: number) => formatNumber(value, { maximumSignificantDigits: 15 });

export function draftQuestion({ objective, title, reason, source, evidence, basis }: Direction) {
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
  direction: HomeDraft; objective?: string | null; initialEdit?: string; onClose: (edit?: string) => void;
}) {
  const [edit, setEdit] = useState(initialEdit);
  const original = draftQuestion(direction);
  const text = edit ?? original;
  const [copy, setCopy] = useState<{ text: string; ok: boolean }>();
  const copied = copy?.text === text ? copy.ok : undefined;
  const update = (value: string) => {
    setEdit(value === original ? undefined : value);
    setCopy(undefined);
  };
  return <HomeDialog title={t('loopx.home.draft')} theme={direction} onClose={() => onClose(edit)} footer={<>
    {copied === false && <p role="alert">{t('view.copyFailed')}</p>}
    <button type="button" className="goal-home-primary" disabled={!text.trim()} onClick={async () => setCopy({ text, ok: await copyText(text) })}>
      {copied ? t('common.copied') : t('common.copy')}
    </button>
    {edit !== undefined && <button type="button" className="ghost" onClick={() => update(original)}>{t('loopx.home.resetDraft')}</button>}
  </>}>
    <textarea rows={7} aria-label={t('loopx.home.draft')} value={text} onChange={event => update(event.target.value)} />
    <p className="goal-home-note">{t('loopx.home.draftHint')}</p>
    {direction.objective !== objective ? <p role="status">{t('loopx.home.changed')}</p>
      : direction.outdated && <p role="status">{t('loopx.home.basisChanged')}</p>}
  </HomeDialog>;
}

export function GoalSource({ token, goalId, summary }: { token?: string; goalId: string; summary?: string | null }) {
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
  onDraft: React.Dispatch<React.SetStateAction<HomeDraft | undefined>>;
  onOpen: (section: HomeDestination, row?: HomeTarget) => void;
}) {
  const resolvedTree = useMemo(
    () => selectNewestAcceptanceTree(observations?.acceptanceTree, tree),
    [observations?.acceptanceTree, tree],
  );
  const { heading, title, objective, directions, scene, reading, hasMetric, completed } = useMemo(
    () => goalHome(detail, goal, resolvedTree, observations), [detail, goal, resolvedTree, observations],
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
  const pageSize = useIsNarrow() && goal?.acceptance?.goalId === goalId
    && goal.acceptance.coverage !== 'unavailable' && goal.acceptance.contract?.outcomes?.length ? 1 : 3;
  const pages = Math.ceil(ideas.length / pageSize);
  const page = batch < pages ? batch : 0;
  if (page !== batch) setBatch(page);
  const visible = ideas.slice(page * pageSize, (page + 1) * pageSize);
  const landmark = failed ? 'unavailable' : scene ?? 'start';
  const theme: Theme = { scene: landmark, failed: tree?.gates.some(gate => gate.verdict === 'failed') || undefined };
  const pair = preview && (ideas.find(row => row.trials?.includes(preview)) ?? preview);
  const previewIndex = pair ? ideas.indexOf(pair) : -1;
  const browseIdea = (offset: number) => {
    const index = (previewIndex + ideas.length + offset) % ideas.length;
    setBatch(Math.floor(index / pageSize));
    setDialog(ideas[index].id);
  };
  const choose = (direction?: Direction) => {
    focusNext.current = true;
    onChoose(direction?.id);
    setDialog(null);
    setBatch(0);
  };
  const open = (row: Direction) => {
    setDialog(null);
    if (row.destination === 'draft' || row.destination === 'files') onDraft({ ...row, ...theme });
    else onOpen(row.destination, { task: row.task, acceptance: row.acceptance });
  };
  const trialButtons = (comparison: Direction, selected: Direction, pick: (row: Direction) => void) =>
    comparison.trials && <div className="goal-home-trials">
      {comparison.trials.map(trial => <button type="button" key={trial.id} aria-pressed={trial === selected}
        onClick={() => pick(trial === selected ? comparison : trial)}>{trial.title}</button>)}
    </div>;
  const label = (row: Direction) => draftEdits[row.id] !== undefined ? t('loopx.home.saved') : openLabel(row);
  const sheet = (dialog === 'source' || dialog === 'adjust' || preview) && <HomeDialog theme={theme}
    bodyKey={pair?.id}
    title={dialog === 'source' ? t('loopx.home.current') : dialog === 'adjust' ? t('loopx.home.adjust') : t('loopx.home.preview')}
    tools={previewIndex >= 0 && ideas.length > 1 && <div className="goal-home-cycle">
      <button type="button" aria-label={t('loopx.home.previousIdea')} onClick={() => browseIdea(-1)}><IconArrowLeft /></button>
      <button type="button" aria-label={t('loopx.home.nextIdea')} onClick={() => browseIdea(1)}><IconArrowRight /></button>
    </div>}
    onClose={() => setDialog(null)}
    footer={preview && <>
      <p className="goal-home-note">{t('loopx.home.local')}</p>
      <button type="button" className="goal-home-primary" onClick={() => choose(preview)}>
        {t('loopx.home.adopt')}<IconArrowRight />
      </button>
      <button type="button" className="ghost" onClick={() => open(preview)}>{label(preview)}</button>
    </>}>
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
        {preview.basis ? <Basis data={preview.basis} trialId={preview.trialId} expanded />
          : preview.evidence !== preview.title && <blockquote><b>{preview.source}</b>{preview.evidence}</blockquote>}
      </>}
  </HomeDialog>;

  const delta = reading && metricChange(reading);
  const past = history && previous?.goal.id === goalId ? previous : undefined;
  const StepIcon = current?.task?.role === 'user' || tree?.pendingOwnerGate ? IconHand
    : current?.task ? IconList : current?.basis?.evidence?.length ? IconSearch : IconArrowRight;
  const gap = current?.acceptance && 'gap' in current.acceptance ? current.acceptance.gap : null;
  return <div className="goal-home" data-scene={landmark} data-failed={theme.failed}>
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
      {heading && <h2>{compactGoalText(heading)}</h2>}
      {observations?.executionTasks && <p>{executionSummary(observations.executionTasks)}</p>}
      {observations?.latestProgress && <p className="gs-latest">{observations.latestProgress}</p>}
      {!objective ? <p>{t('loopx.home.missing')}</p> : heading !== objective && <p>{compactGoalText(objective)}</p>}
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
              <h3>{current?.title ? compactGoalText(current.title) : t('loopx.home.noNext')}</h3>
              {current?.trials ? <SolutionLines comparison={current} /> : current && <p>{compactGoalText(current.reason)}</p>}
              {gap?.evidenceRequired && <p className="goal-home-required"><strong>{t('loopx.accept.required')}</strong> {gap.evidenceRequired}</p>}
              {chosen && <small>{t('loopx.home.chosen')}</small>}
            </div>
            {hasMetric && <div className="goal-home-reading" data-state={reading?.freshness ?? 'unavailable'}
              key={reading?.observedAt ?? reading?.current}>
              {reading && reading.current != null ? <>
                <span>{reading.label}</span>
                <strong>{metricNumber(reading.current)} {reading.unit}</strong>
                <Sparkline points={reading.history} />
                {reading.target != null && <span>{t('a2ui.metric.target', [metricNumber(reading.target), reading.unit].filter(Boolean).join(' '))}</span>}
                {delta && <span>{delta}</span>}
                <span>{t(reading.freshness === 'stale' ? 'a2ui.metric.stale' : 'loopx.home.fresh')}</span>
              </> : <>— {t('a2ui.metric.noReading')}</>}
            </div>}
            {current?.trials && trialButtons(current, current, choose)}
            <div className="goal-home-actions">
              <button type="button" ref={step} className="goal-home-primary" onClick={() => !current ? onOpen('tasks')
                : current.destination === 'files' ? onOpen('files') : open(current)}>
                {current?.destination === 'files' ? t('loopx.home.files') : current ? label(current) : t('loopx.home.tasks')}<IconArrowRight />
              </button>
              {current && (current.task
                ? <DiscussItem task={{ title: current.title, role: current.task.role, state: 'open' }} />
                : <DiscussItem next={current.title} />)}
            </div>
          </div>
          {completed && current?.task?.role === 'agent' && <button type="button" className="goal-home-done"
            onClick={() => onOpen('tasks', { task: { todoId: completed.id, role: 'agent' } })}>
            <span>{t('loopx.tasks.state.done')}</span><b>{compactGoalText(completed.text)}</b><IconChevronRight size={14} />
          </button>}
          <div className="goal-home-links">
            {current?.basis && <Basis key={current.id} data={current.basis} trialId={current.trialId} />}
            {previous && <button type="button" onClick={() => setHistory(true)}>{t('loopx.home.previous')}</button>}
            {current?.destination === 'files' && <button type="button" onClick={() => open(current)}>{label(current)}</button>}
            {completed && current?.task?.role === 'agent' &&
              <button type="button" className="goal-home-files" onClick={() => onOpen('files')}>{t('loopx.home.files')}</button>}
          </div>
        </>}
      </section>
      {!past && observations && <GoalVerification data={observations} tree={resolvedTree} detail={detail}
        onOpenAcceptance={() => onOpen('acceptance')} />}
      {!past && ideas.length > 0 && <section className="goal-home-explore">
        <div className="goal-home-row">
          <h2><IconSparkle size={18} />{t('loopx.home.explore')}</h2>
          {pages > 1 && <div className="goal-home-cycle">
            {page !== 0 && <button type="button" aria-label={t('loopx.home.resetBatch')} onClick={() => setBatch(0)}><IconCornerUpLeft size={16} /></button>}
            <button type="button" onClick={() => setBatch((page + 1) % pages)}>
              <IconRefresh size={16} />{t('loopx.home.more', page + 1, pages)}
            </button>
          </div>}
        </div>
        <div className="goal-home-ideas" aria-live="polite">
          {visible.map(row => <button key={row.id} type="button" aria-haspopup="dialog"
            onClick={() => setDialog(row.trials?.includes(current) ? current.id : row.id)}>
            <IdeaArt row={row} />
            <span><b>{compactGoalText(row.title)}</b>
              {row.trials && <SolutionLines comparison={row} trialId={preview?.trialId ?? current?.trialId} />}
              {draftEdits[row.id] !== undefined ? <small>{t('loopx.home.saved')}</small>
                : !row.trials && row.reason !== row.source && <small>{compactGoalText(row.reason)}</small>}
            </span><IconChevronRight size={16} />
          </button>)}
        </div>
      </section>}
    </div>}
    {sheet}
  </div>;
}
