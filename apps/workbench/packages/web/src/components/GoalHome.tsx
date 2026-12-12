import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { copyText } from '../clipboard';
import { t } from '../i18n';
import type { AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { homeBasis, goalHome, type Direction, type HomeDestination } from '../loopx/goal-home';
import { goalStatusInfo } from '../loopx/goal-summary';
import { readObjectiveRevision, type GoalObjectiveRevision } from '../loopx/governance';
import type { LoopxGoal } from '../loopx/status';
import { DialogSurface } from './Dialog';
import { GoalLandscape, IdeaArt } from './GoalHomeArt';
import { GoalSurfaceCanvas } from './GoalSurfaceCatalog';
import { IconArrowRight, IconChevronRight, IconClose, IconCornerUpLeft, IconExternal, IconRefresh, IconSliders, IconSparkle, IconTarget } from './icons';

const openLabel = (row?: Direction) => row?.task ? t('entity.openTask')
  : row?.destination === 'draft' || row?.destination === 'files' ? t('loopx.home.draft')
  : row?.destination === 'acceptance' ? t('loopx.home.acceptance') : t('loopx.home.tasks');

function HomeDialog({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  const headingId = useId();
  const sheet = <DialogSurface labelledBy={headingId} className="goal-home-dialog" onClose={onClose}>
    <div className="goal-home-row">
      <h2 id={headingId}>{title}</h2>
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

function draftQuestion({ objective, title, reason, source, evidence }: Direction) {
  const question = t('loopx.home.question', objective || '', title, reason);
  return evidence && !question.includes(evidence) ? question + '\n\n' + source + '\n' + evidence : question;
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

export function GoalHome({ token, goalId, detail, goal, tree, observations, choices, refreshKey, onChoose, onOpen, onDraft }: {
  token?: string;
  goalId: string;
  refreshKey: number;
  detail: LoopxGoalDetail | null;
  goal?: LoopxGoal;
  tree: AcceptanceTreeView | null;
  observations?: Direction['basis'];
  choices: string[];
  onChoose: (choices: string[]) => void;
  onDraft: React.Dispatch<React.SetStateAction<Direction | undefined>>;
  onOpen: (section: HomeDestination, task?: Direction['task']) => void;
}) {
  const { heading, title, objective, directions } = goalHome(detail, goal, tree, observations);
  const status = goalStatusInfo({ goal: goal && detail ? {
    ...goal, status: detail.status ?? goal.status,
    activationState: detail.activationState === 'unknown' ? goal.activationState : detail.activationState,
  } : goal });
  const [dialog, setDialog] = useState<string | null>(null);
  const [batch, setBatch] = useState(0);
  const step = useRef<HTMLButtonElement>(null);
  const chosen = directions.find(row => row.id === choices.at(-1));
  useEffect(() => {
    if (detail && choices.length && !chosen) onChoose([]);
  }, [detail, choices, chosen, onChoose]);
  useEffect(() => {
    if (detail) onDraft(draft => {
      if (!draft || draft.outdated || directions.some(row => row.id === draft.id)) return draft;
      return { ...draft, outdated: true };
    });
  }, [detail, directions, onDraft]);
  const current = chosen ?? directions[0];
  const ideas = directions.filter(row => row !== current);
  const offset = ideas.length ? batch * 3 % ideas.length : 0;
  const visible = [...ideas.slice(offset), ...ideas.slice(0, offset)].slice(0, 3);
  const preview = ideas.find(row => row.id === dialog);
  const choose = (direction?: Direction) => {
    onChoose(direction ? [...choices, direction.id] : choices.slice(0, -1));
    setDialog(null);
    setBatch(0);
    step.current?.focus();
  };
  const open = (row: Direction) => {
    setDialog(null);
    if (row.destination === 'draft' || row.destination === 'files') onDraft(row);
    else onOpen(row.destination, row.task);
  };
  const sheet = (dialog === 'source' || dialog === 'adjust' || preview) && <HomeDialog key={dialog}
    title={dialog === 'source' ? t('loopx.home.current') : dialog === 'adjust' ? t('loopx.home.adjust') : t('loopx.home.preview')}
    onClose={() => setDialog(null)}>
    {dialog === 'source' ? <>
      {title && title !== objective && <h3>{title}</h3>}
      <GoalSource key={refreshKey} token={token} goalId={goalId} summary={objective} />
    </> : dialog === 'adjust' ? ideas.map(row =>
      <button className="goal-home-option" type="button" key={row.id} onClick={() => setDialog(row.id)}>
        {row.title}<IconChevronRight size={16} />
      </button>) : preview && <>
        <h3>{preview.title}</h3>
        {(preview.basis || preview.reason !== preview.evidence) && <p>{preview.reason}</p>}
        {preview.basis ? <Basis data={preview.basis} expanded />
          : <blockquote><b>{preview.source}</b>{preview.evidence}</blockquote>}
        <p className="goal-home-note">{t('loopx.home.local', openLabel(preview))}</p>
        <button type="button" className="goal-home-primary" onClick={() => choose(preview)}>
          {t('loopx.home.adopt')}<IconArrowRight />
        </button>
        <button type="button" className="ghost" onClick={() => open(preview)}>{openLabel(preview)}</button>
      </>}
  </HomeDialog>;

  return <div className="goal-home">
    <header className="goal-home-hero">
      <GoalLandscape />
      <div className="goal-home-heading">
        <button type="button" aria-label={t('loopx.home.read')} aria-haspopup="dialog" onClick={() => setDialog('source')}>
          <IconTarget />{t('loopx.home.current')}<IconChevronRight size={14} />
        </button>
        {status && (status.tone === 'paused' || status.tone === 'issue' || status.tone === 'attention') &&
          <span className={`loopx-status-pill is-${status.tone}`}>{status.label}</span>}
      </div>
      {heading && <h2>{heading}</h2>}
      {!objective ? <p>{t('loopx.home.missing')}</p> : heading !== objective && <p>{objective}</p>}
    </header>
    {detail && <section>
      <div className="goal-home-row">
        <h2><IconArrowRight size={20} />{t('loopx.accept.next')}</h2>
        {chosen
          ? <button type="button" onClick={() => choose()}><IconCornerUpLeft size={16} />{t('loopx.home.undo')}</button>
          : ideas.length > 0 && <button type="button" aria-haspopup="dialog" onClick={() => setDialog('adjust')}><IconSliders size={16} />{t('loopx.home.adjust')}</button>}
      </div>
      <div className="goal-home-step" aria-live="polite">
        <div>
          <h3>{current?.title || t('loopx.home.noNext')}</h3>
          {current && <p>{current.reason}</p>}
          {chosen && <small>{t('loopx.home.chosen')}</small>}
        </div>
        {current && <button type="button" ref={step} className="goal-home-primary" onClick={() => open(current)}>
          {openLabel(current)}<IconArrowRight />
        </button>}
        {current?.destination === 'files' && <button className="goal-home-files" type="button" onClick={() => onOpen('files')}>{t('loopx.home.files')}</button>}
      </div>
      {current?.basis && <Basis key={current.id} data={current.basis} />}
    </section>}
    {ideas.length > 0 && <section>
      <div className="goal-home-row">
        <h2><IconSparkle size={21} />{t('loopx.home.explore')}</h2>
        {ideas.length > 3 && <button type="button" onClick={() => setBatch(value => value + 1)}>
          <IconRefresh size={16} />{t('loopx.home.more')}
        </button>}
      </div>
      <div className="goal-home-ideas" aria-live="polite">
        {visible.map((row, index) => <button key={row.id} type="button" aria-haspopup="dialog" onClick={() => setDialog(row.id)}>
          <IdeaArt index={(batch % 2) * 3 + index} />
          <span><b>{row.title}</b><small>{row.reason}</small></span><IconExternal size={16} />
        </button>)}
      </div>
    </section>}
    {sheet}
  </div>;
}
