/**
 * The A2UI surface of a Goal: a stage bar, the surface under it, and on demand its inspector.
 *
 * The daemon sends the layout and the data it binds to: one saved for the Goal, or one it made.
 * The layout on screen is checked against the catalog before anything is drawn, whoever wrote it:
 * the daemon, this page's default, or an edit. What fails is refused, with the reason and a way back.
 * A daemon without the surface feature still gets a page: the default layout, built from the Goal's
 * own status, with nothing on it that pretends to be a control.
 *
 * Every button goes through one route and one gate. An action that spends quota or closes a cycle
 * asks first, and what the daemon says it did is repeated as is. Nothing here merges or publishes.
 */
import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react';
import { ApiError, type Api } from '../api';
import {
  GOAL_SURFACE_STAGES, describeSurfaceIssue, loopStateOf, measuredSamples, nextGoalSurfaceStage,
  readGoalSurfaceDocument, stageFromCycleStage, synthesizeLocalGoalSurface, validateA2UISurface, validateGoalSurfaceDataModel,
  type A2UIValidationIssue, type AllowedSurfaceActionId, type GoalSurfaceActionResult, type GoalSurfaceDocument,
  type GoalSurfaceStage, type StitchLoop,
} from '../a2ui/goal-surface';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { failureLabel, loopxFailureOf } from '../loopx/status';
import { t, type MessageKey } from '../i18n';
import { Dialog } from './Dialog';
import { GoalSurfaceCanvas, type SurfaceContext } from './GoalSurfaceCatalog';
import { GoalSurfaceInspector, type GoalSurfaceInspectorScope } from './GoalSurfaceInspector';
import { GoalSurfaceLoop } from './GoalSurfaceLoop';
import { IconAlertTriangle, IconCheckCircle, IconClose, IconRefresh, IconSurface, IconXCircle } from './icons';

export { GoalSurfaceCanvas };

const STAGE_KEYS: Record<GoalSurfaceStage, MessageKey> = { explore: 'a2ui.stage.explore', decide: 'a2ui.stage.decide', review: 'a2ui.stage.review', watch: 'a2ui.stage.watch' };
const MODE_WORDS: Record<'observe' | 'propose' | 'pr', MessageKey> = { observe: 'a2ui.loop.mode.observe', propose: 'a2ui.loop.mode.propose', pr: 'a2ui.loop.mode.pr' };
/** The actions that ask before they run, and where their words are. The others only read. */
const CONFIRMED = new Set<AllowedSurfaceActionId>(['advance_stage', 'start_build', 'select_solution', 'dismiss_cycle', 'pause_loop', 'resume_loop', 'reset_surface']);
/** How many issues the refusal lists before the rest are left to the inspector. */
const LISTED_ISSUES = 6;
/** The actions that act on the Goal's loop. The others act on the Goal or on this page's layout. */
const LOOP_ACTIONS: ReadonlySet<AllowedSurfaceActionId> = new Set<AllowedSurfaceActionId>([
  'run_probe', 'select_solution', 'dismiss_cycle', 'start_build', 'refresh_reflect', 'pause_loop', 'resume_loop',
]);

type Load =
  | {
    kind: 'ready';
    hostKey: string;
    goalId: string;
    document: GoalSurfaceDocument;
    exploration?: LoopxGoalDetail;
    detailFailed?: boolean;
    previous?: GoalSurfaceDocument['dataModel'];
    foldMonitoring?: boolean;
    emptyLocal?: boolean;
    loops: StitchLoop[];
    /** The hub knows Stitch Loops. */
    loopsSupported: boolean;
    /** The hub takes surface actions; without that, the surface is a view. */
    writable: boolean;
    /**
     * The saved layout, when it was refused and another one is on screen instead. `surface` is that
     * layout when this page refused it; the daemon gives only its reason when it refused it first.
     */
    refused: { surface: unknown | null; issues: A2UIValidationIssue[] } | null;
    /** False when the saved layout could not be read for a reason other than there being none. */
    live: boolean;
  }
  | { kind: 'failed'; hostKey: string; goalId: string; message: string; detail: string };

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
const words = (value: unknown): string | null => (typeof value === 'string' ? value : null);

