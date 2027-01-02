/**
 * A2UI Goal Surface: the contract the Workbench page shares with its daemon, and the checks that
 * keep a surface to layout.
 *
 * Live readings and verification bind to the daemon's DataModel. Briefing blocks can add
 * bounded, attributed prose, with discussion limited to a draft in the existing composer.
 * Nothing in a surface is HTML or code: `validateA2UISurface` refuses what is outside the catalog
 * before anything is drawn, and an action is one of the allowlisted ids.
 *
 * The daemon answers every read with a layout and the data it binds to: one that was saved for
 * the Goal, or one it made itself. When the daemon has no surface feature at all (older hub,
 * offline), `synthesizeLocalGoalSurface` builds a deterministic one from the Goal's own status,
 * so the page shows live state instead of waiting for it or inventing it.
 */
import {
  bannerFields, briefingTypes, validBriefing, type bannerTones, type MilestoneTrack, type ComparisonMatrix, type InsightDeck,
} from '../../../daemon/src/a2ui-briefing';
import { deliveryChecks, isSafeHttpsUrl, type GoalSurfaceProgress } from '../../../daemon/src/adapters/loopx/goal-progress';
import {
  safeTreeText, treeLimits, validTreeComponent, type GoalSurfaceAcceptanceTree, type GoalSurfaceMountedVerifyTree,
} from '../../../daemon/src/a2ui-verify-tree';
import { formatDateTime, t, type MessageKey } from '../i18n';
import { en } from '../i18n/locales/en';
import type { LoopxGoalDetail } from '../loopx/goal-detail';
import { executionNext, selectGoalSummary } from '../loopx/goal-summary';
import { countHostTurnStates } from '../loopx/status';
import { isTaskDone } from '../loopx/tasks';
import { statusWord } from '../loopx/launch';

export type { GoalSurfaceAcceptanceTree, GoalSurfaceMountedVerifyTree } from '../../../daemon/src/a2ui-verify-tree';

export type A2UIVersion = 'a2ui/0.9';
export type A2UICatalogId = 'loopx-workbench-v0';
export const A2UI_VERSION: A2UIVersion = 'a2ui/0.9';
export const A2UI_CATALOG_ID: A2UICatalogId = 'loopx-workbench-v0';

/** The only component types a surface may name. Anything else is refused before it is drawn. */
export const A2UI_COMPONENT_TYPES = [
  'Stack', 'Grid', 'Section',
  'StatusBanner', 'Callout', 'MetricCard', 'TrendChart',
  'EvidenceList', 'SolutionCompare', 'VisualBeforeAfter', 'DiffPreview',
  'Checklist', 'DataTable', 'HypothesisTree', 'MemoryList',
  'AcceptanceTreeCard', 'VerifyTreeExplorer', 'DeliveryChecks', ...briefingTypes, 'ActionBar',
] as const;
export type A2UIComponentType = (typeof A2UI_COMPONENT_TYPES)[number];

const COMPONENT_TYPES: ReadonlySet<string> = new Set<string>(A2UI_COMPONENT_TYPES);
/** The types whose `children` place other components. */
const CONTAINER_TYPES: ReadonlySet<string> = new Set<string>(['Stack', 'Grid', 'Section']);
/** A surface larger than this is refused rather than drawn. The daemon keeps the same limit. */
export const MAX_SURFACE_COMPONENTS = 128;

export type GoalSurfaceStage = 'explore' | 'decide' | 'review' | 'watch';
export const GOAL_SURFACE_STAGES: readonly GoalSurfaceStage[] = ['explore', 'decide', 'review', 'watch'];

/** The only actions a surface can ask for. None of them merges or publishes anything. */
export const ALLOWED_SURFACE_ACTION_IDS = [
  'advance_stage', 'run_probe', 'select_solution', 'dismiss_cycle', 'start_build',
  'toggle_checklist', 'refresh_reflect', 'pause_loop', 'resume_loop', 'reset_surface', 'regenerate_surface',
] as const;
export type AllowedSurfaceActionId = (typeof ALLOWED_SURFACE_ACTION_IDS)[number];

export type StitchLoopTemplate = 'security' | 'latency' | 'accessibility' | 'repo_health' | 'custom';
export const STITCH_LOOP_TEMPLATES: readonly StitchLoopTemplate[] = ['security', 'latency', 'accessibility', 'repo_health', 'custom'];
/** How far a loop goes on its own. There is no merge: a pull request is as far as it gets. */
export type StitchLoopAutonomyMode = 'observe' | 'propose' | 'pr';
export const STITCH_LOOP_AUTONOMY_MODES: readonly StitchLoopAutonomyMode[] = ['observe', 'propose', 'pr'];
export type StitchLoopHealthState = 'optimizing' | 'watching' | 'degraded' | 'paused' | 'unknown';
export type StitchCycleStage =
  | 'observing' | 'suggested' | 'solving' | 'awaiting_direction' | 'building'
  | 'pr_open' | 'reflecting' | 'settled' | 'dismissed' | 'failed';

// ---------------------------------------------------------------------------------------
// Surface: layout and bindings only
// ---------------------------------------------------------------------------------------

/** A reference into the DataModel, as a JSON Pointer: `{ "$bind": "/metric/current" }`. */
export interface A2UIBinding { $bind: string }
/** Either a literal or a binding. A binding is how a surface stays true when the data changes. */
export type A2UIValue<T> = T | A2UIBinding;
export const bind = <Path extends string>(pointer: Path) => ({ $bind: pointer });

interface A2UIComponentBase { id: string }
export interface A2UIStack extends A2UIComponentBase { type: 'Stack'; children?: string[] }
export interface A2UIGrid extends A2UIComponentBase { type: 'Grid'; columns?: 1 | 2 | 3; children?: string[] }
export interface A2UISection extends A2UIComponentBase { type: 'Section'; title?: A2UIValue<string>; open?: A2UIValue<boolean>; children?: string[] }
export type A2UIStatusTone = typeof bannerTones[number];
export interface A2UIStatusBanner extends A2UIComponentBase {
  type: 'StatusBanner' | 'Callout';
  tone?: A2UIValue<A2UIStatusTone>;
  title: A2UIValue<string>;
  subtitle?: A2UIValue<string>;
}
export interface A2UIMetricCard extends A2UIComponentBase {
  type: 'MetricCard';
  label?: A2UIValue<string>;
  value: A2UIBinding;
  unit?: A2UIValue<string>;
  target?: A2UIValue<number | null>;
  /** Which way a better reading goes. Without it a target is shown but not judged. */
  direction?: A2UIValue<MetricDirection>;
  delta?: A2UIValue<string | null>;
  freshness?: A2UIValue<MetricFreshness>;
  sparkline?: A2UIValue<MetricHistory>;
  observedAt?: A2UIValue<string | null>;
  /** Why a reading is stale or missing, usually bound to `/metric/reason`. */
  note?: A2UIValue<string | null>;
}
export interface A2UITrendChart extends A2UIComponentBase {
  type: 'TrendChart';
  title?: A2UIValue<string>;
  points?: A2UIValue<MetricHistory>;
  target?: A2UIValue<number | null>;
  unit?: A2UIValue<string>;
  direction?: A2UIValue<MetricDirection>;
  freshness?: A2UIValue<MetricFreshness>;
  /** Why the series has gaps, usually bound to `/metric/reason`. */
  note?: A2UIValue<string | null>;
}
export interface A2UIEvidenceList extends A2UIComponentBase { type: 'EvidenceList'; title?: A2UIValue<string>; items?: A2UIValue<GoalSurfaceEvidence[]> }
export interface A2UISolutionCompare extends A2UIComponentBase {
  type: 'SolutionCompare';
  title?: A2UIValue<string>;
  items?: A2UIValue<GoalSurfaceSolution[]>;
  selectedId?: A2UIValue<string | null>;
}
export interface A2UIVisualBeforeAfter extends A2UIComponentBase { type: 'VisualBeforeAfter'; title?: A2UIValue<string>; data?: A2UIValue<GoalSurfaceVisual | null> }
export interface A2UIDiffPreview extends A2UIComponentBase { type: 'DiffPreview'; pr?: A2UIValue<GoalSurfacePullRequest | null> }
export interface A2UIChecklist extends A2UIComponentBase { type: 'Checklist'; title?: A2UIValue<string>; items?: A2UIValue<GoalSurfaceChecklistItem[]> }
export interface A2UIDataTable extends A2UIComponentBase { type: 'DataTable'; title?: A2UIValue<string>; table?: A2UIValue<GoalSurfaceTable | null> }
export interface A2UIHypothesisTree extends A2UIComponentBase { type: 'HypothesisTree'; title?: A2UIValue<string>; items?: A2UIValue<GoalSurfaceHypothesis[]> }
export interface A2UIMemoryList extends A2UIComponentBase { type: 'MemoryList'; title?: A2UIValue<string>; items?: A2UIValue<GoalSurfaceMemoryEntry[]> }
export interface A2UIAcceptanceTreeCard extends A2UIComponentBase {
  type: 'AcceptanceTreeCard';
  tree: { $bind: '/acceptanceTree' };
  compact?: boolean;
}
export interface A2UIDeliveryChecks extends A2UIComponentBase {
  type: 'DeliveryChecks';
  checks: { $bind: '/deliveryChecks' };
}
export interface A2UIVerifyTreeExplorer extends A2UIComponentBase {
  type: 'VerifyTreeExplorer';
  mounted: { $bind: '/mountedVerifyTree' };
}
/** One button of an ActionBar. `actionId` is a literal: data can never choose which action runs. */
export interface A2UISurfaceAction {
  /** The button's words. Left out, the button is named after what the action does. */
  label?: A2UIValue<string>;
  actionId: AllowedSurfaceActionId;
  /** The daemon's own layouts write `secondary` for the plain button and `positive` for the filled one. */
  style?: 'primary' | 'positive' | 'secondary';
  payload?: Record<string, unknown>;
}
export interface A2UIActionBar extends A2UIComponentBase { type: 'ActionBar'; hint?: A2UIValue<string | null>; actions?: A2UISurfaceAction[] }

export type A2UIComponent =
  | MilestoneTrack | ComparisonMatrix | InsightDeck
  | A2UIStack | A2UIGrid | A2UISection | A2UIStatusBanner | A2UIMetricCard | A2UITrendChart
  | A2UIEvidenceList | A2UISolutionCompare | A2UIVisualBeforeAfter | A2UIDiffPreview | A2UIChecklist
  | A2UIDataTable | A2UIHypothesisTree | A2UIMemoryList | A2UIAcceptanceTreeCard | A2UIVerifyTreeExplorer | A2UIDeliveryChecks | A2UIActionBar;

export interface A2UISurfaceSpec {
  version: A2UIVersion;
  surfaceId: string;
  catalogId: A2UICatalogId;
  rootId: string;
  components: A2UIComponent[];
}

// ---------------------------------------------------------------------------------------
// DataModel: what the daemon knows. Pointers below are relative to its root.
// ---------------------------------------------------------------------------------------

export type MetricDirection = 'higher_is_better' | 'lower_is_better';
export type MetricFreshness = 'fresh' | 'stale' | 'unavailable';
/**
 * `/metric` and `/secondaryMetric`. `current` is null when nothing was measured: a missing
 * reading stays missing and is never a zero standing in for it.
 */
/** A series as measured. A null is a window with no reading: it is skipped, never drawn as zero. */
export type MetricHistory = Array<number | null>;

export interface GoalSurfaceMetric {
  label: string;
  current: number | null;
  after?: number | null;
  unit?: string;
  target?: number | null;
  direction?: MetricDirection;
  delta?: string | null;
  afterDelta?: string | null;
  freshness: MetricFreshness;
  history: MetricHistory;
  watchHistory?: MetricHistory;
  observedAt?: string | null;
  /** Why a reading is stale or unavailable, in the source's own words. */
  reason?: string | null;
  /** Qualified current reflection, never a previous memory entry. */
  watch?: {
    cycleId: string;
    beforeValue: number | null;
    afterValue: number | null;
    verdict: GoalSurfaceMemoryVerdict;
    freshness: MetricFreshness;
    observedAt?: string;
  };
}
/** `/goal`. The last three fields are what the default layout binds; a stored surface need not carry them. */
export interface GoalSurfaceGoal {
  id: string;
  title: string;
  sinceDelta?: string | null;
  stage?: GoalSurfaceStage | null;
  kind?: string | null;
  status?: string | null;
  /** The core's own next step for this Goal. */
  recommendedAction?: string | null;
  todoProgress?: string | null;
}
export interface GoalSurfaceEvidence {
  id?: string;
  source: string;
  severity: 'high' | 'medium' | 'low';
  title: string;
  detail: string;
  observedAt?: string | null;
  url?: string | null;
}
export interface GoalSurfaceSolution {
  id: string;
  title: string;
  summary: string;
  risk: 'low' | 'medium' | 'high';
  scope: string;
  recommended?: boolean;
  tradeoffs: string[];
  visualPreviewPath?: string | null;
}
export interface GoalSurfaceVisual {
  beforeTitle: string;
  beforeTag: string;
  beforeTone: string;
  beforeRows: string[][];
  beforeCta: string;
  afterTitle: string;
  afterTag: string;
  afterTone: string;
  afterRows: string[][];
  afterCta: string;
  beforeImageUrl?: string | null;
  afterImageUrl?: string | null;
}
export interface GoalSurfaceDiffLine { t: 'hunk' | 'add' | 'del' | 'ctx'; s: string }
export interface GoalSurfacePullRequest {
  number?: number | null;
  url?: string | null;
  branch: string;
  worktree?: string | null;
  agent?: string | null;
  stats: string;
  testReport: string;
  testStatus?: 'running' | 'passed' | 'failed' | 'untested' | null;
  lines: GoalSurfaceDiffLine[];
}
export interface GoalSurfaceChecklistItem { id: string; text: string; owner: string; done: boolean }
export interface GoalSurfaceHypothesis { id: string; status: 'supported' | 'testing' | 'refuted'; title: string; note: string }
export interface GoalSurfaceTableRow { cells: string[]; hl?: boolean }
export interface GoalSurfaceTable { headers: string[]; rows: GoalSurfaceTableRow[] }
export type GoalSurfaceMemoryVerdict = 'improved' | 'neutral' | 'regressed' | 'inconclusive';
export interface GoalSurfaceMemoryEntry { id?: string; verdict: GoalSurfaceMemoryVerdict; text: string; createdAt?: string | null }
/** `/loop`: the monitoring loop attached to the Goal, or null when there is none. */
export interface GoalSurfaceLoop {
  id: string;
  template: StitchLoopTemplate;
  autonomyMode: StitchLoopAutonomyMode;
  state: StitchLoopHealthState;
  cycleId: string | null;
  cycleStage: StitchCycleStage | null;
}
export interface GoalSurfaceDataModel extends GoalSurfaceProgress {
  goal: GoalSurfaceGoal;
  metric?: GoalSurfaceMetric | null;
  secondaryMetric?: GoalSurfaceMetric | null;
  evidence?: GoalSurfaceEvidence[];
  selectedSolutionId?: string | null;
  solutions?: GoalSurfaceSolution[];
  visual?: GoalSurfaceVisual | null;
  pr?: GoalSurfacePullRequest | null;
  checklist?: GoalSurfaceChecklistItem[];
  hypotheses?: GoalSurfaceHypothesis[];
  table?: GoalSurfaceTable | null;
  memory?: GoalSurfaceMemoryEntry[];
  loop?: GoalSurfaceLoop | null;
  readonly acceptanceTree?: GoalSurfaceAcceptanceTree | null;
  readonly mountedVerifyTree?: GoalSurfaceMountedVerifyTree | null;
}

