import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { t } from '../i18n';
import type { AcceptanceTreeView } from '../loopx/acceptance';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { goalHome, type Direction, type HomeDestination } from '../loopx/goal-home';
import { goalStatusInfo } from '../loopx/goal-summary';
import { readObjectiveRevision, type GoalObjectiveRevision } from '../loopx/governance';
import type { LoopxGoal } from '../loopx/status';
import { DialogSurface } from './Dialog';
import { GoalLandscape, IdeaArt } from './GoalHomeArt';
import { IconArrowRight, IconChevronRight, IconClose, IconCornerUpLeft, IconExternal, IconRefresh, IconSliders, IconSparkle, IconTarget } from './icons';

const openLabel = (row?: Direction) => row?.task ? t('entity.openTask')
  : row?.destination === 'files' ? t('loopx.home.files')
  : row?.destination === 'acceptance' ? t('loopx.home.acceptance') : t('loopx.home.tasks');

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

export function GoalHome({ token, goalId, detail, goal, tree, choices, onChoose, onOpen }: {
  token?: string;
  goalId: string;
  detail: LoopxGoalDetail | null;
  goal?: LoopxGoal;
  tree: AcceptanceTreeView | null;
  choices: string[];
  onChoose: (choices: string[]) => void;
  onOpen: (section: HomeDestination, task?: Direction['task']) => void;
}) {
  const { heading, title, objective, directions } = goalHome(detail, goal, tree);
  const status = goalStatusInfo({ goal });
  const [dialog, setDialog] = useState<string | null>(null);
  const [batch, setBatch] = useState(0);
  const headingId = useId();
  const step = useRef<HTMLButtonElement>(null);
  const chosen = directions.find(row => row.id === choices.at(-1));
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
  const sheet = (dialog === 'source' || dialog === 'adjust' || preview) && <DialogSurface key={dialog} labelledBy={headingId} className="goal-home-dialog" onClose={() => setDialog(null)}>
    <div className="goal-home-row">
      <h2 id={headingId}>{dialog === 'source' ? t('loopx.home.current') : dialog === 'adjust' ? t('loopx.home.adjust') : t('loopx.home.preview')}</h2>
      <button type="button" className="icon-btn" aria-label={t('common.close')} onClick={() => setDialog(null)}><IconClose /></button>
    </div>
    {dialog === 'source' ? <>
      {title && title !== objective && <h3>{title}</h3>}
      <GoalSource token={token} goalId={goalId} summary={objective} />
    </> : dialog === 'adjust' ? ideas.map(row =>
      <button className="goal-home-option" type="button" key={row.id} onClick={() => setDialog(row.id)}>
        {row.title}<IconChevronRight size={16} />
      </button>) : preview && <>
        <h3>{preview.title}</h3>
        {preview.reason !== preview.evidence && <p>{preview.reason}</p>}
        <blockquote><b>{preview.source}</b>{preview.evidence}</blockquote>
        <p className="goal-home-note">{t('loopx.home.local', openLabel(preview))}</p>
        <button type="button" className="goal-home-primary" onClick={() => choose(preview)}>
          {t('loopx.home.adopt')}<IconArrowRight />
        </button>
      </>}
  </DialogSurface>;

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
        <button type="button" ref={step} className="goal-home-primary" onClick={() => onOpen(current?.destination ?? 'tasks', current?.task)}>
          {openLabel(current)}<IconArrowRight />
        </button>
      </div>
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
    {sheet && (typeof document !== 'undefined' && document.body ? createPortal(sheet, document.body) : sheet)}
  </div>;
}