// The daemon's default Explore layout shows telemetry. Its checklist comes from Goal tasks,
// which are actionable in the overview and do not by themselves supply an observation.
function unobservedExplore({ stage, dataModel: data, surface }: GoalSurfaceDocument) {
  const metric = data.metric;
  return stage === 'explore' && !data.loop && !data.secondaryMetric &&
    !data.evidence?.length && !data.solutions?.length && !data.selectedSolutionId &&
    !data.memory?.length && !data.hypotheses?.length && !data.table && !data.pr && !data.visual &&
    !data.goal.recommendedAction && !data.goal.todoProgress && !surface.components.some(node => node.type === 'Checklist') &&
    metric?.freshness === 'unavailable' && metric.current == null && metric.after == null && metric.target == null &&
    !metric.watch && !metric.observedAt && !measuredSamples(metric.history).length && !measuredSamples(metric.watchHistory).length;
}

/**
 * Why the saved layout is not on screen. Another layout is: the daemon's, or this page's. The way
 * out is to forget the saved one, which asks first and is final; or to leave the surface.
 */
function SurfaceRefused({ issues, onReset, onClassic }: { issues: A2UIValidationIssue[]; onReset: () => void; onClassic: () => void }) {
  return <div className="gs-refused" role="alert">
    <span className="gs-refused-mark"><IconXCircle size={16} /></span>
    <div className="gs-refused-text">
      <p className="gs-row-title">{t('a2ui.rejected.title')}</p>
      <ul className="gs-issues">{issues.slice(0, LISTED_ISSUES).map((issue, index) => <li key={index}>
        <code>{issue.path || '/'}</code><span>{describeSurfaceIssue(issue)}</span>
      </li>)}</ul>
      {issues.length > LISTED_ISSUES && <p className="gs-meta">+{issues.length - LISTED_ISSUES}</p>}
      <div className="gs-actions-row">
        <button type="button" className="ghost" onClick={onReset}>{t('a2ui.action.reset_surface')}</button>
        <button type="button" className="ghost" onClick={onClassic}>{t('a2ui.mode.hide')}</button>
      </div>
    </div>
  </div>;
}