export interface GoalSurfaceGovernance {
  owner: 'workbench_local_budget';
  hourlyUsed: number;
  hourlyLimit: number;
  minIntervalMs: number;
  reactiveAuthorized: boolean;
  authorizedPair: { agent: string; model: string } | null;
}

/** What a loop's current cycle produced. Each field is absent until the cycle has it. */
export interface GoalSurfaceCycle {
  metric?: GoalSurfaceMetric | null;
  secondaryMetric?: GoalSurfaceMetric | null;
  evidence?: GoalSurfaceEvidence[];
  solutions?: GoalSurfaceSolution[];
  selectedSolutionId?: string | null;
  visual?: GoalSurfaceVisual | null;
  pr?: GoalSurfacePullRequest | null;
  memory?: GoalSurfaceMemoryEntry[];
  hypotheses?: GoalSurfaceHypothesis[];
  table?: GoalSurfaceTable | null;
}
/** A loop together with what its cycle produced: all the default layout can show for it. */
export type GoalSurfaceLoopState = GoalSurfaceLoop & GoalSurfaceCycle;

/** Who wrote the layout on screen, in the daemon's words: someone who saved it for the Goal, or nobody. */
export type GoalSurfaceSource = 'agent_override' | 'synthesized';

export interface GoalSurfaceGenerateOptions {
  async?: boolean;
  stage?: GoalSurfaceStage;
  instruction?: string;
  agent?: string;
  model?: string | null;
  reactive?: boolean;
}

interface SurfaceMetadata {
  revision?: number;
  authoredBy?: string | null;
  stateHash?: string;
  overrideStateHash?: string | null;
  reactive?: boolean;
  generation?: {
    status: 'idle' | 'generating' | 'ready' | 'failed';
    startedAt?: string;
    finishedAt?: string;
    agent?: string;
    model?: string | null;
    error?: string;
    code?: string;
    detail?: string;
  };
}

export interface GoalSurfaceChangedEvent {
  goalId: string;
  stage: GoalSurfaceStage | null;
  source: GoalSurfaceSource;
  revision: number;
  status: 'generating' | 'ready' | 'failed' | 'reset';
  authoredBy?: string;
  stateHash?: string;
  error?: string;
  detail?: string;
}

/**
 * What `GET /api/loopx/goal-surfaces/:goalId` answers, and what every write answers back.
 * `validationError` is set when the daemon refused a saved layout and sent one it made instead;
 * `toast` is what the daemon says a write did.
 */
export interface GoalSurfaceEnvelope extends SurfaceMetadata {
  accepted?: boolean;
  deduped?: boolean;
  ok?: true;
  goalId: string;
  stage: GoalSurfaceStage;
  source: GoalSurfaceSource;
  surface: A2UISurfaceSpec | null;
  dataModel: GoalSurfaceDataModel;
  validationError?: string;
  updatedAt?: string | null;
  toast?: string;
  /** The Goal's loop and its cycle, sent along; the page reads loops from their own route. */
  loop?: Record<string, unknown> | null;
  activeCycle?: Record<string, unknown> | null;
  governance?: GoalSurfaceGovernance;
}

/** The layout and the data it binds to, as the page renders them. */
export interface GoalSurfaceDocument extends SurfaceMetadata {
  goalId: string;
  stage: GoalSurfaceStage;
  surface: A2UISurfaceSpec;
  dataModel: GoalSurfaceDataModel;
  source: GoalSurfaceSource;
  updatedAt?: string | null;
}

/** What a surface action answers, reduced to what the page says afterwards and where it then looks. */
export interface GoalSurfaceActionResult {
  stage: GoalSurfaceStage | null;
  message: string | null;
}

/** A monitoring loop as `/api/loopx/stitch-loops` sends it, reduced to what the page shows and configures. */
export interface StitchLoop extends GoalSurfaceLoop {
  goalId: string;
  name: string;
  /** The repository a build works in. Empty for a loop that only takes signals. */
  repoPath: string;
  targetUrl: string | null;
  paused: boolean;
  updatedAt: string | null;
  lastProbedAt: string | null;
  /** What the current cycle produced, when the daemon sends it with the loop. */
  cycle?: GoalSurfaceCycle | null;
}

/** What attaches a loop to a Goal. Without a `targetUrl`, only a `custom` loop needs no repository. */
export interface StitchLoopCreateInput {
  goalId: string;
  goalTitle?: string;
  template: StitchLoopTemplate;
  name?: string;
  autonomyMode?: StitchLoopAutonomyMode;
  repoPath?: string;
  targetUrl?: string;
}

/** What can change once the loop exists. Its template is fixed by then. */
export interface StitchLoopPatch { name?: string; autonomyMode?: StitchLoopAutonomyMode; repoPath?: string }

/** What one probe measured, as `POST /api/loopx/stitch-loops/:loopId/probe` answers under `snapshot`. */
export interface GoalSurfaceProbeSnapshot {
  observedAt: string;
  value: number | null;
  freshness: MetricFreshness;
  label: string;
  unit: string;
  error?: string;
}

// ---------------------------------------------------------------------------------------
// Catalog
// ---------------------------------------------------------------------------------------

export type A2UICatalogRole = 'layout' | 'disclosure' | 'status' | 'metric' | 'chart' | 'evidence' | 'decision' | 'visual' | 'engineering' | 'acceptance' | 'research' | 'memory' | 'action';

export interface A2UICatalogEntry {
  type: A2UIComponentType;
  role: A2UICatalogRole;
  /** A ready-to-bind component, for the inspector's insert. */
  sample: A2UIComponent;
}

/** The components, in the order the inspector lists them. */
export const CATALOG_SPEC: readonly A2UICatalogEntry[] = [
  { type: 'Stack', role: 'layout', sample: { id: 'custom-stack', type: 'Stack', children: [] } },
  { type: 'Grid', role: 'layout', sample: { id: 'custom-grid', type: 'Grid', columns: 2, children: [] } },
  { type: 'Section', role: 'disclosure', sample: { id: 'custom-section', type: 'Section', title: bind('/goal/title'), open: false, children: [] } },
  { type: 'Callout', role: 'status', sample: { id: 'custom-note', type: 'Callout', title: bind('/goal/recommendedAction'), tone: 'info' } },
  { type: 'StatusBanner', role: 'status', sample: { id: 'custom-banner', type: 'StatusBanner', tone: 'info', title: bind('/goal/title'), subtitle: bind('/goal/sinceDelta') } },
  {
    type: 'MetricCard', role: 'metric',
    sample: {
      id: 'custom-metric', type: 'MetricCard', label: bind('/metric/label'), value: bind('/metric/current'), unit: bind('/metric/unit'),
      target: bind('/metric/target'), delta: bind('/metric/delta'), freshness: bind('/metric/freshness'), sparkline: bind('/metric/history'),
    },
  },
  { type: 'TrendChart', role: 'chart', sample: { id: 'custom-trend', type: 'TrendChart', points: bind('/metric/history'), target: bind('/metric/target'), unit: bind('/metric/unit'), direction: bind('/metric/direction'), freshness: bind('/metric/freshness') } },
  { type: 'EvidenceList', role: 'evidence', sample: { id: 'custom-evidence', type: 'EvidenceList', items: bind('/evidence') } },
  { type: 'SolutionCompare', role: 'decision', sample: { id: 'custom-solutions', type: 'SolutionCompare', items: bind('/solutions'), selectedId: bind('/selectedSolutionId') } },
  { type: 'VisualBeforeAfter', role: 'visual', sample: { id: 'custom-visual', type: 'VisualBeforeAfter', data: bind('/visual') } },
  { type: 'DiffPreview', role: 'engineering', sample: { id: 'custom-diff', type: 'DiffPreview', pr: bind('/pr') } },
  { type: 'Checklist', role: 'acceptance', sample: { id: 'custom-checklist', type: 'Checklist', items: bind('/checklist') } },
  { type: 'DataTable', role: 'research', sample: { id: 'custom-table', type: 'DataTable', table: bind('/table') } },
  { type: 'HypothesisTree', role: 'research', sample: { id: 'custom-hypotheses', type: 'HypothesisTree', items: bind('/hypotheses') } },
  { type: 'MemoryList', role: 'memory', sample: { id: 'custom-memory', type: 'MemoryList', items: bind('/memory') } },
  { type: 'AcceptanceTreeCard', role: 'acceptance', sample: { id: 'custom-acceptance', type: 'AcceptanceTreeCard', tree: bind('/acceptanceTree') } },
  { type: 'DeliveryChecks', role: 'acceptance', sample: { id: 'custom-delivery', type: 'DeliveryChecks', checks: bind('/deliveryChecks') } },
  { type: 'VerifyTreeExplorer', role: 'acceptance', sample: { id: 'custom-verify', type: 'VerifyTreeExplorer', mounted: bind('/mountedVerifyTree') } },
  { type: 'MilestoneTrack', role: 'status', sample: { id: 'custom-track', type: 'MilestoneTrack', title: bind('/goal/title'),
    items: [{ title: '…', status: 'pending' }] } },
  { type: 'ComparisonMatrix', role: 'research', sample: { id: 'custom-comparison', type: 'ComparisonMatrix',
    title: '…', columns: ['A', 'B'], rows: [{ label: '…', cells: ['—', '—'] }] } },
  { type: 'InsightDeck', role: 'decision', sample: { id: 'custom-insights', type: 'InsightDeck', title: '…',
    items: [{ kind: 'decision', title: '…' }] } },
  { type: 'ActionBar', role: 'action', sample: { id: 'custom-actions', type: 'ActionBar', hint: bind('/goal/recommendedAction'), actions: [{ actionId: 'advance_stage', style: 'primary' }] } },
];

const CATALOG_ROLE_KEYS: Record<A2UICatalogRole, MessageKey> = {
  layout: 'a2ui.catalog.role.layout',
  disclosure: 'a2ui.catalog.role.disclosure',
  status: 'a2ui.catalog.role.status',
  metric: 'a2ui.catalog.role.metric',
  chart: 'a2ui.catalog.role.chart',
  evidence: 'a2ui.catalog.role.evidence',
  decision: 'a2ui.catalog.role.decision',
  visual: 'a2ui.catalog.role.visual',
  engineering: 'a2ui.catalog.role.engineering',
  acceptance: 'a2ui.catalog.role.acceptance',
  research: 'a2ui.catalog.role.research',
  memory: 'a2ui.catalog.role.memory',
  action: 'a2ui.catalog.role.action',
};
const CATALOG_DESCRIPTION_KEYS: Record<A2UIComponentType, MessageKey> = {
  Stack: 'a2ui.catalog.desc.Stack',
  Grid: 'a2ui.catalog.desc.Grid',
  Section: 'a2ui.catalog.desc.Section',
  StatusBanner: 'a2ui.catalog.desc.StatusBanner',
  Callout: 'a2ui.catalog.desc.Callout',
  MetricCard: 'a2ui.catalog.desc.MetricCard',
  TrendChart: 'a2ui.catalog.desc.TrendChart',
  EvidenceList: 'a2ui.catalog.desc.EvidenceList',
  SolutionCompare: 'a2ui.catalog.desc.SolutionCompare',
  VisualBeforeAfter: 'a2ui.catalog.desc.VisualBeforeAfter',
  DiffPreview: 'a2ui.catalog.desc.DiffPreview',
  Checklist: 'a2ui.catalog.desc.Checklist',
  DataTable: 'a2ui.catalog.desc.DataTable',
  HypothesisTree: 'a2ui.catalog.desc.HypothesisTree',
  MemoryList: 'a2ui.catalog.desc.MemoryList',
  AcceptanceTreeCard: 'a2ui.catalog.desc.AcceptanceTreeCard',
  DeliveryChecks: 'a2ui.catalog.desc.DeliveryChecks',
  VerifyTreeExplorer: 'a2ui.catalog.desc.VerifyTreeExplorer',
  MilestoneTrack: 'a2ui.catalog.desc.MilestoneTrack',
  ComparisonMatrix: 'a2ui.catalog.desc.ComparisonMatrix',
  InsightDeck: 'a2ui.catalog.desc.InsightDeck',
  ActionBar: 'a2ui.catalog.desc.ActionBar',
};
export const catalogRoleLabel = (role: A2UICatalogRole): string => t(CATALOG_ROLE_KEYS[role]);
export const catalogDescription = (type: A2UIComponentType): string => t(CATALOG_DESCRIPTION_KEYS[type]);

// ---------------------------------------------------------------------------------------
// Bindings
// ---------------------------------------------------------------------------------------

