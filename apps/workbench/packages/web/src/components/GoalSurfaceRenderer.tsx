/**
 * The A2UI surface of a Goal: a stage bar, the surface under it, and on demand its inspector.
 *
 * The daemon sends the layout and the data it binds to: one saved for the Goal, or one it made.
 * The layout on screen is checked against the catalog before anything is drawn, whoever wrote it:
 * the daemon, this page's default, or an edit. What fails is refused, with the reason and a way back.
 * A daemon without the surface feature still gets a page: the default layout, built from the Goal's
 * own status, with nothing on it that pretends to be a control.
 *
 * Only the reader menu and caption can request generation. Layout actions cannot start an Agent.
 */
import { useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import type { InsightDeckItem } from '../../../daemon/src/a2ui-briefing';
import { GoalDecisionPage } from './GoalDecisionPage';
import { GoalItemActions } from './GoalItemActions';
import { GoalReaderMenu } from './GoalReaderMenu';
import { GoalDispatchOverview } from './GoalDispatchedAgentsStrip';
import { CoreSummary, GoalPendingUserTodos, GoalSurfaceOverview, SinceLastViewStrip, type GoalSurfaceReader } from './GoalSurfaceOverview';
import { GoalConversationsList } from './GoalConversationsList';
import { GoalSource } from './GoalHome';
import { Popover } from './Popover';
import { ApiError, type AgentInfo, type Api } from '../api';
import { offeredAgents } from './Pickers';
import {
  GOAL_SURFACE_STAGES, describeSurfaceAction, describeSurfaceIssue, isGoalSurfaceStage, loopStateOf, measuredSamples, nextGoalSurfaceStage,
  isA2UIBinding, readGoalSurfaceDocument, stageFromCycleStage, surfaceModeStorage, synthesizeLocalGoalSurface, validateA2UISurface, validateGoalSurfaceDataModel,
  type A2UIValidationIssue, type AllowedSurfaceActionId, type GoalSurfaceActionResult, type GoalSurfaceChangedEvent, type GoalSurfaceDocument,
  type GoalSurfaceStage, type StitchLoop,
} from '../a2ui/goal-surface';
import {
  acknowledgeGoalViewChanges, buildGoalViewCheckpoint, diffSinceLastView, readGoalViewCheckpoint, writeGoalViewCheckpoint,
  type GoalViewCheckpoint,
} from '../a2ui/since-last-view';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { failureLabel, loopxFailureOf } from '../loopx/status';
import { formatDateTime, t, type MessageKey } from '../i18n';
import { Dialog } from './Dialog';
import { GoalSurfaceCanvas, type SurfaceContext } from './GoalSurfaceCatalog';
import { GoalSurfaceInspector, type GoalSurfaceInspectorScope } from './GoalSurfaceInspector';
import { GoalSurfaceLoop } from './GoalSurfaceLoop';
import { IconAlertTriangle, IconCheck, IconCheckCircle, IconChevron, IconClose, IconPlus, IconSliders, IconRefresh, IconSparkle, IconSurface, IconXCircle } from './icons';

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
    detail?: LoopxGoalDetail;
    exploration?: LoopxGoalDetail;
    detailFailed?: boolean;
    previous?: GoalSurfaceDocument['dataModel'];
    unobserved?: boolean;
    emptyLocal?: boolean;
    loops: StitchLoop[];
    /** The hub knows monitoring loops. */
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
  return stage === 'explore' && !data.executionTasks && !data.latestProgress && !data.loop && !data.secondaryMetric &&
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
function SurfaceRefused({ issues, onReset, onClassic }: { issues: A2UIValidationIssue[]; onReset?: () => void; onClassic: () => void }) {
  return <div className="gs-refused" role="alert">
    <span className="gs-refused-mark"><IconXCircle size={16} /></span>
    <div className="gs-refused-text">
      <p className="gs-row-title">{t('a2ui.rejected.title')}</p>
      <ul className="gs-issues">{issues.slice(0, LISTED_ISSUES).map((issue, index) => <li key={index}>
        <code>{issue.path || '/'}</code><span>{describeSurfaceIssue(issue)}</span>
      </li>)}</ul>
      {issues.length > LISTED_ISSUES && <p className="gs-meta">+{issues.length - LISTED_ISSUES}</p>}
      <div className="gs-actions-row">
        {onReset && <button type="button" className="ghost" onClick={onReset}>{t('a2ui.action.reset_surface')}</button>}
        <button type="button" className="ghost" onClick={onClassic}>{t('a2ui.mode.hide')}</button>
      </div>
    </div>
  </div>;
}

function generationFailure(code?: string) {
  switch (code) {
    case 'no_surface_agent': return t('a2ui.generation.noAgent');
    case 'no_surface_model': return t('a2ui.generation.noModel');
    case 'generation_conflict': return t('a2ui.generation.conflict');
    case 'invalid_generated_surface': return t('a2ui.generation.invalid');
    case 'generation_timeout': return t('a2ui.generation.timeout');
    case 'generation_failed': return t('a2ui.generation.failed');
    default: return code || t('a2ui.generation.failed');
  }
}

function GenerationAgentPicker({ api, value, onChange, disabled }: {
  api: Api; value?: string; onChange: (id?: string) => void; disabled: boolean;
}) {
  const [agents, setAgents] = useState<AgentInfo[] | null>();
  const load = () => api.agents().then(rows => setAgents(offeredAgents(rows)), () => setAgents(null));
  const label = t('a2ui.generation.agent');
  const automatic = t('a2ui.generation.auto');
  return <Popover label={label} align="end" placement="below" disabled={disabled} onOpen={load}
    triggerClassName="gs-agent" trigger={<><IconChevron size={15} open /><span>{label} · {value ?? automatic}</span></>}>
    {close => <>
      {[{ id: '', label: automatic }, ...(agents ?? [])].map(agent =>
        <button key={agent.id} type="button" className="pop-item" role="menuitemradio" aria-checked={agent.id === (value ?? '')}
          onClick={() => { onChange(agent.id || undefined); close(); }}>
          <span className="pop-item-text">{agent.label || agent.id}
            {agent.id && agent.label !== agent.id && <span className="pop-item-hint">{agent.id}</span>}
          </span>
          {agent.id === (value ?? '') && <IconCheck size={15} />}
        </button>)}
      {agents === null ? <button type="button" className="pop-item" onClick={load}>{t('common.retry')}</button>
        : !agents?.length && <div className="pop-title">{t(agents ? 'a2ui.generation.noAgent' : 'common.loading')}</div>}
    </>}
  </Popover>;
}

function GoalSurfaceRenderer({ api, surfaceEvent, hostId = null, token, goalId, goalTitle = '', refreshKey = 0, todoWritable = true, onClassic, onChanged, onNewConversation, tools, feedback, headerSlot, onRenameGoal, reader, renderExploration }: {
  api: Api;
  surfaceEvent?: GoalSurfaceChangedEvent;
  /** Host identity scoping drafts and live surface reads; null/empty for the local hub. */
  hostId?: string | null;
  token?: string;
  goalId: string;
  /** What a new monitoring loop is called when nothing is typed. */
  goalTitle?: string;
  /** Bumped by the reader whenever anything about the Goal changed. */
  refreshKey?: number;
  /** Whether the caller allows Core Todo writes from in-place decision pages. */
  todoWritable?: boolean;
  /** Returns to the classic tabs. */
  onClassic: () => void;
  onNewConversation?: () => void;
  tools?: ReactNode;
  feedback?: ReactNode;
  headerSlot?: HTMLElement | null;
  onRenameGoal?: () => void;
  reader?: GoalSurfaceReader;
  renderExploration?: (detail: LoopxGoalDetail, data: GoalSurfaceDocument['dataModel'], previous?: GoalSurfaceDocument['dataModel']) => ReactNode;
  onChanged?: () => void;
}) {
  const hostKey = hostId ?? '';
  /** The stage on screen; null is the Goal's own current stage. */
  const [stage, setStage] = useState<GoalSurfaceStage | null>(null);
  const [current, setCurrent] = useState<GoalSurfaceStage>('explore');
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<{ refreshKey: number; actionRefreshKey?: number; load: Load } | null>(null);
  const [generation, setGeneration] = useState<GoalSurfaceDocument['generation']>();
  const [agent, setAgent] = useState<string>();
  const generating = generation?.status === 'generating';
  const flight = useRef<AbortController | null>(null);
  const lastEvent = useRef(surfaceEvent);
  const load = snapshot?.refreshKey === refreshKey || snapshot?.actionRefreshKey === refreshKey || generating ? snapshot?.load : null;
  const [reading, setReading] = useState(false);
  const [more, setMore] = useState(false);
  const [exploring, setExploring] = useState(false);
  const page = useRef<HTMLDivElement>(null);
  const reveal = useRef<GoalSurfaceDocument['source']>();
  const [inspector, setInspector] = useState(false);
  const [loopDialog, setLoopDialog] = useState(false);
  const [working, setWorking] = useState<AllowedSurfaceActionId | null>(null);
  const [outcome, setOutcome] = useState<{ actionId: AllowedSurfaceActionId; ok: boolean; message: string } | null>(null);
  const [confirming, setConfirming] = useState<{ actionId: AllowedSurfaceActionId; payload?: Record<string, unknown> } | null>(null);
  const [activeDecision, setActiveDecision] = useState<InsightDeckItem | null>(null);
  const itemActions = useContext(GoalItemActions);
  const [viewBaseline, setViewBaseline] = useState<{ scope: string; checkpoint: GoalViewCheckpoint | null }>(() => ({
    scope: `${hostKey}\0${goalId}`,
    checkpoint: readGoalViewCheckpoint(surfaceModeStorage(), hostId, goalId),
  }));
  const panelId = useId();
  const mountedRef = useRef(true);
  const scopeRef = useRef({ hostKey, goalId });

  const viewScope = `${hostKey}\0${goalId}`;
  if (viewBaseline.scope !== viewScope) {
    setViewBaseline({ scope: viewScope, checkpoint: readGoalViewCheckpoint(surfaceModeStorage(), hostId, goalId) });
  }

  useEffect(() => {
    mountedRef.current = true;
    setAgent(undefined);
    setWorking(null);
    return () => { mountedRef.current = false; };
  }, [api, hostKey, goalId]);

  useEffect(() => {
    setGeneration(undefined);
    return () => {
      reveal.current = undefined;
      flight.current?.abort();
      flight.current = null;
    };
  }, [api, hostKey, goalId, stage]);

  useEffect(() => {
    if (scopeRef.current.hostKey === hostKey && scopeRef.current.goalId === goalId) return;
    scopeRef.current = { hostKey, goalId };
    setStage(null);
    setExploring(false);
    setMore(false);
    setOutcome(null);
    setConfirming(null);
    setActiveDecision(null);
  }, [hostKey, goalId]);

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    setReading(true);
    setConfirming(null);
    const atStart = lastEvent.current;
    const settle = (load: Load) => {
      if (!active) return;
      if (!flight.current && lastEvent.current === atStart) {
        setGeneration(load.kind === 'ready' ? load.document.generation : undefined);
      }
      setSnapshot(before => {
        const last = before?.load;
        // Keep one distinct, validated Explore observation for local inspection only.
        if (load.kind === 'ready' && load.exploration && last?.kind === 'ready' && last.exploration
          && last.hostKey === hostKey && last.goalId === goalId && !last.unobserved && !load.unobserved) {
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
      // A reconnect can race a still-offline read. Keep the last checked layout and retry the status read.
      if (generating && load?.kind === 'ready' && load.hostKey === hostKey && load.goalId === goalId
        && (!stage || load.document.stage === stage) && ('cause' in stored || 'cause' in loops)) {
        setReading(false);
        return;
      }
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
      if (saved && 'document' in saved && stage && saved.document.stage !== stage) {
        settle({ kind: 'failed', hostKey, goalId, message: t('a2ui.state.liveUnavailable'), detail: '' });
        return;
      }
      if (saved && 'document' in saved && !(saved.refused && saved.document.source === 'agent_override')) {
        if (stage === null) setCurrent(saved.document.stage);
        const explore = !saved.refused && saved.document.stage === 'explore';
        const exploration = explore && 'value' in detail && detail.value.goalId === goalId ? detail.value : undefined;
        settle({
          kind: 'ready', hostKey, goalId, document: saved.document, loops: rows, loopsSupported, writable: !api.demo, live: true,
          detail: 'value' in detail && detail.value.goalId === goalId ? detail.value : undefined,
          exploration, detailFailed: explore && !exploration && saved.document.source === 'synthesized',
          unobserved: !loop && !envelope?.loop && !envelope?.activeCycle && unobservedExplore(saved.document),
          // The daemon's reason, when it refused the saved layout and sent one it made instead.
          refused: saved.refused ? { surface: null, issues: [{ code: 'hub_refused', path: '/surface', detail: saved.refused }] } : null,
        });
        return;
      }
      // A valid daemon DataModel is sufficient; only a locally synthesized fallback needs Core status.
      if ('cause' in detail) { settle({ kind: 'failed', hostKey, goalId, message: t('a2ui.state.detailFailed'), detail: failureLabel(loopxFailureOf(detail.cause)) }); return; }
      const refusedStage = envelope?.goalId === goalId && isGoalSurfaceStage(envelope.stage) &&
        (!stage || stage === envelope.stage) ? envelope.stage : null;
      const fallback = synthesizeLocalGoalSurface(detail.value, stage ?? refusedStage ?? cycleStage, loopStateOf(loop));
      if (stage === null) setCurrent(fallback.stage);
      const unreadable = 'cause' in stored ? stored.cause : null;
      const live = !!refusedStage || (unreadable instanceof ApiError && unreadable.status === 404);
      settle({
        kind: 'ready',
        hostKey,
        goalId,
        document: fallback, detail: detail.value,
        exploration: live && !saved && fallback.stage === 'explore' && detail.value.goalId === goalId ? detail.value : undefined,
        emptyLocal: !loop && !fallback.dataModel.goal.recommendedAction && !fallback.dataModel.goal.todoProgress && !fallback.dataModel.table,
        loops: rows, loopsSupported,
        writable: false,
        // The saved layout was refused: the default is on screen, and the refusal stays above it.
        refused: saved ? { surface: envelope?.surface ?? null, issues: 'issues' in saved ? saved.issues
          : [{ code: 'hub_refused', path: '/surface', detail: saved.refused ?? undefined }] } : null,
        live,
      });
    });
    return () => { active = false; controller.abort(); };
  }, [api, hostKey, token, goalId, stage, refreshKey, revision, reader?.goal.executionTasks?.updatedAt, reader?.goal.progressAt]);

  const ready = load?.kind === 'ready' && load.goalId === goalId && load.hostKey === hostKey ? load : null;
  const failedLoad = load?.kind === 'failed' && load.goalId === goalId && load.hostKey === hostKey ? load : null;
  const lastReadyRef = useRef<{ hostKey: string; goalId: string; detail?: LoopxGoalDetail; writable: boolean } | null>(null);
  if (lastReadyRef.current && (lastReadyRef.current.hostKey !== hostKey || lastReadyRef.current.goalId !== goalId)) {
    lastReadyRef.current = null;
  }
  if (ready) {
    lastReadyRef.current = { hostKey, goalId, detail: ready.detail, writable: ready.writable };
  }
  const decisionDetail = ready ? ready.detail : lastReadyRef.current?.detail;
  const decisionSurfaceWritable = ready ? ready.writable : Boolean(lastReadyRef.current?.writable);
  const document = ready?.document ?? null;
  useLayoutEffect(() => setExploring(false), [document?.source]);
  // Merge only the current Goal's typed status fields. A layout never supplies data or changes ownership.
  const projection = useMemo(() => ready?.detail && document
    ? synthesizeLocalGoalSurface(ready.detail, document.stage, null, document.dataModel) : null, [ready, document]);
  const liveData = useMemo(() => {
    if (!document || !projection || !ready?.live || ready.refused) return document?.dataModel;
    const { status, todoProgress, recommendedAction } = projection.dataModel.goal;
    return {
      ...document.dataModel,
      ...(projection.dataModel.deliveryChecks && { deliveryChecks: projection.dataModel.deliveryChecks }),
      goal: { ...document.dataModel.goal, status, todoProgress, recommendedAction },
      checklist: [
        ...(projection.dataModel.checklist ?? []).map(item => ({ ...item, id: 'todo-' + item.id })),
        ...(document.dataModel.checklist ?? []).filter(item => !item.id.startsWith('todo-')),
      ],
    };
  }, [document, projection, ready]);
  const banner = document?.source === 'agent_override' && document.surface.components.find(node => node.type === 'StatusBanner');
  // An Agent can give the checklist a custom title and omit the live counts.
  const summary = useMemo(() => {
    if (document?.source !== 'agent_override' || !projection || !ready?.live || ready.refused) return '';
    const bound = new Set(document.surface.components.flatMap(node =>
      Object.values(node).filter(isA2UIBinding).map(field => field.$bind)));
    const { status, todoProgress } = projection.dataModel.goal;
    return [!banner && !bound.has('/goal/status') && status, !bound.has('/goal/todoProgress') && todoProgress]
      .filter(Boolean).join(' · ');
  }, [document, projection, ready, banner]);
  const liveScope = { hostKey, goalId, refreshKey, viewed: stage ?? document?.stage ?? current };
  const liveScopeRef = useRef(liveScope);
  liveScopeRef.current = liveScope;
  const issues = useMemo(() => (document && liveData ? [...validateA2UISurface(document.surface), ...validateGoalSurfaceDataModel(liveData, goalId)] : []), [document, liveData, goalId]);
  const isAgentSurface = document?.source === 'agent_override' && !ready?.refused && !issues.length;
  const hasLoop = Boolean(ready?.loops.length);
  const exploration = ready?.exploration;
  const canExplore = exploration && renderExploration && !ready.refused && !issues.length;
  const monitoring = canExplore && !isAgentSurface && !hasLoop && projection;
  const reload = () => setRevision(value => value + 1);
  const viewed = document?.stage ?? stage ?? current;
  const showBar = more || hasLoop || stage !== null;
  const busy = working !== null || reading;
  const generationBusy = busy || generating;
  const canGenerate = !!ready?.writable && !!(document?.generation || generation);
  // A rejected layout is read-only. Allow only the scoped recovery action for this Goal.
  const canReset = ready?.writable || (!!ready?.refused && ready.loopsSupported && ready.live);

  // A footer click leaves the viewport at the old page's bottom. Only reveal a requested
  // replacement on readback; a background data refresh must keep the reader's position.
  useLayoutEffect(() => {
    if (generation?.status === 'failed') reveal.current = undefined;
  }, [generation?.status]);
  useLayoutEffect(() => {
    if (!document || reveal.current !== document.source || ready?.refused || issues.length) return;
    reveal.current = undefined;
    setExploring(false);
    page.current?.closest('.scroller, .goal-sidebar-body')?.scrollTo({ top: 0 });
  }, [document?.source, document?.revision]);

  useEffect(() => {
    if (!generating || reading) return;
    const controller = new AbortController();
    let checking = false;
    const timer = setInterval(async () => {
      if (checking || flight.current) return;
      checking = true;
      try {
        const state = await api.getGoalSurfaceGeneration(goalId, viewed, controller.signal);
        if (controller.signal.aborted || state.goalId !== goalId || state.stage !== viewed) return;
        const status = state.generation?.status;
        if (status === 'ready' || status === 'failed' || status === 'idle') reload();
      } catch {
        // Safari may still be offline. Only a checked read or stream event can settle the flight.
      } finally {
        checking = false;
      }
    }, 3000);
    return () => { clearInterval(timer); controller.abort(); };
  }, [api, hostKey, goalId, viewed, stage, generating, reading]);

  useEffect(() => {
    if (surfaceEvent === lastEvent.current) return;
    lastEvent.current = surfaceEvent;
    if (!surfaceEvent) { reload(); return; } // Stream reconnected.
    if (surfaceEvent.goalId !== goalId || (stage && surfaceEvent.stage && surfaceEvent.stage !== stage)) return;
    const { status, error } = surfaceEvent;
    if (status === 'ready' || status === 'reset') {
      setOutcome(null);
      if (status === 'reset') setActiveDecision(null);
      if (!surfaceEvent.stage || surfaceEvent.stage === viewed) {
        flight.current = null;
        if (status === 'reset') setGeneration(undefined);
      }
      reload();
    } else if (!surfaceEvent.stage || surfaceEvent.stage === viewed) {
      if (status === 'failed') {
        flight.current = null;
        setOutcome(null);
      }
      setGeneration({ status, error, detail: surfaceEvent.detail });
    }
  }, [surfaceEvent, goalId, stage, viewed]);

  const generate = async () => {
    if (!canGenerate || generationBusy || flight.current) return;
    reveal.current = 'agent_override';
    const controller = new AbortController();
    flight.current = controller;
    setOutcome(null);
    setGeneration({ status: 'generating' });
    try {
      const answer = await api.generateGoalSurface(goalId, { stage: viewed, reactive: false, agent, async: true }, controller.signal);
      if (flight.current !== controller) return;
      // Acceptance carries the old layout, possibly without Core detail. Never replace the page with it.
      if (answer.accepted) {
        if (answer.goalId !== goalId || answer.stage !== viewed || answer.generation?.status !== 'generating') {
          setGeneration({ status: 'failed', error: 'invalid_generated_surface' });
        }
        return;
      }
      const saved = readGoalSurfaceDocument(answer, goalId, viewed);
      if (!('document' in saved) || saved.refused || saved.document.stage !== viewed || saved.document.source !== 'agent_override') {
        setGeneration({ status: 'failed', error: 'invalid_generated_surface' });
        return;
      }
      // The stream may be down. Only use the checked POST result if no newer notification won.
      setSnapshot(previous => previous?.load.kind === 'ready' ? {
        ...previous, load: { ...previous.load, document: saved.document, detailFailed: false, refused: null },
      } : previous);
      setGeneration(saved.document.generation);
      if (answer.toast) setOutcome({ actionId: 'regenerate_surface', ok: true, message: answer.toast });
    } catch (cause) {
      if (flight.current === controller) {
        // A lost POST response does not establish that the server rejected it. Read back, never resubmit.
        if (cause instanceof TypeError) { reload(); return; }
        const details = cause instanceof ApiError ? cause.details : undefined;
        if (details?.code === 'generation_conflict') {
          setGeneration({ status: 'generating', code: 'generation_conflict' });
          return;
        }
        setGeneration({ status: 'failed', error: words(details?.code) ?? (cause instanceof Error ? cause.message : String(cause)),
          detail: words(details?.detail) ?? undefined });
      }
    } finally {
      if (flight.current === controller) flight.current = null;
    }
  };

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
    if (actionId === 'regenerate_surface') return;
    const loop = ready?.loops[0] ?? null;
    const before = lastEvent.current;
    setWorking(actionId);
    let result: GoalSurfaceActionResult;
    let failed = false;
    try {
      // Bind an untrusted action to the loop and cycle on screen.
      const target = actionId === 'reset_surface' ? { stage: viewed }
        : loop && LOOP_ACTIONS.has(actionId) ? { ...payload, loopId: loop.id, cycleId: loop.cycleId ?? undefined } : payload;
      result = await api.dispatchGoalSurfaceAction(goalId, actionId, target, stage);
    } catch (cause) {
      failed = true;
      if (actionId === 'reset_surface') reveal.current = undefined;
      result = { stage: null, message: cause instanceof Error ? cause.message : String(cause) };
    }
    if (!mountedRef.current || scopeRef.current.goalId !== goalId || scopeRef.current.hostKey !== hostKey) return;
    if (!failed && actionId === 'reset_surface') setActiveDecision(null);
    // An action may have moved the Goal to another stage: the page then follows the Goal again,
    // rather than staying on a stage it was only showing.
    const followGoal = !failed && actionId !== 'reset_surface' && actionId !== 'toggle_checklist';
    if (followGoal) {
      setStage(null);
      if (result.stage) setCurrent(result.stage);
    }
    setOutcome({ actionId, ok: !failed, message: result.message ?? '' });
    setWorking(null);
    // Read back what the action did rather than assume it.
    const event = lastEvent.current;
    const resetAnnounced = actionId === 'reset_surface' && event !== before && event?.status === 'reset'
      && event.goalId === goalId && (!event.stage || event.stage === viewed);
    if (followGoal && onChanged) {
      // GoalDetails bumps its version once for this mutation. A new read replaces the snapshot
      // (including this exception), and any further external version still hides stale data.
      if (liveScopeRef.current.refreshKey === refreshKey) {
        setSnapshot(last => last?.refreshKey === refreshKey ? { ...last, actionRefreshKey: refreshKey + 1 } : last);
      }
      onChanged();
    }
    if (!resetAnnounced) reload();
  };

  const run = (actionId: AllowedSurfaceActionId, payload?: Record<string, unknown>) => {
    if (busy || (actionId === 'reset_surface' ? !canReset : !ready?.writable)) return;
    setOutcome(null);
    // A probe needs a loop. On a Goal that has none, the next step is to attach one, not an error.
    if (actionId === 'run_probe' && !ready?.loops.length && ready?.loopsSupported) { setLoopDialog(true); return; }
    if (CONFIRMED.has(actionId)) setConfirming({ actionId, payload });
    else void perform(actionId, payload);
  };

  const reset = canReset && !busy ? () => run('reset_surface') : undefined;
  // Only the reader's own footer can reset directly. Layout actions and refusal recovery still ask.
  const restoreDefault = () => {
    if (!isAgentSurface || !ready?.writable || busy) return;
    reveal.current = 'synthesized';
    void perform('reset_surface');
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
    regenerate_surface: 'a2ui.action.regenerate_surface', reset_surface: 'a2ui.confirm.reset.ok', run_probe: 'a2ui.action.run_probe', toggle_checklist: 'a2ui.action.toggle_checklist',
    refresh_reflect: 'a2ui.action.refresh_reflect',
  };

  const menu = <GoalReaderMenu headerSlot={headerSlot} onRenameGoal={onRenameGoal}>
    {close => <>
      {onNewConversation && <button type="button" data-testid="goal-reader-new-chat" onClick={() => { close(); onNewConversation(); }}>
        <IconPlus size={15} />{t('loopx.goal.newChat')}
      </button>}
      {(headerSlot || reader) && tools}
      {canGenerate && <button type="button" disabled={generationBusy} onClick={() => { close(); void generate(); }}>
        <IconSparkle size={15} />{t('loopx.home.redraw')}
      </button>}
      {canGenerate && <GenerationAgentPicker api={api} value={agent} onChange={setAgent} disabled={generationBusy} />}
      <button type="button" aria-expanded={more} onClick={() => { close(); setMore(!more); setExploring(false); }}>
        <IconSliders size={15} />{t('loopx.home.monitoring')}
      </button>
    </>}
  </GoalReaderMenu>;
  const overview = reader?.goal.goalId === goalId && !ready?.refused && !issues.length ? reader : undefined;
  const currentCheckpoint = useMemo(() => (
    ready && liveData && !ready.refused && !issues.length
      ? buildGoalViewCheckpoint(liveData, ready.detail, overview?.tree, undefined, current)
      : null
  ), [ready, liveData, issues.length, overview?.tree, current]);
  const storedBaseline = viewBaseline.scope === viewScope ? viewBaseline.checkpoint : null;
  useEffect(() => {
    if (!currentCheckpoint || storedBaseline !== null) return;
    writeGoalViewCheckpoint(surfaceModeStorage(), hostId, goalId, currentCheckpoint);
    setViewBaseline({ scope: viewScope, checkpoint: currentCheckpoint });
  }, [currentCheckpoint, storedBaseline, hostId, goalId, viewScope]);
  const sinceItems = useMemo(
    () => (currentCheckpoint ? diffSinceLastView(storedBaseline, currentCheckpoint) : []),
    [storedBaseline, currentCheckpoint],
  );
  const acknowledgeChanges = () => {
    if (!currentCheckpoint) return;
    const acknowledged = acknowledgeGoalViewChanges(storedBaseline, currentCheckpoint);
    writeGoalViewCheckpoint(surfaceModeStorage(), hostId, goalId, acknowledged);
    setViewBaseline({ scope: viewScope, checkpoint: acknowledged });
  };
  const sinceChanges = storedBaseline && sinceItems.length > 0
    ? { seenAt: storedBaseline.seenAt, items: sinceItems, onAcknowledge: acknowledgeChanges }
    : null;
  const core = overview?.turns && <CoreSummary turns={overview.turns} />;
  let content: ReactNode;
  if (document && ready && liveData) {
    const ctx: SurfaceContext = {
      data: liveData, detail: ready.detail, editorial: !!overview && !isAgentSurface && viewed === 'explore',
      hero: isAgentSurface && banner ? { id: banner.id, original: overview &&
        <GoalSource goalId={goalId} token={token} summary={overview.goal.objective || overview.goal.title} /> } : undefined,
      core: monitoring ? null : core,
      onOpenAcceptance: overview ? () => overview.onOpen('acceptance') : undefined,
      onOpenDecision: item => {
        setOutcome(null);
        setActiveDecision(item);
      },
      writable: ready.writable, busy, busyAction: working, run,
    };
    content = <GoalSurfaceCanvas surface={document.surface} ctx={ctx}
      fallback={<SurfaceRefused issues={issues.length ? issues : [{ code: 'document_invalid', path: '/surface' }]} onReset={reset} onClassic={onClassic} />} />;
  } else if (failedLoad) {
    content = <div className="gs-state" role="alert">
      <IconAlertTriangle size={16} />
      <p>{failedLoad.message}</p>
      {failedLoad.detail && <p className="gs-meta">{failedLoad.detail}</p>}
      <button type="button" className="ghost" onClick={reload}>{t('common.retry')}</button>
    </div>;
  } else {
    content = <div className="gs-state gs-skeleton" role="status" aria-busy="true">
      <span className="gs-skel-label">{t('a2ui.state.loading')}</span>
      <div className="gs-skeleton-stack" aria-hidden="true">
        <div className="gs-skel-block gs-skel-hero" />
        <div className="gs-skel-grid">
          <div className="gs-skel-block gs-skel-metric" />
          <div className="gs-skel-block gs-skel-metric" />
        </div>
        <div className="gs-skel-block gs-skel-row" />
      </div>
    </div>;
  }

  function wrapOverview(canvas: ReactNode) {
    if (overview && liveData && ready && viewed === 'explore') {
      return <GoalSurfaceOverview reader={overview} token={token} detail={ready.detail} data={liveData} sinceChanges={sinceChanges}>
        {canvas}
      </GoalSurfaceOverview>;
    }
    return <>
      {overview && <GoalPendingUserTodos detail={ready?.detail} fallbackOpenCount={overview.openUserTodoCount} onOpen={overview.onOpen} />}
      {sinceChanges && <SinceLastViewStrip {...sinceChanges} />}
      {canvas}
    </>;
  }

  return <div ref={page} className="gs" data-generating={generating ? 'true' : undefined} data-busy={reading && document ? 'true' : undefined}>
    {headerSlot ? menu : <div className="gs-local-tools">{!(headerSlot || reader) && tools}{menu}</div>}
    {feedback}
    <div className="gs-bar" hidden={!showBar}>
      <ol className="gs-stages" aria-label={t('a2ui.stage.label')}>
        {GOAL_SURFACE_STAGES.map((name, index) => <li key={name}>
          <button type="button" className="gs-stage" data-testid={`goal-surface-stage-${name}`} aria-pressed={viewed === name}
            data-current={current === name || undefined} title={t('a2ui.stage.view', t(STAGE_KEYS[name]))}
            disabled={working !== null} onClick={() => { setOutcome(null); setActiveDecision(null); setStage(name); }}>
            <span className="gs-stage-no" aria-hidden="true">{index + 1}</span>
            <span>{t(STAGE_KEYS[name])}</span>
            {current === name && <span className="sr-only">{t('a2ui.stage.current', t(STAGE_KEYS[name]))}</span>}
          </button>
        </li>)}
      </ol>
      {document && <div className="gs-origin">
        <span className="gs-source" data-source={document.source}
          title={[document.authoredBy, document.updatedAt && formatDateTime(document.updatedAt)].filter(Boolean).join(' · ')}>
          {document.source === 'synthesized' ? t('a2ui.source.default')
            : document.revision ? t('a2ui.source.agent', document.revision) : t('a2ui.source.stored')}
        </span>
        {document.overrideStateHash && document.stateHash && document.overrideStateHash !== document.stateHash &&
          <span className="gs-meta">{t('a2ui.source.stale')}</span>}
      </div>}
      {canExplore && <button type="button" className="gs-tool gs-explore"
        aria-expanded={exploring} onClick={() => setExploring(value => !value)}>{t('loopx.home.explore')}</button>}
      <div className="gs-bar-tools">
        <GoalSurfaceLoop api={api} goalId={goalId} goalTitle={goalTitle} loops={ready?.loops ?? []} supported={ready?.loopsSupported ?? false}
          busy={busy} open={loopDialog} onOpen={setLoopDialog} defaultName={goalTitle} run={run} onChanged={() => onChanged?.()} />
        <button type="button" className="gs-tool" aria-expanded={inspector} aria-controls={panelId} aria-label={t('a2ui.inspector.open')} title={t('a2ui.inspector.open')} disabled={!document}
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
        <span>{outcome.ok ? describeSurfaceAction(outcome.actionId, outcome.message) : t('a2ui.action.failed', outcome.message)}</span>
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
    {document && ready?.refused && <SurfaceRefused issues={ready.refused.issues} onReset={reset} onClassic={onClassic} />}
    {inspector && <div id={panelId} hidden={!document}>
      <GoalSurfaceInspector api={api} hostId={hostId} goalId={goalId} stage={viewed} shown={document}
        refused={ready?.refused ?? null} writable={!!ready?.writable} busy={busy}
        onSaved={handleInspectorSaved} />
    </div>}
    {overview && (isAgentSurface || failedLoad) && <GoalDispatchOverview {...overview} goalId={goalId} detail={ready?.detail} />}
    {monitoring && <div className="goal-home-monitoring" hidden={!more}>{content}</div>}
    {canExplore && exploring
      ? renderExploration(exploration, ready.unobserved ? { goal: ready.document.dataModel.goal } : ready.document.dataModel, ready.previous)
      : activeDecision ? <div className="gs-agent-surface">
        <GoalDecisionPage
          item={activeDecision}
          goalId={goalId}
          hostId={hostId}
          token={token}
          detail={decisionDetail}
          writable={decisionSurfaceWritable && todoWritable}
          onBack={() => setActiveDecision(null)}
          onDiscuss={itemActions?.discuss}
          onOpenFile={itemActions?.openFile}
          onResolved={message => {
            setActiveDecision(null);
            setOutcome({ actionId: 'select_solution', ok: true, message });
            setRevision(value => value + 1);
            onChanged?.();
          }}
        />
      </div>
      : isAgentSurface ? <div className="gs-agent-surface">
        {overview && <GoalPendingUserTodos detail={ready?.detail} fallbackOpenCount={overview.openUserTodoCount} onOpen={overview.onOpen} />}
        {content}
        {overview && <GoalConversationsList goalId={goalId} goalTitle={goalTitle} {...overview} />}
      </div>
      : monitoring ? wrapOverview(<GoalSurfaceCanvas surface={monitoring.surface} ctx={{
        data: monitoring.dataModel, detail: ready.detail, editorial: !!overview, core, writable: false, busy, busyAction: null, run,
      }} fallback={content} />) : wrapOverview(content)}
    {!overview && summary && <div className="gs-count">{summary}</div>}
    {(generation?.status === 'failed' || generation?.code === 'generation_conflict') && <p className="gs-outcome" role="alert">
      <IconXCircle size={14} /><span>{generationFailure(generation.code ?? generation.error)}{generation.detail && ` · ${generation.detail}`}</span>
      {canGenerate && !generating && <button type="button" className="text-btn" disabled={busy} onClick={() => void generate()}>{t('common.retry')}</button>}
    </p>}
    {ready && !ready.refused && !issues.length && <footer className="gs-caption">
      {generating ? <span className="gs-generating" role="status"><IconSparkle size={14} />{t('a2ui.generation.running')}</span>
        : isAgentSurface ? <span>{t('loopx.home.cached', document.revision, document.authoredBy)}</span>
        : ready.live && ready.detail && <span>{t('loopx.home.live')}</span>}
      {canGenerate && <button type="button" data-testid="goal-surface-regenerate"
        aria-label={t('a2ui.action.regenerate_surface')} disabled={generationBusy} onClick={() => void generate()}>
        {t('a2ui.action.regenerate_surface')}
      </button>}
      {ready.writable && isAgentSurface && <button type="button"
        data-testid="goal-surface-reset" title={t('a2ui.confirm.reset.body')} disabled={busy} onClick={restoreDefault}>
        {t('a2ui.confirm.reset.ok')}
      </button>}
    </footer>}
    {ready?.emptyLocal && !(ready.exploration && renderExploration) && <button type="button" className="ghost" onClick={onClassic}>
      {t('loopx.tabOverview')} · {t('loopx.home.explore')}
    </button>}

    {confirming && (confirming.actionId === 'reset_surface' ? canReset : ready?.writable) && !busy && <Dialog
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