function GoalSurfaceRenderer({ api, hostId = null, token, goalId, goalTitle = '', refreshKey = 0, onClassic, onChanged, renderExploration }: {
  api: Api;
  /** Host identity scoping drafts and live surface reads; null/empty for the local hub. */
  hostId?: string | null;
  token?: string;
  goalId: string;
  /** What a new Stitch Loop is called when nothing is typed. */
  goalTitle?: string;
  /** Bumped by the reader whenever anything about the Goal changed. */
  refreshKey?: number;
  /** Returns to the classic tabs. */
  onClassic: () => void;
  renderExploration?: (detail: LoopxGoalDetail, data: GoalSurfaceDocument['dataModel'], previous?: GoalSurfaceDocument['dataModel']) => ReactNode;
  onChanged?: () => void;
}) {
  const hostKey = hostId ?? '';
  /** The stage on screen; null is the Goal's own current stage. */
  const [stage, setStage] = useState<GoalSurfaceStage | null>(null);
  const [current, setCurrent] = useState<GoalSurfaceStage>('explore');
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<{ refreshKey: number; load: Load } | null>(null);
  const load = snapshot?.refreshKey === refreshKey ? snapshot.load : null;
  const [reading, setReading] = useState(false);
  const [inspector, setInspector] = useState(false);
  const [loopDialog, setLoopDialog] = useState(false);
  const [working, setWorking] = useState<AllowedSurfaceActionId | null>(null);
  const [outcome, setOutcome] = useState<{ actionId: AllowedSurfaceActionId; ok: boolean; message: string } | null>(null);
  const [confirming, setConfirming] = useState<{ actionId: AllowedSurfaceActionId; payload?: Record<string, unknown> } | null>(null);
  const panelId = useId();
  const mountedRef = useRef(true);
  const scopeRef = useRef({ hostKey, goalId });

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    if (scopeRef.current.hostKey === hostKey && scopeRef.current.goalId === goalId) return;
    scopeRef.current = { hostKey, goalId };
    setStage(null);
    setOutcome(null);
    setConfirming(null);
  }, [hostKey, goalId]);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setReading(true);
    setConfirming(null);
    const settle = (load: Load) => {
      if (!active) return;
      setSnapshot(before => {
        const last = before?.load;
        // Keep one distinct, validated Explore observation for local inspection only.
        if (load.kind === 'ready' && load.exploration && last?.kind === 'ready' && last.exploration
          && last.hostKey === hostKey && last.goalId === goalId && !last.foldMonitoring && !load.foldMonitoring) {
          const from = last.document.dataModel;
          const to = load.document.dataModel;
          if (from.loop?.id === to.loop?.id && (from.evidence?.length || from.metric)) {
            const same = from.loop?.cycleId === to.loop?.cycleId &&
              JSON.stringify([from.metric, from.evidence]) === JSON.stringify([to.metric, to.evidence]);
            const previous = same ? last.previous : {
              goal: from.goal, evidence: from.evidence ?? [], metric: from.metric ?? null, loop: from.loop ?? null,
            };
            return { refreshKey, load: { ...load, previous } };
          }
        }
        return { refreshKey, load };
      });
      setReading(false);
    };
    void Promise.all([
      api.getGoalDetail(goalId, controller.signal).then(value => ({ value }), (cause: unknown) => ({ cause })),
      api.getGoalSurface(goalId, stage ?? undefined, controller.signal).then(value => ({ value }), (cause: unknown) => ({ cause })),
      api.listStitchLoops(goalId, controller.signal).then(value => ({ value }), (cause: unknown) => ({ cause })),
    ]).then(([detail, stored, loops]) => {
      if (!active) return;
      const rows = 'value' in loops ? loops.value : [];
      // Only a missing route qualifies as legacy support; a failed read does not establish absence.
      if ('cause' in loops && !(loops.cause instanceof ApiError && loops.cause.status === 404)) {
        settle({ kind: 'failed', hostKey, goalId, message: t('a2ui.state.loopsFailed'), detail: failureLabel(loopxFailureOf(loops.cause)) });
        return;
      }
      const loopsSupported = 'value' in loops && !api.demo;
      const loop = rows[0] ?? null;
      const cycleStage = stageFromCycleStage(loop?.cycleStage, loop?.state);
      const envelope = 'value' in stored && isRecord(stored.value) ? stored.value : null;
      const saved = 'value' in stored ? readGoalSurfaceDocument(stored.value, goalId, cycleStage) : null;
      if (saved && 'document' in saved) {
        if (stage === null) setCurrent(saved.document.stage);
        const explore = envelope?.source === 'synthesized' && !saved.refused && saved.document.stage === 'explore' &&
          (!stage || stage === 'explore');
        const exploration = explore && 'value' in detail && detail.value.goalId === goalId ? detail.value : undefined;
        settle({
          kind: 'ready', hostKey, goalId, document: saved.document, loops: rows, loopsSupported, writable: !api.demo, live: true,
          exploration, detailFailed: explore && !exploration,
          foldMonitoring: !loop && !envelope?.loop && !envelope?.activeCycle && unobservedExplore(saved.document),
          // The daemon's reason, when it refused the saved layout and sent one it made instead.
          refused: saved.refused ? { surface: null, issues: [{ code: 'hub_refused', path: '/surface', detail: saved.refused }] } : null,
        });
        return;
      }
      // A valid daemon DataModel is sufficient; only a locally synthesized fallback needs Core status.
      if ('cause' in detail) { settle({ kind: 'failed', hostKey, goalId, message: t('a2ui.state.detailFailed'), detail: failureLabel(loopxFailureOf(detail.cause)) }); return; }
      const fallback = synthesizeLocalGoalSurface(detail.value, stage ?? cycleStage, loopStateOf(loop));
      if (stage === null) setCurrent(cycleStage);
      const unreadable = 'cause' in stored ? stored.cause : null;
      const live = !saved && (!unreadable || (unreadable instanceof ApiError && unreadable.status === 404));
      settle({
        kind: 'ready',
        hostKey,
        goalId,
        document: fallback,
        exploration: live && fallback.stage === 'explore' && detail.value.goalId === goalId ? detail.value : undefined,
        emptyLocal: !loop && !fallback.dataModel.goal.recommendedAction && !fallback.dataModel.goal.todoProgress && !fallback.dataModel.table,
        loops: rows, loopsSupported,
        writable: loopsSupported && live,
        // The saved layout was refused: the default is on screen, and the refusal stays above it.
        refused: saved ? { surface: envelope?.surface ?? null, issues: 'issues' in saved ? saved.issues : [] } : null,
        live,
      });
    });
    return () => { active = false; controller.abort(); };
  }, [api, hostKey, token, goalId, stage, refreshKey, revision]);

  const ready = load?.kind === 'ready' && load.goalId === goalId && load.hostKey === hostKey ? load : null;
  const failedLoad = load?.kind === 'failed' && load.goalId === goalId && load.hostKey === hostKey ? load : null;
  const document = ready?.document ?? null;
  const liveScopeRef = useRef({ hostKey, goalId, viewed: stage ?? document?.stage ?? current });
  liveScopeRef.current = { hostKey, goalId, viewed: stage ?? document?.stage ?? current };
  const issues = useMemo(() => (document ? [...validateA2UISurface(document.surface), ...validateGoalSurfaceDataModel(document.dataModel, goalId)] : []), [document, goalId]);
  const reload = () => setRevision(value => value + 1);
  const changed = () => onChanged?.();
  const handleInspectorSaved = (savedStage: GoalSurfaceStage, savedScope: GoalSurfaceInspectorScope) => {
    if (!mountedRef.current) return;
    const live = liveScopeRef.current;
    if (savedScope.hostKey !== live.hostKey || savedScope.goalId !== live.goalId) return;
    setCurrent(savedStage);
    if (live.viewed === savedScope.stage) {
      setStage(null);
      reload();
    }
  };

  const perform = async (actionId: AllowedSurfaceActionId, payload: Record<string, unknown> = {}) => {
    const loop = ready?.loops[0] ?? null;
    setWorking(actionId);
    let result: GoalSurfaceActionResult;
    let failed = false;
    try {
      // Every action goes to the Goal's one route. The loop and its cycle are named when it has them,
      // so the daemon need not look for them, and the stage is the one on screen when that was chosen.
      result = await api.dispatchGoalSurfaceAction(goalId, actionId,
        loop && LOOP_ACTIONS.has(actionId) ? { loopId: loop.id, ...(loop.cycleId ? { cycleId: loop.cycleId } : {}), ...payload } : payload,
        stage);
    } catch (cause) {
      failed = true;
      result = { stage: null, message: cause instanceof Error ? cause.message : String(cause) };
    }
    // An action may have moved the Goal to another stage: the page then follows the Goal again,
    // rather than staying on a stage it was only showing.
    if (!failed) { setStage(null); if (result.stage) setCurrent(result.stage); }
    setOutcome({ actionId, ok: !failed, message: result.message ?? '' });
    setWorking(null);
    // Read back what the action did rather than assume it.
    reload();
    changed();
  };

  const run = (actionId: AllowedSurfaceActionId, payload?: Record<string, unknown>) => {
    if (working || reading || !ready?.writable) return;
    setOutcome(null);
    // A probe needs a loop. On a Goal that has none, the next step is to attach one, not an error.
    if (actionId === 'run_probe' && !ready?.loops.length && ready?.loopsSupported) { setLoopDialog(true); return; }
    if (CONFIRMED.has(actionId)) setConfirming({ actionId, payload });
    else void perform(actionId, payload);
  };

  const confirmWords = (): { title: string; message: string } => {
    const actionId = confirming?.actionId ?? 'advance_stage';
    const payload = confirming?.payload ?? {};
    if (actionId === 'advance_stage') {
      const next = nextGoalSurfaceStage(document?.stage ?? 'explore');
      return { title: t('a2ui.confirm.advance.title', t(STAGE_KEYS[next])), message: t('a2ui.confirm.advance.body') };
    }
    if (actionId === 'start_build') return { title: t('a2ui.confirm.build.title'), message: t('a2ui.confirm.build.body') };
    if (actionId === 'select_solution') {
      const solution = document?.dataModel.solutions?.find(item => item.id === words(payload.solutionId));
      return { title: t('a2ui.confirm.select.title'), message: t('a2ui.confirm.select.body', solution?.title ?? '') };
    }
    if (actionId === 'dismiss_cycle') return { title: t('a2ui.confirm.dismiss.title'), message: t('a2ui.confirm.dismiss.body') };
    if (actionId === 'pause_loop') return { title: t('a2ui.confirm.pause.title'), message: t('a2ui.confirm.pause.body') };
    if (actionId === 'resume_loop') {
      const mode = ready?.loops[0]?.autonomyMode ?? 'observe';
      return { title: t('a2ui.confirm.resume.title'), message: t('a2ui.confirm.resume.body', t(MODE_WORDS[mode])) };
    }
    return { title: t('a2ui.confirm.reset.title'), message: t('a2ui.confirm.reset.body') };
  };
  const CONFIRM_OK: Record<AllowedSurfaceActionId, MessageKey> = {
    advance_stage: 'a2ui.confirm.advance.ok', start_build: 'a2ui.confirm.build.ok', select_solution: 'a2ui.confirm.select.ok',
    dismiss_cycle: 'a2ui.confirm.dismiss.ok', pause_loop: 'a2ui.confirm.pause.ok', resume_loop: 'a2ui.confirm.resume.ok',
    reset_surface: 'a2ui.confirm.reset.ok', run_probe: 'a2ui.action.run_probe', toggle_checklist: 'a2ui.action.toggle_checklist',
    refresh_reflect: 'a2ui.action.refresh_reflect',
  };

  let content: ReactNode;
  if (document && ready) {
    const ctx: SurfaceContext = { data: document.dataModel, writable: ready.writable, busy: working !== null || reading, busyAction: working, run };
    content = <GoalSurfaceCanvas surface={document.surface} ctx={ctx}
      fallback={<SurfaceRefused issues={issues.length ? issues : [{ code: 'document_invalid', path: '/surface' }]} onReset={() => run('reset_surface')} onClassic={onClassic} />} />;
  } else if (failedLoad) {
    content = <div className="gs-state" role="alert">
      <IconAlertTriangle size={16} />
      <p>{failedLoad.message}</p>
      {failedLoad.detail && <p className="gs-meta">{failedLoad.detail}</p>}
      <button type="button" className="ghost" onClick={reload}>{t('common.retry')}</button>
    </div>;
  } else {
    content = <div className="gs-state gs-skeleton" role="status" aria-busy="true">{t('a2ui.state.loading')}</div>;
  }

  const viewed = document?.stage ?? stage ?? current;
  return <div className="gs" data-busy={reading && document ? 'true' : undefined}>
    <div className="gs-bar">
      <ol className="gs-stages" aria-label={t('a2ui.stage.label')}>
        {GOAL_SURFACE_STAGES.map((name, index) => <li key={name}>
          <button type="button" className="gs-stage" data-testid={`goal-surface-stage-${name}`} aria-pressed={viewed === name}
            data-current={current === name || undefined} title={t('a2ui.stage.view', t(STAGE_KEYS[name]))}
            disabled={working !== null} onClick={() => setStage(name)}>
            <span className="gs-stage-no" aria-hidden="true">{index + 1}</span>
            <span>{t(STAGE_KEYS[name])}</span>
            {current === name && <span className="sr-only">{t('a2ui.stage.current', t(STAGE_KEYS[name]))}</span>}
          </button>
        </li>)}
      </ol>
      <div className="gs-bar-tools">
        <GoalSurfaceLoop api={api} goalId={goalId} goalTitle={goalTitle} loops={ready?.loops ?? []} supported={ready?.loopsSupported ?? false}
          busy={working !== null} open={loopDialog} onOpen={setLoopDialog} defaultName={goalTitle} run={run} onChanged={changed} />
        {document && <span className="gs-source" data-source={document.source}>{t(document.source === 'agent_override' ? 'a2ui.source.stored' : 'a2ui.source.default')}</span>}
        <button type="button" className="gs-tool" aria-expanded={inspector} aria-controls={panelId} aria-label={t('a2ui.inspector.open')} disabled={!document}
          onClick={() => setInspector(value => !value)}>
          <IconSurface size={14} /><span>{t('a2ui.inspector.open')}</span>
        </button>
        <button type="button" className="icon-btn" aria-label={t('a2ui.refresh')} title={t('a2ui.refresh')} disabled={reading && !document} onClick={reload}>
          <IconRefresh size={16} />
        </button>
      </div>
    </div>

    {working
      ? <p className="gs-outcome" role="status">{t('a2ui.action.working')}</p>
      : outcome && <p className="gs-outcome" data-ok={outcome.ok || undefined} role={outcome.ok ? 'status' : 'alert'}>
        {outcome.ok ? <IconCheckCircle size={14} /> : <IconXCircle size={14} />}
        <span>{outcome.ok ? outcome.message || t('a2ui.action.done') : t('a2ui.action.failed', outcome.message)}</span>
        <button type="button" className="gs-outcome-close" aria-label={t('common.close')} onClick={() => setOutcome(null)}><IconClose size={12} /></button>
      </p>}

    {ready?.detailFailed && renderExploration && <div className="goal-failure goal-home-failure" role="alert">
      <IconAlertTriangle size={19} /><div>{t('loopx.home.readFailed')}</div>
      <button type="button" className="ghost" disabled={reading} onClick={reload}>{t('common.retry')}</button>
    </div>}
    {document && ready && !ready.live && <p className="gs-notice" role="status">
      <span>{t('a2ui.state.liveUnavailable')}</span>
      <button type="button" className="ghost" onClick={reload}>{t('common.retry')}</button>
    </p>}
    {document && ready?.refused && <SurfaceRefused issues={ready.refused.issues} onReset={() => run('reset_surface')} onClassic={onClassic} />}
    {inspector && <div id={panelId} hidden={!document}>
      <GoalSurfaceInspector api={api} hostId={hostId} goalId={goalId} stage={viewed} shown={document}
        refused={ready?.refused ?? null} writable={!!ready?.writable} busy={reading}
        onSaved={handleInspectorSaved} />
    </div>}
    {ready?.exploration && renderExploration && !issues.length ? <>
      {reading ? <div className="goal-home-loading" role="status" aria-busy="true">{t('common.loading')}</div>
        : renderExploration(ready.exploration, ready.foldMonitoring ? { goal: ready.document.dataModel.goal } : ready.document.dataModel, ready.previous)}
      {ready.foldMonitoring ? <details className="goal-home-monitoring">
        <summary>{t('loopx.home.monitoring')}</summary>
        {content}
      </details> : content}
    </> : content}
    {ready?.emptyLocal && !(ready.exploration && renderExploration) && <button type="button" className="ghost" onClick={onClassic}>
      {t('loopx.tabOverview')} · {t('loopx.home.explore')}
    </button>}

    {confirming && ready?.writable && !reading && <Dialog
      title={confirmWords().title}
      message={confirmWords().message}
      input={confirming.actionId === 'dismiss_cycle' ? { label: t('a2ui.confirm.dismiss.reason'), initial: '' } : undefined}
      confirmLabel={t(CONFIRM_OK[confirming.actionId])}
      danger={confirming.actionId === 'reset_surface' || confirming.actionId === 'dismiss_cycle'}
      onConfirm={value => {
        const pending = confirming;
        setConfirming(null);
        void perform(pending.actionId, pending.actionId === 'dismiss_cycle' ? { ...pending.payload, reason: value ?? '' } : pending.payload);
      }}
      onCancel={() => setConfirming(null)}
    />}
  </div>;
}

export default GoalSurfaceRenderer;