const UNSAFE_SEGMENTS: ReadonlySet<string> = new Set(['__proto__', 'prototype', 'constructor']);
function pointerSegments(pointer: unknown): string[] | null {
  if (pointer === '') return [];
  if (typeof pointer !== 'string' || !pointer.startsWith('/')) return null;
  const segments: string[] = [];
  for (const raw of pointer.slice(1).split('/')) {
    if (/~(?:[^01]|$)/.test(raw)) return null;
    const key = raw.replace(/~1/g, '/').replace(/~0/g, '~');
    if (UNSAFE_SEGMENTS.has(key)) return null;
    segments.push(key);
  }
  return segments;
}

/** RFC6901, including the empty root pointer, without prototype segments. */
export function isSafeJsonPointer(pointer: unknown): pointer is string {
  return pointerSegments(pointer) !== null;
}

/**
 * Reads `pointer` out of `data`, or undefined when the pointer is unsafe or names nothing.
 * Only a value the object itself owns is returned, so nothing is ever read off a prototype.
 */
export function resolveJsonPointer(data: unknown, pointer: string): unknown {
  const segments = pointerSegments(pointer);
  if (segments === null) return undefined;
  let node: unknown = data;
  for (const key of segments) {
    if (Array.isArray(node)) {
      if (!/^(?:0|[1-9]\d*)$/.test(key)) return undefined;
      const index = Number(key);
      if (!Number.isSafeInteger(index) || index >= node.length) return undefined;
      const descriptor = Object.getOwnPropertyDescriptor(node, String(index));
      if (!descriptor || !('value' in descriptor)) return undefined;
      node = descriptor.value;
    } else {
      if (node === null || typeof node !== 'object') return undefined;
      const descriptor = Object.getOwnPropertyDescriptor(node, key);
      if (!descriptor || !('value' in descriptor)) return undefined;
      node = descriptor.value;
    }
  }
  return node;
}

export function isA2UIBinding(value: unknown): value is A2UIBinding {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
    && Object.keys(value).length === 1
    && isSafeJsonPointer(Object.getOwnPropertyDescriptor(value, '$bind')?.value);
}

/** The value a field stands for: what its binding names in `data`, the literal itself, or undefined. */
export function resolveBinding<T>(value: A2UIValue<T> | undefined, data: unknown): T | undefined {
  if (value === undefined) return undefined;
  if (isRecord(value) && Object.prototype.hasOwnProperty.call(value, '$bind')) {
    return (isA2UIBinding(value) ? resolveJsonPointer(data, value.$bind) : undefined) as T | undefined;
  }
  return value as T | undefined;
}

/** An http(s) address without credentials, or a path on this origin: the only URLs a surface can link to or load. */
export function safeSurfaceUrl(raw: unknown): string | null {
  if (typeof raw !== 'string' || !raw.trim()) return null;
  const value = raw.trim();
  if (value.startsWith('/') && !value.startsWith('//') && !value.includes('\\')) return value;
  try {
    const url = new URL(value);
    return (url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

// ---------------------------------------------------------------------------------------
// Validation: fail closed
// ---------------------------------------------------------------------------------------

export type A2UIIssueCode =
  | 'not_object' | 'components_missing' | 'root_missing' | 'root_unknown' | 'component_shape'
  | 'unknown_type' | 'duplicate_id' | 'child_dangling' | 'reused_component' | 'cycle'
  | 'action_not_allowed' | 'binding_unsafe' | 'field_shape'
  | 'version_unsupported' | 'catalog_unsupported' | 'too_many_components' | 'document_invalid' | 'hub_refused';

/** Something in a surface that keeps it from being drawn. `path` says where, in JSON Pointer form. */
export interface A2UIValidationIssue { code: A2UIIssueCode; path: string; detail?: string }

const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === 'object' && value !== null && !Array.isArray(value);
/** A field the object itself owns: never something inherited. */
const own = (object: Record<string, unknown>, key: string): unknown => Object.getOwnPropertyDescriptor(object, key)?.value;

const MAX_JSON_DEPTH = 64;
const MAX_COMPONENT_DEPTH = 12;
const MAX_EXPANDED_NODES = 4096;
const pointerKey = (key: string): string => key.replace(/~/g, '~0').replace(/\//g, '~1');

/** Check the complete JSON value, including fields the typed projection does not consume. */
function checkJson(value: unknown, path: string, issues: A2UIValidationIssue[], bindings = false): void {
  const ancestors = new Set<object>();
  const walk = (node: unknown, at: string, depth: number): void => {
    if (depth > MAX_JSON_DEPTH) { issues.push({ code: 'field_shape', path: at, detail: 'JSON depth exceeds 64' }); return; }
    if (node === null || typeof node === 'string' || typeof node === 'boolean') return;
    if (typeof node === 'number' && Number.isFinite(node)) return;
    if (typeof node !== 'object' || node === null) { issues.push({ code: 'field_shape', path: at, detail: 'Expected finite JSON' }); return; }
    const proto: unknown = Object.getPrototypeOf(node);
    if (ancestors.has(node) || (!Array.isArray(node) && proto !== Object.prototype && proto !== null) || Object.getOwnPropertySymbols(node).length) {
      issues.push({ code: 'field_shape', path: at, detail: 'Expected acyclic JSON' }); return;
    }
    ancestors.add(node);
    if (Array.isArray(node)) {
      for (let i = 0; i < node.length; i++) {
        const descriptor = Object.getOwnPropertyDescriptor(node, String(i));
        if (!descriptor || !('value' in descriptor)) issues.push({ code: 'field_shape', path: `${at}/${i}` });
        else walk(descriptor.value, `${at}/${i}`, depth + 1);
      }
    }
    for (const key of Object.keys(node)) {
      const next = `${at}/${pointerKey(key)}`;
      if (UNSAFE_SEGMENTS.has(key)) issues.push({ code: 'field_shape', path: next, detail: 'Unsafe object key' });
      const descriptor = Object.getOwnPropertyDescriptor(node, key);
      if (!descriptor || !('value' in descriptor)) { issues.push({ code: 'field_shape', path: next }); continue; }
      if (bindings && key === '$bind' && !isA2UIBinding(node)) {
        issues.push({
          code: 'binding_unsafe',
          path: at,
          ...(typeof descriptor.value === 'string' ? { detail: descriptor.value } : {}),
        });
      }
      if (!Array.isArray(node) || !/^(?:0|[1-9]\d*)$/.test(key) || Number(key) >= node.length) walk(descriptor.value, next, depth + 1);
    }
    ancestors.delete(node);
  };
  walk(value, path, 0);
}

type Shape = (value: unknown) => boolean;
const stringShape: Shape = value => typeof value === 'string';
const idShape: Shape = value => typeof value === 'string' && value.trim().length > 0;
const numberShape: Shape = value => typeof value === 'number' && Number.isFinite(value);
const boolShape: Shape = value => typeof value === 'boolean';
const optional = (shape: Shape): Shape => value => value === undefined || shape(value);
const nullable = (shape: Shape): Shape => value => value === null || shape(value);
const list = (shape: Shape): Shape => value => Array.isArray(value) && value.every(shape);
const oneOf = (...values: readonly unknown[]): Shape => value => values.includes(value);
const recordShape = (fields: Record<string, Shape>): Shape => value => isRecord(value)
  && !Object.prototype.hasOwnProperty.call(value, '$bind')
  && Object.entries(fields).every(([key, shape]) => shape(own(value, key)));
const optionalText = optional(nullable(stringShape));
const revisionShape: Shape = value => typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const generationShape = recordShape({
  status: oneOf('idle', 'generating', 'ready', 'failed'),
  startedAt: optional(stringShape), finishedAt: optional(stringShape), agent: optional(stringShape),
  model: optionalText, error: optional(stringShape), code: optional(stringShape), detail: optional(stringShape),
});
const metadataFields = {
  revision: optional(revisionShape), authoredBy: optionalText, stateHash: optional(stringShape),
  overrideStateHash: optionalText, reactive: optional(boolShape), generation: optional(generationShape),
};
const changeFields = {
  goalId: idShape, stage: nullable(isGoalSurfaceStage), source: oneOf('agent_override', 'synthesized'),
  revision: revisionShape, status: oneOf('generating', 'ready', 'failed', 'reset'),
  authoredBy: optional(stringShape), stateHash: optional(stringShape), error: optional(stringShape), detail: optional(stringShape),
};
const changeShape = recordShape(changeFields);

/** A stream notification invalidates a read. It never supplies the layout or action authority. */
export function readGoalSurfaceChangedEvent(data: unknown): GoalSurfaceChangedEvent | null {
  if (!isRecord(data) || !changeShape(data)) return null;
  const event: Record<string, unknown> = {};
  for (const key of Object.keys(changeFields)) {
    const value = own(data, key);
    if (value !== undefined) event[key] = value;
  }
  return event as unknown as GoalSurfaceChangedEvent;
}

const directionShape = oneOf('higher_is_better', 'lower_is_better');
const freshnessShape = oneOf('fresh', 'stale', 'unavailable');
const historyShape = list(nullable(numberShape));
const metricShape = recordShape({
  label: stringShape, current: nullable(numberShape), after: optional(nullable(numberShape)),
  unit: optional(stringShape), target: optional(nullable(numberShape)), direction: optional(directionShape),
  delta: optionalText, afterDelta: optionalText, freshness: freshnessShape, history: historyShape,
  watchHistory: optional(historyShape), observedAt: optionalText, reason: optionalText,
  watch: optional(recordShape({ cycleId: idShape, beforeValue: nullable(numberShape), afterValue: nullable(numberShape),
    verdict: oneOf('improved', 'neutral', 'regressed', 'inconclusive'), freshness: freshnessShape,
    observedAt: optional(stringShape) })),
});
const evidenceShape = list(recordShape({ id: optional(stringShape), source: stringShape,
  severity: oneOf('high', 'medium', 'low'), title: stringShape, detail: stringShape, observedAt: optionalText, url: optionalText }));
const solutionsShape = list(recordShape({ id: stringShape, title: stringShape, summary: stringShape,
  risk: oneOf('low', 'medium', 'high'), scope: stringShape, recommended: optional(boolShape),
  tradeoffs: list(stringShape), visualPreviewPath: optionalText }));
const visualShape = recordShape({ beforeTitle: stringShape, beforeTag: stringShape, beforeTone: stringShape,
  beforeRows: list(list(stringShape)), beforeCta: stringShape, afterTitle: stringShape, afterTag: stringShape,
  afterTone: stringShape, afterRows: list(list(stringShape)), afterCta: stringShape,
  beforeImageUrl: optionalText, afterImageUrl: optionalText });
const prShape = recordShape({ number: optional(nullable(numberShape)), url: optionalText, branch: stringShape,
  worktree: optionalText, agent: optionalText,
  stats: stringShape, testReport: stringShape, testStatus: optional(nullable(oneOf('running', 'passed', 'failed', 'untested'))),
  lines: list(recordShape({ t: oneOf('hunk', 'add', 'del', 'ctx'), s: stringShape })) });
const checklistShape = list(recordShape({ id: stringShape, text: stringShape, owner: stringShape, done: boolShape }));
const hypothesesShape = list(recordShape({ id: stringShape, status: oneOf('supported', 'testing', 'refuted'), title: stringShape, note: stringShape }));
const tableShape = recordShape({ headers: list(stringShape), rows: list(recordShape({ cells: list(stringShape), hl: optional(boolShape) })) });
const verdictShape = oneOf('improved', 'neutral', 'regressed', 'inconclusive');
const memoryShape = list(recordShape({ id: optional(stringShape), verdict: verdictShape, text: stringShape, createdAt: optionalText }));
const cycleStageShape = oneOf('observing', 'suggested', 'solving', 'awaiting_direction', 'building', 'pr_open', 'reflecting', 'settled', 'dismissed', 'failed');
const treeList = (shape: Shape, limit: number = treeLimits.items): Shape =>
  value => Array.isArray(value) && value.length <= limit && value.every(shape);
const treeText: Shape = value => safeTreeText(value) && value.length <= treeLimits.text;
const treeId: Shape = value => idShape(value) && treeText(value);
const nullableTreeText = nullable(treeText);
const optionalTreeText = optional(nullableTreeText);
const tierShape = oneOf('default_on', 'auto_escalated', 'owner_gated');
const gateVerdict = oneOf('unverified', 'passed', 'failed');
const runnerShape = oneOf('single_shot', 'paired_abba');
const acceptanceTreeShape = recordShape({
  revision: revisionShape, objective: treeText, firstScreenMode: oneOf('climbing_curve', 'compact_gates'),
  activeTier: tierShape, milestoneStatus: treeText, pairedAbbaActive: boolShape, outOfTreeSealActive: boolShape, l4BranchingActive: boolShape,
  gates: treeList(recordShape({
    id: treeId, title: treeText, tier: tierShape, verdict: gateVerdict, thresholdLabel: nullable(safeTreeText),
    counterexampleRef: nullableTreeText, sealedHoldout: boolShape, externalPackId: nullableTreeText,
    addedBy: oneOf('cold_start', 'agent_tightening', 'owner'), hasCheckArgv: optional(boolShape),
  }), treeLimits.gates),
  metrics: treeList(recordShape({
    id: treeId, title: treeText, metric: treeText, unit: treeText, higherIsBetter: boolShape, primary: boolShape,
    theoreticalBound: optional(nullable(numberShape)), runnerStrategy: runnerShape, sealedHoldout: boolShape,
    baselineValue: nullable(numberShape), bestValue: nullable(numberShape), bestBasisDigest: optionalTreeText,
    historicalBestValue: optional(nullable(numberShape)), historicalBestCandidateRef: optionalTreeText,
    windowStartBestValue: optional(nullable(numberShape)), bestCandidateRef: nullableTreeText, l4Escalated: boolShape,
    supersededRevisionCount: optional(revisionShape), hasMeasureArgv: optional(boolShape),
    history: treeList(recordShape({
      turnIndex: numberShape, candidateRef: treeText, value: numberShape, status: oneOf('promoted', 'regressed', 'diagnostic_only'),
      runnerStrategy: runnerShape, recordedAt: treeText, failingGateIds: treeList(treeText),
      basisDigest: optionalTreeText, relativeVariance: optional(nullable(numberShape)),
    }), treeLimits.history),
  }), treeLimits.metrics),
  pendingOwnerGate: nullable(recordShape({
    gateId: treeId, requestedBy: treeText, requestedAt: treeText, reason: treeText,
    violations: treeList(recordShape({ code: treeText, subject: treeText, detail: treeText })),
  })),
  turnGuidance: optional(nullable(recordShape({
    kind: oneOf('blocked_m1_prerequisite', 'noise_limited_micro_gains', 'stalled_l4_branching', 'awaiting_owner_gate'),
    recommendedAction: treeText, selectedMetricId: optionalTreeText, failingGateIds: treeList(treeText),
    bestCandidateRef: nullableTreeText, probeCandidateRef: optionalTreeText, deadEndExclusions: optional(treeList(treeText)),
    budgetFeasibilityStatus: optionalTreeText, remainingWorkWindowMinutes: optional(nullable(numberShape)),
    switchMechanismDisposition: optionalTreeText, boundedProbeStatus: optionalTreeText, boundedProbeDisposition: optionalTreeText,
    reversibleProbeFeasible: optional(nullable(boolShape)), plateauReason: optional(nullable(oneOf('step_decay_or_non_advancing', 'token_roi_collapsed'))),
  }))),
});
const packShape = recordShape({
  packId: treeId, repository: nullableTreeText, tiers: treeList(treeText), accessMode: nullableTreeText,
  mountStatus: treeText, gitHead: nullableTreeText, manifestSha256: nullableTreeText, description: nullableTreeText,
  suiteCount: revisionShape, verifiedSuiteCount: revisionShape, boundGateId: nullableTreeText, boundGateVerdict: nullable(gateVerdict),
  suites: treeList(recordShape({
    id: treeId, domain: treeText, path: treeText, sha256Short: nullableTreeText, lines: nullable(numberShape), sha256Verified: boolShape,
  }), treeLimits.suites),
});
const mountedVerifyTreeShape = recordShape({
  publicPack: nullable(packShape), externalPacks: treeList(packShape, treeLimits.packs),
  totalExternalPacks: revisionShape, totalExternalSuites: revisionShape, unboundExternalPackIds: treeList(treeId, treeLimits.packs),
});
const excerptShape = (max: number): Shape => value => typeof value === 'string' && value.length <= max && !/\/data\d+\//.test(value);
const executionTaskShape = recordShape({ id: idShape, title: excerptShape(180), status: idShape, awaitingReview: boolShape,
  model: nullable(stringShape), agent: stringShape, worktree: optional(nullable(excerptShape(80))), branch: optional(nullable(excerptShape(120))),
  updatedAt: stringShape, settledAt: nullable(stringShape),
  resultSummary: nullable(excerptShape(240)), errorMessage: nullable(excerptShape(180)) });
const deliveryLinkShape = recordShape({
  kind: oneOf('pr', 'gist', 'url'),
  label: excerptShape(64),
  href: value => typeof value === 'string' && value.length <= 512 && isSafeHttpsUrl(value),
});
const deliveryIdShape: Shape = value => typeof value === 'string' && value.trim().length > 0 && value.length <= 120 && !/\/data\d+\//.test(value);
const dataFields: Record<string, Shape> = {
  quota: optional(recordShape({ tokensUsed: optional(revisionShape), tokenBudget: optional(revisionShape), state: optional(excerptShape(64)) })),
  executionTasks: optional(recordShape({
    total: revisionShape, running: revisionShape, completed: revisionShape, failed: revisionShape,
    awaitingReview: revisionShape, updatedAt: stringShape,
    items: treeList(executionTaskShape, 20), focus: optional(executionTaskShape),
  })),
  latestProgress: optional(excerptShape(220)), progressAt: optional(stringShape),
  deliveryChecks: optional(treeList(recordShape({
    id: idShape,
    title: excerptShape(240),
    source: oneOf('core', 'dispatch'),
    group: oneOf('completed', 'failed', 'running', 'awaitingReview', 'deferred', 'other'),
    role: optional(oneOf('user', 'agent')),
    priority: optional(value => typeof value === 'string' && /^P[0-4]$/i.test(value)),
    dependsOn: optional(treeList(deliveryIdShape, 8)),
    blocks: optional(treeList(deliveryIdShape, 8)),
    links: optional(treeList(deliveryLinkShape, 4)),
  }), 84)),
  verifySummary: optional(recordShape({ packStatus: oneOf('attached', 'absent', 'unavailable'),
    passedGates: revisionShape, totalGates: revisionShape,
    guards: treeList(recordShape({ reason: excerptShape(240), evidenceRequired: excerptShape(240), todoId: stringShape })),
  })),
  acceptanceTree: optional(nullable(acceptanceTreeShape)), mountedVerifyTree: optional(nullable(mountedVerifyTreeShape)),
  goal: recordShape({ id: idShape, title: stringShape, sinceDelta: optionalText,
    stage: optional(nullable(oneOf(...GOAL_SURFACE_STAGES))), kind: optionalText, status: optionalText,
    recommendedAction: optionalText, todoProgress: optionalText }),
  metric: optional(nullable(metricShape)), secondaryMetric: optional(nullable(metricShape)),
  evidence: optional(evidenceShape), solutions: optional(solutionsShape), selectedSolutionId: optionalText,
  visual: optional(nullable(visualShape)), pr: optional(nullable(prShape)), checklist: optional(checklistShape),
  hypotheses: optional(hypothesesShape), table: optional(nullable(tableShape)), memory: optional(memoryShape),
  loop: optional(nullable(recordShape({ id: stringShape, template: oneOf(...STITCH_LOOP_TEMPLATES),
    autonomyMode: oneOf(...STITCH_LOOP_AUTONOMY_MODES), state: oneOf('optimizing', 'watching', 'degraded', 'paused', 'unknown'),
    cycleId: nullable(stringShape), cycleStage: nullable(cycleStageShape) }))),
};

/** Empty issues means the model is safe to project; unknown fields must still be safe JSON. */
export function validateGoalSurfaceDataModel(data: unknown, goalId?: string): A2UIValidationIssue[] {
  if (!isRecord(data)) return [{ code: 'document_invalid', path: '' }];
  const issues: A2UIValidationIssue[] = [];
  checkJson(data, '', issues);
  if (issues.length) return issues;
  for (const [key, shape] of Object.entries(dataFields)) {
    if (!shape(own(data, key))) issues.push({ code: 'field_shape', path: `/${key}` });
  }
  if (goalId !== undefined && (!isRecord(data.goal) || data.goal.id !== goalId)) issues.push({ code: 'document_invalid', path: '/goal/id' });
  return issues;
}

// These are the same typed literal shapes used by the DataModel, not a second data owner.
const literalFields: Record<string, Record<string, Shape>> = {
  Stack: {}, Grid: { columns: oneOf(1, 2, 3) }, Section: { title: stringShape, open: boolShape },
  StatusBanner: bannerFields, Callout: bannerFields,
  MetricCard: { label: stringShape, value: isA2UIBinding, unit: stringShape, target: nullable(numberShape),
    direction: directionShape, delta: nullable(stringShape), freshness: freshnessShape, sparkline: historyShape,
    observedAt: nullable(stringShape), note: nullable(stringShape) },
  TrendChart: { title: stringShape, points: historyShape, target: nullable(numberShape), unit: stringShape,
    direction: directionShape, freshness: freshnessShape, note: nullable(stringShape) },
  EvidenceList: { title: stringShape, items: evidenceShape },
  SolutionCompare: { title: stringShape, items: solutionsShape, selectedId: nullable(stringShape) },
  VisualBeforeAfter: { title: stringShape, data: nullable(visualShape) }, DiffPreview: { pr: nullable(prShape) },
  Checklist: { title: stringShape, items: checklistShape }, DataTable: { title: stringShape, table: nullable(tableShape) },
  HypothesisTree: { title: stringShape, items: hypothesesShape }, MemoryList: { title: stringShape, items: memoryShape },
  ActionBar: { hint: nullable(stringShape) },
};

function checkActions(value: unknown, path: string, issues: A2UIValidationIssue[]): void {
  if (value === undefined) return;
  if (!Array.isArray(value)) { issues.push({ code: 'field_shape', path }); return; }
  value.forEach((action, index) => {
    const at = `${path}/${index}`;
    if (!isRecord(action)) { issues.push({ code: 'field_shape', path: at }); return; }
    // The action is read from the allowlist and nowhere else: not from data, not from a spelling the catalog lacks.
    const actionId = own(action, 'actionId');
    if (typeof actionId !== 'string' || !(ALLOWED_SURFACE_ACTION_IDS as readonly string[]).includes(actionId)) {
      issues.push({ code: 'action_not_allowed', path: `${at}/actionId`, detail: String(actionId) });
    }
    const label = own(action, 'label');
    if (label !== undefined && typeof label !== 'string' && !isA2UIBinding(label)) issues.push({ code: 'field_shape', path: `${at}/label` });
    if (isA2UIBinding(label) && !isSafeJsonPointer(label.$bind)) issues.push({ code: 'binding_unsafe', path: `${at}/label`, detail: label.$bind });
    const style = own(action, 'style');
    if (style !== undefined && !oneOf('primary', 'positive', 'secondary')(style)) issues.push({ code: 'field_shape', path: `${at}/style` });
    const payload = own(action, 'payload');
    if (payload !== undefined && !isRecord(payload)) issues.push({ code: 'field_shape', path: `${at}/payload` });
  });
}

/** Checks top-level and props literals; only top-level container children place nodes. */
function checkComponentFields(type: string, raw: Record<string, unknown>, at: string, issues: A2UIValidationIssue[]): string[] {
  if (briefingTypes.some(name => name === type)) {
    if (!validBriefing(raw, isA2UIBinding)) issues.push({ code: 'field_shape', path: at });
    return [];
  }
  if (type === 'MetricCard' && !Object.hasOwn(raw, 'value') && !(isRecord(raw.props) && Object.hasOwn(raw.props, 'value'))) {
    issues.push({ code: 'field_shape', path: `${at}/value` });
  }
  if (!validTreeComponent(raw)) issues.push({ code: 'field_shape', path: at });
  const children: string[] = [];
  const checkFields = (fields: Record<string, unknown>, base: string, props = false): void => {
    for (const key of Object.keys(fields)) {
      if (!props && (key === 'id' || key === 'type')) continue;
      const value = fields[key];
      const path = `${base}/${pointerKey(key)}`;
      if (key === 'props' && !props) {
        if (!isRecord(value) || Object.prototype.hasOwnProperty.call(value, '$bind')) issues.push({ code: 'field_shape', path });
        else checkFields(value, path, true);
      } else if (key === 'child' && CONTAINER_TYPES.has(type)) {
        issues.push({ code: 'field_shape', path });
      } else if (key === 'children') {
        if (props || !CONTAINER_TYPES.has(type) || !Array.isArray(value) || !value.every(id => typeof id === 'string' && id.length > 0)) {
          issues.push({ code: 'field_shape', path });
        } else {
          children.push(...(value as string[]));
          if (new Set(children).size !== children.length) issues.push({ code: 'reused_component', path });
        }
      } else if (key === 'actions') {
        if (type !== 'ActionBar') issues.push({ code: 'field_shape', path });
        else checkActions(value, path, issues);
      } else if (props && (key === 'id' || key === 'type' || key === 'props')) {
        issues.push({ code: 'field_shape', path });
      } else if (!isA2UIBinding(value)) {
        const shape = literalFields[type]?.[key];
        if (shape ? !shape(value) : value !== null && typeof value === 'object') issues.push({ code: 'field_shape', path });
      }
    }
  };
  checkFields(raw, at);
  if (type === 'StatusBanner' || type === 'Callout') {
    const title = own(raw, 'title') ?? (isRecord(raw.props) ? own(raw.props, 'title') : undefined);
    if (typeof title !== 'string' && !isA2UIBinding(title)) issues.push({ code: 'field_shape', path: `${at}/title` });
  }
  return children;
}

/**
 * Checks a surface against the catalog and returns everything that keeps it from being drawn;
 * an empty list means it can be rendered. Shared children are legal; cycles, unresolved children,
 * excessive depth and excessive rendered expansion are not.
 */
export function validateA2UISurface(spec: unknown): A2UIValidationIssue[] {
  const issues: A2UIValidationIssue[] = [];
  if (!isRecord(spec)) return [{ code: 'not_object', path: '' }];
  checkJson(spec, '', issues, true);
  if (issues.length) return issues;
  if (own(spec, 'version') !== A2UI_VERSION) issues.push({ code: 'version_unsupported', path: '/version', detail: String(spec.version) });
  if (own(spec, 'catalogId') !== undefined && spec.catalogId !== A2UI_CATALOG_ID) issues.push({ code: 'catalog_unsupported', path: '/catalogId', detail: String(spec.catalogId) });
  const components = own(spec, 'components');
  if (!Array.isArray(components)) return [...issues, { code: 'components_missing', path: '/components' }];
  const rootId = own(spec, 'rootId');
  if (typeof rootId !== 'string' || !rootId.trim()) issues.push({ code: 'root_missing', path: '/rootId' });
  if (components.length > MAX_SURFACE_COMPONENTS) issues.push({ code: 'too_many_components', path: '/components', detail: String(MAX_SURFACE_COMPONENTS) });

  const byId = new Map<string, Record<string, unknown>>();
  const childrenOf = new Map<string, string[]>();
  components.slice(0, MAX_SURFACE_COMPONENTS).forEach((raw, index) => {
    const at = `/components/${index}`;
    if (!isRecord(raw)) { issues.push({ code: 'component_shape', path: at }); return; }
    const id = own(raw, 'id');
    if (typeof id !== 'string' || !id.trim()) { issues.push({ code: 'component_shape', path: `${at}/id` }); return; }
    const type = own(raw, 'type');
    if (typeof type !== 'string' || !COMPONENT_TYPES.has(type)) { issues.push({ code: 'unknown_type', path: `${at}/type`, detail: String(type) }); return; }
    if (byId.has(id)) { issues.push({ code: 'duplicate_id', path: `${at}/id`, detail: id }); return; }
    byId.set(id, raw);
    const before = issues.length;
    const children = checkComponentFields(type, raw, at, issues);
    // A component with a malformed field is not trusted to place its children either.
    if (issues.length === before) childrenOf.set(id, children);
  });

  if (typeof rootId === 'string' && rootId && !byId.has(rootId)) issues.push({ code: 'root_unknown', path: '/rootId', detail: rootId });

  for (const [id, children] of childrenOf) {
    const at = `/components/${Array.from(byId.keys()).indexOf(id)}/children`;
    children.forEach((child, index) => {
      if (!byId.has(child)) issues.push({ code: 'child_dangling', path: `${at}/${index}`, detail: child });
    });
  }

  // Walks every component depth-first, marking the path being walked: meeting it again is a loop.
  const order = Array.from(byId.keys());
  const OPEN = 1;
  const CLOSED = 2;
  const mark = new Map<string, number>();
  let loop: string | null = null;
  for (const start of order) {
    if (mark.get(start)) continue;
    const stack: Array<{ id: string; next: number }> = [{ id: start, next: 0 }];
    mark.set(start, OPEN);
    while (stack.length) {
      const top = stack[stack.length - 1];
      const children = childrenOf.get(top.id) ?? [];
      if (top.next < children.length) {
        const child = children[top.next++];
        const state = mark.get(child) ?? 0;
        if (state === OPEN) loop ??= child;
        else if (state !== CLOSED) { mark.set(child, OPEN); stack.push({ id: child, next: 0 }); }
      } else {
        mark.set(top.id, CLOSED);
        stack.pop();
      }
    }
  }
  if (loop !== null) issues.push({ code: 'cycle', path: `/components/${order.indexOf(loop)}/id`, detail: loop });
  if (loop === null && typeof rootId === 'string' && byId.has(rootId)) {
    const memo = new Map<string, { depth: number; expanded: number }>();
    const measure = (id: string): { depth: number; expanded: number } => {
      const cached = memo.get(id);
      if (cached) return cached;
      let depth = 1;
      let expanded = 1;
      for (const child of childrenOf.get(id) ?? []) {
        if (!byId.has(child)) continue;
        const next = measure(child);
        depth = Math.max(depth, next.depth + 1);
        expanded = Math.min(MAX_EXPANDED_NODES + 1, expanded + next.expanded);
      }
      const result = { depth, expanded };
      memo.set(id, result);
      return result;
    };
    const rendered = measure(rootId);
    if (rendered.depth > MAX_COMPONENT_DEPTH) issues.push({ code: 'field_shape', path: '/rootId', detail: 'Component depth exceeds 12' });
    if (rendered.expanded > MAX_EXPANDED_NODES) issues.push({ code: 'too_many_components', path: '/rootId', detail: String(MAX_EXPANDED_NODES) });
  }
  return issues;
}

/** Normalize accepted props into the catalog's fields; top-level fields take precedence. */
export function asA2UISurface(spec: unknown): A2UISurfaceSpec {
  const surface = spec as A2UISurfaceSpec;
  return {
    ...surface,
    components: surface.components.map(component => {
      const raw = component as unknown as Record<string, unknown>;
      if (!isRecord(raw.props)) return component;
      const { props, ...fields } = raw;
      return { ...(props as Record<string, unknown>), ...fields } as unknown as A2UIComponent;
    }),
  };
}

/** An issue in the words of the interface. */
export function describeSurfaceIssue(issue: A2UIValidationIssue): string {
  const detail = issue.detail ?? '';
  switch (issue.code) {
    case 'not_object': return t('a2ui.issue.not_object');
    case 'components_missing': return t('a2ui.issue.components_missing');
    case 'root_missing': return t('a2ui.issue.root_missing');
    case 'root_unknown': return t('a2ui.issue.root_unknown', detail);
    case 'component_shape': return t('a2ui.issue.component_shape');
    case 'unknown_type': return t('a2ui.issue.unknown_type', detail);
    case 'duplicate_id': return t('a2ui.issue.duplicate_id', detail);
    case 'child_dangling': return t('a2ui.issue.child_dangling', detail);
    case 'reused_component': return t('a2ui.issue.reused_component', detail);
    case 'cycle': return t('a2ui.issue.cycle', detail);
    case 'action_not_allowed': return t('a2ui.issue.action_not_allowed', detail);
    case 'binding_unsafe': return t('a2ui.issue.binding_unsafe', detail);
    case 'field_shape': return t('a2ui.issue.field_shape');
    case 'version_unsupported': return t('a2ui.issue.version_unsupported', detail);
    case 'catalog_unsupported': return t('a2ui.issue.catalog_unsupported', detail);
    case 'too_many_components': return t('a2ui.issue.too_many_components', detail);
    case 'document_invalid': return t('a2ui.issue.document_invalid');
    case 'hub_refused': return t('a2ui.issue.hub_refused', detail);
  }
}

// ---------------------------------------------------------------------------------------
// Reading what the daemon sends
// ---------------------------------------------------------------------------------------

export function isGoalSurfaceStage(value: unknown): value is GoalSurfaceStage {
  return (GOAL_SURFACE_STAGES as readonly unknown[]).includes(value);
}

/** Watch is terminal for this cycle; only the daemon can start another cycle. */
export function nextGoalSurfaceStage(stage: GoalSurfaceStage): GoalSurfaceStage {
  return stage === 'watch' ? 'watch' : GOAL_SURFACE_STAGES[GOAL_SURFACE_STAGES.indexOf(stage) + 1];
}

/** The surface stage a loop's cycle is in, mapped the way the daemon maps it. */
export function stageFromCycleStage(cycleStage: StitchCycleStage | null | undefined, state?: StitchLoopHealthState): GoalSurfaceStage {
  if (state === 'watching' && (!cycleStage || cycleStage === 'settled' || cycleStage === 'reflecting')) return 'watch';
  switch (cycleStage) {
    case 'solving':
    case 'awaiting_direction': return 'decide';
    case 'building':
    case 'pr_open':
    case 'failed': return 'review';
    case 'reflecting':
    case 'settled':
    case 'dismissed': return 'watch';
    default: return 'explore';
  }
}

const text = (value: unknown): string | null => (typeof value === 'string' && value.trim() ? value : null);
const maybe = <T>(value: unknown, allowed: ReadonlySet<string>): T | null => (typeof value === 'string' && allowed.has(value) ? (value as T) : null);

function typedValue<T>(value: unknown, shape: Shape): T | undefined {
  if (value === undefined) return undefined;
  const issues: A2UIValidationIssue[] = [];
  checkJson(value, '', issues);
  return !issues.length && shape(value) ? value as T : undefined;
}

/** Only cycle-owned presentation fields; metric, build and memory have canonical owners. */
export function parseGoalSurfaceCycle(raw: unknown): GoalSurfaceCycle {
  if (!isRecord(raw)) return {};
  return {
    evidence: typedValue<GoalSurfaceEvidence[]>(own(raw, 'evidence'), evidenceShape),
    solutions: typedValue<GoalSurfaceSolution[]>(own(raw, 'solutions'), solutionsShape),
    selectedSolutionId: text(own(raw, 'selectedSolutionId')),
    visual: typedValue<GoalSurfaceVisual | null>(own(raw, 'visual'), nullable(visualShape)),
    hypotheses: typedValue<GoalSurfaceHypothesis[]>(own(raw, 'hypotheses'), hypothesesShape),
    table: typedValue<GoalSurfaceTable | null>(own(raw, 'table'), nullable(tableShape)),
  };
}

const finiteReading = (value: unknown): number | null => numberShape(value) ? value as number : null;
const deltaText = (before: number, after: number, unit: string): string => {
  const delta = Number((after - before).toFixed(2));
  return `${before}${unit} -> ${after}${unit} (${delta > 0 ? '+' : ''}${delta}${unit})`;
};

/** Keep actual zeros, but do not repeat the identical baseline and value in the daemon's delta format. */
export function metricChange(metric: GoalSurfaceMetric) {
  const { current, unit, delta } = metric;
  return current !== null && delta === deltaText(current, current, unit ?? '') ? null : delta;
}

function currentWatch(cycle: Record<string, unknown> | null, direction: unknown, memory: unknown): GoalSurfaceMetric['watch'] {
  const cycleId = text(cycle?.id);
  const reflection = isRecord(cycle?.reflection) ? cycle.reflection : null;
  const probe = isRecord(reflection?.probe) ? reflection.probe : null;
  if (!cycleId || !reflection) return undefined;
  const freshness: MetricFreshness = probe && freshnessShape(probe.freshness) ? probe.freshness as MetricFreshness : 'unavailable';
  const beforeValue = finiteReading(reflection.beforeValue);
  const afterValue = freshness === 'unavailable' ? null : finiteReading(reflection.afterValue);
  const verdict: GoalSurfaceMemoryVerdict = beforeValue === null || afterValue === null || freshness !== 'fresh' || !directionShape(direction)
    ? 'inconclusive' : beforeValue === afterValue ? 'neutral'
      : (direction === 'higher_is_better' ? afterValue > beforeValue : afterValue < beforeValue) ? 'improved' : 'regressed';
  if (reflection.verdict !== verdict) return undefined;
  // Memory may corroborate this reflection. It cannot supply its values, verdict or observation.
  const matching = Array.isArray(memory) && memory.some(entry => isRecord(entry) && entry.cycleId === cycleId
    && entry.beforeValue === beforeValue && entry.afterValue === afterValue && entry.verdict === verdict);
  const observedAt = text(probe?.observedAt);
  return matching ? { cycleId, beforeValue, afterValue, verdict, freshness,
    ...(observedAt ? { observedAt } : {}) } : undefined;
}

function metricFromRecord(raw: unknown, cycle: Record<string, unknown> | null, memory: unknown): GoalSurfaceMetric | null {
  if (!isRecord(raw) || typeof raw.label !== 'string') return null;
  const currentFreshness: MetricFreshness = freshnessShape(raw.freshness) ? raw.freshness as MetricFreshness : 'unavailable';
  const current = currentFreshness === 'unavailable' ? null : finiteReading(raw.currentValue);
  const watch = currentWatch(cycle, raw.direction, memory);
  const reflection = isRecord(cycle?.reflection) ? cycle.reflection : null;
  // Only the qualified current reflection can supply an after reading.
  const after = watch?.afterValue ?? null;
  const before = finiteReading(reflection?.beforeValue ?? cycle?.beforeValue);
  const unit = typeof raw.unit === 'string' ? raw.unit : '';
  const history = Array.isArray(raw.history)
    ? raw.history.flatMap(point => isRecord(point) && numberShape(point.value) ? [point.value as number] : []).slice(-30)
    : [];
  return {
    label: raw.label, current, after, unit, target: finiteReading(raw.targetValue),
    ...(directionShape(raw.direction) ? { direction: raw.direction as MetricDirection } : {}),
    delta: before !== null && current !== null ? deltaText(before, current, unit) : '',
    afterDelta: before !== null && after !== null ? deltaText(before, after, unit) : null,
    freshness: currentFreshness, history,
    ...(watch ? { watch } : {}),
    ...(watch?.beforeValue != null && after !== null ? { watchHistory: [watch.beforeValue, after] } : {}),
    observedAt: text(raw.observedAt),
    reason: text(raw.reason) ?? (current === null ? 'Telemetry unavailable' : before === null ? 'No baseline yet' : null),
  };
}

const UNSAFE_WORKTREE_PATH_RE = /(?:file:\/\/|\/(?:data\d+|home|Users|tmp|var|root)\/)/i;

export function sanitizeWorktreeSlug(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim().replace(/[\\/]+$/, '');
  if (!trimmed) return null;
  const base = trimmed.split(/[\\/]/).pop()?.trim() ?? '';
  if (!base || base === '.' || base === '..') return null;
  const clean = base.replace(/[\x00-\x1f\s`"'<>]+/g, '-').slice(0, 80);
  if (!clean || UNSAFE_WORKTREE_PATH_RE.test(clean)) return null;
  return clean;
}

function prFromBuild(raw: unknown, cycleStage?: StitchCycleStage | null): GoalSurfacePullRequest | null {
  const buildShape = recordShape({ branch: stringShape,
    files: list(recordShape({ additions: numberShape, deletions: numberShape })),
    testStatus: oneOf('running', 'passed', 'failed', 'untested'), testReport: optional(stringShape),
    patch: optional(stringShape), prNumber: optional(nullable(numberShape)), prUrl: optional(stringShape),
    sandboxKey: optional(stringShape), agent: optional(stringShape) });
  const build = typedValue<Record<string, unknown>>(raw, buildShape);
  if (!build) return null;
  const files = build.files as Array<{ additions: number; deletions: number }>;
  const additions = files.reduce((sum, file) => sum + file.additions, 0);
  const deletions = files.reduce((sum, file) => sum + file.deletions, 0);
  if (!Number.isFinite(additions) || !Number.isFinite(deletions)) return null;
  const patch = typeof build.patch === 'string' ? build.patch : '';
  // Never claim tests are running unless the build cycle itself is actively running.
  const testStatus: GoalSurfacePullRequest['testStatus'] = build.testStatus === 'running'
    ? (cycleStage === 'building' ? 'running' : 'untested')
    : build.testStatus as 'passed' | 'failed' | 'untested';
  const worktree = typeof build.sandboxKey === 'string' && !build.sandboxKey.startsWith('linked-')
    ? sanitizeWorktreeSlug(build.sandboxKey)
    : null;
  const agent = typeof build.agent === 'string' && build.agent.trim() ? build.agent.trim().slice(0, 64) : null;
  const pr: GoalSurfacePullRequest = {
    ...(build.prNumber != null ? { number: build.prNumber as number } : {}),
    ...(build.prUrl ? { url: build.prUrl as string } : {}), branch: build.branch as string,
    ...(worktree ? { worktree } : {}),
    ...(agent ? { agent } : {}),
    stats: `${files.length} files · +${additions} / -${deletions}${build.prStatus === 'local_branch' ? ' · local branch' : ''}`,
    testReport: typeof build.testReport === 'string' ? build.testReport : testStatus === 'untested' ? 'No test report available' : testStatus,
    testStatus,
    lines: patch ? patch.split('\n').slice(0, 400).map(line => {
      if (line.startsWith('@@')) return { t: 'hunk', s: line };
      if (line.startsWith('+') && !line.startsWith('+++')) return { t: 'add', s: line.slice(1) };
      if (line.startsWith('-') && !line.startsWith('---')) return { t: 'del', s: line.slice(1) };
      return { t: 'ctx', s: line };
    }) : [],
  };
  return typedValue<GoalSurfacePullRequest>(pr, prShape) ?? null;
}

function memoryFromRecord(raw: unknown): GoalSurfaceMemoryEntry[] {
  if (!Array.isArray(raw)) return [];
  return raw.flatMap(entry => {
    if (!isRecord(entry)) return [];
    const lesson = typeof entry.lesson === 'string' && entry.lesson ? entry.lesson : typeof entry.text === 'string' ? entry.text : null;
    if (lesson === null) return [];
    const memory: GoalSurfaceMemoryEntry = {
      ...(typeof entry.id === 'string' ? { id: entry.id } : {}),
      verdict: verdictShape(entry.verdict) ? entry.verdict as GoalSurfaceMemoryVerdict : 'inconclusive',
      text: lesson, createdAt: text(entry.at),
    };
    return typedValue<GoalSurfaceMemoryEntry[]>([memory], memoryShape) ?? [];
  });
}

const TEMPLATES: ReadonlySet<string> = new Set<string>(STITCH_LOOP_TEMPLATES);
const AUTONOMY_MODES: ReadonlySet<string> = new Set<string>(STITCH_LOOP_AUTONOMY_MODES);
const HEALTH_STATES: ReadonlySet<string> = new Set<string>(['optimizing', 'watching', 'degraded', 'paused', 'unknown']);
const CYCLE_STAGES: ReadonlySet<string> = new Set<string>(['observing', 'suggested', 'solving', 'awaiting_direction', 'building', 'pr_open', 'reflecting', 'settled', 'dismissed', 'failed']);

/** When something happened; a time that cannot be read counts as never. */
const stamp = (value: string | null): number => {
  const at = value ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? at : 0;
};

/**
 * One loop record as the daemon sends it. A field that is missing or unknown keeps its safest
 * meaning: a loop is never shown as more autonomous or healthier than the daemon said.
 */
export function parseStitchLoop(raw: unknown): StitchLoop | null {
  if (!isRecord(raw)) return null;
  const id = text(raw.id);
  const goalId = text(raw.goalId);
  if (!id || !goalId) return null;
  const paused = raw.paused === true;
  const cycle = isRecord(raw.cycle) ? raw.cycle : null;
  return {
    id,
    goalId,
    name: text(raw.name) ?? id,
    template: maybe<StitchLoopTemplate>(raw.template, TEMPLATES) ?? 'custom',
    autonomyMode: maybe<StitchLoopAutonomyMode>(raw.autonomyMode, AUTONOMY_MODES) ?? 'observe',
    state: paused ? 'paused' : maybe<StitchLoopHealthState>(raw.state, HEALTH_STATES) ?? 'unknown',
    cycleId: text(cycle?.id),
    cycleStage: maybe<StitchCycleStage>(cycle?.stage, CYCLE_STAGES),
    repoPath: text(raw.repoPath) ?? '',
    targetUrl: text(raw.targetUrl),
    paused,
    updatedAt: text(raw.updatedAt),
    lastProbedAt: text(raw.lastProbedAt),
    cycle: {
      ...parseGoalSurfaceCycle(raw.cycle),
      metric: metricFromRecord(raw.metric, cycle, raw.memory),
      pr: prFromBuild(cycle?.build, maybe<StitchCycleStage>(cycle?.stage, CYCLE_STAGES)),
      memory: memoryFromRecord(raw.memory),
    },
  };
}

/** The loops the daemon lists, the one changed last first: that is the one a Goal's surface is about. */
export function parseStitchLoops(payload: unknown, goalId?: string | null): StitchLoop[] {
  if (!isRecord(payload) || payload.ok === false || !Array.isArray(payload.loops)) {
    throw new Error('the hub did not send a loop list');
  }
  const loops: StitchLoop[] = [];
  for (const row of payload.loops) {
    const loop = parseStitchLoop(row);
    if (!loop) throw new Error('the hub sent an invalid loop');
    if (!goalId || loop.goalId === goalId) loops.push(loop);
  }
  return loops.sort((a, b) => stamp(b.updatedAt) - stamp(a.updatedAt));
}

/** The loop as the surface's `/loop` shows it, with whatever its cycle produced. */
export function loopStateOf(loop: StitchLoop | null | undefined): GoalSurfaceLoopState | null {
  if (!loop) return null;
  return {
    id: loop.id, template: loop.template, autonomyMode: loop.autonomyMode, state: loop.state, cycleId: loop.cycleId, cycleStage: loop.cycleStage,
    metric: loop.cycle?.metric ?? null,
    secondaryMetric: loop.cycle?.secondaryMetric ?? null,
    evidence: loop.cycle?.evidence ?? [],
    solutions: loop.cycle?.solutions ?? [],
    selectedSolutionId: loop.cycle?.selectedSolutionId ?? null,
    visual: loop.cycle?.visual ?? null,
    pr: loop.cycle?.pr ?? null,
    memory: loop.cycle?.memory ?? [],
    hypotheses: loop.cycle?.hypotheses ?? [],
    table: loop.cycle?.table ?? null,
  };
}

/**
 * Reads the answer of `GET /api/loopx/goal-surfaces/:goalId`. `refused` carries the daemon's
 * reason when it rejected a saved layout and sent one it made instead. A surface this page's own
 * validator refuses comes back as issues rather than as something half-read.
 */
export function readGoalSurfaceDocument(payload: unknown, goalId: string, fallbackStage: GoalSurfaceStage):
  | { document: GoalSurfaceDocument; refused: string | null }
  | { issues: A2UIValidationIssue[] } {
  if (!isRecord(payload)) return { issues: [{ code: 'document_invalid', path: '/surface' }] };
  const surface = own(payload, 'surface');
  const dataModel = own(payload, 'dataModel');
  if (!isRecord(surface) || !isRecord(dataModel)) return { issues: [{ code: 'document_invalid', path: isRecord(surface) ? '/dataModel' : '/surface' }] };
  const goalStage = isRecord(dataModel.goal) ? dataModel.goal.stage : null;
  const sentStage = own(payload, 'stage');
  const stage = isGoalSurfaceStage(sentStage) ? sentStage : isGoalSurfaceStage(goalStage) ? goalStage : fallbackStage;
  const issues = validateA2UISurface(surface);
  if (own(payload, 'ok') !== undefined && payload.ok !== true) issues.push({ code: 'document_invalid', path: '/ok' });
  if (own(payload, 'goalId') !== undefined && payload.goalId !== goalId) issues.push({ code: 'document_invalid', path: '/goalId' });
  if (sentStage !== undefined && !isGoalSurfaceStage(sentStage)) issues.push({ code: 'document_invalid', path: '/stage' });
  if (isGoalSurfaceStage(sentStage) && isGoalSurfaceStage(goalStage) && sentStage !== goalStage) issues.push({ code: 'document_invalid', path: '/dataModel/goal/stage' });
  if (own(payload, 'source') !== undefined && payload.source !== 'agent_override' && payload.source !== 'synthesized') issues.push({ code: 'document_invalid', path: '/source' });
  for (const key of ['updatedAt', 'validationError', 'toast']) {
    if (!optionalText(own(payload, key))) issues.push({ code: 'document_invalid', path: `/${key}` });
  }
  const metadata: Record<string, unknown> = {};
  for (const [key, shape] of Object.entries(metadataFields)) {
    const value = own(payload, key);
    if (!shape(value)) issues.push({ code: 'document_invalid', path: `/${key}` });
    else if (value !== undefined) metadata[key] = value;
  }
  issues.push(...validateGoalSurfaceDataModel(dataModel, goalId).map(issue => ({ ...issue, path: `/dataModel${issue.path}` })));
  if (issues.length) return { issues };
  return {
    document: {
      goalId, stage, surface: asA2UISurface(surface), dataModel: dataModel as unknown as GoalSurfaceDataModel,
      source: payload.source === 'agent_override' ? 'agent_override' : 'synthesized',
      ...metadata, updatedAt: text(own(payload, 'updatedAt')),
    },
    refused: text(own(payload, 'validationError')),
  };
}

/** What `POST /api/loopx/goal-surfaces/:goalId/action` answers: the Goal's stage now, and the daemon's words for what it did. */
export function readGoalSurfaceAction(payload: unknown): GoalSurfaceActionResult {
  if (!isRecord(payload) || (own(payload, 'ok') !== undefined && payload.ok !== true)) throw new Error('the hub refused the surface action');
  const stage = own(payload, 'stage');
  if (stage !== undefined && !isGoalSurfaceStage(stage)) throw new Error('the hub sent an invalid surface action stage');
  if (!optionalText(own(payload, 'toast'))) throw new Error('the hub sent an invalid surface action message');
  return { stage: isGoalSurfaceStage(stage) ? stage : null, message: text(own(payload, 'toast')) };
}

/** Match only this action's stock daemon receipt. Custom text and unknown results stay verbatim. */
export function describeSurfaceAction(action: AllowedSurfaceActionId, message: string): string {
  if (!message) return t('a2ui.action.done');
  switch (action) {
    case 'advance_stage': {
      const stage = GOAL_SURFACE_STAGES.find(name => message === en['a2ui.receipt.advance_stage'](name));
      return stage ? t('a2ui.receipt.advance_stage', t(`a2ui.stage.${stage}`)) : message;
    }
    case 'run_probe': {
      if (message === en['a2ui.receipt.unavailable']) return t('a2ui.receipt.unavailable');
      const probe = /^Probe complete: (no value|-?\d+(?:\.\d+)?(?:e[+-]?\d+)?) (.*)$/.exec(message);
      if (!probe) return message;
      const value = probe[1] === 'no value' ? t('a2ui.metric.noReading') : probe[1];
      return t('a2ui.receipt.run_probe', value, probe[2]);
    }
    case 'refresh_reflect': {
      const verdict = /^Reflection: (\w+)$/.exec(message)?.[1];
      return verdictShape(verdict) ? t('a2ui.receipt.refresh_reflect', t(`a2ui.memory.verdict.${verdict as GoalSurfaceMemoryVerdict}`)) : message;
    }
    case 'start_build':
      if (message === en['a2ui.receipt.buildFailed']) return t('a2ui.receipt.buildFailed');
      if (message === en['a2ui.receipt.branchReady']) return t('a2ui.receipt.branchReady');
      break;
    case 'toggle_checklist':
      if (message === en['a2ui.receipt.reopened']) return t('a2ui.receipt.reopened');
      break;
  }
  const key = `a2ui.receipt.${action}` as const;
  return message === en[key] ? t(key) : message;
}

const SYNTH_EXACT_KEYS: Readonly<Record<string, MessageKey>> = {
  'Grounded observations and open hypotheses': 'a2ui.synth.banner.explore',
  'Choose the direction; a human starts the sandbox build': 'a2ui.synth.banner.decide',
  'Review the sandbox evidence and pull request': 'a2ui.synth.banner.review',
  'Watch outcome has not been measured': 'a2ui.synth.banner.watchUnmeasured',
  'Watch measurement is not attributed to the current cycle': 'a2ui.synth.banner.watchUnattributed',
  'Watch outcome is not verified by fresh telemetry': 'a2ui.synth.banner.watchStale',
  'Watching a measured improvement': 'a2ui.synth.banner.watchImproved',
  'Measured regression needs attention': 'a2ui.synth.banner.watchRegressed',
  'Watching measured outcomes': 'a2ui.synth.banner.watchNeutral',
  'Watch outcome remains unverified': 'a2ui.synth.banner.watchUnverified',
  'Replanning required: loop is degraded after prior regression': 'a2ui.synth.replan.degradedTitle',
  'A prior regression opened a fresh observation cycle. Review RewardMemory lessons and run a fresh probe before starting another build.': 'a2ui.synth.replan.degradedBody',
  'Replanning required: measured regression': 'a2ui.synth.replan.regressedTitle',
  'The post-merge reading regressed against baseline. Inspect RewardMemory lessons and run a fresh probe before starting another build.': 'a2ui.synth.replan.regressedBody',
  'Replanning cue: target metric did not move': 'a2ui.synth.replan.neutralTitle',
  'The post-merge reading stayed flat against baseline. Re-check the hypothesis and evidence before spending another cycle.': 'a2ui.synth.replan.neutralBody',
  'Replanning cue: outcome remains inconclusive': 'a2ui.synth.replan.inconclusiveTitle',
  'Telemetry is incomplete or missing a valid baseline. Refresh reflection or run a fresh probe before deciding.': 'a2ui.synth.replan.inconclusiveBody',
  'Metric history': 'a2ui.synth.section.metricHistory',
  'Watch window': 'a2ui.synth.section.watchWindow',
  'Current metric history': 'a2ui.synth.section.currentHistory',
  Evidence: 'a2ui.synth.section.evidence',
  'Grounded evidence': 'a2ui.synth.section.groundedEvidence',
  'Evidence details': 'a2ui.synth.section.evidenceDetails',
  Hypotheses: 'a2ui.synth.section.hypotheses',
  'Hypothesis tree': 'a2ui.synth.section.hypothesisTree',
  'Solution options': 'a2ui.synth.section.solutions',
  'Before / after preview': 'a2ui.synth.section.beforeAfter',
  'Visual verification': 'a2ui.synth.section.visualVerify',
  'Comparison data': 'a2ui.synth.section.comparisonData',
  'Verification data': 'a2ui.synth.section.verificationData',
  'Archived comparison': 'a2ui.synth.section.archivedComparison',
  'Archived data': 'a2ui.synth.section.archivedData',
  'Prior lessons': 'a2ui.synth.section.priorLessons',
  RewardMemory: 'a2ui.synth.section.memory',
  'Human merge gate': 'a2ui.synth.section.humanMergeGate',
  'Telemetry is unavailable; retry the probe before deciding.': 'a2ui.synth.hint.exploreUnavailable',
  'Evidence is grounded and ready for review.': 'a2ui.synth.hint.exploreReady',
  'Select an option, then start an isolated sandbox build. Human review and merge remain required.': 'a2ui.synth.hint.decide',
  'A human must review and merge the pull request. Reflection only measures outcomes.': 'a2ui.synth.hint.review',
  'Regression detected; run a fresh probe to open a new observation cycle before building.': 'a2ui.synth.hint.watchRegressed',
  'Verified improvement is being watched; refresh reflection or pause the loop anytime.': 'a2ui.synth.hint.watchImproved',
  'Refresh reflection to check post-change telemetry, or run a fresh probe to inspect new signals.': 'a2ui.synth.hint.watchDefault',
  'Run probe': 'a2ui.action.run_probe',
  'Continue to options': 'a2ui.synth.action.continueOptions',
  'Dismiss cycle': 'a2ui.action.dismiss_cycle',
  'Build selected solution': 'a2ui.synth.action.buildSelected',
  'Refresh reflection': 'a2ui.action.refresh_reflect',
  'Continue to watch': 'a2ui.synth.action.continueWatch',
  'Pause loop': 'a2ui.action.pause_loop',
  'Resume loop': 'a2ui.action.resume_loop',
  'No observations yet': 'a2ui.synth.since.none',
  'Review exact test commands and results': 'a2ui.synth.check.tests',
  'Inspect changed files and unified diff': 'a2ui.synth.check.diff',
};

/** Localize only exact stock daemon-synthesized labels/banners; custom agent copy stays verbatim. */
export function localizeSynthesizedText(value: string | null | undefined): string | null {
  if (!value || !value.trim()) return null;
  const trimmed = value.trim();
  if (Object.hasOwn(SYNTH_EXACT_KEYS, trimmed)) {
    return t(SYNTH_EXACT_KEYS[trimmed] as never);
  }
  const cycleMatch = /^Cycle\s+[A-Za-z0-9._-]+\s+updated\s+(.+)$/.exec(trimmed);
  if (cycleMatch) {
    const ts = Date.parse(cycleMatch[1]);
    return t('a2ui.synth.since.cycleUpdated', Number.isFinite(ts) ? formatDateTime(ts) : cycleMatch[1]);
  }
  const probeMatch = /^Last probe\s+(.+)$/.exec(trimmed);
  if (probeMatch) {
    const ts = Date.parse(probeMatch[1]);
    return t('a2ui.synth.since.lastProbe', Number.isFinite(ts) ? formatDateTime(ts) : probeMatch[1]);
  }
  const openPrMatch = /^Open PR #(\d*)\s+and review CI$/.exec(trimmed);
  if (openPrMatch) {
    return t('a2ui.synth.check.openPr', openPrMatch[1] ? `#${openPrMatch[1]}` : '');
  }
  return value;
}

// ---------------------------------------------------------------------------------------
// Metrics: a missing reading is missing, never zero
// ---------------------------------------------------------------------------------------

/** True when a metric has no reading to show: nothing was measured, or the source is down. */
export function isMetricUnavailable(value: unknown, freshness: unknown): boolean {
  return typeof value !== 'number' || !Number.isFinite(value) || freshness === 'unavailable';
}

/** The one qualifier a reading needs: `unavailable`, `stale`, or `fresh`. */
export function metricReadingState(metric: { current?: unknown; freshness?: unknown } | null | undefined): MetricFreshness {
  if (!metric || isMetricUnavailable(metric.current, metric.freshness)) return 'unavailable';
  return metric.freshness === 'stale' ? 'stale' : 'fresh';
}

/** The samples of a history that were really measured, each with its place in the series; a null is a gap, not a zero. */
export function measuredSamples(history: unknown): Array<{ value: number; index: number }> {
  if (!Array.isArray(history)) return [];
  return history.flatMap((value, index) => (typeof value === 'number' && Number.isFinite(value) ? [{ value, index }] : []));
}

/** Whether a series has a reading at its end. An outage leaves the last samples missing. */
export function historyTailState(history: unknown, freshness: unknown): MetricFreshness {
  if (freshness === 'unavailable' || freshness === 'stale') return freshness;
  const samples = measuredSamples(history);
  if (!samples.length) return 'unavailable';
  const last = samples[samples.length - 1].index;
  return Array.isArray(history) && last === history.length - 1 ? 'fresh' : 'unavailable';
}

export type MetricTrendTone = 'neutral' | 'positive' | 'warn' | 'danger';
export type WorktreeExecutionStatus = 'running' | 'completed' | 'failed' | 'awaitingReview' | 'idle';

/**
 * Classifies one worktree execution task honestly by task lifecycle (never inferring test pass/fail
 * without an explicit test-result field, and never claiming "running" if `settledAt` is set).
 */
export function classifyWorktreeTask(task: {
  status: string;
  awaitingReview?: boolean;
  settledAt?: string | null;
}): WorktreeExecutionStatus {
  const settled = typeof task.settledAt === 'string' && task.settledAt.trim().length > 0;
  if (task.status === 'failed') return 'failed';
  if (task.status === 'completed') return 'completed';
  if (task.awaitingReview) return 'awaitingReview';
  if (task.status === 'running' && !settled) return 'running';
  return 'idle';
}

const DAEMON_DELTA_RE = /^(-?\d+(?:\.\d+)?)([^>]*?)\s*->\s*(-?\d+(?:\.\d+)?)([^(]*?)\s*\(([+-]?\d+(?:\.\d+)?)([^)]*)\)$/;
const SIGNED_DELTA_RE = /^([+-])\s*(\d+(?:\.\d+)?)/;

/**
 * Normalizes a metric delta string for display:
 * - Suppresses redundant identical-baseline daemon deltas like `5 -> 5 (0)` or `1% -> 1% (0%)`.
 * - Preserves non-zero deltas and computes semantic `improved` direction when known.
 */
export function formatMetricDelta(
  value: number | null,
  unit: string | null | undefined,
  delta: string | null | undefined,
  direction: MetricDirection | null | undefined,
): { text: string; improved: boolean | null } | null {
  if (value === null || typeof delta !== 'string') return null;
  const trimmed = delta.trim();
  if (!trimmed) return null;
  const sameBaseline = deltaText(value, value, unit ?? '');
  if (trimmed === sameBaseline) return null;
  const daemonMatch = DAEMON_DELTA_RE.exec(trimmed);
  if (daemonMatch) {
    const before = Number(daemonMatch[1]);
    const after = Number(daemonMatch[3]);
    const diff = Number(daemonMatch[5]);
    if (Number.isFinite(before) && Number.isFinite(after) && before === after && diff === 0) return null;
    const improved = Number.isFinite(diff) && diff !== 0 && direction
      ? (direction === 'lower_is_better' ? diff < 0 : diff > 0)
      : null;
    return { text: trimmed, improved };
  }
  const signedMatch = SIGNED_DELTA_RE.exec(trimmed);
  if (signedMatch) {
    const magnitude = Number(signedMatch[2]);
    const signed = signedMatch[1] === '-' ? -magnitude : magnitude;
    const improved = Number.isFinite(signed) && signed !== 0 && direction
      ? (direction === 'lower_is_better' ? signed < 0 : signed > 0)
      : null;
    return { text: trimmed, improved };
  }
  return { text: trimmed, improved: null };
}

/**
 * Monochrome-first trend color: neutral ink by default; semantic danger/warn on regression,
 * positive when verified improved or hitting target cleanly.
 */
export function metricTrendTone(options: {
  points: MetricHistory;
  direction?: MetricDirection | null;
  target?: number | null;
  watchVerdict?: GoalSurfaceMemoryVerdict | null;
  freshness?: MetricFreshness | null;
}): MetricTrendTone {
  const { points, direction, target, watchVerdict, freshness } = options;
  if (freshness && freshness !== 'fresh') return 'neutral';
  if (watchVerdict === 'regressed') return 'danger';
  if (watchVerdict === 'improved') return 'positive';
  if (watchVerdict === 'neutral' || watchVerdict === 'inconclusive') return 'neutral';
  const samples = measuredSamples(points);
  if (samples.length < 2 || !direction) return 'neutral';
  const prev = samples[samples.length - 2].value;
  const last = samples[samples.length - 1].value;
  const diff = last - prev;
  if (diff === 0) return 'neutral';
  const movingBetter = direction === 'lower_is_better' ? diff < 0 : diff > 0;
  const metTarget = typeof target === 'number' && Number.isFinite(target)
    ? (direction === 'lower_is_better' ? last <= target : last >= target)
    : null;
  if (!movingBetter) return metTarget === false ? 'danger' : 'warn';
  return metTarget === true ? 'positive' : 'neutral';
}

export interface ChartScale {
  floor: number;
  ceiling: number;
  ticks: number[];
  isInteger: boolean;
}

const NICE_MULTIPLIERS = [1, 2, 5, 10] as const;

function nextNiceStep(rawStep: number, integerOnly: boolean): number {
  const safe = rawStep > 0 && Number.isFinite(rawStep) ? rawStep : 1;
  const exponent = Math.floor(Math.log10(safe));
  const power = 10 ** exponent;
  const fraction = safe / power;
  const mult = NICE_MULTIPLIERS.find(m => m >= fraction - 1e-9) ?? 10;
  const step = mult * power;
  return integerOnly ? Math.max(1, Math.round(step)) : Number(step.toPrecision(12));
}

function cleanScaleFloat(value: number, step: number): number {
  if (!Number.isFinite(value) || Math.abs(value) <= Math.abs(step) * 1e-9) return 0;
  return Number(value.toPrecision(12));
}

/**
 * Chooses Intl.NumberFormatOptions for TrendChart Y-axis tick labels from tick spacing
 * so adjacent fractional ticks remain distinguishable while integer scales stay whole numbers.
 */
export function chartTickFormatOptions(scale: ChartScale, value: number): Intl.NumberFormatOptions {
  if (scale.isInteger || value === 0) return { maximumFractionDigits: 0 };
  let minStep = Infinity;
  let maxAbs = 0;
  for (let i = 0; i < scale.ticks.length; i++) {
    const abs = Math.abs(scale.ticks[i]);
    if (abs > maxAbs) maxAbs = abs;
    if (i > 0) {
      const diff = Math.abs(scale.ticks[i - 1] - scale.ticks[i]);
      if (diff > 0 && diff < minStep) minStep = diff;
    }
  }
  if (!Number.isFinite(minStep) || minStep <= 0) minStep = maxAbs || Math.abs(value);
  let digits = Math.max(0, -Math.floor(Math.log10(minStep) + 1e-9));
  while (digits < 20 && Math.abs(Math.round(minStep * 10 ** digits) - minStep * 10 ** digits) > 1e-6) {
    digits += 1;
  }
  if (digits > 6 && maxAbs < 1e-6) {
    const sig = Math.min(12, Math.max(2, Math.ceil(Math.log10((maxAbs || minStep) / minStep) - 1e-9) + 1));
    return { notation: 'scientific', maximumSignificantDigits: sig };
  }
  return { maximumFractionDigits: Math.min(20, Math.max(3, digits)) };
}

/**
 * Computes clean Y-axis ticks using 1-2-5 nice steps:
 * - Integer series never produce fractional ticks (e.g. [0, 1, 5] -> [6, 4, 2, 0]).
 * - Non-negative values never dip below zero.
 */
export function computeChartScale(values: readonly number[]): ChartScale {
  const finite = values.filter(v => typeof v === 'number' && Number.isFinite(v));
  if (!finite.length) return { floor: 0, ceiling: 1, ticks: [1, 0], isInteger: true };
  const isInteger = finite.every(v => Number.isInteger(v));
  const rawMin = finite.reduce((min, v) => Math.min(min, v), Infinity);
  const rawMax = finite.reduce((max, v) => Math.max(max, v), -Infinity);
  const span = rawMax - rawMin;

  if (span === 0) {
    if (isInteger) {
      if (rawMin >= 0) {
        const step = Math.max(1, nextNiceStep(Math.max(1, rawMax) / 2, true));
        const floor = rawMin === 0 ? 0 : Math.max(0, Math.floor((rawMin - step) / step) * step);
        const ceiling = Math.max(floor + step * 2, Math.ceil((rawMax + step) / step) * step);
        const ticks: number[] = [];
        for (let v = ceiling; v >= floor; v -= step) ticks.push(v);
        return { floor, ceiling, ticks, isInteger: true };
      }
      const step = Math.max(1, nextNiceStep(Math.abs(rawMax) / 2, true));
      const floor = rawMin - step;
      const ceiling = rawMax + step;
      return { floor, ceiling, ticks: [ceiling, rawMax, floor], isInteger: true };
    }
    const pad = Math.abs(rawMax) * 0.2 || 1;
    const step = nextNiceStep(pad, false);
    const floor = rawMin >= 0
      ? Math.max(0, cleanScaleFloat(Math.floor((rawMin - step) / step) * step, step))
      : cleanScaleFloat(Math.floor((rawMin - step) / step) * step, step);
    const ceiling = cleanScaleFloat(Math.ceil((rawMax + step) / step) * step, step);
    const ticks: number[] = [];
    for (let i = 0; i <= 4; i++) {
      const v = cleanScaleFloat(ceiling - i * step, step);
      if (v < floor - step * 1e-9) break;
      ticks.push(v);
    }
    return { floor, ceiling, ticks, isInteger: false };
  }

  let step = nextNiceStep(span / 3, isInteger);
  let floor = Math.floor(rawMin / step) * step;
  if (rawMin >= 0 && floor < 0) floor = 0;
  let ceiling = Math.ceil(rawMax / step) * step;
  if (ceiling <= floor) ceiling = floor + step;

  // Keep ticks readable (at most 5 ticks / 4 intervals).
  for (let guard = 0; guard < 6 && Math.round((ceiling - floor) / step) > 4; guard++) {
    step = nextNiceStep(step * 1.5, isInteger);
    floor = Math.floor(rawMin / step) * step;
    if (rawMin >= 0 && floor < 0) floor = 0;
    ceiling = Math.ceil(rawMax / step) * step;
  }

  const count = Math.max(1, Math.round((ceiling - floor) / step));
  const ticks: number[] = [];
  for (let i = 0; i <= count; i++) {
    const val = isInteger ? Math.round(ceiling - i * step) : cleanScaleFloat(ceiling - i * step, step);
    ticks.push(Object.is(val, -0) ? 0 : val);
  }
  return {
    floor: isInteger ? Math.round(floor) : cleanScaleFloat(floor, step),
    ceiling: isInteger ? Math.round(ceiling) : cleanScaleFloat(ceiling, step),
    ticks,
    isInteger,
  };
}

// ---------------------------------------------------------------------------------------
// The default layout
// ---------------------------------------------------------------------------------------

/** How many todo rows the default checklist lists. The Tasks tab has the whole board. */
export const DEFAULT_CHECKLIST_ROWS = 12;

/**
 * Builds the surface for a Goal whose daemon has no surface to give, binding only what the
 * Goal's own status carries: its status, what it waits on, the recommended action, both todo
 * lists and its monitors. A region with nothing to show is left out rather than filled; a loop
 * that has produced no reading shows that it has none, and never a zero.
 */
export function synthesizeLocalGoalSurface(
  detail: LoopxGoalDetail,
  stage: GoalSurfaceStage,
  loop: GoalSurfaceLoopState | null = null,
  observations?: GoalSurfaceDataModel,
): GoalSurfaceDocument {
  const rows = [
    ...detail.userTodos.items.map((item) => ({ item, owner: t('a2ui.synth.you') })),
    ...detail.agentTodos.items.map((item) => ({ item, owner: t('a2ui.synth.agent') })),
  ];
  const seen = new Set<string>();
  const isDone = (row: (typeof rows)[number]) => isTaskDone(row.item.status);
  // Open work first, so a long board still shows what is left; the done rows fill the rest.
  const checklist: GoalSurfaceChecklistItem[] = [];
  for (const { item, owner } of [...rows.filter((row) => !isDone(row)), ...rows.filter(isDone)]) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    if (checklist.length === DEFAULT_CHECKLIST_ROWS) break;
    checklist.push({ id: item.id, text: item.text, owner, done: isTaskDone(item.status) });
  }
  const todoTotal = detail.userTodos.total + detail.agentTodos.total;
  const todoDone = detail.userTodos.done + detail.agentTodos.done;

  const now = Date.now();
  const wakeText = (nextDueAt: string | null): string => {
    if (!nextDueAt) return t('loopx.monitors.unscheduled');
    const when = formatDateTime(nextDueAt);
    return Date.parse(nextDueAt) <= now ? `${t('loopx.monitors.dueNow')} · ${when}` : when;
  };
  const monitorTable: GoalSurfaceTable | null = detail.monitors.length ? {
    headers: [t('loopx.monitors.targetKey'), t('loopx.monitors.cadence'), t('loopx.monitors.nextWakeup')],
    rows: detail.monitors.map((monitor) => ({ cells: [monitor.title, monitor.cadence ?? '—', wakeText(monitor.nextDueAt)] })),
  } : null;
  const table = loop?.table ?? monitorTable;

  const status = detail.status ?? 'unknown';
  const waitingOnYou = detail.waitingOn === 'user' || detail.waitingOn === 'owner'
    || detail.userTodos.open > 0 || status === 'active_state_user_gate' || status === 'active_state_user_todo'
    || status === 'pending_approval' || status === 'awaiting_approval' || status === 'blocked';
  const stopped = detail.activationState === 'stopped' || status === 'stopped';
  const unreadable = status === 'unknown' || status === 'state_incomplete' || status === 'state_projection_gap' || status === 'run_artifact_missing';
  const finished = ['done', 'completed', 'archived'].includes(status) || detail.activationState === 'archived';
  const live = countHostTurnStates(detail.hostTurns).live > 0;
  const execution = observations?.executionTasks;
  const stateLabel = finished ? t('loopx.goalsPage.filterDone') : stopped ? t('loopx.stoppedShort')
    : waitingOnYou ? t('loopx.goalsPage.filterNeedsYou')
    : observations?.latestProgress ? t('loopx.delivery.progress') : live ? t('loopx.goalsPage.filterRunning')
    : status === 'active' || status === 'active_state_running' ? t('loopx.goalsPage.filterIdle') : statusWord(status);
  const tone: A2UIStatusTone = waitingOnYou && !stopped && !finished ? 'warning' : unreadable ? 'danger' : stopped ? 'neutral' : 'info';
  const recommendation = (!finished && !stopped && !waitingOnYou && !observations?.acceptanceTree?.pendingOwnerGate
    ? executionNext(execution)?.title : null) ?? selectGoalSummary(detail.title, [detail.nextAction, detail.recommendedAction]);

  const dataModel: GoalSurfaceDataModel = {
    goal: {
      id: detail.goalId, title: detail.title, sinceDelta: null, stage, kind: null,
      status: stateLabel,
      recommendedAction: recommendation ?? (waitingOnYou ? t('a2ui.synth.waitingOnYou') : null),
      todoProgress: todoTotal > 0 ? t('loopx.overview.todoProgress', todoDone, todoTotal) : null,
    },
    checklist,
    table,
    metric: loop ? (loop.metric ?? null) : observations?.metric ?? null,
    secondaryMetric: loop?.secondaryMetric ?? null,
    ...(observations?.executionTasks && { executionTasks: observations.executionTasks }),
    ...(observations?.latestProgress && { latestProgress: observations.latestProgress }),
    ...(observations?.progressAt && { progressAt: observations.progressAt }),
    ...(observations?.deliveryChecks && { deliveryChecks: deliveryChecks(rows.map(({ item, owner }) => ({
      ...item,
      role: item.role ?? (owner === t('a2ui.synth.you') ? 'user' : 'agent'),
    })), execution?.items ?? []) }),
    ...(observations?.verifySummary && { verifySummary: observations.verifySummary }),
    ...(observations?.acceptanceTree && { acceptanceTree: observations.acceptanceTree }),
    ...(observations?.mountedVerifyTree && { mountedVerifyTree: observations.mountedVerifyTree }),
    evidence: observations?.evidence ?? loop?.evidence ?? [],
    solutions: loop?.solutions ?? [],
    selectedSolutionId: loop?.selectedSolutionId ?? null,
    visual: loop?.visual ?? null,
    pr: loop?.pr ?? null,
    hypotheses: loop?.hypotheses ?? [],
    memory: loop?.memory ?? [],
    loop: loop ? { id: loop.id, template: loop.template, autonomyMode: loop.autonomyMode, state: loop.state, cycleId: loop.cycleId, cycleStage: loop.cycleStage } : null,
  };

  const components: A2UIComponent[] = [];
  let rootId = 0;
  /** Adds a component and returns its id. Ids are stable, so the same status always yields the same surface. */
  const add = (type: A2UIComponent['type'], fields: Omit<A2UIComponent, 'id' | 'type'>): string => {
    const id = `${type.toLowerCase()}-${rootId++}`;
    components.push({ id, type, ...fields } as A2UIComponent);
    return id;
  };
  const root: string[] = [];

  // The page already names the Goal; the banner leads with where the Goal stands and what is asked of its owner.
  root.push(add('StatusBanner', { tone, title: bind('/goal/status'), subtitle: bind('/goal/recommendedAction') }));
  if (observations && dataModel.acceptanceTree) root.push(add('AcceptanceTreeCard', { tree: bind('/acceptanceTree') }));
  if (observations && dataModel.mountedVerifyTree) root.push(add('VerifyTreeExplorer', { mounted: bind('/mountedVerifyTree') }));
  if (dataModel.deliveryChecks && (!dataModel.mountedVerifyTree || dataModel.executionTasks || dataModel.verifySummary?.guards.length)) {
    root.push(add('DeliveryChecks', { checks: bind('/deliveryChecks') }));
  }
  if (loop && !recommendation && !waitingOnYou && todoTotal > 0 && !checklist.length) {
    // Todos are counted but none was listed: say how many, rather than show an empty list or nothing.
    root.push(add('StatusBanner', { tone: 'neutral', title: bind('/goal/todoProgress') }));
  }

  const watch = loop?.metric?.watch;
  const showAfter = !!watch && watch.cycleId === loop?.cycleId && watch.freshness !== 'unavailable'
    && numberShape(watch.afterValue) && loop?.metric?.after === watch.afterValue;
  const metricCard = (pointer: '/metric' | '/secondaryMetric', reading: 'current' | 'after') => add('MetricCard', {
    label: bind(`${pointer}/label`), value: bind(`${pointer}/${reading}`), unit: bind(`${pointer}/unit`), target: bind(`${pointer}/target`),
    direction: bind(`${pointer}/direction`),
    delta: bind(`${pointer}/${reading === 'current' ? 'delta' : 'afterDelta'}`),
    freshness: bind(`${pointer}/${reading === 'current' ? 'freshness' : 'watch/freshness'}`),
    sparkline: bind(`${pointer}/${reading === 'current' ? 'history' : 'watchHistory'}`),
    observedAt: bind(`${pointer}/${reading === 'current' ? 'observedAt' : 'watch/observedAt'}`),
    note: bind(`${pointer}/reason`),
  });
  if (!loop && stage === 'explore' && observations?.metric && (observations.metric.current != null || measuredSamples(observations.metric.history).length)) {
    root.push(metricCard('/metric', 'current'));
    if (measuredSamples(observations.metric.history).length > 1) root.push(add('TrendChart', {
      points: bind('/metric/history'), target: bind('/metric/target'), unit: bind('/metric/unit'),
      freshness: bind('/metric/freshness'), note: bind('/metric/reason'),
    }));
  }
  if ((stage === 'explore' || stage === 'watch') && loop) {
    const reading = stage === 'watch' && showAfter ? 'after' : 'current';
    root.push(loop.secondaryMetric
      ? add('Grid', { columns: 2, children: [metricCard('/metric', reading), metricCard('/secondaryMetric', 'current')] })
      : metricCard('/metric', reading));
  }
  if (stage === 'explore' && dataModel.evidence?.length) root.push(add('EvidenceList', { items: bind('/evidence') }));
  if (stage === 'decide' && dataModel.solutions?.length) root.push(add('SolutionCompare', { items: bind('/solutions'), selectedId: bind('/selectedSolutionId') }));
  if (stage === 'review' && (loop?.pr || (loop && dataModel.executionTasks?.items.length))) root.push(add('DiffPreview', { pr: bind('/pr') }));
  if (stage === 'review' && loop?.visual) root.push(add('VisualBeforeAfter', { data: bind('/visual') }));
  if (stage === 'watch' && loop) {
    root.push(add('TrendChart', {
      points: bind(showAfter ? '/metric/watchHistory' : '/metric/history'), target: bind('/metric/target'),
      unit: bind('/metric/unit'), direction: bind('/metric/direction'),
      freshness: bind(showAfter ? '/metric/watch/freshness' : '/metric/freshness'), note: bind('/metric/reason'),
    }));
    if (dataModel.memory?.length) root.push(add('MemoryList', { items: bind('/memory') }));
  }
  if (checklist.length) {
    root.push(add('Checklist', {
      // The core may have counted more todos than it listed, or the list may be cut: the title says how many are shown.
      title: observations ? bind('/goal/todoProgress') : checklist.length < todoTotal ? t('a2ui.synth.openWorkPartial', checklist.length, todoTotal) : t('a2ui.synth.openWork'),
      items: bind('/checklist'),
    }));
  }
  if (observations && !checklist.length && todoTotal > 0) {
    root.push(add('StatusBanner', { tone: 'neutral', title: bind('/goal/todoProgress') }));
  }
  if (table) root.push(add('DataTable', { ...(loop?.table ? {} : { title: t('a2ui.synth.monitors') }), table: bind('/table') }));

  if (loop) {
    const actions: A2UISurfaceAction[] = [];
    if (stage === 'explore') actions.push({ actionId: 'run_probe' });
    if (stage === 'review' && loop.cycleId) actions.push({ actionId: 'start_build', payload: { cycleId: loop.cycleId } });
    if (stage === 'decide' && loop.cycleId) actions.push({ actionId: 'dismiss_cycle', payload: { cycleId: loop.cycleId } });
    if (stage === 'watch') actions.push({ actionId: 'refresh_reflect' });
    if (stage !== 'watch') actions.push({ actionId: 'advance_stage', style: 'primary' });
    if (loop.state === 'paused') actions.push({ actionId: 'resume_loop' });
    else if (stage === 'watch') actions.push({ actionId: 'pause_loop' });
    root.push(add('ActionBar', { actions }));
  }

  const rootComponent = add('Stack', { children: root });
  return {
    goalId: detail.goalId,
    stage,
    surface: { version: A2UI_VERSION, surfaceId: `goal:${detail.goalId}:${stage}:default`, catalogId: A2UI_CATALOG_ID, rootId: rootComponent, components },
    dataModel,
    source: 'synthesized',
    updatedAt: null,
  };
}

// ---------------------------------------------------------------------------------------
// The Surface / classic choice, kept per Goal on this device
// ---------------------------------------------------------------------------------------

/** Where the choice is kept: one Goal per entry, so opting in on one never changes another. */
export const GOAL_SURFACE_MODE_KEY = 'calli.goalSurface.mode';

export type SurfaceModeStorage = Pick<Storage, 'getItem' | 'setItem'>;

/** This device's storage, or null where none can be read: outside a browser, or when access is blocked. */
export function surfaceModeStorage(): SurfaceModeStorage | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage;
  } catch {
    return null;
  }
}

const modeScope = (hostId: string | null | undefined, goalId: string): string => `${hostId ? `${hostId}:` : ''}${goalId}`;

/** A reader defaults to the live view unless explicitly switched to details on this host. */
export function readGoalSurfaceMode(storage: SurfaceModeStorage | null | undefined, hostId: string | null | undefined, goalId: string): boolean {
  try {
    const parsed: unknown = JSON.parse(storage?.getItem(GOAL_SURFACE_MODE_KEY) ?? 'null');
    const goals = isRecord(parsed) ? own(parsed, 'on') : null;
    return !isRecord(goals) || own(goals, modeScope(hostId, goalId)) !== false;
  } catch {
    return true;
  }
}

export function writeGoalSurfaceMode(storage: SurfaceModeStorage | null | undefined, hostId: string | null | undefined, goalId: string, on: boolean): void {
  try {
    if (!storage) return;
    const parsed: unknown = JSON.parse(storage.getItem(GOAL_SURFACE_MODE_KEY) ?? 'null');
    const saved = isRecord(parsed) ? own(parsed, 'on') : null;
    // No prototype: a Goal id is whatever the core says, and must only ever become one own key.
    const goals: Record<string, boolean> = Object.assign(Object.create(null) as Record<string, boolean>, isRecord(saved) ? saved : {});
    const scope = modeScope(hostId, goalId);
    if (on) delete goals[scope];
    else goals[scope] = false;
    storage.setItem(GOAL_SURFACE_MODE_KEY, JSON.stringify({ on: goals }));
  } catch {
    // Storage can be blocked: the choice then lasts for this page only.
  }
}
